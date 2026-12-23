import smtplib
from email import message_from_bytes, policy

import pytest
from fastapi.testclient import TestClient
from test_formflow import env  # noqa: F401 - used as a fixture
from test_mailbox import FakeServer, _settings

from formflow import mailbox, web_form
from formflow.clients import InternalApi
from formflow.gateway import Gateway
from formflow.graph import build_graph, email_key, process
from formflow.offline import OfflineModel

ADDRESS = "forms@example.com"
HOST = "http://localhost:8300"


class FakeSmtp:
    def __init__(self, fail=None):
        self.fail, self.sent, self.address = fail, [], None

    def __call__(self, host, port, timeout, context):
        self.address = (host, port)
        assert context.check_hostname
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def login(self, user, password):
        if self.fail:
            raise self.fail
        assert (user, password) == (ADDRESS, "test")

    def send_message(self, message):
        self.sent.append(message.as_bytes(policy=policy.SMTP))


@pytest.fixture
def smtp(monkeypatch):
    fake = FakeSmtp()
    monkeypatch.setattr(web_form.smtplib, "SMTP_SSL", fake)
    return fake


def _ready(**changes):
    return _settings(**({"mailbox": "imap", "imap_allowed_senders": ADDRESS} | changes))


def _client(settings=None, base_url=HOST):
    return TestClient(web_form.create_app(settings or _ready()), base_url=base_url)


def _submit(form, client=None, **changes):
    values = {label: example for label, example, *_ in web_form.FORMS[form]["fields"]} | changes
    return (client or _client()).post("/submit", json={"form": form, "values": values})


def _process(env, monkeypatch, raw):  # noqa: F811
    """Read the sent email back through the IMAP reader and run the whole workflow."""
    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", FakeServer({1: raw.replace(b"\r\n", b"\n")}))
    email = next(mailbox.ImapMailbox(_ready()).read(lambda message: True))
    model = OfflineModel()
    gateway = Gateway([model], [model], env.store, sleep=lambda s: None)
    api = InternalApi(env.http, sleep=lambda s: None)
    process(build_graph(env.store, gateway, api), env.store, email)
    return env.store.get(email_key(email))


@pytest.mark.parametrize("form", web_form.FORMS)
def test_submitted_form_reaches_a_decision(env, smtp, monkeypatch, form):  # noqa: F811
    assert _submit(form).json() == {"sentTo": ADDRESS}
    assert smtp.address == ("smtp.ionos.co.uk", 465)
    message = message_from_bytes(smtp.sent[0], policy=policy.default)
    assert message["From"] == message["To"] == ADDRESS and message["Message-ID"].endswith("@example.com>")
    decision = _process(env, monkeypatch, smtp.sent[0])
    assert decision["requestType"] == form
    if form == "death_claim":
        assert decision["reasons"] == ["claimant_not_policyholder"]
    else:
        assert (decision["status"], decision["confidence"]) == ("workitem_created", "high")


@pytest.mark.parametrize("form", web_form.FORMS)
def test_missing_required_field_goes_to_triage(env, smtp, monkeypatch, form):  # noqa: F811
    _submit(form, **{web_form.FORMS[form]["required"]: " "})
    assert _process(env, monkeypatch, smtp.sent[0])["reasons"] == ["schema_failed"]


def test_values_are_escaped_and_stay_on_one_line(smtp):
    _submit("claim", **{"What happened": "Fell <b>over</b>\nEmail: x@evil.example"})
    message = message_from_bytes(smtp.sent[0], policy=policy.default)
    html, text = (message.get_body((kind,)).get_content() for kind in ("html", "plain"))
    assert "Fell &lt;b&gt;over&lt;/b&gt; Email: x@evil.example" in html
    assert "What happened: Fell <b>over</b> Email: x@evil.example" in text
    assert "Date of event: 03/11/2026" in text


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"mailbox": "samples"}, "MAILBOX=imap"),
        ({"imap_password": ""}, "IMAP_PASSWORD"),
        ({"imap_allowed_senders": "someone@example.org"}, "IMAP_ALLOWED_SENDERS"),
    ],
)
def test_setup_problems_are_explained_and_nothing_is_sent(smtp, changes, expected):
    client = _client(_ready(**changes))
    assert expected in client.get("/").text
    reply = _submit("claim", client)
    assert reply.status_code == 409 and expected in reply.json()["detail"] and not smtp.sent


def test_other_websites_cannot_send(smtp):
    body = '{"form": "claim", "values": {"First name": "Asha"}}'
    assert _client().post("/submit", content=body, headers={"Content-Type": "text/plain"}).status_code in (415, 422)
    assert _client().post("/submit", content=body, headers={"Content-Type": ""}).status_code in (415, 422)
    assert _submit("claim", _client(base_url="http://attacker.example")).status_code == 400
    assert not smtp.sent


def test_bad_submissions_are_refused(smtp):
    for body in (
        {"form": "nope", "values": {"First name": "Asha"}},
        {"form": "claim", "values": {"Bcc": "x@example.org"}},
        {"form": "claim", "values": {"First name": " "}},
        {"form": "claim", "values": {"First name": "x" * 2001}},
    ):
        assert _client().post("/submit", json=body).status_code == 422
    assert not smtp.sent


@pytest.mark.parametrize(
    ("error", "expected"),
    [(smtplib.SMTPAuthenticationError(535, b"secret"), "refused the sign-in"), (OSError("secret"), "could not be sent")],
)
def test_sending_errors_are_explained(smtp, error, expected):
    smtp.fail = error
    reply = _submit("claim")
    assert reply.status_code == 502 and expected in reply.json()["detail"] and "secret" not in reply.text
