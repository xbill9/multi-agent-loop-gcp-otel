"""Does the content builder need the superseded research round?

    python3 scripts/builder_history.py live    --mode full|final [--topics N] [--jobs 4]
    python3 scripts/builder_history.py replay  [--reps 3]
    python3 scripts/builder_history.py judge
    python3 scripts/builder_history.py report

live    sends topics to the running app (make run, with BUILDER_HISTORY and
        BUILDER_CAPTURE_DIR set), saves each course, then reads every run's
        spans from Cloud Trace: research rounds, and the content builder's
        input and output tokens.
replay  for every captured run with two or more research rounds, runs the
        content builder agent in-process on the message it was sent (full) and
        on the trimmed message (final), --reps times each. Same research, same
        agent, same model: only the history differs. Tokens come from Gemini's
        usage metadata.
judge   blind pairwise comparison of each replayed full/final course pair, by
        a separate model, asked twice with the order swapped.
report  every figure in the write-up, computed here.

Everything is written under experiments/builder-history/.
"""

import argparse
import asyncio
import collections
import concurrent.futures
import datetime as dt
import glob
import json
import math
import os
import pathlib
import random
import re
import statistics
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "experiments" / "builder-history"
CAPTURES = OUT / "captures"
APP = os.environ.get("APP_URL", "http://localhost:8000")
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "gemini-3.1-pro-preview")

TOPICS = [
    "Beekeeping for beginners", "Espresso at home", "Composting at home", "Knife sharpening",
    "Sourdough bread", "Bicycle maintenance", "Birdwatching", "Home brewing beer",
    "Urban gardening", "Watercolor painting", "Rock climbing safety", "Chess openings",
    "Fly fishing", "Woodworking joinery", "Astrophotography", "Personal budgeting",
    "Hydroponics", "Candle making", "Kayaking basics", "Bonsai care",
]


# ---------- live runs ----------

def ask(topic: str) -> dict:
    start = time.time()
    text = ""
    with httpx.Client(timeout=900) as client:
        with client.stream("POST", f"{APP}/api/chat_stream", json={"message": topic}) as response:
            for line in response.iter_lines():
                if line:
                    event = json.loads(line)
                    if event["type"] == "result":
                        text = event["text"]
    return {"topic": topic, "seconds": round(time.time() - start, 1), "course": text,
            "finished": dt.datetime.now(dt.UTC).isoformat()}


def trace_api():
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    project = os.environ.get("GOOGLE_CLOUD_PROJECT") or project
    return AuthorizedSession(credentials), f"https://cloudtrace.googleapis.com/v1/projects/{project}/traces"


def run_spans(session, api, trace_id):
    for _ in range(12):  # spans arrive a few seconds after the run
        response = session.get(f"{api}/{trace_id}")
        if response.status_code == 200:
            spans = response.json()["spans"]
            if any(s.get("labels", {}).get("gen_ai.operation.name") == "generate_content"
                   and s["labels"].get("gen_ai.agent.name") == "content_builder" for s in spans):
                return spans
        time.sleep(10)
    print(f"trace {trace_id}: no content_builder generate_content span after 2 minutes", file=sys.stderr)
    return None


def summarize_trace(spans):
    labels = [s.get("labels", {}) for s in spans]
    builder = [x for x in labels if x.get("gen_ai.operation.name") == "generate_content" and x.get("gen_ai.agent.name") == "content_builder"]
    researcher = [x for x in labels if x.get("gen_ai.operation.name") == "generate_content" and x.get("gen_ai.agent.name") == "researcher"]
    message = next((x for x in labels if "builder.history" in x), {})
    return {
        "research_rounds": len(researcher),
        "builder_input_tokens": sum(int(x.get("gen_ai.usage.input_tokens", 0)) for x in builder),
        "builder_output_tokens": sum(int(x.get("gen_ai.usage.output_tokens", 0)) for x in builder),
        "builder_calls": len(builder),
        "message": {k: message[k] for k in message if k.startswith("builder.")},
    }


def live(args):
    out = OUT / f"live-{args.mode}.jsonl"
    before = set(glob.glob(str(CAPTURES / "*.json")))
    topics = TOPICS[: args.topics]
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        runs = list(pool.map(ask, topics))
    new = sorted(set(glob.glob(str(CAPTURES / "*.json"))) - before)
    by_topic = {}
    for path in new:
        capture = json.load(open(path))
        if capture["builder.history"] != args.mode:
            continue
        user_text = capture["final"][0]  # the user's request comes first
        topic = next((t for t in topics if t in user_text), None)
        if topic:
            by_topic[topic] = capture["trace_id"]
    session, api = trace_api()
    with out.open("a") as f:
        for run in runs:
            trace_id = by_topic.get(run["topic"])
            record = {"mode": args.mode, **run, "trace_id": trace_id}
            spans = run_spans(session, api, trace_id) if trace_id else None
            if spans:
                record.update(summarize_trace(spans))
            else:
                record["missing_spans"] = True
            f.write(json.dumps(record) + "\n")
            print(f"{args.mode:5s} {run['topic'][:28]:28s} {run['seconds']:6.1f}s rounds={record.get('research_rounds')} "
                  f"builder_in={record.get('builder_input_tokens')} out={record.get('builder_output_tokens')} course={len(run['course'])}")


# ---------- replay ----------

async def build_once(parts):
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    sys.path.insert(0, str(ROOT / "agents" / "content_builder"))
    from agent import root_agent

    runner = InMemoryRunner(agent=root_agent, app_name="replay")
    session = await runner.session_service.create_session(app_name="replay", user_id="replay")
    message = types.Content(role="user", parts=[types.Part(text=t) for t in parts])
    text, prompt, output, calls = "", 0, 0, 0
    async for event in runner.run_async(user_id="replay", session_id=session.id, new_message=message):
        if event.usage_metadata and not event.partial:
            calls += 1
            prompt += event.usage_metadata.prompt_token_count or 0
            output += event.usage_metadata.candidates_token_count or 0
        if event.content and not event.partial:
            text += "".join(p.text for p in event.content.parts or [] if p.text and not p.thought)
    return {"input_tokens": prompt, "output_tokens": output, "calls": calls, "course": text}


def replay(args):
    out = OUT / "replay.jsonl"
    done = {(r["trace_id"], r["variant"], r["rep"]) for r in map(json.loads, out.open())} if out.exists() else set()
    jobs = []
    for path in sorted(CAPTURES.glob("*.json")):
        capture = json.load(open(path))
        if capture["builder.research_rounds"] < 2 or capture["builder.history"] != "full":
            continue
        for rep in range(args.reps):
            for variant in ("full", "final"):
                if (capture["trace_id"], variant, rep) not in done:
                    jobs.append((capture, variant, rep))
    random.Random(7).shuffle(jobs)  # interleave variants so drift over time hits both

    async def main():
        semaphore = asyncio.Semaphore(args.jobs)

        async def one(capture, variant, rep):
            async with semaphore:
                result = await build_once(capture[variant])
            record = {"trace_id": capture["trace_id"], "variant": variant, "rep": rep,
                      "research_rounds": capture["builder.research_rounds"], **result}
            with out.open("a") as f:
                f.write(json.dumps(record) + "\n")
            print(f"{capture['trace_id'][:8]} {variant:5s} rep{rep} in={result['input_tokens']} out={result['output_tokens']} course={len(result['course'])}")

        await asyncio.gather(*(one(*job) for job in jobs))

    print(f"{len(jobs)} replays")
    asyncio.run(main())


# ---------- judge ----------

JUDGE_PROMPT = """You are comparing two versions of a course module written from the same research for the same request.

REQUEST AND RESEARCH:
{research}

COURSE A:
{a}

COURSE B:
{b}

Judge which course is better as a course module for the request: accuracy to the research, coverage of what the request needs, structure and clarity. Ignore length on its own.
Reply with JSON only: {{"winner": "A" | "B" | "tie", "reason": "<one sentence>"}}"""


def judge(args):
    from google import genai

    client = genai.Client()
    # --reference final: the judge sees only the last research round. Biased: a
    # course built from both rounds is marked down for round-one material the
    # judge was never shown. --reference full shows every round (the fair test).
    out = OUT / ("judge.jsonl" if args.reference == "final" else "judge-fullref.jsonl")
    done = {(r["trace_id"], r["rep"], r["order"]) for r in map(json.loads, out.open())} if out.exists() else set()
    replays = [json.loads(line) for line in (OUT / "replay.jsonl").open()]
    pairs = collections.defaultdict(dict)
    for r in replays:
        pairs[(r["trace_id"], r["rep"])][r["variant"]] = r["course"]
    captures = {json.load(open(p))["trace_id"]: json.load(open(p)) for p in CAPTURES.glob("*.json")}
    for (trace_id, rep), courses in sorted(pairs.items()):
        if set(courses) != {"full", "final"}:
            continue
        research = "\n\n".join(captures[trace_id][args.reference])
        for order in ("full_first", "final_first"):
            if (trace_id, rep, order) in done:
                continue
            a, b = (courses["full"], courses["final"]) if order == "full_first" else (courses["final"], courses["full"])
            response = client.models.generate_content(
                model=JUDGE_MODEL,
                contents=JUDGE_PROMPT.format(research=research, a=a, b=b),
                config={"response_mime_type": "application/json", "temperature": 0},
            )
            verdict = json.loads(response.text)
            letter = verdict["winner"]
            winner = "tie" if letter == "tie" else (("full" if letter == "A" else "final") if order == "full_first" else ("final" if letter == "A" else "full"))
            record = {"trace_id": trace_id, "rep": rep, "order": order, "model": JUDGE_MODEL, "reference": args.reference,
                      "letter": letter, "winner": winner, "reason": verdict.get("reason", "")}
            with out.open("a") as f:
                f.write(json.dumps(record) + "\n")
            print(f"{trace_id[:8]} rep{rep} {order:11s} -> {winner}")


# ---------- report ----------

def wilson(k, n, z=1.959964):
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (100 * (centre - half), 100 * (centre + half))


def h2_count(text):
    return len(re.findall(r"^## ", text, flags=re.M))


def report(args):
    lines = []

    def say(s=""):
        lines.append(s)
        print(s)

    say(f"# builder-history report, computed {dt.datetime.now(dt.UTC).isoformat(timespec='seconds')}")
    captures = [json.load(open(p)) for p in sorted(CAPTURES.glob("*.json"))]
    say(f"\n## captured builder messages: {len(captures)}")
    for rounds, group in sorted(collections.defaultdict(list, {r: [c for c in captures if c['builder.research_rounds'] == r] for r in {c['builder.research_rounds'] for c in captures}}).items()):
        full = [c["builder.full.chars"] for c in group]
        final = [c["builder.final.chars"] for c in group]
        say(f"rounds={rounds} n={len(group)} full chars {min(full)}-{max(full)}  final chars {min(final)}-{max(final)}"
            f"  full parts {sorted({c['builder.full.parts'] for c in group})} final parts {sorted({c['builder.final.parts'] for c in group})}")
    say("one-round runs: full message == final message: "
        f"{sum(c['full'] == c['final'] for c in captures if c['builder.research_rounds'] == 1)} of {sum(c['builder.research_rounds'] == 1 for c in captures)}")

    for mode in ("full", "final"):
        path = OUT / f"live-{mode}.jsonl"
        if not path.exists():
            continue
        records = [json.loads(line) for line in path.open()]
        runs = [r for r in records if r.get("trace_id") and not r.get("missing_spans")]
        missing = [r["topic"] for r in records if r.get("missing_spans") or not r.get("trace_id")]
        if missing:
            say(f"{mode}: runs without content_builder spans in Cloud Trace, left out: {missing}")
        say(f"\n## live runs, BUILDER_HISTORY={mode}: {len(runs)}")
        for rounds in sorted({r["research_rounds"] for r in runs}):
            group = [r for r in runs if r["research_rounds"] == rounds]
            tokens = [r["builder_input_tokens"] for r in group]
            say(f"rounds={rounds} n={len(group)} builder input tokens {min(tokens)}-{max(tokens)} median {statistics.median(tokens)}"
                f"  builder output tokens {min(r['builder_output_tokens'] for r in group)}-{max(r['builder_output_tokens'] for r in group)}")

    path = OUT / "replay.jsonl"
    if path.exists():
        replays = [json.loads(line) for line in path.open()]
        say(f"\n## replay: {len(replays)} builder calls on {len({r['trace_id'] for r in replays})} two-round messages")
        cases = collections.defaultdict(lambda: collections.defaultdict(list))
        for r in replays:
            cases[r["trace_id"]][r["variant"]].append(r)
        cut, out_ratio = [], []
        for trace_id, v in sorted(cases.items()):
            full_in = statistics.median(r["input_tokens"] for r in v["full"])
            final_in = statistics.median(r["input_tokens"] for r in v["final"])
            full_out = statistics.median(r["output_tokens"] for r in v["full"])
            final_out = statistics.median(r["output_tokens"] for r in v["final"])
            cut.append(100 * (full_in - final_in) / full_in)
            out_ratio.append(final_out / full_out)
            say(f"{trace_id[:8]} rounds={v['full'][0]['research_rounds']} input full {full_in:.0f} final {final_in:.0f} (-{cut[-1]:.1f}%)"
                f"  output full {full_out:.0f} final {final_out:.0f}"
                f"  course chars full {statistics.median(len(r['course']) for r in v['full']):.0f} final {statistics.median(len(r['course']) for r in v['final']):.0f}"
                f"  H2 full {statistics.median(h2_count(r['course']) for r in v['full'])} final {statistics.median(h2_count(r['course']) for r in v['final'])}")
        say(f"input token cut per message: min {min(cut):.1f}% max {max(cut):.1f}% median {statistics.median(cut):.1f}%")
        extra = collections.defaultdict(list)
        for v in cases.values():
            extra[v["full"][0]["research_rounds"]].append(
                statistics.median(r["input_tokens"] for r in v["full"]) - statistics.median(r["input_tokens"] for r in v["final"]))
        for rounds, values in sorted(extra.items()):
            say(f"extra builder input tokens with full history, {rounds} rounds: min {min(values):.0f} max {max(values):.0f}")
        say(f"output tokens final/full per message: min {min(out_ratio):.2f} max {max(out_ratio):.2f}")
        spread = [max(r['input_tokens'] for r in v[x]) - min(r['input_tokens'] for r in v[x]) for v in cases.values() for x in v]
        say(f"input token spread across reps of one message: max {max(spread)}")
        live_full = {json.loads(line)["trace_id"]: json.loads(line) for line in (OUT / "live-full.jsonl").open()} if (OUT / "live-full.jsonl").exists() else {}
        matched = [(statistics.median(r["input_tokens"] for r in v["full"]), live_full[t]["builder_input_tokens"]) for t, v in cases.items() if t in live_full]
        if matched:
            say("replayed full vs live builder input tokens (same message): "
                + ", ".join(f"{a:.0f}/{b}" for a, b in matched))

    for name, label in (("judge-fullref.jsonl", "judge shown every research round (fair)"),
                        ("judge.jsonl", "judge shown only the last research round (biased toward final)")):
        path = OUT / name
        if not path.exists():
            continue
        verdicts = [json.loads(line) for line in path.open()]
        counts = collections.Counter(v["winner"] for v in verdicts)
        n = len(verdicts)
        say(f"\n## {label}, {verdicts[0]['model']}: {n} verdicts on {n // 2} course pairs, each pair asked in both orders")
        for k in ("full", "final", "tie"):
            lo, hi = wilson(counts[k], n)
            say(f"{k:5s} {counts[k]:3d} of {n}  ({100 * counts[k] / n:.1f}%, 95% Wilson {lo:.1f}-{hi:.1f}%)")
        letters = collections.Counter(v["letter"] for v in verdicts)
        say(f"by position: A {letters['A']}, B {letters['B']}, tie {letters['tie']}")
        pairs = collections.defaultdict(dict)
        for v in verdicts:
            pairs[(v["trace_id"], v["rep"])][v["order"]] = v["winner"]
        consistent = sum(1 for p in pairs.values() if len(p) == 2 and p["full_first"] == p["final_first"])
        say(f"pairs where both orders agree: {consistent} of {len(pairs)}")

    (OUT / "report.txt").write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("live")
    p.add_argument("--mode", choices=["full", "final"], required=True)
    p.add_argument("--topics", type=int, default=len(TOPICS))
    p.add_argument("--jobs", type=int, default=4)
    p = sub.add_parser("replay")
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--jobs", type=int, default=6)
    p = sub.add_parser("judge")
    p.add_argument("--reference", choices=["final", "full"], default="full")
    sub.add_parser("report")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    CAPTURES.mkdir(parents=True, exist_ok=True)
    {"live": live, "replay": replay, "judge": judge, "report": report}[args.command](args)


if __name__ == "__main__":
    main()
