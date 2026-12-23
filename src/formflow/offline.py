"""A keyless stand-in for the LLM: reads 'Label: value' lines. For demos and tests only."""

import re
from datetime import datetime

from .gateway import Reply, dump_reply

_LABELS = {
    "policy number": "policyNo", "policy no": "policyNo", "first name": "firstName",
    "last name": "lastName", "surname": "lastName", "postcode": "postcode",
    "email": "email", "email address": "email", "address - postcode": "postcode",
    "your address - postcode": "postcode", "insured person's first name": "firstName",
    "insured person's surname": "lastName",
    "postcode of your home address": "postcode", "deceased's first name": "firstName",
    "surname of the deceased": "lastName", "deceased's address - postcode": "postcode",
    "claimant's email address": "email",
}  # fmt: skip
_DETAILS = {
    "claim type": "claimType", "date of event": "incidentDate", "what happened": "description",
    "medical reason": "medicalReason", "last day worked": "unableToWorkFrom", "occupation": "occupation",
    "switch from": "fromFund", "switch to": "toFund", "percentage to switch": "switchPercentage",
    "what type of claim are you looking to make?": "claimType",
    "brief description of the condition you are claiming for": "description",
    "brief description of what you are claiming for": "medicalReason",
    "please tell us about the condition that's keeping you from work": "medicalReason",
    "when did you first find yourself unable to work?": "unableToWorkFrom",
    "what is your occupation?": "occupation",
    "cic claim details of the claim": "description", "fracture claim details of claim": "description",
    "fracture what was the date of this injury?": "incidentDate",
    "deceased's date of death": "dateOfDeath", "cause(s) of death": "causeOfDeath",
    "claimant's first name": "claimantName", "claimant's last name": "claimantName",
    "claimant's relationship to the deceased": "claimantRelationship",
    "what the enquiry relates to": "enquiryAbout", "detail about the enquiry": "description",
    "what customer would like us to do to resolve": "requestedAction",
    "cancel from": "effectiveDate", "reason for leaving": "cancellationReason",
}  # fmt: skip
_TYPES = (
    ("waiver of premium", "waiver_of_premium"), ("income protection", "income_protection"),
    ("fund switch", "switch"), ("cancellation", "cancellation"),
    ("death claim", "death_claim"), ("claim", "claim"), ("enquiries", "general_enquiry"),
)  # fmt: skip


def _iso_date(value: str) -> str:
    try:
        return datetime.strptime(value, "%d/%m/%Y").date().isoformat()
    except ValueError:
        return value


class OfflineModel:
    provider, name = "offline", "label-parser"

    def wait(self) -> None:
        pass

    def complete(self, system: str, user: str) -> Reply:
        subject = next((ln for ln in user.splitlines() if ln.startswith("Subject:")), "").lower()
        request_type = next((t for phrase, t in _TYPES if phrase in subject), "other")
        data: dict = {"requestType": request_type, "typeReason": "Matched the email subject.", "details": {}}
        if "total permanent disability" in subject:
            data["details"]["claimType"] = "Total permanent disability"
        for line in user.splitlines():
            label, sep, value = line.replace("Address: - ", "Address - ").partition(":")
            label, value = re.sub(r"\s+", " ", label).strip().lower(), value.strip()
            if not sep or not value:
                continue
            if label in _LABELS:
                data[_LABELS[label]] = value
            elif label in _DETAILS:
                field, details = _DETAILS[label], data["details"]
                details[field] = f"{details[field]} {value}" if field in details else _iso_date(value)
        return Reply(dump_reply(data))
