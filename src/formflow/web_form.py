"""A web form for testing. Submitting it emails the form to the mailbox that FormFlow reads."""

import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .mail import SEND_ERRORS, send
from .mailbox import MailboxError, allowed_senders, is_allowed
from .outlook import graph_problem

Value = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


def _customer(policy: str, first: str, last: str, postcode: str, email: str) -> list[tuple[str, ...]]:
    return [
        ("Policy number", policy), ("First name", first), ("Last name", last),
        ("Postcode", postcode), ("Email", email),
    ]  # fmt: skip


# Made-up customers from data/policies.json. Each field is (label, example value, kind of input).
# "required" is the field that the "Required field missing" test leaves out.
FORMS: dict[str, dict[str, Any]] = {
    "claim": {
        "name": "Claim", "subject": "Web form: Claim submission", "required": "What happened",
        "fields": [
            *_customer("LP100001", "Asha", "Verma", "SW1A 1AA", "asha.verma@example.com"),
            ("Claim type", "Critical illness"),
            ("Date of event", "2026-11-03", "date"),
            ("What happened", "Diagnosed with a heart condition after tests at the hospital.", "long"),
        ],
    },
    "death_claim": {
        "name": "Death claim", "subject": "Web form: Death claim notification",
        "required": "Deceased's date of death",
        "fields": [
            ("Policy number", "LC5000013"),
            ("Deceased's first name", "Harold"),
            ("Surname of the deceased", "Whitby"),
            ("Deceased's address - Postcode", "NR2 1TF"),
            ("Deceased's date of death", "2026-12-02", "date"),
            ("Cause(s) of death", "Pneumonia"),
            ("Claimant's first name", "Edith"),
            ("Claimant's last name", "Whitby"),
            ("Claimant's relationship to the deceased", "Husband / wife / civil partner"),
            ("Claimant's email address", "edith.whitby@example.com"),
        ],
    },
    "income_protection": {
        "name": "Income protection", "subject": "Web form: Income protection", "required": "Last day worked",
        "fields": [
            *_customer("IP200002", "Daniel", "Okafor", "M1 1AE", "daniel.okafor@example.com"),
            ("Medical reason", "Back injury"),
            ("Last day worked", "2026-11-14", "date"),
            ("Occupation", "Electrician"),
        ],
    },
    "waiver_of_premium": {
        "name": "Waiver of premium", "subject": "Web form: Waiver of premium", "required": "Medical reason",
        "fields": [
            *_customer("WP6000028", "Imran", "Shah", "BD1 1HX", "imran.shah@example.com"),
            ("Medical reason", "Recovering from surgery"),
            ("Last day worked", "2026-12-01", "date"),
        ],
    },
    "switch": {
        "name": "Fund switch", "subject": "Web form: Fund switch", "required": "Switch to",
        "fields": [
            *_customer("PN300004", "Tom", "Hughes", "CF10 1EP", "tom.hughes@example.com"),
            ("Switch from", "Global Equity Fund"),
            ("Switch to", "Cautious Managed Fund"),
            ("Percentage to switch", "40%"),
        ],
    },
    "cancellation": {
        "name": "Cancellation", "subject": "Web form: Cancellation", "required": "Cancel from",
        "fields": [
            *_customer("LP100005", "Sofia", "Rossi", "B1 1HQ", "sofia.rossi@example.com"),
            ("Cancel from", "2027-01-31", "date"),
            ("Reason for leaving", "Moving abroad"),
        ],
    },
    "general_enquiry": {
        "name": "General enquiry", "subject": "Web form: Life insurance general enquiries",
        "required": "Detail about the enquiry",
        "fields": [
            *_customer("FR4000092", "Owen", "Price", "SA1 3SN", "owen.price@example.com"),
            ("What the enquiry relates to", "Life insurance"),
            ("Detail about the enquiry", "I have lost my policy documents.", "long"),
            ("What customer would like us to do to resolve", "Please post me a new copy."),
        ],
    },
}  # fmt: skip


class Submission(BaseModel):
    form: str
    values: dict[str, Value]


def setup_problem(settings: Settings) -> str | None:
    """Why a submitted form could not be sent, or would be ignored once it arrived."""
    if settings.mailbox == "samples":
        return "Set MAILBOX=imap or MAILBOX=graph in .env. FormFlow is reading the sample emails, not your mailbox."
    if settings.mailbox == "graph":
        if problem := graph_problem(settings):
            return problem
    elif not settings.imap_user or not settings.imap_password.get_secret_value():
        return "Add IMAP_USER and IMAP_PASSWORD to .env."
    if not is_allowed(settings.address, allowed_senders(settings)):
        return (
            f"Add {settings.address} to {settings.mailbox.upper()}_ALLOWED_SENDERS in .env. "
            "The form sends from this address, so FormFlow would ignore the email."
        )
    return None


def build_email(address: str, form: dict[str, Any], values: dict[str, str]) -> EmailMessage:
    """The form as an email from the mailbox to itself. Empty fields are left out."""
    rows = []
    for label, _, *kind in form["fields"]:
        value = " ".join(values.get(label, "").split())
        if kind == ["date"]:
            value = "/".join(reversed(value.split("-")))
        if value:
            rows.append((label, value))
    message = EmailMessage()
    message["From"] = message["To"] = address
    message["Subject"] = form["subject"]
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=address.rpartition("@")[2])
    message.set_content("\n".join(["A web form was submitted.", "", *(f"{k}: {v}" for k, v in rows)]))
    cells = "".join(f"<tr><td>{escape(k)}</td><td>{escape(v)}</td></tr>" for k, v in rows)
    message.add_alternative(
        f"<html><body><p>A web form was submitted.</p><table>{cells}</table></body></html>", subtype="html"
    )
    return message


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="FormFlow web form", docs_url=None, redoc_url=None, openapi_url=None)
    # With the JSON-only check below, this stops other websites from sending email through this page.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    templates = Jinja2Templates(Path(__file__).parent / "templates")

    @app.get("/", response_class=HTMLResponse)
    def show(request: Request):
        return templates.TemplateResponse(
            request, "web_form.html", {"forms": FORMS, "problem": setup_problem(settings)}
        )

    @app.post("/submit")
    def submit(request: Request, submission: Submission) -> dict[str, str]:
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise HTTPException(415, "Send the form as JSON.")
        if not (form := FORMS.get(submission.form)):
            raise HTTPException(422, "Unknown form.")
        if set(submission.values) - {field[0] for field in form["fields"]}:
            raise HTTPException(422, "Unknown field.")
        if not any(submission.values.values()):
            raise HTTPException(422, "Fill in at least one field.")
        if problem := setup_problem(settings):
            raise HTTPException(409, problem)
        try:
            send(settings, build_email(settings.address, form, submission.values))
        except smtplib.SMTPAuthenticationError:
            raise HTTPException(
                502, "The mail server refused the sign-in. Check IMAP_USER and IMAP_PASSWORD."
            ) from None
        except MailboxError as exc:
            raise HTTPException(502, f"The email could not be sent. {exc}") from None
        except SEND_ERRORS as exc:
            raise HTTPException(502, f"The email could not be sent ({type(exc).__name__}). Try again.") from None
        return {"sentTo": settings.address}

    return app


def app() -> FastAPI:
    return create_app(Settings())
