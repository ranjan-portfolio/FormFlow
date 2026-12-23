"""Scores models on the labelled samples: price, accuracy, groundedness and relevance.

accuracy      Are the facts right? Request type, identity, dates, funds and percentages match the label.
groundedness  Is it from the email? Every value returned can be found in the email's text.
relevance     Is it the right information? The details this request needs, on the point, and no others.
price         What the tokens cost at list price, including retries and failed calls.

All four are calculated by fixed rules, so the same answers always get the same score.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from langsmith import tracing_context

from . import experiments, rules
from .config import Settings, SetupError
from .database import open_store
from .gateway import NEED_KEY, Gateway, UsageStore, build_gateway, make_model
from .graph import build_graph, email_key
from .mailbox import read_inbox
from .mock_api import PolicySearch, find_policies
from .sanitize import html_to_text

IDENTITY = ("policyNo", "firstName", "lastName", "postcode", "email")
DATES = {"incidentDate", "dateOfDeath", "unableToWorkFrom", "effectiveDate"}
NAMES = {"fromFund", "toFund", "claimantName"}
# These details have one right answer. The others are free text, so the label gives words they must contain.
EXACT = DATES | NAMES | {"switchPercentage"}
GROUNDED_WORDS = 0.8  # Share of a free text's words that must be in the email. Leaves room for "a" or "due to".
SMALL_WORDS = {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "due",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "my",
        "of",
        "on",
        "or",
        "that",
        "the",
        "their",
        "to",
        "was",
        "with",
    }


@dataclass
class Tally:
    right: int = 0
    total: int = 0

    def add(self, ok: bool) -> bool:
        self.right += ok
        self.total += 1
        return ok

    def __str__(self) -> str:
        return f"{100 * self.right / self.total:.0f}% ({self.right}/{self.total})" if self.total else "-"


@dataclass
class Report:
    name: str
    accuracy: Tally = field(default_factory=Tally)
    groundedness: Tally = field(default_factory=Tally)
    relevance: Tally = field(default_factory=Tally)
    outcomes: Tally = field(default_factory=Tally)
    cost: float = 0.0
    unpriced: set[str] = field(default_factory=set)
    latency: list[int] = field(default_factory=list)
    read: int = 0  # Emails that a model answered, well or badly.
    unanswered: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    link: str = ""


# Comparing values --------------------------------------------------------------
def _words(text: str) -> set[str]:
    """Words cut to 5 letters, so that "diagnosed" and "diagnosis" count as the same."""
    found = re.findall(r"\w+", rules._name(text))
    return {w if w.isdigit() else w[:5] for w in found if w not in SMALL_WORDS}


def _dates(text: str) -> set[str]:
    """Every date written in the text, as YYYY-MM-DD. Numeric dates are day first."""
    found = set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text))
    patterns = (
        (r"\b\d{1,2}/\d{1,2}/\d{4}\b", ("%d/%m/%Y",)),
        (r"\b\d{1,2} [A-Za-z]{3,9} \d{4}\b", ("%d %B %Y", "%d %b %Y")),
    )
    for pattern, formats in patterns:
        for value in re.findall(pattern, text):
            for style in formats:
                try:
                    found.add(datetime.strptime(value, style).date().isoformat())
                except ValueError:
                    pass
    return found


def same_value(name: str, got: str | None, expected: str | None) -> bool:
    if not got or not expected:
        return not got and not expected
    if name in ("policyNo", "postcode"):
        return rules.same_code(got, expected)
    if name == "email":
        return rules.same_email(got, expected)
    if name == "switchPercentage":
        return got.strip().rstrip("% ") == expected
    return rules.same_name(got, expected)


def is_grounded(name: str, value: str, text: str) -> bool:
    if name in ("policyNo", "postcode"):
        return rules._compact(value) in rules._compact(text)
    if name in DATES:
        return value in _dates(text)
    if name == "switchPercentage":
        return re.search(rf"\b{re.escape(value.strip().rstrip('% '))}\b", text) is not None
    if name in ("firstName", "lastName", "email", "fromFund", "toFund"):
        return rules._name(value) in rules._name(text)
    words, source = _words(value), _words(text)
    # An invented number changes the meaning, so numbers must always be in the email.
    if any(w.isdigit() and w not in source for w in words):
        return False
    return not words or len(words & source) / len(words) >= GROUNDED_WORDS


# Scoring -----------------------------------------------------------------------
def score(report: Report, name: str, text: str, label: dict[str, Any], result: dict[str, Any], prices: dict) -> None:
    """`result` is a finished workflow state or a stored decision. Both have the same fields."""
    calls = result.get("llmCalls") or []
    for call in calls:
        tokens = call.get("inputTokens", 0), call.get("outputTokens", 0)
        price = prices.get(key := f"{call['provider']}:{call['model']}")
        if price:
            report.cost += (tokens[0] * price["input"] + tokens[1] * price["output"]) / 1_000_000
        elif any(tokens):
            report.unpriced.add(key)
        if call.get("ok"):
            report.latency.append(call["latencyMs"])

    extraction = result.get("extraction")
    if calls and not extraction and all(c.get("errorType") != "InvalidJson" for c in calls):
        last = calls[-1]
        why = f"{last.get('errorType')} {last.get('httpStatus', '')}".strip()
        report.unanswered.append(f"{name} ({why})")  # The service was busy or down, which says nothing about quality.
        return

    wrong = [
        f"{k} is {result.get(k) or 'empty'}, expected {label[k] or 'empty'}"
        for k in ("status", "confidence", "reasons")
        if result.get(k) != label[k]
    ]
    report.outcomes.add(not wrong)
    if calls:
        report.read += 1
        wrong += _score_extraction(report, text, label, extraction)
    if wrong:
        report.problems.append(f"{name}: {'; '.join(wrong)}")


def _score_extraction(report: Report, text: str, label: dict[str, Any], extraction: dict[str, Any] | None) -> list[str]:
    answer = extraction or {}
    details = {k: v for k, v in answer.get("details", {}).items() if v}
    expected = label["details"]
    wrong = []

    facts = {name: (answer.get(name), label["fields"][name]) for name in ("requestType", *IDENTITY)}
    facts |= {name: (details.get(name), value) for name, value in expected.items() if name in EXACT}
    for name, (got, right) in facts.items():
        if not report.accuracy.add(extraction is not None and same_value(name, got, right)):
            wrong.append(f"accuracy: {name} is {got or 'empty'}, expected {right or 'empty'}")

    returned = {name: answer[name] for name in IDENTITY if answer.get(name)} | details
    for name, value in returned.items():
        if not report.groundedness.add(is_grounded(name, value, text)):
            wrong.append(f"groundedness: {name} is not in the email ({value})")

    for name in sorted(expected.keys() | details.keys()):
        got = details.get(name)
        if name not in expected:
            ok, problem = False, f"{name} was not needed ({got})"
        elif not got:
            ok, problem = False, f"{name} is missing"
        else:
            # Whether an exact value is right is counted under accuracy, so it is not counted twice.
            ok = name in EXACT or _words(expected[name]) <= _words(got)
            problem = f"{name} misses the point ({got})"
        if not report.relevance.add(ok):
            wrong.append(f"relevance: {problem}")
    return wrong


# Running -----------------------------------------------------------------------
class _Scratch:
    """Stands in for the database, so an evaluation leaves no decisions or triage behind."""

    def claim(self, *_: Any) -> bool:
        return True

    def record(self, *_: Any) -> None: ...

    def send_to_triage(self, *_: Any) -> None: ...


class _LocalApi:
    def __init__(self, policies: list[dict[str, Any]]):
        self._policies = policies

    def policy_by_number(self, policy_no: str) -> dict[str, Any] | None:
        found = find_policies(self._policies, PolicySearch(policyNo=policy_no))
        return found[0] if len(found) == 1 else None

    def policies_by_name(self, first_name: str, last_name: str, postcode: str) -> list[dict[str, Any]]:
        return find_policies(self._policies, PolicySearch(firstName=first_name, lastName=last_name, postcode=postcode))

    def create_workitem(self, email_key: str, workitem: dict[str, Any]) -> str:
        return "WI-EVAL"


def _gateway(settings: Settings, model: str, usage: UsageStore) -> Gateway:
    if not model:
        return build_gateway(settings, usage)
    provider, _, name = model.partition(":")
    if provider in NEED_KEY:
        if not name:
            raise SetupError(f"Give the model as {provider}:NAME.")
        if settings.app_env == "production":
            raise SetupError("This provider is for fake data and cannot run in production.")
        if not getattr(settings, f"{provider}_api_key").get_secret_value():
            raise SetupError(f"Add {provider.upper()}_API_KEY to .env first.")
    route = [make_model(settings, provider, name)]
    return Gateway(route, route, usage, settings.llm_attempts_per_model, settings.llm_requests_per_day)


def evaluate(
    settings: Settings, models: list[str], stored: bool = False, per_day: int = 3000, langsmith: bool = False
) -> str:
    if stored and models:
        raise SetupError("Use --stored or --model, not both.")
    labels = json.loads(settings.labels_file.read_text())
    prices = json.loads(settings.prices_file.read_text())
    emails = {name: e for e in read_inbox(settings.inbox_dir) if (name := e["webLink"].rsplit("/", 1)[-1]) in labels}
    if stored and langsmith:
        raise SetupError("Use --stored or --langsmith, not both.")
    client = experiments.connect(settings) if langsmith else None
    texts = {name: _text(email) for name, email in emails.items()}
    # Before any model is called, so that a wrong key costs nothing.
    examples = experiments.sync(client, texts, labels) if client else []
    store = open_store(settings)  # Keeps the daily count of model requests, which also protects the free limits.

    def run(model: str) -> Report:
        report = Report(model or ("stored decisions" if stored else "current setup"))
        graph = None
        if not stored:
            api = _LocalApi(json.loads(settings.policies_file.read_text()))
            graph = build_graph(_Scratch(), gateways[model], api)

        def answer(name: str) -> dict[str, Any] | None:
            if graph:
                return graph.invoke({"email": emails[name], "steps": []})
            found = store.get(email_key(emails[name]))
            return found if found and found["status"] != "processing" else None

        def score_into(target: Report, name: str, result: dict[str, Any]) -> None:
            score(target, name, texts[name], labels[name], result, prices["usdPerMillionTokens"])

        if client:

            def feedback(name: str, result: dict[str, Any]) -> list[dict[str, Any]]:
                single = Report(report.name)
                score_into(single, name, result)
                return _feedback(single)

            results, report.link = experiments.run(client, report.name, examples, answer, feedback)
        else:
            with tracing_context(enabled=False):
                results = {name: result for name in emails if (result := answer(name))}
        for name, result in results.items():
            score_into(report, name, result)
        if not stored:
            report.unanswered += [name for name in emails if name not in results]
        return report

    chosen = list(dict.fromkeys(models)) or [""]
    gateways = {} if stored else {model: _gateway(settings, model, store) for model in chosen}
    # Each model has its own rate limit, so they can run at the same time.
    with ThreadPoolExecutor(len(chosen)) as pool:
        reports = list(pool.map(run, chosen))
    if stored and not reports[0].outcomes.total:
        raise SystemExit("No stored sample decisions. Run `formflow eval` without --stored.")
    return render(reports, len(emails), per_day, prices["checked"])


def _text(email: dict[str, Any]) -> str:
    body = html_to_text(email["body"]["content"], email["body"]["contentType"])
    return f"{html_to_text(email['subject'], 'text')}\n{body}"


def _feedback(report: Report) -> list[dict[str, Any]]:
    """One email's scores for LangSmith, from 0 to 1. A score that does not apply is left out."""
    tallies = {
        "accuracy": report.accuracy,
        "groundedness": report.groundedness,
        "relevance": report.relevance,
        "right_outcome": report.outcomes,
    }
    comment = "; ".join(report.problems)
    scores = [{"key": k, "score": t.right / t.total, "comment": comment} for k, t in tallies.items() if t.total]
    if report.read and not report.unpriced:
        # The price of one email is too small to read, so show it for 1,000.
        scores.append({"key": "usd_per_1000_emails", "score": round(report.cost * 1000, 4)})
    return scores


def render(reports: list[Report], emails: int, per_day: int, checked: str) -> str:
    rows = [["Model", "Accuracy", "Groundedness", "Relevance", "Right outcome", f"Price at {per_day:,}/day", "Speed"]]
    for r in reports:
        price = "no price set" if r.unpriced else f"${r.cost / r.read * per_day * 30:,.0f}/month" if r.read else "-"
        speed = f"{sorted(r.latency)[len(r.latency) // 2] / 1000:.1f}s" if r.latency else "-"
        rows.append([r.name, *map(str, (r.accuracy, r.groundedness, r.relevance, r.outcomes)), price, speed])
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip() for row in rows]
    for r in reports:
        lines += ["", f"{r.name}:"] + [f"  {p}" for p in r.problems or ["no problems"]]
        if r.link:
            lines.append(f"  LangSmith: {r.link}")
        if r.unanswered:
            lines.append(f"  NOT SCORED, the model did not answer: {', '.join(r.unanswered)}")
        if r.unpriced:
            lines.append(f"  Add a price to data/prices.json for: {', '.join(sorted(r.unpriced))}")
    lines += ["", f"{emails} labelled emails. List prices checked {checked}. Speed is the middle value."]
    return "\n".join(lines)
