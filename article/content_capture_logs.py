"""Size of the GenAI event log entries for one trace: label keys and characters.

    python3 article/content_capture_logs.py TRACE_ID [TRACE_ID ...]
"""
import json
import sys

from observe.gcp import LOG_API, Cloud

cloud = Cloud()
for trace_id in sys.argv[1:]:
    spans = cloud.trace_spans(trace_id)
    start = min(s["startTime"] for s in spans)
    body = {
        "resourceNames": [f"projects/{cloud.project}"],
        "filter": f'timestamp>="{start[:19]}Z" AND trace="{trace_id}" '
                  f'AND logName="projects/{cloud.project}/logs/gen_ai.client.inference.operation.details"',
        "pageSize": 100,
    }
    entries = cloud.session.post(LOG_API, json=body).json().get("entries", [])
    keys = sorted({k for e in entries for k in e.get("labels", {}) if k.startswith("gen_ai.")})
    chars = sum(len(v) for e in entries for k, v in e.get("labels", {}).items() if k.startswith("gen_ai."))
    size = sum(len(json.dumps(e)) for e in entries)
    print(f"trace {trace_id}: {len(entries)} gen_ai.client.inference.operation.details entries, "
          f"{size} bytes as JSON, {chars} characters in gen_ai.* labels {keys}")
