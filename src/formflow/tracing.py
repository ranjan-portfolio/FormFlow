"""Tracing to Langfuse or LangSmith, with customer data masked before it leaves this machine.

Masking is an allow list: text is hidden unless its key is known to be safe, so a new
field is masked by default. Langfuse is used when its keys are set, otherwise LangSmith.
"""

import base64
import json
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from typing import Any
from uuid import UUID

from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from langsmith import Client, get_tracing_context, tracing_context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status

from .config import Settings, SetupError

SAFE_TEXT_KEYS = {
    "requestType", "status", "confidence", "reasons", "matchedBy", "step", "outcome", "provider",
    "model", "model_name", "model_provider", "errorType", "promptVersion", "emailKey", "finish_reason",
    "langgraph_node", "langgraph_step", "ls_provider", "ls_model_name", "ls_model_type", "ls_run_depth",
    "type", "service_tier",
}  # fmt: skip

# What Langfuse needs to draw a trace: names, types, times, models, tokens and cost. Never content.
_SAFE_ATTRIBUTES = {
    "langfuse.trace.name", "langfuse.environment", "langfuse.release", "langfuse.version",
    "langfuse.observation.type", "langfuse.observation.level", "langfuse.observation.model.name",
    "langfuse.observation.usage_details", "langfuse.observation.cost_details",
    "langfuse.observation.completion_start_time",
    "langfuse.internal.as_root", "langfuse.internal.is_app_root",
}  # fmt: skip
_langfuse: ContextVar[Langfuse | None] = ContextVar("langfuse", default=None)


def mask(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: mask(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(v, key) for v in value]
    if value is None or isinstance(value, (bool, int, float)) or key in SAFE_TEXT_KEYS:
        return value
    return "[masked]"


def _mask_attribute(key: str, value: Any) -> Any:
    if key in _SAFE_ATTRIBUTES:
        return value
    name = key.rpartition(".")[2]
    if not isinstance(value, str):
        return mask(value, name)
    try:
        return json.dumps(mask(json.loads(value), name))  # Langfuse stores content as JSON text.
    except ValueError:
        return mask(value, name)


class MaskingExporter(SpanExporter):
    """The last step before sending, so everything in a trace passes through it.

    Langfuse's own masking options skip a span's error text and events, and a provider's error
    can repeat customer data.
    """

    def __init__(self, exporter: SpanExporter):
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._exporter.export([self._masked(span) for span in spans])

    @staticmethod
    def _masked(span: ReadableSpan) -> ReadableSpan:
        return ReadableSpan(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes={k: _mask_attribute(k, v) for k, v in (span.attributes or {}).items()},
            kind=span.kind,
            status=Status(span.status.status_code),  # Without the error text. Events are left out too.
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)


def make_client(settings: Settings, **kwargs: Any) -> Client:
    return Client(
        api_url=settings.langsmith_endpoint,
        api_key=settings.langsmith_api_key.get_secret_value(),
        anonymizer=mask,
        **kwargs,
    )


def make_langfuse(settings: Settings) -> Langfuse | None:
    """None when Langfuse is not set up."""
    public = settings.langfuse_public_key.strip()
    secret = settings.langfuse_secret_key.get_secret_value().strip()
    if not public and not secret:
        return None
    if not public or not secret:
        raise SetupError("Langfuse needs both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in .env.")
    return _connect(public, secret, settings.langfuse_base_url.rstrip("/"), settings.app_env)


@cache  # The worker traces every 30 seconds, and each client keeps a background thread.
def _connect(public: str, secret: str, base_url: str, environment: str) -> Langfuse:
    exporter = OTLPSpanExporter(
        endpoint=f"{base_url}/api/public/otel/v1/traces",
        headers={
            "Authorization": "Basic " + base64.b64encode(f"{public}:{secret}".encode()).decode(),
            "x-langfuse-public-key": public,
            "x-langfuse-ingestion-version": "4",
        },
        timeout=5,
    )
    return Langfuse(
        public_key=public,
        secret_key=secret,
        base_url=base_url,
        environment=environment,
        mask=lambda *, data, **_: mask(data),
        span_exporter=MaskingExporter(exporter),
        tracer_provider=TracerProvider(),  # Our own, so other libraries' traces are never included.
    )


def start_trace(run_id: UUID) -> tuple[dict[str, str], list[Any]]:
    """Return (where to find this run's trace, callbacks that record it)."""
    if client := _langfuse.get():
        handler = CallbackHandler(
            public_key=client._resources.public_key, trace_context={"trace_id": run_id.hex}
        )
        return {"traceId": run_id.hex, "traceTool": "Langfuse"}, [handler]
    if get_tracing_context()["enabled"]:
        return {"traceId": str(run_id), "traceTool": "LangSmith"}, []
    return {}, []


@contextmanager
def tracing(settings: Settings, client: Client | None = None):
    """Trace with a masking client, or not at all. Never uses an unmasked default client."""
    if client is None and (langfuse := make_langfuse(settings)):
        token = _langfuse.set(langfuse)
        try:
            with tracing_context(enabled=False):
                yield
        finally:
            _langfuse.reset(token)
            langfuse.flush()
        return
    if client is None and not settings.langsmith_api_key.get_secret_value():
        with tracing_context(enabled=False):
            yield
        return
    client = client or make_client(settings)
    try:
        with tracing_context(enabled=True, client=client, project_name=settings.langsmith_project):
            yield
    finally:
        client.flush()
