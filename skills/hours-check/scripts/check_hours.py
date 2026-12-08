import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # project root
import osm_hours  # noqa: E402


def out(obj):
    print(json.dumps(obj))
    sys.exit(0)


data = json.load(sys.stdin)
params, brief = data.get("params") or {}, data.get("brief") or {}

when_text = params.get("when") or brief.get("when")
if not when_text:
    out({"error": "No date and time were given. Ask the user when they plan to go."})
try:
    when = datetime.fromisoformat(str(when_text))
except ValueError:
    out({"error": f"Could not read '{when_text}'. Use YYYY-MM-DDTHH:MM, for example 2026-12-04T19:00."})
duration = float(params.get("duration_hours") or brief.get("duration_hours") or 2)

results, counts = [], {}
for place in data.get("candidates") or []:
    status = osm_hours.status(place.get("opening_hours"), when, duration)
    counts[status["status"]] = counts.get(status["status"], 0) + 1
    results.append({"id": place.get("id") or place.get("osm_id") or place.get("name"),
                    "name": place.get("name"), **status})
out({"when": when.isoformat(timespec="minutes"), "duration_hours": duration,
     "summary": counts, "results": results})
