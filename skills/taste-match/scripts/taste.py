import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # project root
import taste  # noqa: E402

data = json.load(sys.stdin)
group = data.get("group") or {}
ratings = group.get("ratings") or []
cfg = taste.config()
brief = data.get("brief") or {}
context = {"meal": taste.meal_of(brief.get("meal"), brief.get("when"))}      # what this outing is for: dinner, brunch...

results, counts = [], {"with_history": 0, "no_history": 0, "likely_like": 0, "likely_dislike": 0}
for place in data.get("candidates") or []:
    pid = place.get("id") or place.get("osm_id")
    g = taste.group_scores({**place, "id": pid}, ratings, cfg, context)
    counts["with_history" if g["status"] == "ok" else "no_history"] += 1
    if g["score"] is not None and g["score"] >= cfg["mention_at"]:
        counts["likely_like"] += 1
    elif g["score"] is not None and g["score"] <= -cfg["mention_at"]:
        counts["likely_dislike"] += 1
    results.append({"id": pid, "name": place.get("name"), **g})
print(json.dumps({"rated_places": len(ratings), "summary": counts, "results": results}))
