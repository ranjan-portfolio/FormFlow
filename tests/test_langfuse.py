import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from langsmith import get_tracing_context
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from test_formflow import EMAILS, env, providers  # noqa: F401 - fixtures

from formflow.clients import InternalApi
from formflow.config import Settings, SetupError
from formflow.gateway import build_gateway
from formflow.graph import build_graph, process
from formflow.tracing import make_langfuse, start_trace, tracing

SECRETS = ("Asha", "Verma", "SW1A", "LP100001", "heart condition", "asha.verma", "Policy number")


@pytest.fixture
def server():
    """Receives what the real Langfuse client sends over the network."""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            received.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_port}", received
    http.shutdown()


def _settings(url, **changes):
    values = {
        "groq_api_key": "test", "gemini_api_key": "test", "llm_requests_per_minute": 6000,
        "langfuse_public_key": f"pk-lf-{uuid4()}", "langfuse_secret_key": "sk-lf-test",
        "langfuse_base_url": url, "langsmith_api_key": "test", "langsmith_endpoint": "http://localhost:1",
    }  # fmt: skip
    return Settings(_env_file=None, **(values | changes))


def _run(env, settings, api=None):  # noqa: F811
    gateway = build_gateway(settings, env.store)
    gateway._sleep = lambda s: None
    graph = build_graph(env.store, gateway, api or InternalApi(env.http))
    with tracing(settings):
        assert not get_tracing_context()["enabled"]  # Never both tools at once.
        return process(graph, env.store, EMAILS["01-claim"])


def _spans(received):
    for _, _, body in received:
        for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
            for scope in resource.scope_spans:
                yield from scope.spans


def test_trace_is_complete_and_has_no_customer_data(env, providers, server):  # noqa: F811
    providers[1]["groq_status"] = 400  # The error repeats customer data, then Gemini answers.
    url, received = server
    state = _run(env, _settings(url))
    assert state["status"] == "workitem_created"
    assert {path for path, _, _ in received} == {"/api/public/otel/v1/traces"}
    assert all(auth.startswith("Basic ") for _, auth, _ in received)

    spans = list(_spans(received))
    names = {span.name for span in spans}
    assert {"webform-to-workitem", "extract", "validate", "ChatGroq", "ChatGoogleGenerativeAI"} <= names
    decision = env.store.get(state["emailKey"])
    assert decision["traceTool"] == "Langfuse"
    assert {span.trace_id.hex() for span in spans} == {decision["traceId"]}
    assert any(span.status.code == 2 for span in spans)  # The failed Groq calls show as errors.
    assert not any(span.status.message or span.events for span in spans)

    body = b"".join(body for _, _, body in received)
    for expected in ("[masked]", "openai/gpt-oss-20b", "workitem_created"):
        assert expected.encode() in body, expected
    for secret in SECRETS:
        assert secret.encode() not in body, secret


def test_a_crash_leaks_nothing(env, providers, server):  # noqa: F811
    class Broken:
        def policy_by_number(self, number):
            raise RuntimeError("Asha Verma, LP100001, asha.verma@example.com")

    url, received = server
    assert _run(env, _settings(url), Broken())["reasons"] == ["unexpected_error"]
    body = b"".join(body for _, _, body in received)
    assert b"find_policy" in body
    for secret in SECRETS:
        assert secret.encode() not in body, secret


def test_langfuse_being_down_does_not_stop_the_work(env, providers):  # noqa: F811
    assert _run(env, _settings("http://127.0.0.1:1"))["status"] == "workitem_created"


def test_the_connection_is_reused():
    settings = _settings("http://x")
    assert make_langfuse(settings) is make_langfuse(settings)


def test_setup():
    with pytest.raises(SetupError, match="both"), tracing(_settings("http://x", langfuse_secret_key="")):
        pass
    with tracing(_settings("http://x", langfuse_public_key="", langfuse_secret_key="", langsmith_api_key="")):
        assert start_trace(uuid4()) == ({}, [])
