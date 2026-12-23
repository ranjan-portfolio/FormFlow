"""Saves an evaluation in LangSmith: the labelled samples as a dataset, and one experiment per model.

Unlike traces of real emails, nothing is masked here, because masked answers cannot be compared.
So `data/inbox` must only ever hold made-up emails.
"""

from collections.abc import Callable
from typing import Any

from langsmith import Client
from langsmith.schemas import Example
from langsmith.utils import LangSmithError

from .config import Settings, SetupError
from .gateway import PROMPT_VERSION

DATASET = "formflow-samples"


def connect(settings: Settings) -> Client:
    if not (key := settings.langsmith_api_key.get_secret_value()):
        raise SetupError("Add LANGSMITH_API_KEY to .env first.")
    return Client(api_url=settings.langsmith_endpoint, api_key=key)


def sync(client: Client, texts: dict[str, str], labels: dict[str, dict[str, Any]]) -> list[Example]:
    """Create the dataset, or bring it up to date with the samples. Nothing in LangSmith is deleted."""
    try:
        if not client.has_dataset(dataset_name=DATASET):
            client.create_dataset(DATASET, description="FormFlow's made-up emails, with the expected results.")
        found = {(e.inputs or {}).get("name"): e for e in client.list_examples(dataset_name=DATASET)}
        for name, text in texts.items():
            inputs, outputs = {"name": name, "email": text}, labels[name]
            if name not in found:
                client.create_example(inputs=inputs, outputs=outputs, dataset_name=DATASET)
            elif (found[name].inputs, found[name].outputs) != (inputs, outputs):
                client.update_example(found[name].id, inputs=inputs, outputs=outputs)
        examples = [e for e in client.list_examples(dataset_name=DATASET) if e.inputs.get("name") in texts]
    except LangSmithError as exc:
        raise SetupError(
            f"LangSmith refused the request ({type(exc).__name__}). Check LANGSMITH_API_KEY and "
            "LANGSMITH_ENDPOINT in .env. The key must be allowed to create datasets."
        ) from exc
    return sorted(examples, key=lambda e: e.inputs["name"])


def run(
    client: Client,
    model: str,
    examples: list[Example],
    answer: Callable[[str], dict[str, Any] | None],
    feedback: Callable[[str, dict[str, Any]], list[dict[str, Any]]],
) -> tuple[dict[str, dict[str, Any]], str]:
    """Return (results by sample name, link). LangSmith records each step while `answer` runs."""
    results: dict[str, dict[str, Any]] = {}

    def target(inputs: dict[str, Any]) -> dict[str, Any]:
        name = inputs["name"]
        results[name] = result = answer(name) or {}
        return {k: result.get(k) for k in ("status", "confidence", "reasons", "extraction")}

    def scores(inputs: dict[str, Any]) -> dict[str, Any]:
        result = results.get(inputs["name"])
        return {"results": feedback(inputs["name"], result) if result else []}

    experiment = client.evaluate(
        target,
        data=examples,
        evaluators=[scores],
        experiment_prefix=model.replace("/", "-").replace(":", "-").replace(" ", "-"),
        metadata={"model": model, "promptVersion": PROMPT_VERSION},
        max_concurrency=0,  # One at a time, to stay inside the free limits.
        disable_evaluator_tracing=True,  # The scores are saved without using up more traces.
    )
    client.flush()
    return {name: result for name, result in results.items() if result}, experiment.url or ""
