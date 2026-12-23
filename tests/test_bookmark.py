"""The bookmark must save work without ever losing an email. Checked for both kinds of mailbox."""

from datetime import UTC, datetime, timedelta

import pytest
from test_mailbox import FakeServer, _email
from test_mailbox import _settings as imap_settings
from test_outlook import SENDER, microsoft  # noqa: F401 - used as a fixture
from test_outlook import _settings as graph_settings

from formflow import mailbox as mailbox_module
from formflow import store as store_module
from formflow.cli import read_new
from formflow.graph import email_key
from formflow.mailbox import ImapMailbox, MailboxError
from formflow.outlook import OutlookMailbox


class Clock:
    ahead = timedelta(0)

    def __call__(self):
        return datetime.now(UTC) + self.ahead


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(store_module, "now", clock)
    return clock


@pytest.fixture
def store(new_store):
    return new_store()


class Imap:
    def __init__(self, monkeypatch):
        self.dates, self.searched = {}, []
        inbox = self

        class Server(FakeServer):
            def uid(self, command, *args):
                if command == "SEARCH":
                    inbox.searched.append(args[1])
                status, reply = super().uid(command, *args)
                if command == "FETCH" and "HEADER" in args[1]:
                    assert "INTERNALDATE" in args[1]
                    numbers = map(int, args[0].split(","))
                    for index, number in enumerate(numbers):
                        date = f"{inbox.dates[number]:%d-%b-%Y %H:%M:%S} +0000"
                        reply[index * 2 + 1] = b' INTERNALDATE "%s" UID %d)' % (date.encode(), number)
                return status, reply

        self.server = Server({})
        monkeypatch.setattr(mailbox_module.imaplib, "IMAP4_SSL", self.server)
        self.settings = {}

    def add(self, name, ago, sender="forms@example.org"):
        number = len(self.dates) + 1
        self.dates[number] = datetime.now(UTC) - ago
        self.server.emails[number] = _email(sender, f"<{name}@x>")

    def open(self):
        return ImapMailbox(imap_settings(**self.settings))

    def fail(self, on):
        self.server.fail = "drop" if on else None

    def allow_friend(self):
        self.settings = {"imap_allowed_senders": "forms@example.org, friend@private.example"}


class Outlook:
    def __init__(self, fake):
        self.fake, self.settings = fake, {}

    def add(self, name, ago, sender=SENDER):
        hours = ago.total_seconds() / 3600
        self.fake.add(internetMessageId=f"<{name}@x>", hours_ago=hours, **{"from": {"emailAddress": {"address": sender}}})

    def open(self):
        return OutlookMailbox(graph_settings(**self.settings))

    def fail(self, on):
        import httpx

        self.fake.fail = httpx.Response(500) if on else None

    def allow_friend(self):
        self.settings = {"graph_allowed_senders": f"{SENDER}, friend@private.example"}


@pytest.fixture(params=["imap", "graph"])
def inbox(request, monkeypatch, microsoft):  # noqa: F811
    return Imap(monkeypatch) if request.param == "imap" else Outlook(microsoft)


def _name(email):
    return email["internetMessageId"][1:-3]


def _run(inbox, store, crash_on=None):
    """One check of the mailbox. Returns the names of the emails handled."""
    handled = []
    for email in read_new(inbox.open(), store):
        assert store.claim(email_key(email), email)
        if _name(email) == crash_on:
            return handled  # The program stops here, with this email unfinished.
        store.record(email_key(email), {"status": "triaged"})
        handled.append(_name(email))
    return handled


def _bookmark(inbox, store):
    mark = store._bookmark(inbox.open().source)
    return datetime.now(UTC) - mark["receivedAt"] if mark else None


def test_reading_continues_from_the_last_email(inbox, store, clock):
    inbox.add("old", timedelta(days=3))
    inbox.add("recent", timedelta(hours=2))
    assert _run(inbox, store) == ["old", "recent"]
    assert timedelta(hours=1, minutes=59) < _bookmark(inbox, store) < timedelta(hours=2, minutes=1)
    looked_at = []
    mailbox = inbox.open()
    since, full = store.read_from(mailbox.source, mailbox.days)
    list(mailbox.read(lambda message: looked_at.append(message) or False, since))
    assert not full and len(looked_at) == 1  # "old" is not looked at again.
    inbox.add("new", timedelta(minutes=1))
    assert _run(inbox, store) == ["new"]


def test_a_slightly_late_email_is_still_found(inbox, store, clock):
    inbox.add("a", timedelta(minutes=5))
    _run(inbox, store)
    inbox.add("same-time", timedelta(minutes=5))
    inbox.add("late", timedelta(minutes=12))
    assert sorted(_run(inbox, store)) == ["late", "same-time"]


def test_a_failed_check_does_not_move_the_bookmark(inbox, store, clock):
    inbox.add("a", timedelta(days=2))
    inbox.fail(True)
    with pytest.raises(MailboxError):
        _run(inbox, store)
    assert _bookmark(inbox, store) is None
    inbox.fail(False)
    assert _run(inbox, store) == ["a"]


def test_an_email_left_by_a_crash_is_not_passed_over(inbox, store, clock):
    inbox.add("first", timedelta(hours=9))
    _run(inbox, store)
    inbox.add("crash", timedelta(hours=5))
    inbox.add("after", timedelta(hours=1))
    assert _run(inbox, store, crash_on="crash") == []
    assert _run(inbox, store) == ["after"]  # "crash" is still reserved for ten minutes.
    assert _bookmark(inbox, store) > timedelta(hours=4, minutes=59)
    clock.ahead = timedelta(minutes=11)
    assert _run(inbox, store) == ["crash"]
    assert _bookmark(inbox, store) < timedelta(hours=1, minutes=1)


def test_a_long_outage_loses_nothing(inbox, store, clock):
    inbox.add("before", timedelta(days=12))
    source = inbox.open().source
    long_ago = datetime.now(UTC) - timedelta(days=12)
    store._save_bookmark(source, {"receivedAt": long_ago, "fullCheckAt": long_ago})
    inbox.add("during", timedelta(days=10))  # Older than the usual 7 days.
    assert "during" in _run(inbox, store)


def test_an_email_moved_out_of_junk_is_found_within_a_day(inbox, store, clock):
    inbox.add("a", timedelta(minutes=1))
    _run(inbox, store)
    inbox.add("from-junk", timedelta(days=2))
    assert _run(inbox, store) == []
    clock.ahead = timedelta(hours=25)
    assert _run(inbox, store) == ["from-junk"]


def test_a_newly_allowed_sender_is_read_from_the_start(inbox, store, clock):
    inbox.add("friend", timedelta(days=2), "friend@private.example")
    inbox.add("form", timedelta(minutes=1))
    assert _run(inbox, store) == ["form"]
    inbox.allow_friend()
    assert _run(inbox, store) == ["friend"]


def test_an_empty_mailbox(inbox, store, clock):
    assert _run(inbox, store) == [] and _bookmark(inbox, store) is None
