#!/usr/bin/env bash
# Send one topic to the web app and print the progress lines and the size of the course.
#   ./ask.sh [URL] [TOPIC]
set -euo pipefail
URL=${1:-http://localhost:8000}
TOPIC=${2:-Curling}
start=$(date +%s)
curl -sN --max-time 900 -X POST "$URL/api/chat_stream" -H 'Content-Type: application/json' \
  -d "{\"message\": $(printf '%s' "$TOPIC" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read()))')}" |
python3 -c '
import json, sys, collections
seen = collections.Counter()
for line in sys.stdin:
    ev = json.loads(line)
    if ev["type"] == "progress":
        seen[ev["text"]] += 1
    else:
        print("\n".join(f"  {n:3d} x {t}" for t, n in seen.items()))
        text = ev["text"]
        print(f"  course: {len(text)} characters")
        print("  " + text[:200].replace("\n", " "))
'
echo "  total: $(( $(date +%s) - start )) s"
