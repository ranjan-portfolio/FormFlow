from types import SimpleNamespace
from uuid import uuid4

import pytest
from langsmith.utils import LangSmithAuthError
from test_formflow import EMAILS, env  # noqa: F401 - used as a fixture

from formflow import evaluate as ev
from formflow import experiments
from formflow.config import Settings, SetupError


class FakeLangSmith:
    """Keeps the examples, and runs an experiment the way LangSmith's own client does."""

    def __init__(self):
        self.examples, self.exists, self.feedback, self.outputs = [], False, {}, {}
        self.updated = 0

    def has_dataset(self, dataset_name):
        return self.exists

    def create_dataset(self, name, description):
        self.exists = True

    def list_examples(self, dataset_name):
        return iter(self.examples)

    def create_example(self, inputs, outputs, dataset_name):
        self.examples.append(SimpleNamespace(id=uuid4(), inputs=inputs, outputs=outputs))

    def update_example(self, id, inputs, outputs):
        self.updated += 1
        next(e for e in self.examples if e.id == id).__dict__.update(inputs=inputs, outputs=outputs)

    def evaluate(self, target, data, evaluators, experiment_prefix, **options):
        self.prefix, self.options = experiment_prefix, options
        for example in data:
            name = example.inputs["name"]
            self.outputs[name] = target(example.inputs)
            self.feedback[name] = {r["key"]: r["score"] for r in evaluators[0](example.inputs)["results"]}
        return SimpleNamespace(url="https://langsmith.example/compare")

    def flush(self):
        pass


@pytest.fixture
def langsmith(env, monkeypatch):  # noqa: F811
    fake = FakeLangSmith()
    monkeypatch.setattr(experiments, "connect", lambda settings: fake)
    monkeypatch.setattr(ev, "open_store", lambda settings: env.store)
    return fake


def _run(**options):
    return ev.evaluate(Settings(_env_file=None), ["offline"], langsmith=True, **options)


def test_scores_reach_langsmith_and_match_the_terminal(langsmith):
    report = _run()
    assert "(22/23)" in report and "https://langsmith.example/compare" in report
    assert langsmith.feedback["01-claim"] == {
        "accuracy": 1, "groundedness": 1, "relevance": 1, "right_outcome": 1, "usd_per_1000_emails": 0,
    }  # fmt: skip
    assert langsmith.feedback["13-free-text-claim"]["accuracy"] == 0
    assert langsmith.feedback["09-injection"] == {"right_outcome": 1}  # Stopped before any model.
    assert langsmith.outputs["01-claim"]["extraction"]["policyNo"] == "LP100001"
    assert langsmith.options["disable_evaluator_tracing"] is True


def test_the_dataset_is_kept_up_to_date_without_copies(langsmith):
    _run()
    ids = [e.id for e in langsmith.examples]
    langsmith.examples[0].outputs = {"old": True}
    langsmith.examples.append(SimpleNamespace(id=uuid4(), inputs={"name": "added-by-hand"}, outputs={}))
    _run()
    assert [e.id for e in langsmith.examples][:-1] == ids and langsmith.updated == 1 and len(ids) == len(EMAILS)
    assert "added-by-hand" not in langsmith.feedback


def test_problems_are_explained_before_any_model_is_called(langsmith, monkeypatch):
    def refuse(dataset_name):
        raise LangSmithAuthError("403")

    langsmith.has_dataset = refuse
    monkeypatch.setattr(ev, "_gateway", lambda *_: pytest.fail("a model was prepared"))
    with pytest.raises(SetupError, match="LANGSMITH_ENDPOINT"):
        _run()
    with pytest.raises(SetupError, match="not both"):
        ev.evaluate(Settings(_env_file=None), [], stored=True, langsmith=True)


def test_a_key_is_needed():
    with pytest.raises(SetupError, match="LANGSMITH_API_KEY"):
        experiments.connect(Settings(_env_file=None))
