"""OpenTelemetry to Google Cloud for the course creator: Cloud Trace, Cloud Logging
and Cloud Monitoring, through the Telemetry API (telemetry.googleapis.com).

Agents: ADK's own --otel_to_cloud sets the tracer, logger and meter providers and
records an invoke_agent span per agent run, a generate_content span per Gemini
call (model, input and output tokens) and an execute_tool span per tool call.
This module adds what ADK leaves out off Agent Engine:

* httpx client and FastAPI server instrumentation, so every A2A call and the web
  app's call to the orchestrator carry a W3C traceparent header and the receiving
  service continues the same trace. One request is one trace across five services.
* A handler on the root logger, so Python log lines go to Cloud Logging carrying
  the trace and span id they were written under.
* GcpTelemetryPlugin: an execute_tool google_search span built from the Gemini
  response's grounding metadata. The built-in search runs inside the model call,
  so no tool callback sees it.

Web app: no ADK, so setup_providers() builds the same exporters itself.

service.version is "adk-<version>_genai-<version>", read from the installed
packages, so every span, log line and metric records which versions produced it.
"""

import json
import logging
import os
from importlib import metadata

from opentelemetry import _logs, trace


def _patch_get_logger() -> None:
    """opentelemetry-api 1.46 renamed get_logger's instrumenting_module_name and
    instrumenting_library_version to name and version. google-adk 2.16.1 calls it
    with the old names at import time (telemetry/tracing.py) and caps the api at
    1.45.2 for that reason. Accept both. Must run before ADK is imported."""
    import inspect

    original = _logs.get_logger
    if getattr(original, "_accepts_old_names", False):
        return
    if "instrumenting_module_name" in inspect.signature(original).parameters:
        return  # opentelemetry-api 1.45 or older: ADK's call already fits

    def get_logger(*args, instrumenting_module_name=None, instrumenting_library_version=None, **kwargs):
        if instrumenting_module_name is not None:
            kwargs.setdefault("name", instrumenting_module_name)
        if instrumenting_library_version is not None:
            kwargs.setdefault("version", instrumenting_library_version)
        return original(*args, **kwargs)

    get_logger._accepts_old_names = True
    _logs.get_logger = get_logger


_patch_get_logger()

# a2a-sdk traces its own event-queue plumbing: about 300 of a run's 500 spans, all
# inside the A2A request's server span. The httpx and FastAPI spans already show
# each A2A call. Set OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=true to see them.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")

try:  # The web app does not install ADK.
    from google.adk.plugins.base_plugin import BasePlugin
except ImportError:
    BasePlugin = object

MAX_ATTR = 4000  # characters kept of an attribute value
_CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"
_ENDPOINT = "https://telemetry.googleapis.com/v1/"
# Loggers whose records are the exporters' own traffic; sending them would feed
# the exporter its own output.
_QUIET = ("opentelemetry", "urllib3", "google.auth", "requests", "httpcore")


def _version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "none"


def release() -> str:
    """The installed google-adk and google-genai versions, read at start-up."""
    return f"adk-{_version('google-adk')}_genai-{_version('google-genai')}"


def configure(service: str) -> None:
    """Names the service before any provider is built. Call first."""
    os.environ.setdefault("OTEL_SERVICE_NAME", service)
    extra = f"service.version={release()}"
    current = os.environ.get("OTEL_RESOURCE_ATTRIBUTES")
    os.environ["OTEL_RESOURCE_ATTRIBUTES"] = f"{current},{extra}" if current else extra
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()


def setup_providers(service: str) -> None:
    """Tracer and logger providers exporting to the Telemetry API (web app only)."""
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.logs import set_logger_provider
    from opentelemetry.resourcedetector.gcp_resource_detector import (
        GoogleCloudResourceDetector,
    )
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.resources import OTELResourceDetector, Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    credentials, project = google.auth.default(scopes=[_CLOUD_PLATFORM])
    project = os.environ.get("GOOGLE_CLOUD_PROJECT") or project
    resource = (
        Resource.create({"gcp.project_id": project, "cloud.account.id": project})
        .merge(OTELResourceDetector().detect())
        .merge(GoogleCloudResourceDetector(raise_on_error=False).detect())
    )
    session = AuthorizedSession(credentials)
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(session=session, endpoint=_ENDPOINT + "traces"))
    )
    trace.set_tracer_provider(tracer_provider)
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(session=session, endpoint=_ENDPOINT + "logs"))
    )
    set_logger_provider(logger_provider)


class _NotExporterTraffic(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith(_QUIET)


def instrument_app(app) -> None:
    """FastAPI server spans, and Python logging to Cloud Logging. Call after the
    providers exist: for an agent, after ADK's get_fast_api_app returns."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.logging.handler import LoggingHandler

    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="/a2a/agent/.well-known/.*", exclude_spans=["receive", "send"]
    )
    handler = LoggingHandler(level=logging.INFO, logger_provider=_logs.get_logger_provider())
    handler.addFilter(_NotExporterTraffic())
    logging.getLogger().addHandler(handler)
    if logging.getLogger().level > logging.INFO:
        logging.getLogger().setLevel(logging.INFO)


def _json(value) -> str:
    return json.dumps(value, default=str)[:MAX_ATTR]


class GcpTelemetryPlugin(BasePlugin):
    """An execute_tool span for Gemini's built-in google_search."""

    def __init__(self, name: str = "gcp_telemetry"):
        super().__init__(name=name)
        self._tracer = trace.get_tracer(__name__)

    async def after_model_callback(self, *, callback_context, llm_response):
        grounding = llm_response.grounding_metadata
        if llm_response.partial or not grounding or not grounding.web_search_queries:
            return None
        sources = [
            {"title": chunk.web.title, "domain": chunk.web.domain}
            for chunk in grounding.grounding_chunks or []
            if chunk.web
        ]
        with self._tracer.start_as_current_span(
            "execute_tool google_search",
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.agent.name": callback_context.agent_name,
                "gen_ai.tool.name": "google_search",
                "gen_ai.tool.description": "Gemini built-in Google Search grounding, run inside the model call",
                "gen_ai.tool.call.arguments": _json({"queries": grounding.web_search_queries}),
                "gen_ai.tool.call.result": _json(sources),
            },
        ):
            logging.getLogger(__name__).info(
                "google_search: %d queries, %d sources", len(grounding.web_search_queries), len(sources)
            )
        return None
