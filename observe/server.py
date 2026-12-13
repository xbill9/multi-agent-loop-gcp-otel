"""Local telemetry viewer: the demo and the dashboard in one page, read from Google Cloud.

    python3 -m observe.server [--port 8080] [--app http://localhost:8000]

Send a topic and watch it stream, then the run's trace (waterfall from Cloud
Trace), the log lines written under it (Cloud Logging) and the GenAI metric
panels (Cloud Monitoring, the same queries as the dashboard). Earlier runs,
including ones started from the course creator's own UI, are listed too.
"""

import argparse
import json
import os
import pathlib

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool

from observe.gcp import SERVICES, Cloud, new_traceparent, send_topic, span_rows

HERE = pathlib.Path(__file__).resolve().parent
APP_URL = os.environ.get("APP_URL", "http://localhost:8000")
cloud = Cloud()
app = FastAPI(title="course creator telemetry")


class Run(BaseModel):
    topic: str


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/api/config")
async def config():
    return {
        "project": cloud.project,
        "app_url": APP_URL,
        "services": SERVICES,
        "dashboard_url": await run_in_threadpool(cloud.dashboard_url),
        "traces_url": f"https://console.cloud.google.com/traces/explorer?project={cloud.project}",
    }


@app.post("/api/run")
async def run(body: Run):
    trace_id, traceparent = new_traceparent()

    def events():
        yield json.dumps({"type": "trace", "trace_id": trace_id, "trace_url": cloud.trace_url(trace_id),
                          "logs_url": cloud.logs_url(trace_id)}) + "\n"
        try:
            for event in send_topic(APP_URL, body.topic, traceparent):
                yield json.dumps(event) + "\n"
        except Exception as e:  # the app is down or the run failed: say so in the stream
            yield json.dumps({"type": "error", "text": f"{type(e).__name__}: {e}"}) + "\n"

    return StreamingResponse(iterate_in_threadpool(events()), media_type="application/x-ndjson")


@app.get("/api/traces")
async def traces(minutes: int = 180):
    return await run_in_threadpool(cloud.recent_traces, minutes)


@app.get("/api/trace/{trace_id}")
async def trace(trace_id: str, wait: bool = False):
    if wait:
        spans = await run_in_threadpool(cloud.wait_for_trace, trace_id)
    else:
        spans = await run_in_threadpool(cloud.trace_spans, trace_id)
    if not spans:
        raise HTTPException(404, f"no spans yet for {trace_id}")
    out = span_rows(spans)
    out.update(trace_id=trace_id, trace_url=cloud.trace_url(trace_id), logs_url=cloud.logs_url(trace_id))
    return out


@app.get("/api/logs/{trace_id}")
async def logs(trace_id: str):
    return await run_in_threadpool(cloud.trace_logs, trace_id)


@app.get("/api/metrics")
async def metrics(hours: int = 6):
    return await run_in_threadpool(cloud.panels, hours)


def main():
    global APP_URL
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("VIEWER_PORT", 8080)))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--app", default=APP_URL)
    args = parser.parse_args()
    APP_URL = args.app
    print(f"viewer http://{args.host}:{args.port}  app {APP_URL}  project {cloud.project}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
