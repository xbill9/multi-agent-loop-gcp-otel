"""Read the course creator's telemetry back from Google Cloud.

Shared by the Cloud Monitoring dashboard (observe/dashboard.py), `make demo`
(observe/demo.py) and the local viewer (observe/server.py), so all three show
the same panels from the same queries.

* traces:  Cloud Trace API v1
* logs:    Cloud Logging entries.list, filtered on the trace id each line carries
* metrics: Cloud Monitoring's PromQL API over ADK's GenAI metrics

Application default credentials; project from GOOGLE_CLOUD_PROJECT, else the
credentials' default.
"""

import collections
import datetime as dt
import json
import os
import secrets
import time
import urllib.parse

import google.auth
import httpx
from google.auth.transport.requests import AuthorizedSession

TRACE_API = "https://cloudtrace.googleapis.com/v1/projects/{project}/traces"
LOG_API = "https://logging.googleapis.com/v2/entries:list"
PROM_API = "https://monitoring.googleapis.com/v1/projects/{project}/location/global/prometheus/api/v1"
DASHBOARD_NAME = "ADK course creator (OpenTelemetry)"
# The web app's own span, and on Cloud Run the front end's span above it.
ROOT_SPANS = ("POST /api/chat_stream", "/api/chat_stream")

# Fixed order: a service keeps its colour on every panel and in the waterfall.
SERVICES = ["researcher", "judge", "content_builder", "orchestrator", "web", "cloud_run"]
AGENTS = SERVICES[:3]

# The metric's `job` label is the service name: `researcher` locally, `otel-researcher`
# and `otel-content-builder` on Cloud Run. Match both, and fold them into one `agent`
# label so each agent is one series wherever it ran.
_AGENT_JOBS = 'job=~"(otel-)?(researcher|judge|content[-_]builder)"'
_ORCHESTRATOR = 'job=~"(otel-)?orchestrator"'


def _by_agent(expr, extra=""):
    """sum by (agent[, extra]) of a `sum by (job[, extra])` expression."""
    named = ('label_replace(label_replace(%s, "agent", "content_builder", "job", "(otel-)?content.builder"), '
             '"agent", "$2", "job", "(otel-)?(researcher|judge)")' % expr)
    return f"sum by (agent{extra})({named})"


# One list of panels. {w} is the window each point covers: ${__interval} on the
# Cloud Monitoring dashboard, the step in seconds in the local viewer.
PANELS = [
    {
        "id": "input_tokens",
        "title": "Gemini input tokens per agent",
        "unit": "tokens",
        "query": _by_agent('sum by (job)(increase({"gen_ai.client.token.usage_sum","gen_ai.token.type"="input",%s}[{w}]))' % _AGENT_JOBS),
        "series": "agent",
    },
    {
        "id": "output_tokens",
        "title": "Gemini output tokens per agent",
        "unit": "tokens",
        "query": _by_agent('sum by (job)(increase({"gen_ai.client.token.usage_sum","gen_ai.token.type"="output",%s}[{w}]))' % _AGENT_JOBS),
        "series": "agent",
    },
    {
        "id": "agent_runs",
        "title": "Agent runs",
        "unit": "runs",
        "query": _by_agent('sum by (job)(increase({"gen_ai.invoke_agent.duration_count",%s}[{w}]))' % _AGENT_JOBS),
        "series": "agent",
    },
    {
        "id": "gemini_latency",
        "title": "Gemini call latency, p95",
        "unit": "s",
        "query": "histogram_quantile(0.95, %s)" % _by_agent(
            'sum by (job, le)(rate({"gen_ai.client.operation.duration_bucket",%s}[{w}]))' % _AGENT_JOBS, ", le"),
        "series": "agent",
    },
    {
        "id": "course_runs",
        "title": "Courses built",
        "unit": "runs",
        "query": 'sum by ("gen_ai.agent.name")(increase({"gen_ai.invoke_agent.duration_count",%s,"gen_ai.agent.name"="course_creation_pipeline"}[{w}]))' % _ORCHESTRATOR,
        "series": "gen_ai.agent.name",
    },
    {
        "id": "course_latency",
        "title": "Course run duration (orchestrator), p50 and p95",
        "unit": "s",
        "queries": [
            ("p50", 'histogram_quantile(0.5, sum by (le)(rate({"gen_ai.invoke_workflow.duration_bucket",%s}[{w}])))' % _ORCHESTRATOR),
            ("p95", 'histogram_quantile(0.95, sum by (le)(rate({"gen_ai.invoke_workflow.duration_bucket",%s}[{w}])))' % _ORCHESTRATOR),
        ],
    },
]


def panel_queries(panel, window):
    """[(fixed series name or None, query)] with the window filled in."""
    pairs = panel.get("queries") or [(None, panel["query"])]
    return [(name, q.replace("{w}", window)) for name, q in pairs]


class Cloud:
    def __init__(self, project=None):
        credentials, default_project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        self.session = AuthorizedSession(credentials)
        self.project = project or os.environ.get("GOOGLE_CLOUD_PROJECT") or default_project
        self.session.headers["x-goog-user-project"] = self.project

    # --- links -------------------------------------------------------------

    def trace_url(self, trace_id):
        return f"https://console.cloud.google.com/traces/explorer;traceId={trace_id}?project={self.project}"

    def logs_url(self, trace_id):
        query = urllib.parse.quote(f'trace="{trace_id}"', safe="")
        return f"https://console.cloud.google.com/logs/query;query={query}?project={self.project}"

    def dashboard_url(self):
        dash = self.find_dashboard()
        if not dash:
            return None
        return f"https://console.cloud.google.com/monitoring/dashboards/builder/{dash['name'].split('/')[-1]}?project={self.project}"

    # --- traces ------------------------------------------------------------

    def recent_traces(self, minutes=180):
        start = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)).isoformat()
        params = {"startTime": start, "view": "ROOTSPAN", "pageSize": 1000}
        out = []
        while True:
            r = self.session.get(TRACE_API.format(project=self.project), params=params)
            r.raise_for_status()
            body = r.json()
            for t in body.get("traces", []):
                roots = [s for s in t["spans"] if s["name"] in ROOT_SPANS]
                if roots:
                    s = min(roots, key=lambda r: r["startTime"])
                    out.append({"trace_id": t["traceId"], "start": s["startTime"], "seconds": _seconds(s)})
            if not body.get("nextPageToken"):
                break
            params["pageToken"] = body["nextPageToken"]
        return sorted(out, key=lambda t: t["start"], reverse=True)

    def trace_spans(self, trace_id):
        r = self.session.get(f"{TRACE_API.format(project=self.project)}/{trace_id}")
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return r.json().get("spans", [])

    def wait_for_trace(self, trace_id, timeout=180, settle=2, every=5, on_poll=None):
        """Poll until the span count stops changing for `settle` polls in a row
        and the content builder's Gemini call has arrived (spans export in batches)."""
        last, steady, spans = -1, 0, []
        deadline = time.time() + timeout
        while time.time() < deadline:
            spans = self.trace_spans(trace_id)
            done = any(_label(s, "gen_ai.operation.name") == "generate_content" and service(s) == "content_builder" for s in spans)
            steady = steady + 1 if len(spans) == last and done else 0
            if on_poll:
                on_poll(len(spans))
            if steady >= settle:
                break
            last = len(spans)
            time.sleep(every)
        return spans

    # --- logs --------------------------------------------------------------

    def trace_logs(self, trace_id, since=None, limit=1000):
        """Log lines written under one trace. Without a time bound Cloud Logging
        answers with empty pages, so the search starts a minute before the
        trace (or `since`) and follows page tokens."""
        if since is None:
            spans = self.trace_spans(trace_id)
            since = min((_ts(s["startTime"]) for s in spans), default=dt.datetime.now(dt.UTC) - dt.timedelta(hours=3))
        start = (since - dt.timedelta(minutes=1)).isoformat()
        body = {
            "resourceNames": [f"projects/{self.project}"],
            "filter": f'timestamp>="{start}" AND (trace="{trace_id}" OR trace="projects/{self.project}/traces/{trace_id}")',
            "orderBy": "timestamp asc",
            "pageSize": limit,
        }
        entries = []
        for _ in range(20):
            r = self.session.post(LOG_API, json=body)
            r.raise_for_status()
            page = r.json()
            entries += page.get("entries", [])
            if not page.get("nextPageToken") or len(entries) >= limit:
                break
            body["pageToken"] = page["nextPageToken"]
        out = []
        for e in entries:
            http = e.get("httpRequest")
            if http:  # Cloud Run's request log: one line per request its front end served
                text = (f'{http.get("requestMethod", "")} {http.get("requestUrl", "")} '
                        f'{http.get("status", "")} {http.get("latency", "")}').strip()
            else:
                text = e.get("textPayload") or json.dumps(e.get("jsonPayload") or {})
            out.append({
                "time": e.get("timestamp"),
                "severity": e.get("severity", "DEFAULT"),
                "service": service_name(e.get("resource", {}).get("labels", {}).get("job")
                                        or e.get("resource", {}).get("labels", {}).get("service_name")
                                        or e.get("otel", {}).get("resource", {}).get("attributes", {}).get("service.name", "?")),
                "span_id": e.get("spanId"),
                "log": urllib.parse.unquote(e.get("logName", "").split("/")[-1]),
                "text": text,
            })
        return out

    # --- metrics -----------------------------------------------------------

    def query_range(self, query, start, end, step):
        r = self.session.post(
            PROM_API.format(project=self.project) + "/query_range",
            data={"query": query, "start": start, "end": end, "step": step},
        )
        r.raise_for_status()
        body = r.json()
        if body.get("status") != "success":
            raise RuntimeError(body.get("error"))
        return body["data"]["result"]

    def panels(self, hours=6, points=72):
        end = int(time.time())
        start = end - hours * 3600
        step = max(60, (end - start) // points)
        out = []
        for panel in PANELS:
            series = []
            for name, q in panel_queries(panel, f"{step}s"):
                for row in self.query_range(q, start, end, step):
                    label = name or row["metric"].get(panel["series"], "?")
                    pts = [[int(t), float(v)] for t, v in row["values"] if v not in ("NaN", "+Inf", "-Inf")]
                    series.append({"name": label, "points": pts})
            order = {n: i for i, n in enumerate(SERVICES + ["p50", "p95"])}
            series.sort(key=lambda s: order.get(s["name"], 99))
            out.append({"id": panel["id"], "title": panel["title"], "unit": panel["unit"], "step": step, "series": series})
        return {"start": start, "end": end, "step": step, "panels": out}

    # --- dashboard ---------------------------------------------------------

    def find_dashboard(self):
        url = f"https://monitoring.googleapis.com/v1/projects/{self.project}/dashboards"
        params = {"pageSize": 1000}
        while True:
            r = self.session.get(url, params=params)
            r.raise_for_status()
            body = r.json()
            for d in body.get("dashboards", []):
                if d.get("displayName") == DASHBOARD_NAME:
                    return d
            if not body.get("nextPageToken"):
                return None
            params["pageToken"] = body["nextPageToken"]


# --- spans ----------------------------------------------------------------


def _label(span, key):
    return span.get("labels", {}).get(key)


def _ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _seconds(span):
    return (_ts(span["endTime"]) - _ts(span["startTime"])).total_seconds()


def service_name(name):
    """otel-content-builder on Cloud Run, content_builder locally: one name."""
    return name.removeprefix("otel-").replace("-", "_").replace("course_creator", "web")


def service(span):
    labels = span.get("labels", {})
    if labels.get("/component") == "AppServer":
        return "cloud_run"  # the front end's own span for each request it sampled
    return service_name(labels.get("service.name") or labels.get("g.co/r/cloud_run_revision/service_name") or "?")


def operation(span):
    labels = span.get("labels", {})
    op = labels.get("gen_ai.operation.name")
    if op:
        target = labels.get("gen_ai.tool.name") if op == "execute_tool" else labels.get("gen_ai.agent.name")
        return f"{op} {target or labels.get('gen_ai.request.model') or ''}".strip()
    return span["name"]


SHOWN_LABELS = (
    "gen_ai.operation.name", "gen_ai.agent.name", "gen_ai.request.model", "gen_ai.tool.name",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "http.route", "http.url", "url.full",
    "http.status_code", "http.response.status_code", "service.version",
)


def span_rows(spans):
    """Spans in tree order, each with depth, offset and duration in seconds,
    service, operation, tokens and the labels worth showing."""
    if not spans:
        return {"rows": [], "summary": {}}
    ids = {s["spanId"] for s in spans}
    children = collections.defaultdict(list)
    for s in spans:
        parent = s.get("parentSpanId")
        children[parent if parent in ids else None].append(s)
    t0 = min(_ts(s["startTime"]) for s in spans)
    rows = []

    def walk(span, depth):
        labels = span.get("labels", {})
        rows.append({
            "span_id": span["spanId"],
            "depth": depth,
            "service": service(span),
            "name": operation(span),
            "start": (_ts(span["startTime"]) - t0).total_seconds(),
            "seconds": _seconds(span),
            "input_tokens": int(labels.get("gen_ai.usage.input_tokens", 0) or 0),
            "output_tokens": int(labels.get("gen_ai.usage.output_tokens", 0) or 0),
            "labels": {k: v for k, v in labels.items() if k in SHOWN_LABELS or k.startswith("builder.")},
        })
        for child in sorted(children[span["spanId"]], key=lambda c: c["startTime"]):
            walk(child, depth + 1)

    for top in sorted(children[None], key=lambda c: c["startTime"]):
        walk(top, 0)

    gen = [r for r in rows if r["name"].startswith("generate_content")]
    summary = {
        "spans": len(rows),
        "seconds": max(r["start"] + r["seconds"] for r in rows),
        "services": dict(collections.Counter(r["service"] for r in rows)),
        "gemini_calls": len(gen),
        "research_rounds": sum(1 for r in gen if r["service"] == "researcher"),
        "input_tokens": sum(r["input_tokens"] for r in gen),
        "output_tokens": sum(r["output_tokens"] for r in gen),
        "tokens_by_agent": {
            a: {"input": sum(r["input_tokens"] for r in gen if r["service"] == a),
                "output": sum(r["output_tokens"] for r in gen if r["service"] == a)}
            for a in AGENTS
        },
    }
    return {"rows": rows, "summary": summary}


# --- sending a topic ------------------------------------------------------


def new_traceparent():
    """A W3C traceparent with a fresh trace id. The web app's FastAPI
    instrumentation continues it, so the run's trace id is known before it starts."""
    trace_id = secrets.token_hex(16)
    return trace_id, f"00-{trace_id}-{secrets.token_hex(8)}-01"


def send_topic(app_url, topic, traceparent):
    """Yield the web app's NDJSON events for one topic."""
    with httpx.Client(timeout=httpx.Timeout(900, connect=10)) as client:
        with client.stream("POST", f"{app_url}/api/chat_stream", json={"message": topic},
                           headers={"traceparent": traceparent}) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line.strip():
                    yield json.loads(line)
