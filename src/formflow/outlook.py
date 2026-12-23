"""Reads and sends email through Microsoft Graph, for Outlook and Microsoft 365 business mailboxes.

FormFlow signs in as itself, not as a person. Which mailbox it may open is set by the Exchange
administrator, as described in docs/outlook-setup.md.
"""

import base64
import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import msal

from .config import Settings, SetupError
from .mailbox import MailboxError, allowed_senders, is_allowed, source_id

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["https://graph.microsoft.com/.default"]
# Sign-in errors that repeat until the settings or the app registration are corrected.
SETUP_ERRORS = {"invalid_client", "unauthorized_client", "invalid_request", "invalid_scope", "invalid_resource"}


def graph_problem(settings: Settings) -> str | None:
    """What is missing from .env, if anything."""
    if not all(v.strip() for v in (settings.graph_tenant_id, settings.graph_client_id, settings.graph_mailbox)):
        return "Add GRAPH_TENANT_ID, GRAPH_CLIENT_ID and GRAPH_MAILBOX to .env."
    if bool(settings.graph_certificate_file.strip()) == bool(settings.graph_client_secret.get_secret_value()):
        return "Set either GRAPH_CERTIFICATE_FILE or GRAPH_CLIENT_SECRET in .env, not both."
    return None


class GraphClient:
    def __init__(self, tenant: str, client_id: str, certificate_file: str, secret: str, mailbox: str):
        self._tenant, self._client_id = tenant, client_id
        self._credential = _certificate(certificate_file) if certificate_file else secret
        self._user = f"{GRAPH}/users/{quote(mailbox, safe='@')}"
        self._http = _new_http()
        self._app: msal.ConfidentialClientApplication | None = None
        self._wait_until = 0.0

    def messages(self, folder: str, since: datetime) -> Iterator[dict[str, Any]]:
        """Who sent each email and its ID, oldest first. No subject or text."""
        url = f"{self._user}/mailFolders/{quote(folder, safe='')}/messages"
        params = {
            "$filter": f"receivedDateTime ge {since:%Y-%m-%dT%H:%M:%SZ}",
            "$orderby": "receivedDateTime",
            "$select": "id,internetMessageId,from,receivedDateTime",
            "$top": "100",
        }
        reply = self._request("GET", url, params=params)
        while True:
            if reply.status_code == 404:
                raise SetupError("Outlook mailbox or folder not found. Check GRAPH_MAILBOX and GRAPH_FOLDER.")
            page = _checked(reply).json()
            yield from page["value"]
            if not (url := page.get("@odata.nextLink")):
                return
            if not url.startswith(f"{GRAPH}/"):  # The access token must never go to another site.
                raise MailboxError("Microsoft Graph sent an unexpected link.")
            reply = self._request("GET", url)

    def message(self, message_id: str) -> dict[str, Any] | None:
        """The whole email without attachments, or None if it has just been moved or deleted."""
        params = {"$select": "id,internetMessageId,subject,from,receivedDateTime,webLink,body"}
        reply = self._request("GET", f"{self._user}/messages/{quote(message_id, safe='')}", params=params)
        return None if reply.status_code == 404 else _checked(reply).json()

    def send(self, message: EmailMessage) -> None:
        content = base64.b64encode(message.as_bytes(policy=policy.SMTP))
        _checked(
            self._request(
                "POST", f"{self._user}/sendMail", content=content, headers={"Content-Type": "text/plain"}
            )
        )

    def _request(self, method: str, url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> httpx.Response:
        if time.monotonic() < self._wait_until:
            raise MailboxError("Microsoft Graph asked FormFlow to wait.")
        # Immutable IDs stay the same when an email is moved to another folder.
        headers = {
            "Authorization": f"Bearer {self._token()}", "Prefer": 'IdType="ImmutableId"', **(headers or {}),
        }  # fmt: skip
        try:
            reply = self._http.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise MailboxError(f"Could not reach Microsoft Graph ({type(exc).__name__}).") from exc
        if reply.status_code == 401:
            self._app = None  # Drop the stored token, so the next try signs in again.
        if reply.status_code in (429, 503, 504):
            wait = reply.headers.get("Retry-After", "")
            self._wait_until = time.monotonic() + (min(int(wait), 3600) if wait.isdecimal() else 0)
        return reply

    def _token(self) -> str:
        try:
            if not self._app:
                self._app = msal.ConfidentialClientApplication(
                    self._client_id,
                    authority=f"https://login.microsoftonline.com/{self._tenant}",
                    client_credential=self._credential,
                    **_msal_options(),
                )
            result = self._app.acquire_token_for_client(SCOPES)  # Reuses the token until it is about to expire.
        except OSError as exc:
            raise MailboxError(f"Could not reach Microsoft to sign in ({type(exc).__name__}).") from exc
        except ValueError:
            raise SetupError(
                "Microsoft sign-in could not start. Check GRAPH_TENANT_ID and the certificate file."
            ) from None
        if token := result.get("access_token"):
            return token
        code = re.search(r"AADSTS\d+", str(result.get("error_description")))
        reason = code[0] if code else str(result.get("error"))
        if result.get("error") in SETUP_ERRORS:
            raise SetupError(
                f"Microsoft refused the sign-in ({reason}). Check the GRAPH_ settings, "
                "and that the certificate or secret has not expired."
            )
        raise MailboxError(f"Microsoft sign-in failed ({reason}).")


class OutlookMailbox:
    """Reads new emails from allowed senders only. Never changes the mailbox."""

    def __init__(self, settings: Settings):
        self._allowed = allowed_senders(settings)
        if not self._allowed:
            # Email text is sent to an LLM provider, so private mail must never be picked up.
            raise SetupError(
                "Add GRAPH_ALLOWED_SENDERS to .env: the addresses your form emails come from, "
                "separated by commas. Use @example.com to allow a whole domain."
            )
        self._client = connect(settings)
        self._folder, self.days = settings.graph_folder, settings.graph_days
        self.source = source_id("graph", settings.address.lower(), self._folder, sorted(self._allowed))
        self.newest: datetime | None = None  # Received time of the newest email in the last read.

    def read(
        self, is_new: Callable[[dict[str, Any]], bool], since: datetime | None = None
    ) -> Iterator[dict[str, Any]]:
        self.newest, since = None, since or datetime.now(UTC) - timedelta(days=self.days)
        # The list is finished first, because processing emails between pages could make a page link expire.
        listed = list(self._client.messages(self._folder, since))
        if listed:
            self.newest = max(datetime.fromisoformat(found["receivedDateTime"]) for found in listed)
        for found in listed:
            message_id = found.get("internetMessageId") or f"<graph-{found['id']}>"
            if not is_allowed(_sender(found), self._allowed) or not is_new({"internetMessageId": message_id}):
                continue
            if email := self._client.message(found["id"]):
                yield {
                    "id": email["id"],
                    "internetMessageId": message_id,
                    "subject": email.get("subject") or "",
                    "from": {"emailAddress": {"address": _sender(email)}},
                    "receivedDateTime": email["receivedDateTime"],
                    "webLink": email.get("webLink") or "",
                    "body": email.get("body") or {"contentType": "text", "content": ""},
                }


def connect(settings: Settings) -> GraphClient:
    if problem := graph_problem(settings):
        raise SetupError(problem)
    return _connect(
        settings.graph_tenant_id.strip(), settings.graph_client_id.strip(), settings.graph_certificate_file.strip(),
        settings.graph_client_secret.get_secret_value(), settings.graph_mailbox.strip(),
    )  # fmt: skip


@cache  # Reading and sending share one client, so they share one sign-in.
def _connect(*details: str) -> GraphClient:
    return GraphClient(*details)


def _new_http() -> httpx.Client:
    return httpx.Client(timeout=30)


def _msal_options() -> dict[str, Any]:
    return {"timeout": 30}


def _certificate(path: str) -> dict[str, str]:
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeDecodeError) as exc:
        raise SetupError(f"Could not read GRAPH_CERTIFICATE_FILE ({type(exc).__name__}).") from None
    key = re.search(r"-----BEGIN (?:\w+ )?PRIVATE KEY-----.+?-----END (?:\w+ )?PRIVATE KEY-----", text, re.DOTALL)
    certificate = re.search(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text, re.DOTALL)
    if not key or not certificate:
        raise SetupError("GRAPH_CERTIFICATE_FILE must hold both the private key and the certificate.")
    return {"private_key": key[0], "public_certificate": certificate[0]}


def _checked(reply: httpx.Response) -> httpx.Response:
    """Errors never include Microsoft's message, which can name the mailbox or its content."""
    if reply.is_success:
        return reply
    if reply.status_code == 403:
        raise MailboxError(
            "Microsoft Graph refused access to the mailbox. A new permission can take up to two hours to work."
        )
    raise MailboxError(f"Microsoft Graph answered with error {reply.status_code}.")


def _sender(message: dict[str, Any]) -> str:
    return ((message.get("from") or {}).get("emailAddress") or {}).get("address") or ""
