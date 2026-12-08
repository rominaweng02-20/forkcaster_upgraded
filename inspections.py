"""NYC health inspection results (DOHMH, NYC Open Data) matched to the OpenStreetMap places.

Two halves:
  build time   read_csv() summarizes every restaurant; match() links each to an OSM place;
               write_db() saves the links in a small SQLite file (data/nyc_inspections.sqlite).
  run time     lookup() reads that file. No CSV and no network at run time.

Matching (entity_match.py) is the hard part. A place with no confident match is "unknown",
never guessed.

Data: NYC Open Data, DOHMH Restaurant Inspection Results (public). Standard library only.
"""

from __future__ import annotations

import csv
import os
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from entity_match import distance_m, match, normalize_name, similarity  # noqa: F401  (re-exported)

DEFAULT_DB = Path(__file__).parent / "data" / "nyc_inspections.sqlite"
POLICY_PATH = Path(__file__).parent / "skills" / "inspection-check" / "policy.yaml"
LETTERS = ("A", "B", "C")
FOOD_AMENITIES = ("restaurant", "cafe", "bar", "pub", "fast_food", "ice_cream", "food_court")
FOOD_SHOPS = ("bakery", "pastry", "confectionery")


def db_path() -> Path:
    return Path(os.environ.get("FORKCASTER_INSPECTIONS") or DEFAULT_DB)


def available() -> bool:
    return db_path().is_file()


# ------------------------------------------------------------------ reading the CSV

def _date(text: str | None) -> date | None:
    try:
        d = datetime.strptime((text or "").strip(), "%m/%d/%Y").date()
    except ValueError:
        return None
    return d if d.year > 1900 else None          # 01/01/1900 marks "never inspected"


def read_csv(path) -> list[dict]:
    """One summary per restaurant (CAMIS): newest letter grade plus what the newest visit found."""
    by_camis: dict[str, list[dict]] = defaultdict(list)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            by_camis[row["CAMIS"]].append(row)
    out = []
    for camis, rows in by_camis.items():
        visits: dict[date, dict] = {}
        for r in rows:
            d = _date(r["INSPECTION DATE"])
            if not d:
                continue
            v = visits.setdefault(d, {"actions": set(), "critical": 0, "score": None, "grade": "", "grade_date": None})
            if r["ACTION"]:
                v["actions"].add(r["ACTION"].strip().lower())
            if (r["CRITICAL FLAG"] or "").strip().lower() == "critical":
                v["critical"] += 1
            if r["SCORE"].strip():
                v["score"] = int(float(r["SCORE"]))
            if r["GRADE"].strip() in LETTERS:
                v["grade"] = r["GRADE"].strip()
                v["grade_date"] = _date(r["GRADE DATE"]) or d
        first = rows[-1]
        try:
            lat, lon = float(first["Latitude"] or 0), float(first["Longitude"] or 0)
        except ValueError:
            lat = lon = 0.0
        rec = {"camis": camis, "name": first["DBA"].strip(), "lat": lat, "lon": lon,
               "building": first["BUILDING"].strip(), "zip": first["ZIPCODE"].strip(),
               "phone": re.sub(r"\D", "", first["PHONE"] or "")[-10:],
               "grade": "", "grade_date": None, "last_inspection": None, "last_score": None,
               "last_critical": 0, "closed_by_dohmh": 0}
        if visits:
            newest = max(visits)
            v = visits[newest]
            actions = " ".join(v["actions"])
            rec.update(last_inspection=newest, last_score=v["score"], last_critical=v["critical"],
                       closed_by_dohmh=int("closed by dohmh" in actions and "re-opened" not in actions))
            graded = [d for d in visits if visits[d]["grade"]]
            if graded:
                g = visits[max(graded, key=lambda d: visits[d]["grade_date"] or d)]
                rec.update(grade=g["grade"], grade_date=g["grade_date"])
        out.append(rec)
    return out


# ------------------------------------------------------------------ storing and reading

def write_db(path, matches: dict[str, dict], meta: dict | None = None) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.execute("""CREATE TABLE inspections (osm_id TEXT PRIMARY KEY, camis TEXT, dohmh_name TEXT, grade TEXT,
        grade_date TEXT, last_inspection TEXT, last_score INTEGER, last_critical INTEGER,
        closed_by_dohmh INTEGER, match_method TEXT, match_confidence TEXT)""")
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO inspections VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (pid, m["record"]["camis"], m["record"]["name"], m["record"]["grade"] or None,
         str(m["record"]["grade_date"]) if m["record"]["grade_date"] else None,
         str(m["record"]["last_inspection"]) if m["record"]["last_inspection"] else None,
         m["record"]["last_score"], m["record"]["last_critical"], m["record"]["closed_by_dohmh"],
         m["method"], m["confidence"]) for pid, m in matches.items()])
    meta = {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "attribution": "NYC Open Data, DOHMH Restaurant Inspection Results", **(meta or {})}
    con.executemany("INSERT INTO meta VALUES (?,?)", list(meta.items()))
    con.commit()
    con.close()
    tmp.replace(path)
    return len(matches)


def lookup(osm_ids: list[str], path=None) -> dict[str, dict]:
    """osm_id -> inspection summary. Places with no confident match are simply absent."""
    path = Path(path) if path else db_path()
    if not path.is_file() or not osm_ids:
        return {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {}
    for i in range(0, len(osm_ids), 500):
        chunk = osm_ids[i:i + 500]
        for r in con.execute(f"SELECT * FROM inspections WHERE osm_id IN ({','.join('?' * len(chunk))})", chunk):
            out[r["osm_id"]] = dict(r)
    con.close()
    return out


# ------------------------------------------------------------------ judging a record

def policy() -> dict:
    import yaml                                    # only needed at run time, never by the build step
    return yaml.safe_load(Path(os.environ.get("FORKCASTER_INSPECTION_POLICY") or POLICY_PATH).read_text())


def assess(rec: dict | None, today: date | None = None, pol: dict | None = None) -> dict:
    """status is A/B/C (newest letter grade), ungraded (inspected, no letter yet), or unknown (no match)."""
    pol = pol or policy()
    today = today or date.today()
    if not rec:
        return {"status": "unknown", "reason": "no matching health inspection record"}
    out = {"status": rec["grade"] or "ungraded", "grade_date": rec["grade_date"],
           "last_inspection": rec["last_inspection"], "last_score": rec["last_score"],
           "critical_violations": rec["last_critical"], "match": rec["match_method"],
           "match_confidence": rec["match_confidence"], "flags": []}
    last = _date_iso(rec["last_inspection"])
    if last and (today - last).days > pol["stale_after_days"]:
        out["flags"].append("inspection is old")
    if rec["closed_by_dohmh"]:
        out["closed_by_dohmh"] = True
        if last and (today - last).days <= pol["closed_exclude_days"]:
            out["exclude"] = "closed by the health department at its last inspection"
    if rec["match_confidence"] != "high":
        out["flags"].append("match not certain")
    return out


def _date_iso(text):
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None
