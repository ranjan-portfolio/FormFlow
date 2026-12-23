"""The LangGraph workflow: receive > extract > check > find policy > validate > create.

Any step can send the email to triage instead. Only `extract` uses an LLM.
"""

import hashlib
import logging
import operator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from . import rules
from .clients import ApiError, InternalApi
from .gateway import PROMPT_VERSION, Gateway, GatewayError
from .sanitize import html_to_text, looks_like_injection
from .schemas import check_schema
from .store import Store
from .tracing import start_trace

log = logging.getLogger(__name__)
MAX_FORWARD_CHARS = 75_000  # DynamoDB allows 400 KB for one item, and a character can take 4 bytes.
MAX_EMAIL_CHARS = 8000  # About 2,000 tokens, which fits free-tier per-minute token limits.


class State(TypedDict, total=False):
    email: dict[str, Any]
    emailKey: str
    text: str
    extraction: dict[str, Any]  # What the LLM said
    llmRaw: str
    llmCalls: list[dict[str, Any]]
    data: dict[str, Any]  # What passed the schema check
    policy: dict[str, Any]
    matchedBy: Literal["policy_no", "name"]
    confidence: rules.Confidence
    checks: dict[str, bool]
    reasons: list[str]
    problems: list[str]
    workitemId: str
    status: Literal["processing", "duplicate", "workitem_created", "triaged"]
    steps: Annotated[list[dict[str, Any]], operator.add]


def email_key(email: dict[str, Any]) -> str:
    return hashlib.sha256(email["internetMessageId"].strip().encode()).hexdigest()[:32]


def _step(name: str, outcome: str) -> dict[str, Any]:
    return {"steps": [{"step": name, "outcome": outcome, "at": datetime.now(UTC)}]}


def _original(email: dict[str, Any], text: str | None = None) -> dict[str, str]:
    """The parts of an email that the support group needs."""
    try:
        subject = html_to_text(email["subject"], "text")
        if text is None:
            text = html_to_text(email["body"]["content"], email["body"]["contentType"])
    except Exception:  # noqa: BLE001 - an unreadable email must still reach a person.
        subject, text = "Unreadable email", "The text could not be read. Open the original email."
    return {"subject": subject, "from": email["from"]["emailAddress"]["address"], "text": text[:MAX_FORWARD_CHARS]}


def _to_triage(name: str, *reasons: str, **update: Any) -> dict[str, Any]:
    return {"reasons": list(reasons), "confidence": "low", **update, **_step(name, "triage")}


def build_graph(store: Store, gateway: Gateway, api: InternalApi):
    def receive(state: State) -> dict[str, Any]:
        email, key = state["email"], email_key(state["email"])
        if not store.claim(key, email):
            return {"emailKey": key, "status": "duplicate", **_step("receive", "duplicate")}
        body = html_to_text(email["body"]["content"], email["body"]["contentType"])
        subject = html_to_text(email["subject"], "text").replace("\n", " ")
        text = f"Subject: {subject}\n{body}"
        update = {"emailKey": key, "text": text, "status": "processing"}
        if looks_like_injection(text):
            return _to_triage("receive", "possible_injection", **update)
        if len(text) > MAX_EMAIL_CHARS:
            return _to_triage("receive", "email_too_long", **update)
        return update | _step("receive", "ok")

    def extract(state: State) -> dict[str, Any]:
        try:
            result = gateway.extract(state["text"])
        except GatewayError as exc:
            return _to_triage("extract", "llm_unavailable", llmCalls=exc.calls)
        return {
            "extraction": result.data,
            "llmRaw": result.raw,
            "llmCalls": result.calls,
            **_step("extract", "ok"),
        }

    def check(state: State) -> dict[str, Any]:
        extraction = state["extraction"]
        if extraction["requestType"] == "other":
            return _to_triage("check", "request_type_unclear")
        data, problems = check_schema(extraction)
        if data is None:
            return _to_triage("check", "schema_failed", problems=problems)
        if invented := rules.fields_not_in_text(data, state["text"]):
            return _to_triage(
                "check", "value_not_in_email", problems=[f"{f}: not found in the email" for f in invented]
            )
        return {"data": data, **_step("check", "ok")}

    def find_policy(state: State) -> dict[str, Any]:
        data = state["data"]
        try:
            if data.get("policyNo") and (policy := api.policy_by_number(data["policyNo"])):
                return {"policy": policy, "matchedBy": "policy_no", **_step("find_policy", "ok")}
            matches = api.policies_by_name(data["firstName"], data["lastName"], data["postcode"])
        except ApiError as exc:
            return _to_triage("find_policy", "policy_api_failed", problems=[f"Policy API: {exc}"])
        if len(matches) != 1:
            return _to_triage("find_policy", "several_policies" if matches else "policy_not_found")
        return {"policy": matches[0], "matchedBy": "name", **_step("find_policy", "ok")}

    def validate(state: State) -> dict[str, Any]:
        confidence, reasons, checks = rules.score(state["data"], state["policy"], state["matchedBy"])
        if confidence == "low":
            return _to_triage("validate", *reasons, checks=checks)
        return {"confidence": confidence, "reasons": reasons, "checks": checks, **_step("validate", "ok")}

    def create(state: State) -> dict[str, Any]:
        workitem = {
            "request": state["data"],
            "policy": state["policy"],
            "confidence": state["confidence"],
            "needsCheck": state["confidence"] != "high",
            "reasons": state["reasons"],
            "emailLink": state["email"]["webLink"],
        }
        try:
            workitem_id = api.create_workitem(state["emailKey"], workitem)
        except ApiError as exc:
            # After a timeout the workitem may exist, so tell the person who picks this up.
            problem = f"Workitem API: {exc}. Check whether a workitem already exists."
            return _to_triage("create", "workitem_api_failed", problems=[problem])
        return {"workitemId": workitem_id, "status": "workitem_created", **_step("create", "ok")}

    def triage(state: State) -> dict[str, Any]:
        store.send_to_triage(
            state["emailKey"],
            {
                "reasons": state["reasons"],
                "problems": state.get("problems", []),
                "emailLink": state["email"]["webLink"],
                "suggested": state.get("extraction"),
            },
            _original(state["email"], state["text"]),
        )
        return {"status": "triaged", **_step("triage", "ok")}

    def record(state: State) -> dict[str, Any]:
        store.record(state["emailKey"], _decision(state))
        return {}

    graph = StateGraph(State)
    path = [receive, extract, check, find_policy, validate, create]
    for node in [*path, triage, record]:
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "receive")
    for node, following in zip(path, [*path[1:], record], strict=True):
        name, next_name = node.__name__, following.__name__

        def route(state: State, next_name: str = next_name) -> str:
            if state["status"] == "duplicate":
                return END
            return "triage" if state["steps"][-1]["outcome"] == "triage" else next_name

        ends = [next_name, "triage"] + ([END] if name == "receive" else [])
        graph.add_conditional_edges(name, route, ends)
    graph.add_edge("triage", "record")
    graph.add_edge("record", END)
    return graph.compile()


def _decision(state: State) -> dict[str, Any]:
    extraction = state.get("extraction") or {}
    return {
        "status": state["status"],
        "confidence": state["confidence"],
        "reasons": state["reasons"],
        "problems": state.get("problems", []),
        "requestType": extraction.get("requestType"),
        "typeReason": extraction.get("typeReason"),
        "extraction": state.get("extraction"),
        "llmRaw": state.get("llmRaw"),
        "llmCalls": state.get("llmCalls", []),
        "promptVersion": PROMPT_VERSION,
        "policyNo": state.get("policy", {}).get("policyNo"),
        "matchedBy": state.get("matchedBy"),
        "checks": state.get("checks"),
        "workitemId": state.get("workitemId"),
        "steps": state["steps"],
    }


def process(graph, store: Store, email: dict[str, Any]) -> dict[str, Any]:
    """Run one email. An unexpected error sends it to triage instead of losing it."""
    key, run_id = email_key(email), uuid4()
    trace, callbacks = start_trace(run_id)
    try:
        state = graph.invoke(
            {"email": email, "steps": []},
            {"callbacks": callbacks, "run_id": run_id, "run_name": "webform-to-workitem", "metadata": {"emailKey": key}},
        )
        if trace and state["status"] != "duplicate":
            store.add_trace(key, trace)
        return state
    except Exception as exc:  # noqa: BLE001
        log.error("Email %s failed: %s", key, type(exc).__name__)
        reasons, problems = ["unexpected_error"], [f"Unexpected error: {type(exc).__name__}"]
        failed = {"status": "triaged", "confidence": "low", "reasons": reasons, "problems": problems}
        item = {"reasons": reasons, "problems": problems, "emailLink": email["webLink"]}
        store.send_to_triage(key, item, _original(email))
        store.record(key, failed | trace)
        return failed | {"emailKey": key}
