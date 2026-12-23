"""Fixed rules. The LLM never scores itself."""

import re
import unicodedata
from typing import Any, Literal

Confidence = Literal["high", "medium", "low"]

# What each reason code means, for the console and forwarded emails.
REASONS = {
    "policy_no_missing": "No policy number given; matched by name and postcode",
    "policy_no_not_found": "Policy number not found; matched by name and postcode",
    "possible_injection": "Text looks like an attempt to instruct the AI",
    "email_too_long": "Email is too long to process safely",
    "llm_unavailable": "No AI model returned a usable answer",
    "request_type_unclear": "Request type is unclear or not supported",
    "schema_failed": "Required details are missing or not valid",
    "value_not_in_email": "AI returned a value that is not in the email",
    "policy_not_found": "No matching policy",
    "several_policies": "More than one matching policy",
    "details_conflict": "Name or postcode differs from the policy",
    "email_mismatch": "Email address differs from the policy",
    "claimant_not_policyholder": "Claimant is not the policyholder, so their email cannot be matched",
    "policy_api_failed": "Policy API failed",
    "workitem_api_failed": "Workitem API failed",
    "unexpected_error": "Unexpected error",
}


def _name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _compact(value: str) -> str:
    return re.sub(r"[\s-]+", "", unicodedata.normalize("NFKC", value)).casefold()


def same_name(a: str, b: str) -> bool:
    return _name(a) == _name(b)


def same_code(a: str, b: str) -> bool:
    """For postcodes and policy numbers: ignores case, spaces and hyphens."""
    return _compact(a) == _compact(b)


def same_email(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def fields_not_in_text(data: dict[str, Any], text: str) -> list[str]:
    """Identity fields the LLM returned that do not appear in the email, so may be invented."""
    named, compact = _name(text), _compact(text)
    missing = [f for f in ("firstName", "lastName", "email") if _name(data[f]) not in named]
    missing += [f for f in ("policyNo", "postcode") if data.get(f) and _compact(data[f]) not in compact]
    return missing


def score(
    data: dict[str, Any], policy: dict[str, Any], matched_by: Literal["policy_no", "name"]
) -> tuple[Confidence, list[str], dict[str, bool]]:
    """Return (confidence, reason codes, individual checks) for exactly one candidate policy."""
    checks = {
        "firstName": same_name(data["firstName"], policy["firstName"]),
        "lastName": same_name(data["lastName"], policy["lastName"]),
        "postcode": same_code(data["postcode"], policy["postcode"]),
        "email": same_email(data["email"], policy["email"]),
    }
    reasons = []
    if not (checks["firstName"] and checks["lastName"] and checks["postcode"]):
        reasons.append("details_conflict")
    if not checks["email"]:
        # In a death claim the email belongs to the claimant, so say so instead of "mismatch".
        is_death = data["requestType"] == "death_claim"
        reasons.append("claimant_not_policyholder" if is_death else "email_mismatch")
    if reasons:
        return "low", reasons, checks
    if matched_by == "policy_no":
        return "high", [], checks
    return "medium", ["policy_no_not_found" if data.get("policyNo") else "policy_no_missing"], checks
