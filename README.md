# multi-agent-loop-gcp-otel

The ADK course creator from [multi-agent-loop](https://github.com/xbill9/multi-agent-loop), instrumented with OpenTelemetry and sent to Google Cloud: Cloud Trace, Cloud Logging and Cloud Monitoring. A sibling of [multi-agent-loop-sentry](https://github.com/xbill9/multi-agent-loop-sentry), which sends the same app's telemetry to Sentry.

A researcher, a judge and a content builder run as separate A2A services; an orchestrator loops research and judging up to three times, then builds a course. ADK 2.x, Gemini on Vertex AI, Cloud Run. google-adk 2.16.1, google-genai 3.9.0, opentelemetry-sdk 1.46.1.

Every request becomes one trace in Cloud Trace across all five services, with an `invoke_agent` span per agent run, a `generate_content` span per Gemini call (model, input and output tokens) and an `execute_tool` span per tool call. Python log lines from every service go to Cloud Logging carrying the trace and span id they were written under, and ADK's GenAI metrics (token counts, agent and model latency) go to Cloud Monitoring.

## How the telemetry works

| What | Where it comes from |
| --- | --- |
| Agent, model and tool spans, GenAI metrics, GenAI event logs | ADK's own `--otel_to_cloud`, exporting OTLP to the Telemetry API (`telemetry.googleapis.com`) |
| One trace across the A2A hops | `HTTPXClientInstrumentor` and `FastAPIInstrumentor` in [shared/gcp_telemetry.py](shared/gcp_telemetry.py): W3C `traceparent` on every A2A call and on the web app's call to the orchestrator |
| Python logs in Cloud Logging, linked to the trace | an OpenTelemetry `LoggingHandler` on the root logger, exported through ADK's log processor (log name `adk-otel`) |
| Gemini's built-in `google_search` | `GcpTelemetryPlugin`, an ADK plugin that builds an `execute_tool google_search` span from the response's grounding metadata |
| Web app | no ADK, so `setup_providers()` builds the same OTLP exporters itself |
| Versions | `service.version` is `adk-<version>_genai-<version>`, read from the installed packages at start-up |

[shared/adk_app.py](shared/adk_app.py) imports `gcp_telemetry` before ADK, and with `--otel_to_cloud` calls `configure()` before ADK builds its providers and `instrument_app()` after. The A2A endpoint's runner gets the plugin too.

Three settings that are not defaults:

- **opentelemetry 1.46.1 over ADK's cap.** google-adk 2.16.1 declares `opentelemetry-api<=1.45.2`, because 1.46 renamed `get_logger`'s keyword arguments and ADK calls it with the old ones at import time. `gcp_telemetry` patches `get_logger` to accept both, and each `pyproject.toml` lifts the cap with `[tool.uv] override-dependencies`.
- **a2a-sdk's own tracing is off** (`OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=false`). It traces its event queue: about 300 of a run's 500 spans. The httpx and FastAPI spans already show each A2A call. Set it to `true` to see them.
- **Message content is not captured**, the OpenTelemetry default. Set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=EVENT_ONLY` to put prompts and responses in the GenAI event logs.

## Experiment: what the content builder needs

`BUILDER_HISTORY=final` sends the content builder only the request, the last research and the last verdict instead of every round. Measured in [experiments/builder-history](experiments/builder-history/README.md): it halves the builder's input tokens on two-round runs and loses the first round's fundamentals, so the default stays `full`.

## Run it locally

Needs Python 3.11 or later, gcloud with application default credentials (`gcloud auth application-default login`), and Vertex AI and the Telemetry API (`telemetry.googleapis.com`) enabled in the project.

```bash
make install
make run          # five services in the background, UI on http://localhost:8000
make ask          # send TOPIC=Curling and print what streams back
make trace        # the newest run's trace from Cloud Trace: spans per service and operation, tokens
make down
```

Off Google Cloud the resource has no location, and Cloud Monitoring refuses points without one ("Unrecognized region or location"), so `run_local.sh` sets `cloud.region=us-central1`. On Cloud Run the resource detector supplies it.

## See it: demo, viewer and dashboard

```bash
make dashboard    # create or update the Cloud Monitoring dashboard "ADK course creator (OpenTelemetry)"
make demo         # send TOPIC=Curling, wait for its trace, print the waterfall, tokens per agent, its logs and links
make viewer       # http://localhost:8080: the same, in a browser
```

All three read the telemetry back from Google Cloud with application default credentials, and share one list of panels in [observe/gcp.py](observe/gcp.py), so the dashboard and the viewer chart the same PromQL queries.

- **Trace id up front.** `make demo` and the viewer send the request with a W3C `traceparent` carrying a fresh trace id. The web app's FastAPI instrumentation continues it, so the run's trace is known before it starts; then they poll Cloud Trace until every span has arrived.
- **Viewer** ([observe/server.py](observe/server.py)): type a topic and watch it stream, then the run's waterfall from Cloud Trace (click a span for its attributes, including the `builder.*` sizes, and its log lines), the log lines written under the trace from Cloud Logging, the metric panels from Cloud Monitoring with a table view, and the last three hours of runs, including runs started from the course creator's own UI. `APP_URL` or `--app` points it at a deployed web app.
- **Dashboard** ([observe/dashboard.py](observe/dashboard.py), JSON in [observe/dashboard.json](observe/dashboard.json)): Gemini input and output tokens per agent, agent runs, Gemini call latency p95, courses built, course run duration p50 and p95, and a logs panel on `adk-otel`.
- **Log lines** carry the bare trace id in `trace`. Cloud Logging returns empty pages for a trace filter with no time bound, so the query starts a minute before the trace.

## Deploy to Cloud Run

```bash
make deploy       # otel-researcher, otel-judge, otel-content-builder, otel-orchestrator, otel-course-creator
make url
```

The `otel-` prefix lets this deploy sit beside the original multi-agent-loop and Sentry services in the same project. `PREFIX=` changes it. Every service runs with `--no-cpu-throttling`, because the exporters send from background threads.

## Changes from multi-agent-loop-sentry

- `shared/gcp_telemetry.py` replaces `shared/sentry_tracing.py`.
- Agent Dockerfiles and `run.sh`: `--otel_to_cloud` in place of `--trace_to_cloud`.
- `app/main.py`: OTLP to the Telemetry API in place of `CloudTraceSpanExporter`.
- `scripts/last_trace.py`: reads the newest run back from the Cloud Trace API.
- `deploy.sh`: `otel-` prefix, no Sentry settings.

## License

Apache 2.0. The agents and web app come from Google's [Building a Multi-Agent System](https://codelabs.developers.google.com/codelabs/production-ready-ai-roadshow/1-building-a-multi-agent-system/building-a-multi-agent-system) codelab by way of [multi-agent-loop](https://github.com/xbill9/multi-agent-loop).
