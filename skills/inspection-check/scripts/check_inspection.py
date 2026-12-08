import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # project root
import inspections  # noqa: E402

data = json.load(sys.stdin)
brief = data.get("brief") or {}
candidates = data.get("candidates") or []

if not inspections.available():
    print(json.dumps({"error": "No inspection index. Run: python3 scripts/build_inspections.py"}))
    sys.exit(0)

today = date.fromisoformat(brief["today"]) if brief.get("today") else date.today()
ids = [c.get("osm_id") or c.get("id") for c in candidates]
found = inspections.lookup([i for i in ids if i])
pol = inspections.policy()

results, counts = [], {}
for place, pid in zip(candidates, ids):
    verdict = inspections.assess(found.get(pid), today, pol)
    counts[verdict["status"]] = counts.get(verdict["status"], 0) + 1
    results.append({"id": pid, "name": place.get("name"), **verdict})
print(json.dumps({"summary": counts, "results": results}))
