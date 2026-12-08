import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # project root
import occasion_profiles as op  # noqa: E402  (reads ../profiles.yaml; edit that file to change the rules)

data = json.load(sys.stdin)
params, brief = data.get("params") or {}, data.get("brief") or {}

occs, err = op.normalize_occasions(params.get("occasions") or brief.get("occasions"))
if err:
    print(json.dumps({"error": err, "valid_occasions": list(op.occasions())}))
    sys.exit(0)

party = op.to_int(params.get("party_size") or brief.get("party_size"), 2)
duration = float(params.get("duration_hours") or brief.get("duration_hours") or 2)
rainy = bool(params.get("is_rainy") if "is_rainy" in params else brief.get("is_rainy", False))
profile = op.build_profile(occs, party, duration, rainy, op.normalize_meal(params.get("meal") or brief.get("meal")))

results = op.score_places(data.get("candidates") or [], profile)
limit = int(params.get("limit") or 12)
print(json.dumps({
    "occasions": occs, "party_size": party, "rainy": profile["rainy"],
    "criteria": profile["criteria"],
    "results": results[:limit],
}))
