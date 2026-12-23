import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import requests as requests_lib
from conftest import everything
from fastapi.testclient import TestClient

from formflow import console, mock_api
from formflow import store as store_module
from formflow.clients import InternalApi
from formflow.config import Settings
from formflow.gateway import Gateway, GatewayError, Reply, build_gateway, dump_reply, is_simple
from formflow.graph import build_graph, email_key, process
from formflow.mailbox import read_inbox
from formflow.offline import OfflineModel
from formflow.sanitize import html_to_text
from formflow.tracing import make_client, mask, tracing

DATA = Path(__file__).parent.parent / "data"
POLICIES = json.loads((DATA / "policies.json").read_text())
LABELS = json.loads((DATA / "labels.json").read_text())
EMAILS = {e["webLink"].rsplit("/", 1)[-1]: e for e in read_inbox(DATA / "inbox")}


class FakeModel:
    def __init__(self, *replies, name="fake"):
        self.provider, self.name, self.replies, self.calls = "test", name, list(replies), 0

    def wait(self):
        pass

    def complete(self, system, user):
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply, 10, 5)


@pytest.fixture
def env(new_store):
    class Env:
        workitems = {}  # noqa: RUF012 - a new class for each test
        store = new_store()
        http = TestClient(mock_api.create_app(POLICIES, workitems.setdefault))

        def run(self, name, model=None, api=None):
            model = model or OfflineModel()
            gateway = Gateway([model], [model], self.store, sleep=lambda s: None)
            api = api or InternalApi(self.http, sleep=lambda s: None)
            process(build_graph(self.store, gateway, api), self.store, EMAILS[name])
            return self.store.get(email_key(EMAILS[name]))

    return Env()


# The free-text email needs a real LLM, so the label parser cannot do it.
@pytest.mark.parametrize("name", [n for n in EMAILS if n != "13-free-text-claim"])
def test_samples_reach_the_labelled_outcome(env, name):
    decision, label = env.run(name), LABELS[name]
    assert {k: decision[k] for k in ("status", "confidence", "reasons")} == {
        k: label[k] for k in ("status", "confidence", "reasons")
    }
    created = label["status"] == "workitem_created"
    assert len(env.workitems) == (1 if created else 0)
    assert len(everything(env.store, "triage")) == (0 if created else 1)
    for field, value in label.get("fields", {}).items():
        assert decision["extraction"][field] == value


def test_income_protection_uses_the_date_work_stopped(env):
    details = env.run("23-income-protection-online")["extraction"]["details"]
    assert details["unableToWorkFrom"] == "2026-10-05"


def test_same_email_twice_creates_one_workitem(env):
    assert "traceId" not in env.run("01-claim")
    model = FakeModel()
    env.run("01-claim", model)
    assert model.calls == 0
    assert len(env.workitems) == 1


def test_crashed_run_is_picked_up_after_its_lease(env, monkeypatch):
    key, email = email_key(EMAILS["01-claim"]), EMAILS["01-claim"]
    assert env.store.claim(key, email)
    assert not env.store.claim(key, email)
    later = datetime.now(UTC) + timedelta(minutes=11)
    monkeypatch.setattr(store_module, "now", lambda: later)
    assert env.store.claim(key, email)


def test_invented_value_goes_to_triage(env):
    reply = {
        "requestType": "cancellation", "policyNo": "LP100001", "firstName": "Asha", "lastName": "Verma",
        "postcode": "SW1A 1AA", "email": "asha.verma@example.com", "details": {"effectiveDate": "2027-01-15"},
    }  # fmt: skip
    # The email gives another address. A model that "fixes" it to match the policy must not pass.
    decision = env.run("06-email-mismatch", FakeModel(dump_reply(reply)))
    assert decision["reasons"] == ["value_not_in_email"]


def test_workitem_api_failure_goes_to_triage(env):
    def handler(request):
        return httpx.Response(200, json=[POLICIES[0]]) if "search" in request.url.path else httpx.Response(503)

    api = InternalApi(
        httpx.Client(transport=httpx.MockTransport(handler), base_url="http://x"), sleep=lambda s: None
    )
    assert env.run("01-claim", api=api)["reasons"] == ["workitem_api_failed"]


def test_unexpected_error_is_not_lost(env):
    class Broken:
        def policy_by_number(self, policy_no):
            raise KeyError("boom")

    decision = env.run("01-claim", api=Broken())
    assert decision["status"] == "triaged" and decision["reasons"] == ["unexpected_error"]
    assert len(everything(env.store, "triage")) == 1


def test_gateway_retries_then_fails_over(env):
    first, second = FakeModel(TimeoutError(), "not json"), FakeModel(dump_reply({"requestType": "other"}), name="b")
    gateway = Gateway([first, second], [first, second], env.store, sleep=lambda s: None)
    calls = gateway.extract("hello").calls
    assert [(c["model"], c["ok"]) for c in calls] == [("fake", False), ("fake", False), ("b", True)]


def test_gateway_stops_at_the_daily_limit(env):
    model = FakeModel(dump_reply({"requestType": "other"}), "unused")
    gateway = Gateway([model], [model], env.store, daily_limit=1)
    gateway.extract("hello")
    with pytest.raises(GatewayError) as error:
        gateway.extract("hello")
    assert error.value.calls[0]["errorType"] == "DailyLimitReached" and model.calls == 1


def test_free_tier_providers_are_refused_in_production(env):
    with pytest.raises(SystemExit):
        build_gateway(Settings(_env_file=None, app_env="production", groq_api_key="x"), env.store)


def test_sanitiser_drops_hidden_content_and_keeps_labels():
    html = (
        "<style>x</style><script>bad()</script><!-- note --><p style='display:none'>secret</p>"
        "<table><tr><td>First name:</td><td>A\u200bsha</td></tr></table>Line<br>two"
    )
    assert html_to_text(html) == "First name: Asha\nLine\ntwo"


def test_routing():
    sample = EMAILS["01-claim"]["body"]["content"]
    assert is_simple(html_to_text(sample))
    assert not is_simple(html_to_text(EMAILS["13-free-text-claim"]["body"]["content"]))


def test_mask_hides_text_by_default():
    assert mask({"firstName": "Asha", "new": ["x"], "confidence": "low", "n": 1}) == {
        "firstName": "[masked]", "new": ["[masked]"], "confidence": "low", "n": 1,
    }  # fmt: skip


@pytest.fixture
def providers(monkeypatch):
    """A local server that answers like Groq and Gemini, so the real client classes are used."""
    requests, state = [], {"groq_status": 200}
    good = OfflineModel().complete("", _text("01-claim")).text

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 200
            if "generateContent" in self.path:
                requests.append(("gemini", body))
                part = {"content": {"role": "model", "parts": [{"text": good}]}, "finishReason": "STOP"}
                usage = {"promptTokenCount": 9, "candidatesTokenCount": 4, "totalTokenCount": 13}
                reply = {"candidates": [part], "usageMetadata": usage}
            else:
                requests.append(("groq", body))
                status = state["groq_status"]
                message = {"role": "assistant", "content": good}
                reply = {
                    "id": "1", "object": "chat.completion", "created": 1, "model": body["model"],
                    "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
                }  # fmt: skip
                if status != 200:
                    reply = {"error": {"message": "bad JSON", "failed_generation": good}}
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("GROQ_API_BASE", url)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", url)
    yield requests, state
    server.shutdown()


def _settings():
    return Settings(
        _env_file=None, groq_api_key="test", gemini_api_key="test", llm_requests_per_minute=6000,
        langsmith_api_key="test", langsmith_endpoint="http://localhost:1",
    )  # fmt: skip


def test_real_clients_send_the_schema_and_fail_over(env, providers):
    requests, state = providers
    gateway = build_gateway(_settings(), env.store)
    gateway._sleep = lambda s: None
    result = gateway.extract(_text("01-claim"))
    assert result.data["firstName"] == "Asha" and result.calls[0]["inputTokens"] == 9
    body = requests[0][1]
    assert body["model"] == "openai/gpt-oss-20b"
    assert body["response_format"]["json_schema"]["strict"] is True

    state["groq_status"] = 400
    calls = gateway.extract(_text("01-claim")).calls
    assert [(c["provider"], c["ok"], c.get("httpStatus")) for c in calls] == [
        ("groq", False, 400), ("groq", False, 400), ("gemini", True, None),
    ]  # fmt: skip
    config = requests[-1][1]["generationConfig"]
    assert config["responseMimeType"] == "application/json" and config["responseJsonSchema"]


def test_traces_contain_no_customer_data(env, providers):
    """Capture what the LangSmith client really sends, including provider error text."""
    sent = []

    class Session:
        def request(self, method, url, **kwargs):
            data = kwargs.get("data") or b""
            sent.append(data if isinstance(data, bytes) else str(data).encode())
            response = requests_lib.Response()
            response.status_code, response._content = 200, b"{}"
            return response

        def mount(self, *args):
            pass

        def close(self):
            pass

    providers[1]["groq_status"] = 400  # The error repeats customer data, then Gemini answers.
    settings = _settings()
    client = make_client(settings, session=Session(), auto_batch_tracing=False)
    gateway = build_gateway(settings, env.store)
    gateway._sleep = lambda s: None
    graph = build_graph(env.store, gateway, InternalApi(env.http))
    with tracing(settings, client):
        state = process(graph, env.store, EMAILS["01-claim"])
    assert state["status"] == "workitem_created"
    assert env.store.get(state["emailKey"])["traceId"]
    body = b"".join(sent)
    for expected in ("webform-to-workitem", "[masked]", "ChatGroq", "ChatGoogleGenerativeAI"):
        assert expected.encode() in body
    for secret in ("Asha", "Verma", "SW1A", "LP100001", "heart condition", "example.com"):
        assert secret.encode() not in body, secret


def _text(name):
    email = EMAILS[name]
    return f"Subject: {email['subject']}\n{html_to_text(email['body']['content'])}"


def test_console_filters_shows_and_reviews(env):
    env.run("01-claim")
    env.run("06-email-mismatch")
    web = TestClient(console.create_app(env.store))
    page = web.get("/", params={"status": "triaged"}).text
    assert "Email address differs from the policy" in page.split("<tbody>")[1]
    assert "Workitem created" not in page.split("<tbody>")[1]
    key = email_key(EMAILS["01-claim"])
    assert "label-parser" in web.get(f"/decisions/{key}").text
    page = web.post(f"/decisions/{key}/review", data={"verdict": "incorrect", "note": "<b>x</b>"}).text
    assert "Marked incorrect" in page and "&lt;b&gt;x&lt;/b&gt;" in page
    assert web.get("/decisions/none").status_code == 404
