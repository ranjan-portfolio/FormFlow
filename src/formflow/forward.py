"""Forwards low-confidence emails to the support group.

The triage list is the queue. An email waits there as "pending" until the mail server accepts it,
so a mail failure or a restart never loses one.
"""

import logging
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any

from .config import Settings, SetupError
from .mail import SEND_ERRORS, send
from .rules import REASONS
from .store import Store

log = logging.getLogger(__name__)


def forward_address(settings: Settings) -> str:
    """Where to forward, or "" when forwarding is off. The sample emails are never forwarded."""
    address = settings.triage_email.strip()
    if not address or settings.mailbox == "samples":
        return ""
    if address.count("@") != 1 or any(c in address for c in ' ,;<>"'):
        raise SetupError("TRIAGE_EMAIL in .env must be one plain email address.")
    if address.lower() == settings.address.lower():
        # FormFlow would read its own forwarded email and forward it again, without end.
        raise SetupError("TRIAGE_EMAIL in .env must not be the mailbox that FormFlow reads.")
    return address


def build_forward(settings: Settings, item: dict[str, Any]) -> EmailMessage:
    original = item["forward"]
    lines = ["FormFlow could not confirm this email. Please handle it by hand.", ""]
    lines += [f"Reason: {REASONS.get(reason, reason)}" for reason in item["reasons"]]
    lines += [f"Detail: {problem}" for problem in item.get("problems", [])]
    lines += [
        f"Decision: {settings.console_url}/decisions/{item['_id']}",
        "",
        "----- Original email (text only, without attachments) -----",
        f"From: {original['from']}",
        original["text"],
    ]
    message = EmailMessage()
    message["From"], message["To"] = settings.address, original["to"]
    message["Subject"] = " ".join(f"Triage: {original['subject']}".split())
    message["Date"] = formatdate()
    # Always the same for one email, so mail systems can spot a repeat.
    message["Message-ID"] = f"<triage-{item['_id']}@{settings.address.rpartition('@')[2]}>"
    message["Auto-Submitted"] = "auto-generated"  # Asks mail systems not to send automatic replies.
    message.set_content("\n".join(lines))
    return message


def forward_pending(settings: Settings, store: Store) -> int:
    """Send what is waiting. Returns how many were sent."""
    sent = 0
    while item := store.next_forward():
        try:
            send(settings, build_forward(settings, item))
        except (*SEND_ERRORS, ValueError) as exc:
            status = store.forward_failed(item, type(exc).__name__)
            log.warning("Could not forward %s (%s). Status: %s.", item["_id"], type(exc).__name__, status)
            if isinstance(exc, ValueError):
                continue  # Only this email is affected.
            break  # The mail server has a problem, so leave the rest for later.
        store.forward_sent(item)
        sent += 1
    return sent
