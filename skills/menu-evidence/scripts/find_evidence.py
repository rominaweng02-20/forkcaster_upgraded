import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # project root
import site_evidence  # noqa: E402

data = json.load(sys.stdin)
params, brief = data.get("params") or {}, data.get("brief") or {}
cfg = site_evidence.config()

wanted = params.get("ids")
topics = params["topics"] if "topics" in params else [*brief.get("dietary_needs", []), "outdoor", "groups"]
unknown = [t for t in topics if t not in cfg["topics"]]
topics = [t for t in dict.fromkeys(topics) if t in cfg["topics"]]

by_id = {(c.get("id") or c.get("osm_id")): c for c in data.get("candidates") or []}
ids = [i for i in (wanted or list(by_id)) if i in by_id][:cfg["fetch"]["max_sites_per_run"]]
urls = {i: by_id[i]["website"] for i in ids if by_id[i].get("website")}
scanned = site_evidence.scan_many(urls, cfg)

results, counts = [], {"checked": 0, "with_evidence": 0, "no_website": 0, "errors": 0}
for i in ids:
    place = by_id[i]
    if i not in scanned:
        counts["no_website"] += 1
        results.append({"id": i, "name": place.get("name"), "evidence": {}, "error": "no website listed"})
        continue
    r = scanned[i]
    evidence = {t: q for t, q in r["evidence"].items() if t in topics}
    counts["checked"] += 1
    counts["errors"] += bool(r["error"])
    counts["with_evidence"] += bool(evidence)
    results.append({"id": i, "name": place.get("name"), "website": r["url"], "pages": r["pages"],
                    "evidence": evidence, "about": r.get("about", ""), "error": r["error"]})
print(json.dumps({"topics": topics, "not_recognized": unknown, "summary": counts, "results": results}))
