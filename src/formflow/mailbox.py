"""Where emails come from: a folder of sample files, or a real mailbox over IMAP.

Both produce the Microsoft Graph message shape. Outlook mailboxes are in outlook.py.
"""

import hashlib
import imaplib
import json
import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from .config import Settings, SetupError

MAX_DOWNLOAD = 2_000_000  # Bytes per email. Enough for the text; large attachments are cut off.


class MailboxError(Exception):
    """The mailbox could not be read this time. Trying again later may work."""


def read_inbox(folder: Path) -> Iterator[dict[str, Any]]:
    for path in sorted(folder.glob("*.json")):
        yield json.loads(path.read_text())


def allowed_senders(settings: Settings) -> list[str]:
    graph = settings.mailbox == "graph"
    senders = settings.graph_allowed_senders if graph else settings.imap_allowed_senders
    return [s.strip().lower() for s in senders.split(",") if s.strip()]


def is_allowed(address: str, allowed: list[str]) -> bool:
    address = address.lower()
    return any(address.endswith(a) if a.startswith("@") else address == a for a in allowed)


def source_id(*parts: str | list[str]) -> str:
    """Names the bookmark. New settings, such as another allowed sender, start a new one."""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]


class ImapMailbox:
    """Reads new emails from allowed senders only. Never changes the mailbox."""

    def __init__(self, settings: Settings):
        self._host, self._port = settings.imap_host, settings.imap_port
        self._user, self._password = settings.imap_user, settings.imap_password
        self._folder, self.days = settings.imap_folder, settings.imap_days
        self._allowed = allowed_senders(settings)
        self.source = source_id("imap", self._host, self._user, self._folder, sorted(self._allowed))
        self.newest: datetime | None = None  # Received time of the newest email in the last read.
        if not self._user or not self._password.get_secret_value():
            raise SetupError("Add IMAP_USER and IMAP_PASSWORD to .env.")
        if not self._allowed:
            # Email text is sent to an LLM provider, so private mail must never be picked up.
            raise SetupError(
                "Add IMAP_ALLOWED_SENDERS to .env: the addresses your form emails come from, "
                "separated by commas. Use @example.com to allow a whole domain."
            )

    def read(
        self, is_new: Callable[[dict[str, Any]], bool], since: datetime | None = None
    ) -> Iterator[dict[str, Any]]:
        self.newest, since = None, since or datetime.now(UTC) - timedelta(days=self.days)
        try:
            with imaplib.IMAP4_SSL(self._host, self._port, timeout=30) as connection:
                self._sign_in(connection)
                for uid, headers in self._recent(connection, since):
                    message = {"internetMessageId": self._message_id(uid, headers)}
                    if self._is_allowed(headers) and is_new(message):
                        yield message | self._download(connection, uid)
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailboxError(f"Could not read the mailbox ({type(exc).__name__}).") from exc

    def _sign_in(self, connection: imaplib.IMAP4_SSL) -> None:
        try:
            connection.login(self._user, self._password.get_secret_value())
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            # Stop instead of retrying, because repeated failures can lock the account.
            raise SetupError("The mail server refused the sign-in. Check IMAP_USER and IMAP_PASSWORD.") from None
        folder = self._folder.replace("\\", "\\\\").replace('"', '\\"')
        if connection.select(f'"{folder}"', readonly=True)[0] != "OK":
            raise SetupError(f"Mailbox folder not found: {self._folder}")
        validity = connection.response("UIDVALIDITY")[1][0]
        self._validity = validity.decode() if validity else "0"

    def _recent(self, connection: imaplib.IMAP4_SSL, since: datetime) -> Iterator[tuple[str, EmailMessage]]:
        # IMAP searches by whole days in the server's time zone, so start a day early and check the time here.
        day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
        uids = _ok(connection.uid("SEARCH", "SINCE", day))[0].decode().split()
        for start in range(0, len(uids), 100):
            batch = ",".join(uids[start : start + 100])
            fields = "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID)])"
            for about, content in _parts(_ok(connection.uid("FETCH", batch, fields))):
                received = _received(about)
                if received and received < since:
                    continue
                if received:
                    self.newest = max(self.newest or received, received)
                if uid := re.search(rb"\bUID (\d+)", about):
                    yield uid[1].decode(), message_from_bytes(content, policy=policy.default)

    def _is_allowed(self, headers: EmailMessage) -> bool:
        return is_allowed(parseaddr(_header(headers, "From"))[1], self._allowed)

    def _message_id(self, uid: str, headers: EmailMessage) -> str:
        # The UID is unique within the mailbox, for the rare email without a Message-ID.
        return _header(headers, "Message-ID").strip() or f"<uid-{self._validity}-{uid}@{self._host}>"

    def _download(self, connection: imaplib.IMAP4_SSL, uid: str) -> dict[str, Any]:
        query = f"(INTERNALDATE BODY.PEEK[]<0.{MAX_DOWNLOAD}>)"
        about, content = next(iter(_parts(_ok(connection.uid("FETCH", uid, query)))), (b"", b""))
        message = message_from_bytes(content, policy=policy.default)
        when = _received(about) or datetime.now(UTC)
        return {
            "id": uid,
            "subject": _header(message, "Subject"),
            "from": {"emailAddress": {"address": parseaddr(_header(message, "From"))[1]}},
            "receivedDateTime": when.isoformat(),
            "webLink": f"imap://{self._host}/{self._folder};UID={uid}",
            "body": _body(message),
        }


def _received(about: bytes) -> datetime | None:
    received = imaplib.Internaldate2tuple(about)
    return datetime.fromtimestamp(time.mktime(received), UTC) if received else None


def _header(message: EmailMessage, name: str) -> str:
    try:
        return str(message[name] or "")
    except Exception:  # noqa: BLE001 - badly formed headers raise many different errors.
        return ""


def _body(message: EmailMessage) -> dict[str, str]:
    """An unreadable body becomes empty text, which the workflow sends to triage."""
    try:
        part = message.get_body(("html", "plain"))
        if part is None:
            return {"contentType": "text", "content": ""}
        kind = "html" if part.get_content_subtype() == "html" else "text"
        try:
            content = part.get_content()
        except LookupError:  # Unknown character set.
            content = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        return {"contentType": kind, "content": content}
    except Exception:  # noqa: BLE001
        return {"contentType": "text", "content": ""}


def _ok(reply: tuple[str, list[Any]]) -> list[Any]:
    if reply[0] != "OK":
        raise imaplib.IMAP4.error(reply[0])
    return reply[1]


def _parts(data: list[Any]) -> Iterator[tuple[bytes, bytes]]:
    """Pair each email's content with its details, which may come before or after the content."""
    for index, item in enumerate(data):
        if isinstance(item, tuple):
            after = data[index + 1] if index + 1 < len(data) else b""
            yield item[0] + b" " + (after if isinstance(after, bytes) else b""), item[1]
