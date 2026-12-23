"""Uses the real Microsoft sign-in library and HTTP client against a stand-in for Microsoft."""

import base64
import json
import re
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from test_formflow import EMAILS, env  # noqa: F401 - used as a fixture
from test_web_form import _submit

from formflow import outlook, web_form
from formflow import store as store_module
from formflow.clients import InternalApi
from formflow.config import Settings, SetupError
from formflow.forward import forward_address, forward_pending
from formflow.gateway import Gateway
from formflow.graph import build_graph, email_key, process
from formflow.mailbox import MailboxError
from formflow.offline import OfflineModel
from formflow.outlook import OutlookMailbox

MAILBOX = "forms@contoso.example"
SENDER = "noreply@forms.example.com"
LOGIN = "https://login.microsoftonline.com/contoso.example"


class Microsoft:
    """Entra ID sign-in and the mail part of Microsoft Graph."""

    def __init__(self):
        self.emails, self.sent, self.calls, self.assertions = [], [], [], []
        self.sign_ins, self.sign_in_error, self.fail, self.next_link = 0, None, None, None
        self.page_size = 2

    # Entra ID, in the form MSAL expects from an HTTP client.
    def get(self, url, **kwargs):
        if url.endswith("/common/discovery/instance"):
            return SimpleNamespace(status_code=200, headers={}, text='{"metadata": []}')
        assert url.startswith(LOGIN)
        body = {"issuer": f"{LOGIN}/v2.0", "authorization_endpoint": f"{LOGIN}/authorize", "token_endpoint": f"{LOGIN}/token"}
        return SimpleNamespace(status_code=200, headers={}, text=json.dumps(body))

    def post(self, url, data=None, **kwargs):
        if isinstance(self.sign_in_error, Exception):
            raise self.sign_in_error
        assert url == f"{LOGIN}/token" and data["scope"] == "https://graph.microsoft.com/.default"
        self.assertions.append(data.get("client_assertion"))
        if self.sign_in_error:
            return SimpleNamespace(status_code=401, headers={}, text=json.dumps(self.sign_in_error))
        self.sign_ins += 1
        body = {"access_token": f"token-{self.sign_ins}", "expires_in": 3600, "token_type": "Bearer"}
        return SimpleNamespace(status_code=200, headers={}, text=json.dumps(body))

    def close(self):
        pass

    # Microsoft Graph.
    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "graph.microsoft.com", "The token went to another site"
        assert request.headers["Authorization"] == f"Bearer token-{self.sign_ins}"
        self.calls.append((request.method, unquote(request.url.path)))
        if self.fail:
            return self.fail
        path = unquote(request.url.path).removeprefix(f"/v1.0/users/{MAILBOX}")
        if path == "/sendMail":
            assert request.headers["Content-Type"] == "text/plain"
            self.sent.append(base64.b64decode(request.content, validate=True))
            return httpx.Response(202)
        assert request.method == "GET" and request.headers["Prefer"] == 'IdType="ImmutableId"'
        query = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        fields = query["$select"].split(",")
        if path == "/mailFolders/inbox/messages":
            assert not {"body", "subject"} & set(fields)  # Private mail stays private.
            since = re.fullmatch(r"receivedDateTime ge (\S+)", query["$filter"])[1]
            found = sorted(
                (e for e in self.emails if e["receivedDateTime"] >= since), key=lambda e: e[query["$orderby"]]
            )
            start = int(query.get("$skip", 0))
            page = found[start : start + self.page_size]
            body = {"value": [{k: e.get(k) for k in fields} for e in page]}
            if start + self.page_size < len(found):
                url = request.url.copy_set_param("$skip", start + self.page_size)
                body["@odata.nextLink"] = self.next_link or str(url)
            return httpx.Response(200, json=body)
        email = next((e for e in self.emails if path == f"/messages/{e['id']}"), None)
        if not email or email.get("gone"):
            return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
        return httpx.Response(200, json={k: email.get(k) for k in fields})

    def add(self, sample="01-claim", hours_ago=1, **changes):
        when = f"{datetime.now(UTC) - timedelta(hours=hours_ago):%Y-%m-%dT%H:%M:%SZ}"
        number = len(self.emails)
        email = EMAILS[sample] | {"id": f"AAMk/{number}=", "receivedDateTime": when} | changes
        self.emails.append(email)
        return email

    def downloaded(self):
        return [path.partition("/messages/")[2] for _, path in self.calls if "/messages/" in path]


@pytest.fixture
def microsoft(monkeypatch):
    fake = Microsoft()
    monkeypatch.setattr(outlook, "_new_http", lambda: httpx.Client(transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(outlook, "_msal_options", lambda: {"http_client": fake})
    outlook._connect.cache_clear()
    yield fake
    outlook._connect.cache_clear()


def _settings(**changes):
    values = {
        "mailbox": "graph", "graph_tenant_id": "contoso.example", "graph_client_id": "app-1",
        "graph_client_secret": "test-secret", "graph_mailbox": MAILBOX,
        "graph_allowed_senders": f"{SENDER}, {MAILBOX}",
        # Must be ignored: the IMAP settings belong to a different mailbox.
        "imap_user": "other@example.com", "imap_allowed_senders": "friend@private.example",
    }  # fmt: skip
    return Settings(_env_file=None, **(values | changes))


def _read(settings=None, is_new=lambda message: True):
    return list(OutlookMailbox(settings or _settings()).read(is_new))


def _from(address):
    return {"emailAddress": {"name": SENDER, "address": address}}


def _process(env, email):  # noqa: F811
    model = OfflineModel()
    gateway = Gateway([model], [model], env.store, sleep=lambda s: None)
    process(build_graph(env.store, gateway, InternalApi(env.http, sleep=lambda s: None)), env.store, email)
    return env.store.get(email_key(email))


def test_an_outlook_email_becomes_a_workitem(env, microsoft):  # noqa: F811
    microsoft.add(webLink="https://outlook.office365.com/owa/?ItemID=1")
    decision = _process(env, _read()[0])
    assert (decision["status"], decision["confidence"]) == ("workitem_created", "high")
    assert decision["emailLink"] == "https://outlook.office365.com/owa/?ItemID=1"


def test_only_allowed_senders_are_downloaded_oldest_first_across_pages(microsoft):
    ids = ["<a@x>", "<b@x>", "<c@x>", "<d@x>", "<e@x>"]
    microsoft.add(internetMessageId=ids[0], hours_ago=1)
    microsoft.add(internetMessageId=ids[1], hours_ago=2, **{"from": _from("friend@private.example")})
    microsoft.add(internetMessageId=ids[2], hours_ago=3, **{"from": _from(SENDER.upper())})
    microsoft.add(internetMessageId=ids[3], hours_ago=24 * 8)  # Older than 7 days.
    microsoft.add(internetMessageId=ids[4], hours_ago=5, **{"from": None})
    assert [e["internetMessageId"] for e in _read()] == ["<c@x>", "<a@x>"]
    assert microsoft.downloaded() == ["AAMk/2=", "AAMk/0="]
    assert {method for method, _ in microsoft.calls} == {"GET"}  # The mailbox is never changed.


def test_finished_and_deleted_emails_are_skipped(microsoft, new_store):
    store = new_store()
    microsoft.add()
    microsoft.add("06-email-mismatch", gone=True)

    def is_new(message):
        return store.is_new(email_key(message))

    (email,) = _read(is_new=is_new)
    store.claim(email_key(email), email)
    store.record(email_key(email), {"status": "triaged"})
    microsoft.calls.clear()
    assert _read(is_new=is_new) == [] and "AAMk/0=" not in microsoft.downloaded()


def test_a_missing_message_id_is_stable(microsoft):
    microsoft.add(internetMessageId=None)
    assert _read()[0]["internetMessageId"] == _read()[0]["internetMessageId"] == "<graph-AAMk/0=>"


def test_the_certificate_signs_in_and_the_token_is_reused(microsoft, tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "FormFlow")])
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1)).sign(key, hashes.SHA256())
    )  # fmt: skip
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path = tmp_path / "graph.pem"
    path.write_bytes(private + certificate.public_bytes(serialization.Encoding.PEM))
    settings = _settings(graph_client_secret="", graph_certificate_file=str(path))
    _read(settings)
    _read(settings)
    assert microsoft.sign_ins == 1
    (assertion,) = microsoft.assertions
    claims = jwt.decode(assertion, key.public_key(), algorithms=["PS256", "RS256"], audience=f"{LOGIN}/token")
    assert claims["iss"] == claims["sub"] == "app-1"
    path.write_bytes(private)
    outlook._connect.cache_clear()
    with pytest.raises(SetupError, match="both the private key and the certificate"):
        _read(settings)


def test_sending_a_form_and_forwarding_triage(env, microsoft, monkeypatch):  # noqa: F811
    client = TestClient(web_form.create_app(_settings()), base_url="http://localhost:8300")
    assert "cannot be sent yet" not in client.get("/").text
    assert _submit("claim", client).json() == {"sentTo": MAILBOX}
    message = message_from_bytes(microsoft.sent[0], policy=policy.default)
    assert message["From"] == message["To"] == MAILBOX and "Asha" in message.get_body(("html",)).get_content()

    settings = _settings(triage_email="support@example.com")
    env.store.forward_to = forward_address(settings)
    microsoft.add("06-email-mismatch")
    assert _process(env, _read()[0])["confidence"] == "low"
    microsoft.fail = httpx.Response(403)
    assert forward_pending(settings, env.store) == 0
    later = datetime.now(UTC) + timedelta(minutes=5)
    monkeypatch.setattr(store_module, "now", lambda: later)
    microsoft.fail = None
    assert forward_pending(settings, env.store) == 1
    message = message_from_bytes(microsoft.sent[1], policy=policy.default)
    assert (message["From"], message["To"]) == (MAILBOX, "support@example.com")
    assert microsoft.sign_ins == 1


def test_setup_mistakes_stop_with_an_explanation(microsoft):
    for changes, expected in (
        ({"graph_tenant_id": ""}, "GRAPH_TENANT_ID"),
        ({"graph_client_secret": ""}, "either GRAPH_CERTIFICATE_FILE or"),
        ({"graph_certificate_file": "x.pem"}, "not both"),
        ({"graph_allowed_senders": " "}, "GRAPH_ALLOWED_SENDERS"),
        ({"graph_client_secret": "", "graph_certificate_file": "/none.pem"}, "Could not read"),
        ({"graph_folder": "nope"}, "folder not found"),
    ):
        with pytest.raises(SetupError, match=expected):
            _read(_settings(**changes))
    with pytest.raises(SetupError, match="must not be the mailbox"):
        forward_address(_settings(triage_email=MAILBOX.upper()))
    outlook._connect.cache_clear()
    microsoft.sign_in_error = {"error": "invalid_client", "error_description": "AADSTS7000222: expired, secret-detail"}
    with pytest.raises(SetupError, match=r"AADSTS7000222") as error:
        _read()
    assert "secret-detail" not in str(error.value)
    reply = _submit("claim", TestClient(web_form.create_app(_settings()), base_url="http://localhost:8300"))
    assert reply.status_code == 502 and "AADSTS7000222" in reply.json()["detail"]


def test_passing_problems_are_tried_again(microsoft):
    microsoft.add()
    microsoft.sign_in_error = ConnectionError("secret")
    with pytest.raises(MailboxError, match="sign in"):
        _read()
    microsoft.sign_in_error = None
    microsoft.fail = httpx.Response(403, json={"error": {"message": "secret"}})
    with pytest.raises(MailboxError, match="two hours") as error:
        _read()
    assert "secret" not in str(error.value)
    microsoft.fail = httpx.Response(401)
    with pytest.raises(MailboxError):
        _read()
    microsoft.fail = None
    assert len(_read()) == 1 and microsoft.sign_ins == 2  # A refused token is replaced.


def test_a_request_to_slow_down_is_respected(microsoft, monkeypatch):
    microsoft.fail = httpx.Response(429, headers={"Retry-After": "120"})
    with pytest.raises(MailboxError, match="429"):
        _read()
    microsoft.fail, calls = None, len(microsoft.calls)
    with pytest.raises(MailboxError, match="wait"):
        _read()
    assert len(microsoft.calls) == calls
    later = outlook.time.monotonic() + 121
    monkeypatch.setattr(outlook, "time", SimpleNamespace(monotonic=lambda: later))
    assert _read() == []


def test_the_token_is_never_sent_to_another_site(microsoft):
    for n in range(3):
        microsoft.add(internetMessageId=f"<{n}@x>")
    microsoft.next_link = "https://graph.microsoft.com.attacker.example/v1.0/next"
    with pytest.raises(MailboxError, match="unexpected link"):
        _read()
