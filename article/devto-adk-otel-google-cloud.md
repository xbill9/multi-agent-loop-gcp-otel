---
title: "OpenTelemetry for a Four-Agent ADK App: Cloud Trace, Logging, Monitoring and the Settings That Shape Them"
published: false
description: "A Google ADK researcher, judge, content builder and orchestrator talk over A2A, locally and on Cloud Run. One OpenTelemetry setup sends every span, log line and metric to Google Cloud, and five settings decide what arrives."
tags: adk, opentelemetry, googlecloud, observability
cover_image: https://raw.githubusercontent.com/xbill9/multi-agent-loop-gcp-otel/main/article/devto-cover.46220fcd.jpg
---

This article instruments a multi-agent system built with Google's Agent Development Kit (ADK) with OpenTelemetry and sends it to Google Cloud: Cloud Trace, Cloud Logging and Cloud Monitoring. Four agents research a topic, judge the research and write a course, each one its own service, and every request becomes one trace across all of them.

https://github.com/xbill9/multi-agent-loop-gcp-otel

**ADK exports its own agent, model and tool spans, its GenAI metrics and its log lines with one flag, `--otel_to_cloud`. Two OpenTelemetry instrumentations join the services into one trace, and five settings decide what reaches Google Cloud.** On Cloud Run the default sampler left the orchestrator with 1 span in two of three runs; with `OTEL_TRACES_SAMPLER=always_on` it recorded 12 to 17 in every run. a2a-sdk's own tracing turns a 33-span run into 237 spans. Capturing message content makes the GenAI log entries 8.35 times larger. Without `cloud.region` every local metric export fails with `400 Bad Request`. Three ways to see the result come with the repo: a Cloud Monitoring dashboard, `make demo` in the terminal, and a local viewer in the browser.

---

#### What Is Being Traced?

The app is the course creator from Google's Production-Ready AI Roadshow codelab, updated for ADK 2.x: type a topic, get a structured course.

| Service | Built with | Role |
| :--- | :--- | :--- |
| Researcher | ADK `Agent` with `google_search` | Gathers information on the topic |
| Judge | ADK `Agent` with `output_schema` | Returns `pass` or `fail` and feedback |
| Content builder | ADK `Agent` | Writes the course from the research |
| Orchestrator | `SequentialAgent`, `LoopAgent`, `RemoteA2aAgent` | Loops researcher and judge up to three times, then calls the content builder |
| Course creator | FastAPI web app | Streams progress and shows the course |

Every agent runs `gemini-3-flash-preview` on Vertex AI. The orchestrator reaches the other three over A2A, so one course crosses five services. The same app with Sentry in place of Google Cloud is in [Tracing a Four-Agent ADK Course Creator Across Cloud Run With Sentry](https://dev.to/xbill/tracing-a-four-agent-adk-course-creator-across-cloud-run-with-sentry-k3j).

---

#### At This Point You Should Have…

- Python 3.11 or later, and `gcloud` with application default credentials (`gcloud auth application-default login`)
- A Google Cloud project with Vertex AI and the Telemetry API (`telemetry.googleapis.com`) enabled
- The repository cloned and `make install` run

Every run below used google-adk 2.16.1, google-genai 3.9.0, a2a-sdk 1.3.1 and opentelemetry-sdk 1.46.1.

---

#### Step 1 — Turn On ADK's Export With `--otel_to_cloud`

Each agent starts with ADK's API server and one flag:

```bash
python3 adk_app.py --port 8001 --otel_to_cloud --a2a .
```

With it, ADK builds an OpenTelemetry tracer, logger and meter, and exports all three over OTLP to the Telemetry API. That gives, per service:

- an `invoke_agent` span for every agent run and an `invoke_workflow` span for every pipeline
- a `generate_content` span for every Gemini call, with the model and the input and output tokens
- an `execute_tool` span for every tool call
- 14 GenAI metrics in Cloud Monitoring, among them token usage, Gemini call latency and agent run duration
- one `gen_ai.client.inference.operation.details` log entry per Gemini call

ADK records the Gemini spans itself. Its start-up log says so on google-genai 3.9.0:

```plaintext
Skipping GoogleGenAiSdkInstrumentor (This instrumentation only instruments "google-genai>=1.32.0,<3", but currently installed version ("google-genai 3.9.0") falls outside of that range, so nothing can be instrumented.); ADK records telemetry spans itself.
```

google-adk 2.16.1 declares `opentelemetry-api>=1.39,<=1.45.2`, because 1.46 renamed `get_logger`'s keyword arguments and ADK calls it with the old ones. `shared/gcp_telemetry.py` patches `get_logger` to accept both, and every `pyproject.toml` lifts the cap with `[tool.uv] override-dependencies`, so the services run opentelemetry 1.46.1.

---

#### Step 2 — One Trace Across Five Services

ADK's spans stop at the service boundary. Two instrumentations carry the trace across it: httpx puts a W3C `traceparent` header on every outgoing call, A2A included, and FastAPI reads it on the way in:

```python
def configure(service: str) -> None:
    """Names the service before any provider is built. Call first."""
    os.environ.setdefault("OTEL_SERVICE_NAME", service)
    extra = f"service.version={release()}"
    current = os.environ.get("OTEL_RESOURCE_ATTRIBUTES")
    os.environ["OTEL_RESOURCE_ATTRIBUTES"] = f"{current},{extra}" if current else extra
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()
```

`service.version` is `adk-2.16.1_genai-3.9.0`, read from the installed packages at start-up, so every span and log line says which versions produced it. The web app has no ADK, so `setup_providers()` builds the same OTLP exporters for it.

Gemini's built-in `google_search` runs inside the model call on Google's side, and no tool callback fires for it. `GcpTelemetryPlugin`, an ADK plugin, reads the queries Gemini returns in `grounding_metadata` and records an `execute_tool google_search` span, with a log line such as `google_search: 4 queries, 18 sources`.

---

#### Step 3 — Logs Linked to the Trace

An OpenTelemetry `LoggingHandler` on the root logger sends every Python log line through ADK's log exporter, carrying the trace id and span id it was written under. One course on Cloud Run wrote 32 lines under its trace, from four log names:

| Log name | Lines | Written by |
| :--- | :---: | :--- |
| `adk-otel` | 19 | The four agent services' Python logging |
| `run.googleapis.com/requests` | 7 | Cloud Run's front end, one per request |
| `otlp` | 3 | The web app's Python logging |
| `gen_ai.client.inference.operation.details` | 3 | ADK, one per Gemini call |

The `trace` field holds the bare trace id on the OpenTelemetry lines and `projects/<project>/traces/<id>` on Cloud Run's request lines, so the query matches both forms: 25 lines carry the first and 7 the second. With no time bound, `entries.list` answered five pages in a row with no entries and another page token, so the repo's reader starts the search a minute before the trace.

---

#### Step 4 — Run It Locally and Read the Trace Back

```bash
make run          # five services in the background, UI on http://localhost:8000
make demo TOPIC=Curling
```

`make demo` sends the topic with a `traceparent` carrying a fresh trace id. The web app's FastAPI instrumentation continues it, so the trace id is known before the run starts. When the course comes back, the script polls Cloud Trace until the span count stops changing, then prints the waterfall, the tokens per agent, the log lines and the console links:

```plaintext
42 spans over 58.4 s, 5 Gemini calls, 2 research round(s)
spans per service: content_builder 4, judge 8, orchestrator 17, researcher 10, web 3
Gemini tokens      input  output
  researcher         1411    3356
  judge              3913    2060
  content_builder    2784    1820
  total              8108    7236
```

That run needed two research rounds. A one-round run of the same topic came to 33 spans over 49.1 s.

---

#### Step 5 — Deploy to Cloud Run

```bash
make deploy       # otel-researcher, otel-judge, otel-content-builder, otel-orchestrator, otel-course-creator
```

Every service runs with `--no-cpu-throttling`, because the exporters send from background threads, and with `OTEL_TRACES_SAMPLER=always_on`, because of what the next table shows.

The same three topics ran on Cloud Run twice, first with the OpenTelemetry default sampler and then with `always_on`:

| Topic | Research rounds | Orchestrator spans, default sampler | Research rounds | Orchestrator spans, `always_on` |
| :--- | :---: | :---: | :---: | :---: |
| Curling | 1 | 15 | 1 | 16 |
| Sourdough bread | 2 | 1 | 2 | 17 |
| Beekeeping for beginners | 2 | 1 | 1 | 12 |

Cloud Run's front end traces at most one request every 10 seconds per instance and passes its decision on in `traceparent` ([Cloud Run tracing](https://docs.cloud.google.com/run/docs/trace)). The default sampler, `parentbased_always_on`, follows the parent's decision. The front end's own spans show it. In the Curling run the front end traced the orchestrator's `/run_sse` request, and the orchestrator recorded 15 spans. In the other two it traced the session request and left `/run_sse` out, and the orchestrator recorded only its session span. The researcher, judge and content builder kept their spans in all three, each behind its own front end. `always_on` records every span whatever the header says.

---

#### Step 6 — Use the Deployed App

A course built from the deployed page in Chrome ("Knife sharpening basics") is one trace of 34 spans over 43.1 s, with 3 Gemini calls, 3,850 input tokens and 5,395 output tokens. The spans come from six sources: the five services and Cloud Run's front end, whose request spans have no service name and carry `/component: AppServer`.

![The viewer showing the knife-sharpening trace from Cloud Run: 43.1 s, 3 Gemini calls, 3,850 input and 5,395 output tokens, and the waterfall across the orchestrator, researcher, judge and content builder](https://raw.githubusercontent.com/xbill9/multi-agent-loop-gcp-otel/main/docs/img/viewer-trace-cloudrun.jpg)

---

#### The Options for Seeing It

**Cloud Trace explorer.** Every trace, its waterfall and each span's attributes. `make demo` and the viewer print a direct link per trace.

**Cloud Logging.** The query `trace="<id>"` gives every line a run wrote, across services and log names.

**A Cloud Monitoring dashboard.** `make dashboard` creates or updates "ADK course creator (OpenTelemetry)" through the Monitoring API: Gemini input and output tokens per agent, agent runs, Gemini call latency at the 95th percentile, courses built, course duration at the median and the 95th percentile, and a logs panel on `adk-otel`. Each chart is a PromQL query, and the JSON is in `observe/dashboard.json`.

**`make trace` and `make demo`.** The newest run, or a new one, read back from the Cloud Trace API and printed in the terminal.

**A local viewer.** `make viewer` serves a page on `localhost:8080` that runs a topic, then shows its waterfall, its log lines and the metric charts, read from the same three APIs with the same PromQL as the dashboard. Clicking a span shows its attributes and highlights its log lines. `--app` points it at the deployed web app.

![The viewer's log table for the Cloud Run trace: each line's service, span id, log name and message](https://raw.githubusercontent.com/xbill9/multi-agent-loop-gcp-otel/main/docs/img/viewer-logs-cloudrun.jpg)

![The viewer's metric charts from Cloud Monitoring: tokens per agent, agent runs, Gemini latency, courses built and course duration](https://raw.githubusercontent.com/xbill9/multi-agent-loop-gcp-otel/main/docs/img/viewer-metrics.jpg)

---

#### The Five Settings

**1. `OTEL_TRACES_SAMPLER=always_on` on Cloud Run.** Step 5 has the measurement: 1 orchestrator span with the default sampler in two runs of three, 12 to 17 with `always_on`. Every recorded span is billed by Cloud Trace, so a busy service may want a ratio sampler instead.

**2. a2a-sdk's own tracing, off.** a2a-sdk 1.3.1 traces its event queue. With `OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=true`, a one-round local run had 237 spans, against 33 with it off:

```plaintext
237 spans over 38.0 s, 3 Gemini calls, 1 research round(s)
spans per service: content_builder 64, judge 64, orchestrator 40, researcher 65, web 4
```

The extra spans are calls such as `EventQueueSource.enqueue_event` and `_deliver_to_sink`, 14 of each per agent service. The httpx and FastAPI spans already show each A2A call, so `gcp_telemetry` sets the variable to `false` unless it is set.

**3. Message content, off.** By default the `gen_ai.client.inference.operation.details` entries carry tokens, finish reasons and the agent name. `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=EVENT_ONLY` adds the prompts, the replies and the system instructions as entry labels:

| Setting | Entries | Bytes as JSON | Characters in `gen_ai.*` labels |
| :--- | :---: | :---: | :---: |
| default | 5 | 7,832 | 482 |
| `EVENT_ONLY` | 5 | 65,411 | 55,441 |

Both runs made 5 Gemini calls. The prompts and replies then sit in Cloud Logging with the rest of the project's logs.

**4. `cloud.region` when running off Google Cloud.** `run_local.sh` sets `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=local,cloud.region=us-central1`. With the region left out, every metric export from all four agent services failed:

```plaintext
ERROR - http.py:221 - Failed to export metrics batch code: 400, reason: Bad Request
```

Traces and logs still arrived. On Cloud Run the resource detector supplies the region.

**5. `--no-cpu-throttling` on Cloud Run.** Under request-based billing the CPU is cut back once the response is sent, and the exporters' background threads wait for the next request. The flag keeps the CPU allocated, and the instance is billed for it ([Cloud Run billing settings](https://docs.cloud.google.com/run/docs/configuring/billing-settings)). How many spans this app loses without it is untested here.

---

#### A Custom Attribute: What the Content Builder Reads

ADK sends a remote agent the session history up to that agent's last reply. The content builder runs once, at the end, so it reads every research round and every verdict. The orchestrator measures that message and puts its size on its own `invoke_agent content_builder` span:

```python
span = trace.get_current_span()
span.set_attributes(sizes)
```

On Cloud Run, the span for one course reads:

```plaintext
Sourdough bread  builder.history=full builder.research_rounds=2
                 builder.full.parts=9 builder.full.chars=11442
                 builder.final.parts=5 builder.final.chars=5514
```

That Sourdough run on Cloud Run had two research rounds, and the content builder read 11,442 characters, 2,864 input tokens, where the last round alone comes to 5,514 characters. With `BUILDER_HISTORY=final` it gets only the request, the last research and the last verdict, and two-round input fell to 1,586 to 1,803 tokens in eight live runs. A blind comparison by `gemini-3.1-pro-preview`, shown every research round, preferred the full-history course in 66 of 66 verdicts: the second round adds to the first, and the trimmed course loses the first round's basics. The experiment, its data and its script are in `experiments/builder-history/`.

---

🔎 Tip: the metric's `job` label is the service name, so it reads `researcher` locally and `otel-researcher` or `otel-content-builder` on Cloud Run. The dashboard's queries match both with `job=~"(otel-)?(researcher|judge|content[-_]builder)"` and fold them into one `agent` label with `label_replace`, so each agent is one line wherever it ran.

---

#### Compare and Contrast: Five Ways to See One Run

| | Waterfall | Log lines | Metrics over time | Starts a run | Needs |
| :--- | :---: | :---: | :---: | :---: | :--- |
| Cloud Trace explorer | 🥇 best | linked | ❌ no | ❌ no | Console access |
| Logs Explorer | ❌ no | 🥇 every log name | ❌ no | ❌ no | Console access |
| Monitoring dashboard | ❌ no | `adk-otel` panel | 🥇 best | ❌ no | `make dashboard` once |
| `make demo` | text | 🥈 good | ❌ no | 🥇 yes | A terminal |
| `make viewer` | 🥈 good | 🥈 per span | 🥈 same queries | 🥇 yes | `localhost:8080` |

---

#### So, Which One?

For a live demo, `make viewer`: one page runs the topic and then shows the trace, its log lines and the metrics, with no console sign-in. For day-to-day work the Cloud Trace explorer and Logs Explorer hold everything and keep it; the dashboard covers token use and latency over hours and days. `make demo` is the quickest check after a deploy.

---

#### Summary

The goal of this article was to send a four-agent ADK app's traces, logs and metrics to Google Cloud with OpenTelemetry and show the ways to read them. The key to the solution was ADK's `--otel_to_cloud` export, joined across services by the httpx and FastAPI instrumentations. The results were:

- 🟢 One Cloud Trace trace per course across five services, with every Gemini call's model and tokens, and `service.version` naming the package versions
- 🟢 Every Python log line in Cloud Logging under its trace and span id; one Cloud Run course wrote 32 lines from four log names
- 🟢 14 GenAI metrics in Cloud Monitoring, charted by one dashboard and a local viewer from the same PromQL
- ⚠️ On Cloud Run the default sampler dropped the orchestrator's spans in two runs of three; `OTEL_TRACES_SAMPLER=always_on` fixed it
- ⚠️ a2a-sdk's own tracing turns 33 spans into 237; it stays off
- ⚠️ Capturing message content makes the GenAI log entries 8.35 times larger and puts prompts in the project's logs
- ❌ Off Google Cloud, metrics need `cloud.region`, or every export fails with `400 Bad Request`

The runs used one Google Cloud project in `us-central1`, five Cloud Run services and one workstation, with `gemini-3-flash-preview` on Vertex AI, google-adk 2.16.1, google-genai 3.9.0, a2a-sdk 1.3.1 and opentelemetry-sdk 1.46.1. The Cloud Run images run Python 3.12 and the workstation Python 3.14.7. Each setting was compared on single runs of one topic, and the number of research rounds varies from run to run, so span counts are compared between runs with the same number of rounds. The dashboard was created and its queries checked through the Monitoring API; its charts were not opened in the console for this article. Every figure is in `article/evidence/`.

The strategy for sending a multi-agent ADK app's telemetry to Google Cloud with OpenTelemetry was validated with an incremental step by step approach.

---

#### References

- Repository: https://github.com/xbill9/multi-agent-loop-gcp-otel
- The same app with Sentry: https://github.com/xbill9/multi-agent-loop-sentry
- ADK 2.x version of the codelab this builds on: https://github.com/xbill9/multi-agent-loop
- Original codelab: https://codelabs.developers.google.com/codelabs/production-ready-ai-roadshow/1-building-a-multi-agent-system/building-a-multi-agent-system
- Cloud Run tracing and its sampling rate: https://docs.cloud.google.com/run/docs/trace
- Cloud Trace sampling: https://docs.cloud.google.com/trace/docs/trace-sampling
- Cloud Run billing settings and CPU allocation: https://docs.cloud.google.com/run/docs/configuring/billing-settings
- PromQL variables in Cloud Monitoring dashboards: https://docs.cloud.google.com/monitoring/dashboards/filter-permanent
- OpenTelemetry SDK environment variables: https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/
- Agent Development Kit: https://github.com/google/adk-python
