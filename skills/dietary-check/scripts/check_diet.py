import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # project root
import osm_diet  # noqa: E402

data = json.load(sys.stdin)
params, brief = data.get("params") or {}, data.get("brief") or {}

asked = params.get("needs") or brief.get("dietary_needs") or []
if isinstance(asked, str):
    asked = [asked]
needs, ignored = [], []
for item in asked:
    need = osm_diet.normalize_need(item)
    if need and need not in needs:
        needs.append(need)
    elif not need:
        ignored.append(item)

results, counts = [], {}
for place in data.get("candidates") or []:
    verdict = osm_diet.check_place(place, needs)
    counts[verdict["overall"]] = counts.get(verdict["overall"], 0) + 1
    results.append({"id": place.get("id") or place.get("osm_id") or place.get("name"),
                    "name": place.get("name"), **verdict})

print(json.dumps({
    "needs": needs,
    "not_recognized": ignored,       # e.g. an allergy: tell the user this tool cannot verify it
    "summary": counts,
    "results": results,
}))
