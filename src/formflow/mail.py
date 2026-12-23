"""Sends email through the same account as the mailbox."""

import smtplib
import ssl
from email.message import EmailMessage

from .config import Settings, SetupError
from .mailbox import MailboxError
from .outlook import connect

SEND_ERRORS = (OSError, smtplib.SMTPException, MailboxError)


def send(settings: Settings, message: EmailMessage) -> None:
    if settings.mailbox == "graph":
        try:
            connect(settings).send(message)
        except SetupError as exc:  # Would otherwise stop the whole program.
            raise MailboxError(str(exc)) from None
        return
    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20, context=context) as server:
        server.login(settings.imap_user, settings.imap_password.get_secret_value())
        server.send_message(message)
