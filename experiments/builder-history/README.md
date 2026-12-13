# Does the content builder need the first research round?

When the judge fails the first round of research, the loop runs the researcher and the judge again, and the content builder then reads every round. Its input roughly doubles. The question: is the first round dead weight? Would the builder do as well with only the request, the last research and the last verdict?

It would not. The second round's research expands the first instead of replacing it, so trimming the history halves the builder's input tokens and loses the fundamentals the first round covered.

Every figure here is from [report.txt](report.txt), computed by `scripts/builder_history.py report` from the files in this directory. google-adk 2.16.1, google-genai 3.9.0, `gemini-3-flash-preview` for every agent, run locally on 2026-12-13.

## What the builder is sent

ADK sends a remote A2A agent the session history back to that agent's last reply. The content builder runs once, at the end, so it gets the whole run: the request, each research round, each verdict. Thought parts are dropped, so each research text appears once. The builder's instruction asks for the approved `research_findings`, but that is the orchestrator's session state, and state does not cross A2A.

`BUILDER_HISTORY=final` (in [agents/orchestrator/agent.py](../../agents/orchestrator/agent.py), through `RemoteA2aAgent`'s `context_builder`) sends only the request, the last researcher reply and the last judge reply. For one-round runs the two messages are identical: 20 of 20 captured.

## Tokens

Live runs, builder input tokens read from Cloud Trace:

| History | Research rounds | Runs | Builder input tokens |
| --- | --- | --- | --- |
| full | 1 | 10 | 1,298–1,521 |
| full | 2 | 9 | 2,875–3,329 |
| full | 3 | 1 | 4,835 |
| final | 1 | 7 | 1,311–1,647 |
| final | 2 | 8 | 1,586–1,803 |

Replay: each of the 11 captured multi-round messages from the full-history runs was sent to the content builder agent in both forms, 3 times each (66 calls). Same research, same agent, same model; only the history differs.

- Input tokens fell 41.5 to 64.0% per message (median 44.5%); 64.0% is the three-round run.
- Input tokens were identical across the three repetitions of each message, and the replayed full message matched the live run's builder input tokens exactly in all 10 messages that have a live record.
- Output tokens with trimmed history were 0.76 to 1.01 times those with full history.
- Courses with full history had 6 to 9 `##` sections (median per message); with trimmed history, 4 to 5.

## Quality

`gemini-3.1-pro-preview` compared the two courses of each of the 33 replay pairs, blind, asked twice with the order swapped (66 verdicts), and shown every research round and verdict as the reference:

- Full history won 66 of 66 (95% Wilson 94.5–100.0%). Both orders agreed on all 33 pairs.
- The reasons name the same gap each time: the trimmed course covers only the last round's material and leaves out the first round's fundamentals.

The second round is written to fill the judge's gaps. In the fly-fishing run the second research opens "This technical guide expands on the core mechanics of fly fishing", and the passing verdict approves the findings "when paired with the initial overview". The verdict approves both rounds together.

**A judge shown only the last round reverses the result.** Given the trimmed message as its reference, the same model preferred the trimmed course 62 of 66 times, marking the full-history course down for "outside information", which was the first round's research. That run is kept in [judge.jsonl](judge.jsonl) as a demonstration: the judge's reference decides the answer.

## So, which history?

Keep the full history. The first round's tokens buy the course's foundations, and the cost of a failed verdict is the retry plus a longer builder input, 1,236 to 1,498 more builder input tokens for a second round in these replays, and 3,093 for the three-round run. To cut it, give the researcher the judge's checklist up front so the first round passes more often, or have the researcher's second round return one merged document instead of an addendum.

## Scope

One topic list of 20, one model for the agents, one judge model, local runs. Five trimmed-history live runs lost their content-builder spans when the stack was restarted from outside this experiment mid-run; they are left out of the live table, and their captured messages are not used. The quality result is a model's pairwise preference, not a human rating.

## Files

- `captures/`: the full and trimmed message for every run, by trace id
- `live-full.jsonl`, `live-final.jsonl`: live runs with Cloud Trace token counts and the course
- `replay.jsonl`: the 66 replayed builder calls, with tokens and course
- `judge-fullref.jsonl`: the fair comparison; `judge.jsonl`: the last-round-only comparison
- `report.txt`: every figure above
