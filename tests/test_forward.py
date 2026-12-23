import smtplib
from datetime import timedelta
from email import message_from_bytes, policy

import pytest
from conftest import everything
from fastapi.testclient import TestClient
from test_formflow import EMAILS, POLICIES
from test_web_form import ADDRESS, FakeSmtp, _ready

from formflow import cli, console, mail, mock_api
from formflow import store as store_module
from formflow.clients import InternalApi
from formflow.config import SetupError
from formflow.forward import forward_address, forward_pending
from formflow.gateway import Gateway
from formflow.graph import build_graph, email_key, process
from formflow.offline import OfflineModel
from formflow.store import FORWARD_ATTEMPTS

SUPPORT = "support@example.com"
SETTINGS = _ready(triage_email=SUPPORT)


@pytest.fixture
def smtp(monkeypatch):
    fake = FakeSmtp()
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", fake)
    return fake


@pytest.fixture
def store(new_store):
    return new_store(SUPPORT)


def _run(store, *names, graph=None):
    http = TestClient(mock_api.create_app(POLICIES, {}.setdefault))
    model = OfflineModel()
    gateway = Gateway([model], [model], store, sleep=lambda s: None)
    graph = graph or build_graph(store, gateway, InternalApi(http, sleep=lambda s: None))
    for name in names:
        process(graph, store, EMAILS[name])


def _sent(smtp, index=0):
    return message_from_bytes(smtp.sent[index], policy=policy.default)


def _console(store, name):
    return TestClient(console.create_app(store)).get(f"/decisions/{email_key(EMAILS[name])}").text


def test_only_low_confidence_emails_are_forwarded_once(smtp, store):
    # High, medium, then low.
    _run(store, "01-claim", "03-waiver-no-policy-number", "06-email-mismatch")
    assert forward_pending(SETTINGS, store) == 1
    _run(store, "06-email-mismatch")  # Reading the same email again changes nothing.
    assert forward_pending(SETTINGS, store) == 0 and len(smtp.sent) == 1

    message, key = _sent(smtp), email_key(EMAILS["06-email-mismatch"])
    assert (message["From"], message["To"]) == (ADDRESS, SUPPORT)
    assert message["Subject"] == "Triage: Web form: Cancellation"
    text = message.get_content()
    assert "Reason: Email address differs from the policy" in text
    assert f"http://localhost:8100/decisions/{key}" in text and "someone.else@example.net" in text
    assert "text" not in store.triage_item(key)["forward"]  # Kept only until it is sent.
    assert f"To {SUPPORT} on" in _console(store, "06-email-mismatch")


def test_every_kind_of_triage_is_forwarded(smtp, store):
    _run(store, *EMAILS)
    triaged = len(store.find({"confidence": "low"}))
    assert triaged == len(store.find({"status": "triaged"})) > 5
    assert forward_pending(SETTINGS, store) == triaged == len(smtp.sent)


def test_an_unexpected_error_is_still_forwarded(smtp, store):
    class Broken:
        def invoke(self, *args):
            raise RuntimeError("boom")

    _run(store, "01-claim", graph=Broken())
    assert forward_pending(SETTINGS, store) == 1
    assert "Asha" in _sent(smtp).get_content()


def test_a_failure_is_retried_later_and_then_given_up(smtp, store, monkeypatch):
    _run(store, "06-email-mismatch", "08-missing-description")
    smtp.fail = smtplib.SMTPServerDisconnected("secret")
    assert forward_pending(SETTINGS, store) == 0
    # The first failure ends the round, and the reserved email waits before its next try.
    assert sorted(t["forward"]["attempts"] for t in everything(store, "triage")) == [0, 1]
    assert "Not sent yet (SMTPServerDisconnected)" in _console(store, "06-email-mismatch")

    real, clock = store_module.now, {"ahead": timedelta(0)}
    monkeypatch.setattr(store_module, "now", lambda: real() + clock["ahead"])
    smtp.fail, clock["ahead"] = None, timedelta(minutes=2)
    assert forward_pending(SETTINGS, store) == 2 and len(smtp.sent) == 2

    _run(store, "10-unsupported-request")
    smtp.fail = OSError("secret")
    for _ in range(FORWARD_ATTEMPTS + 3):
        clock["ahead"] += timedelta(days=1)
        forward_pending(SETTINGS, store)
    item = store.triage_item(email_key(EMAILS["10-unsupported-request"]))
    assert item["forward"]["status"] == "failed" and item["forward"]["attempts"] == FORWARD_ATTEMPTS
    page = _console(store, "10-unsupported-request")
    assert "Could not be sent" in page and "secret" not in page


def test_a_crash_while_sending_is_tried_again_with_the_same_id(smtp, store, monkeypatch):
    _run(store, "06-email-mismatch")
    first = store.next_forward()
    assert store.next_forward() is None  # Reserved, so another worker cannot send it too.
    real = store_module.now
    monkeypatch.setattr(store_module, "now", lambda: real() + timedelta(minutes=11))
    assert forward_pending(SETTINGS, store) == 1
    assert first["_id"] in _sent(smtp)["Message-ID"]


def test_forwarding_is_off_without_an_address_or_with_samples(smtp, new_store):
    assert forward_address(_ready()) == ""
    assert forward_address(_ready(triage_email=SUPPORT, mailbox="samples")) == ""
    store = new_store()
    _run(store, "06-email-mismatch")
    (item,) = everything(store, "triage")
    assert "forward" not in item
    cli.forward(_ready(), store)
    assert not smtp.sent


@pytest.mark.parametrize("address", [ADDRESS.upper(), "a@example.com, b@example.com", "Support <a@example.com>", "nope"])
def test_unsafe_addresses_are_refused(address):
    with pytest.raises(SetupError, match="TRIAGE_EMAIL"):
        forward_address(_ready(triage_email=address))
