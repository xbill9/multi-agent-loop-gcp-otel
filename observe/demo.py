"""Send one topic, wait for its trace in Cloud Trace, and print where to look.

    python3 -m observe.demo [--topic T] [--app URL] [--project P]

The request carries a traceparent with a fresh trace id, so the trace id is
known before the run starts. After the course comes back, it waits for every
span to land in Cloud Trace, prints the span tree with Gemini tokens per call,
the log lines written under that trace, and links to the trace, its logs and
the dashboard.
"""

import argparse
import sys
import time

from observe.gcp import AGENTS, Cloud, _ts as gcp_ts, new_traceparent, send_topic, span_rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--topic", default="Curling")
    parser.add_argument("--app", default="http://localhost:8000")
    parser.add_argument("--project")
    parser.add_argument("--logs", type=int, default=12, help="log lines to print")
    args = parser.parse_args()

    cloud = Cloud(args.project)
    trace_id, traceparent = new_traceparent()
    print(f"topic    {args.topic}")
    print(f"app      {args.app}")
    print(f"project  {cloud.project}")
    print(f"trace    {trace_id}\n")

    started = time.time()
    last = ""
    course = ""
    for event in send_topic(args.app, args.topic, traceparent):
        if event["type"] == "progress":
            if event["text"] != last:  # each agent reply streams several events
                print(f"  {time.time() - started:6.1f}s  {event['text']}")
            last = event["text"]
        else:
            course = event["text"]
    took = time.time() - started
    print(f"\ncourse   {len(course)} characters in {took:.0f} s")
    print("         " + course[:160].replace("\n", " "))

    print("\nwaiting for the trace in Cloud Trace ", end="", flush=True)
    spans = cloud.wait_for_trace(trace_id, on_poll=lambda n: print(f"{n} ", end="", flush=True))
    print()
    if not spans:
        sys.exit(f"no spans for {trace_id} in {cloud.project}")
    tree = span_rows(spans)
    s = tree["summary"]
    print(f"\n{s['spans']} spans over {s['seconds']:.1f} s, {s['gemini_calls']} Gemini calls, "
          f"{s['research_rounds']} research round(s)")
    print("spans per service: " + ", ".join(f"{k} {v}" for k, v in sorted(s["services"].items())))
    print("Gemini tokens      input  output")
    for agent in AGENTS:
        t = s["tokens_by_agent"][agent]
        print(f"  {agent:15s} {t['input']:7d} {t['output']:7d}")
    print(f"  {'total':15s} {s['input_tokens']:7d} {s['output_tokens']:7d}")

    print("\nwaterfall (agent and model spans)")
    width = 40
    total = s["seconds"] or 1
    for r in tree["rows"]:
        if not (r["name"].startswith(("invoke_agent", "generate_content", "execute_tool")) or r["depth"] == 0):
            continue
        a = int(r["start"] / total * width)
        b = max(a + 1, int((r["start"] + r["seconds"]) / total * width))
        bar = " " * a + "█" * (b - a)
        tokens = f"  {r['input_tokens']}→{r['output_tokens']} tok" if r["input_tokens"] else ""
        print(f"  {bar:{width}s} {r['seconds']:6.2f}s  [{r['service']}] {r['name']}{tokens}")

    logs = cloud.trace_logs(trace_id, since=min(gcp_ts(x["startTime"]) for x in spans))
    print(f"\n{len(logs)} log lines carry this trace id; the last {min(args.logs, len(logs))}:")
    for line in logs[-args.logs:]:
        print(f"  {line['time'][11:23]} {line['severity']:7s} [{line['service']}] {line['text'][:110]}")

    print("\nlinks")
    print(f"  trace      {cloud.trace_url(trace_id)}")
    print(f"  logs       {cloud.logs_url(trace_id)}")
    print(f"  dashboard  {cloud.dashboard_url() or 'not created yet: make dashboard'}")
    print("  viewer     http://localhost:8080  (make viewer)")


if __name__ == "__main__":
    main()
