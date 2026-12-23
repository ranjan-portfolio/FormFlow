import json

import pytest
from test_formflow import EMAILS, env  # noqa: F401 - used as a fixture

from formflow import evaluate as ev
from formflow.config import Settings, SetupError
from formflow.sanitize import html_to_text

LABELS = json.loads(Settings(_env_file=None).labels_file.read_text())
PRICES = {"p:m": {"input": 1.0, "output": 10.0}}
GOOD = {
    "requestType": "claim", "policyNo": "LP100001", "firstName": "Asha", "lastName": "Verma",
    "postcode": "SW1A1AA", "email": "Asha.Verma@example.com",
    "details": {
        "claimType": "Critical illness", "incidentDate": "2026-11-03",
        "description": "Diagnosed with a heart condition", "toFund": None,
    },
}  # fmt: skip


def _score(changes=None, details=None, calls=None, **result):
    answer = GOOD | (changes or {}) | {"details": GOOD["details"] | (details or {})}
    label, email = LABELS["01-claim"], EMAILS["01-claim"]
    calls = calls or [
        {"provider": "p", "model": "m", "ok": True, "latencyMs": 5, "inputTokens": 1000, "outputTokens": 200}
    ]
    state = (
        {k: label[k] for k in ("status", "confidence", "reasons")} | {"extraction": answer, "llmCalls": calls} | result
    )
    report = ev.Report("m")
    text = f"{email['subject']}\n{html_to_text(email['body']['content'], 'html')}"
    ev.score(report, "01-claim", text, label, state, PRICES)
    return report


def _tallies(report):
    return [(t.right, t.total) for t in (report.accuracy, report.groundedness, report.relevance)]


def test_a_good_answer_scores_full_marks():
    report = _score()
    assert _tallies(report) == [(7, 7), (8, 8), (3, 3)] and not report.problems
    assert report.cost == pytest.approx(0.003)


@pytest.mark.parametrize(
    ("changes", "details", "expected"),
    [
        ({"requestType": "cancellation"}, {}, [(6, 7), (8, 8), (3, 3)]),
        # A real postcode from nowhere: wrong and invented.
        ({"postcode": "M1 1AE"}, {}, [(6, 7), (7, 8), (3, 3)]),
        # Day and month swapped.
        ({}, {"incidentDate": "2026-03-11"}, [(6, 7), (7, 8), (3, 3)]),
        # In the email, but not what was asked for.
        ({}, {"description": "Critical illness"}, [(7, 7), (8, 8), (2, 3)]),
        # Invented on top of a correct answer.
        ({}, {"description": "Heart condition, stroke and lung cancer since childhood"}, [(7, 7), (7, 8), (3, 3)]),
        ({}, {"description": "Heart condition after 12 tests"}, [(7, 7), (7, 8), (3, 3)]),
        # A field of another request type.
        ({}, {"medicalReason": "heart condition"}, [(7, 7), (9, 9), (3, 4)]),
        ({}, {"description": None}, [(7, 7), (7, 7), (2, 3)]),
    ],
)
def test_each_kind_of_mistake_lowers_the_right_score(changes, details, expected):
    report = _score(changes, details)
    assert _tallies(report) == expected and report.problems


def test_an_unavailable_model_is_not_scored_but_bad_json_is():
    call = {"provider": "p", "model": "m", "ok": False}
    failed = {"extraction": None, "status": "triaged", "confidence": "low", "reasons": ["llm_unavailable"]}
    busy = _score(calls=[call | {"errorType": "RateLimitError"}], **failed)
    assert busy.unanswered == ["01-claim (RateLimitError)"] and not busy.outcomes.total and not busy.read
    bad = _score(calls=[call | {"errorType": "InvalidJson", "inputTokens": 1000, "outputTokens": 200}], **failed)
    assert _tallies(bad) == [(0, 7), (0, 0), (0, 3)] and bad.outcomes.total == 1 and bad.cost > 0


def test_a_model_without_a_price_is_reported():
    report = _score(calls=[{"provider": "x", "model": "y", "ok": True, "latencyMs": 1, "inputTokens": 5}])
    assert "no price set" in ev.render([report], 1, 3000, "today") and "x:y" in ev.render([report], 1, 3000, "today")


def test_dates_are_found_however_they_are_written():
    text = "On 9 October 2026, then 03/04/2026 and 2026-12-01, not 45/13/2026."
    assert ev._dates(text) == {"2026-10-09", "2026-04-03", "2026-12-01"}


def test_every_sample_is_fully_labelled():
    assert LABELS.keys() == EMAILS.keys()
    for name, label in LABELS.items():
        if name != "09-injection":  # Never reaches a model.
            assert label["fields"].keys() == {"requestType", *ev.IDENTITY} and "details" in label


def test_the_labels_agree_with_the_emails():
    """A mistake in a label would blame the model."""
    for name, label in LABELS.items():
        email = EMAILS[name]
        text = f"{email['subject']}\n{html_to_text(email['body']['content'], 'html')}"
        values = {k: v for k, v in label.get("fields", {}).items() if k != "requestType" and v} | label.get(
            "details", {}
        )
        for field, value in values.items():
            assert ev.is_grounded(field, value, text), (name, field)


def test_evaluating_leaves_nothing_behind(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ev, "open_store", lambda settings: env.store)
    settings = Settings(_env_file=None, llm_providers="offline")
    report = ev.evaluate(settings, ["offline"])
    assert "(22/23)" in report and "13-free-text-claim" in report
    assert env.store.counts()["total"] == 0
    with pytest.raises(SystemExit, match="No stored"):
        ev.evaluate(settings, [], stored=True)
    env.run("01-claim")
    assert "(1/1)" in ev.evaluate(settings, [], stored=True)


def test_setup_mistakes_are_explained(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ev, "open_store", lambda settings: env.store)
    for model, message in (("groq", "groq:NAME"), ("groq:x", "GROQ_API_KEY"), ("openai:x", "OPENAI_API_KEY"), ("nope:x", "Unknown")):
        with pytest.raises(SetupError, match=message):
            ev.evaluate(Settings(_env_file=None), [model])
