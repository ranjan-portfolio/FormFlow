import imaplib
from email.message import EmailMessage

import pytest

from formflow import mailbox
from formflow.config import Settings, SetupError
from formflow.graph import email_key
from formflow.mailbox import ImapMailbox, MailboxError


def _settings(**changes):
    values = {
        "imap_user": "forms@example.com", "imap_password": "test",
        "imap_allowed_senders": "forms@example.org, @forms.example.com",
    }  # fmt: skip
    return Settings(_env_file=None, **(values | changes))


def _email(sender, message_id="<1@x>", html=None):
    message = EmailMessage()
    message["From"], message["Subject"] = sender, "Web form: Cancellation"
    if message_id:
        message["Message-ID"] = message_id
    message.set_content("First name: Asha")
    if html:
        message.add_alternative(html, subtype="html")
    return message.as_bytes()


class FakeServer:
    """Answers like imaplib, with the UID after the content as some servers send it."""

    def __init__(self, emails, fail=None):
        self.emails, self.fail, self.downloaded, self.readonly = emails, fail, [], None

    def __call__(self, host, port, timeout):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def login(self, user, password):
        if self.fail == "login":
            raise imaplib.IMAP4.error("no")

    def select(self, folder, readonly):
        self.readonly = readonly
        return "OK", [b"1"]

    def response(self, name):
        return name, [b"77"]

    def uid(self, command, *args):
        if self.fail == "drop":
            raise imaplib.IMAP4.abort("gone")
        if command == "SEARCH":
            return "OK", [" ".join(map(str, self.emails)).encode()]
        assert command == "FETCH" and "PEEK" in args[1]  # PEEK leaves emails unread.
        reply = []
        for uid in map(int, args[0].split(",")):
            content, date = self.emails[uid], b""
            if "HEADER" in args[1]:
                content = content.split(b"\n\n")[0] + b"\n\n"
            else:
                self.downloaded.append(uid)
                date = b' INTERNALDATE "21-Dec-2026 09:30:00 +0000"'
            reply += [(b"1 (BODY[] {9}", content), b" UID %d%s)" % (uid, date)]
        return "OK", reply


def _read(monkeypatch, server, is_new=lambda message: True, **changes):
    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", server)
    return list(ImapMailbox(_settings(**changes)).read(is_new))


def test_only_allowed_senders_are_downloaded(monkeypatch):
    server = FakeServer({
        1: _email("Forms <FORMS@example.org>"),
        2: _email("friend@private.example"),
        3: _email("noreply@forms.example.com", "<3@x>"),
        4: _email('"forms@example.org" <friend@private.example>'),
        5: _email("x@evilforms.example.com.attacker.example"),
    })  # fmt: skip
    emails = _read(monkeypatch, server)
    assert [e["id"] for e in emails] == ["1", "3"] and server.downloaded == [1, 3]
    assert server.readonly is True
    assert emails[0]["receivedDateTime"] == "2026-12-21T09:30:00+00:00"


def test_html_is_preferred_and_a_missing_id_is_stable(monkeypatch):
    server = FakeServer({9: _email("forms@example.org", None, "<p>First name: Asha</p>")})
    first, second = _read(monkeypatch, server)[0], _read(monkeypatch, server)[0]
    assert first["body"]["contentType"] == "html" and "Asha" in first["body"]["content"]
    assert first["internetMessageId"] == second["internetMessageId"] == "<uid-77-9@imap.ionos.co.uk>"


def test_finished_emails_are_not_downloaded_again(monkeypatch, new_store):
    store = new_store()
    server = FakeServer({1: _email("forms@example.org")})

    def is_new(message):
        return store.is_new(email_key(message))

    email = _read(monkeypatch, server, is_new)[0]
    assert store.claim(email_key(email), email)
    assert _read(monkeypatch, server, is_new) == []
    store.record(email_key(email), {"status": "triaged"})
    assert _read(monkeypatch, server, is_new) == [] and server.downloaded == [1]


def test_unreadable_email_still_comes_through(monkeypatch):
    raw = b"From: forms@example.org\nMessage-ID: <b@x>\nContent-Type: text/plain; charset=nonsense\n\nHello"
    assert "Hello" in _read(monkeypatch, FakeServer({1: raw}))[0]["body"]["content"]


def test_errors(monkeypatch):
    with pytest.raises(SystemExit, match="IMAP_ALLOWED_SENDERS"):
        ImapMailbox(_settings(imap_allowed_senders=" , "))
    with pytest.raises(SystemExit, match="refused the sign-in"):
        _read(monkeypatch, FakeServer({}, fail="login"))
    with pytest.raises(MailboxError):
        _read(monkeypatch, FakeServer({1: b""}, fail="drop"))


def test_wrong_setup_has_its_own_exit_code(monkeypatch, capsys):
    """Docker relies on code 2 to stop retrying a refused password."""
    from formflow import cli

    def refuse(*args):
        raise SetupError("The mail server refused the sign-in.")

    monkeypatch.setattr(cli, "run", refuse)
    monkeypatch.setattr("sys.argv", ["formflow", "run"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "refused" in capsys.readouterr().err
