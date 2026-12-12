"""Print the newest course-creator trace from Cloud Trace, counted by code.

    python3 scripts/last_trace.py [--project P] [--minutes 30] [--trace TRACE_ID] [--tree]

Finds the newest trace with a POST /api/chat_stream span, then prints the span
count per service and per operation, Gemini token totals, and (with --tree) the
span tree. Reads the Cloud Trace API v1 with application default credentials.
"""

import argparse
import collections
import datetime as dt
import os

import google.auth
from google.auth.transport.requests import AuthorizedSession

API = "https://cloudtrace.googleapis.com/v1/projects/{project}/traces"


def get_session(project):
    credentials, default_project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return AuthorizedSession(credentials), project or os.environ.get("GOOGLE_CLOUD_PROJECT") or default_project


def newest_trace(session, project, minutes):
    start = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)).isoformat()
    params = {"startTime": start, "view": "ROOTSPAN", "pageSize": 1000}
    traces = []
    while True:  # the list API returns partial pages; follow nextPageToken to the end
        response = session.get(API.format(project=project), params=params)
        response.raise_for_status()
        body = response.json()
        traces += body.get("traces", [])
        if not body.get("nextPageToken"):
            break
        params["pageToken"] = body["nextPageToken"]
    traces = [t for t in traces if t["spans"][0]["name"] == "POST /api/chat_stream"]
    if not traces:
        raise SystemExit(f"no POST /api/chat_stream trace in the last {minutes} minutes in {project}")
    return max(traces, key=lambda t: t["spans"][0]["startTime"])["traceId"]


def seconds(span):
    start = dt.datetime.fromisoformat(span["startTime"].replace("Z", "+00:00"))
    end = dt.datetime.fromisoformat(span["endTime"].replace("Z", "+00:00"))
    return (end - start).total_seconds()


def service(span):
    labels = span.get("labels", {})
    return labels.get("service.name") or labels.get("g.co/r/cloud_run_revision/service_name") or "?"


def operation(span):
    labels = span.get("labels", {})
    op = labels.get("gen_ai.operation.name")
    if op:
        target = labels.get("gen_ai.tool.name") if op == "execute_tool" else labels.get("gen_ai.agent.name")
        return f"{op} {target or labels.get('gen_ai.request.model') or ''}".strip()
    return span["name"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    parser.add_argument("--minutes", type=int, default=30)
    parser.add_argument("--trace")
    parser.add_argument("--tree", action="store_true")
    args = parser.parse_args()
    session, project = get_session(args.project)
    trace_id = args.trace or newest_trace(session, project, args.minutes)
    response = session.get(f"{API.format(project=project)}/{trace_id}")
    response.raise_for_status()
    spans = response.json()["spans"]

    root = min(spans, key=lambda s: s["startTime"])
    print(f"trace {trace_id}  project {project}")
    print(f"  {len(spans)} spans, root '{root['name']}' {seconds(root):.1f} s")
    print(f"  https://console.cloud.google.com/traces/explorer;traceId={trace_id}?project={project}")

    print("\nspans per service")
    for name, n in collections.Counter(service(s) for s in spans).most_common():
        print(f"  {n:4d}  {name}")

    print("\nGenAI spans per operation")
    ops = collections.Counter(operation(s) for s in spans if "gen_ai.operation.name" in s.get("labels", {}))
    for name, n in sorted(ops.items()):
        print(f"  {n:4d}  {name}")

    tokens = collections.Counter()
    for s in spans:
        labels = s.get("labels", {})
        for key in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"):
            if key in labels and labels.get("gen_ai.operation.name") in ("generate_content", "chat"):
                tokens[key] += int(labels[key])
    if tokens:
        print("\nGemini tokens (generate_content spans)")
        for key, n in tokens.items():
            print(f"  {n:7d}  {key}")

    if args.tree:
        children = collections.defaultdict(list)
        ids = {s["spanId"] for s in spans}
        for s in spans:
            parent = s.get("parentSpanId")
            children[parent if parent in ids else None].append(s)

        def walk(span, depth):
            print(f"{'  ' * depth}{seconds(span):7.2f}s  [{service(span)}] {operation(span)}")
            for child in sorted(children[span["spanId"]], key=lambda c: c["startTime"]):
                walk(child, depth + 1)

        print("\nspan tree")
        for top in sorted(children[None], key=lambda c: c["startTime"]):
            walk(top, 0)


if __name__ == "__main__":
    main()
