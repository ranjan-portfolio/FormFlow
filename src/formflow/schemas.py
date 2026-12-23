"""What the LLM must return, and what each request type requires.

The LLM fills one flat schema (LLMExtraction). Step 3 then applies the stricter
rules for the request type, so a missing field is caught by code, not by the LLM.
"""

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, ValidationError

RequestType = Literal[
    "claim",
    "death_claim",
    "income_protection",
    "waiver_of_premium",
    "switch",
    "cancellation",
    "general_enquiry",
    "other",
]


class _LLMModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# No defaults here: strict JSON schema mode needs every field to be listed as required.
class LLMDetails(_LLMModel):
    claimType: str | None = Field(
        description="claim: kind of claim, e.g. critical illness, fracture, total permanent "
        "disability. Use the form title if no field gives it"
    )
    incidentDate: str | None = Field(description="claim: date of the injury or event, YYYY-MM-DD")
    description: str | None = Field(description="claim, general_enquiry: the condition, event or question")
    dateOfDeath: str | None = Field(description="death_claim: YYYY-MM-DD")
    causeOfDeath: str | None = Field(description="death_claim: cause or causes given")
    claimantName: str | None = Field(description="death_claim: full name of the person claiming")
    claimantRelationship: str | None = Field(description="death_claim: relationship to the deceased")
    enquiryAbout: str | None = Field(description="general_enquiry: product or topic chosen")
    requestedAction: str | None = Field(description="general_enquiry: what the customer wants done")
    medicalReason: str | None = Field(
        description="income_protection, waiver_of_premium: illness or injury"
    )
    unableToWorkFrom: str | None = Field(
        description="income_protection, waiver_of_premium: when work stopped, not when symptoms "
        "started, YYYY-MM-DD"
    )
    occupation: str | None = Field(description="income_protection: job")
    fromFund: str | None = Field(description="switch: fund to move out of")
    toFund: str | None = Field(description="switch: fund to move into")
    switchPercentage: str | None = Field(description="switch: digits only, e.g. 50")
    effectiveDate: str | None = Field(description="cancellation: requested end date, YYYY-MM-DD")
    cancellationReason: str | None = Field(description="cancellation: reason given")


class LLMExtraction(_LLMModel):
    requestType: RequestType
    typeReason: str = Field(description="One short sentence: why this request type was chosen")
    policyNo: str | None
    firstName: str | None
    lastName: str | None
    postcode: str | None
    email: str | None = Field(description="The customer's email address given in the form")
    details: LLMDetails


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Percentage = Annotated[
    float,
    BeforeValidator(lambda v: v.strip().rstrip("%") if isinstance(v, str) else v),
    Field(gt=0, le=100),
]


class ClaimDetails(BaseModel):
    claimType: Text
    description: Text
    incidentDate: date | None = None  # Illness claims have no incident date on the form.


class DeathClaimDetails(BaseModel):
    dateOfDeath: date
    claimantName: Text
    claimantRelationship: Text
    causeOfDeath: Text | None = None


class GeneralEnquiryDetails(BaseModel):
    description: Text
    enquiryAbout: Text | None = None
    requestedAction: Text | None = None


class IncomeProtectionDetails(BaseModel):
    medicalReason: Text
    unableToWorkFrom: date
    occupation: Text | None = None


class WaiverDetails(BaseModel):
    medicalReason: Text
    unableToWorkFrom: date | None = None  # The waiver form does not ask for it.


class SwitchDetails(BaseModel):
    fromFund: Text
    toFund: Text
    switchPercentage: Percentage


class CancellationDetails(BaseModel):
    effectiveDate: date
    cancellationReason: Text | None = None


# To support a new web form, add its type to RequestType, its fields to LLMDetails, and a rule here.
DETAILS_BY_TYPE: dict[str, type[BaseModel]] = {
    "claim": ClaimDetails,
    "death_claim": DeathClaimDetails,
    "income_protection": IncomeProtectionDetails,
    "waiver_of_premium": WaiverDetails,
    "switch": SwitchDetails,
    "cancellation": CancellationDetails,
    "general_enquiry": GeneralEnquiryDetails,
}


class Applicant(BaseModel):
    policyNo: Text | None = None
    firstName: Text
    lastName: Text
    postcode: Text
    email: Annotated[Text, Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]


def check_schema(extraction: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """Return (validated data, []) or (None, problems). Problems name fields, never values."""
    request_type = extraction["requestType"]
    problems: list[str] = []
    validated: dict[str, Any] = {"requestType": request_type}
    for model, source, prefix in (
        (Applicant, extraction, ""),
        (DETAILS_BY_TYPE[request_type], extraction["details"], "details."),
    ):
        try:
            data = model.model_validate(source).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:
            for err in exc.errors():
                field = prefix + ".".join(map(str, err["loc"]))
                missing = err["input"] is None or err["input"] == ""
                problems.append(f"{field}: {'missing' if missing else 'not valid'}")
            continue
        if prefix:
            validated["details"] = data
        else:
            validated.update(data)
    return (None, problems) if problems else (validated, [])
