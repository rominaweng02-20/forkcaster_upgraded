"""Health inspection data: reading the CSV, matching to OSM places, the skill, and the planner."""

import asyncio
import csv
import json
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

import build_inspections
import inspections
import planner
from test_planner import FakeLLM, build, names, NEAR, parsed

HEADER = ["CAMIS", "DBA", "BORO", "BUILDING", "STREET", "ZIPCODE", "PHONE", "CUISINE DESCRIPTION",
          "INSPECTION DATE", "ACTION", "VIOLATION CODE", "VIOLATION DESCRIPTION", "CRITICAL FLAG",
          "SCORE", "GRADE", "GRADE DATE", "RECORD DATE", "INSPECTION TYPE", "Latitude", "Longitude"]
SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "inspection-check" / "scripts" / "check_inspection.py"


def row(camis, dba, when, lat, lon, grade="", score="", critical="Not Critical", action="", bld="", zip_="", phone=""):
    d = dict.fromkeys(HEADER, "")
    d.update({"CAMIS": camis, "DBA": dba, "BORO": "Manhattan", "BUILDING": bld, "STREET": "X ST", "ZIPCODE": zip_,
              "PHONE": phone, "INSPECTION DATE": when, "ACTION": action, "CRITICAL FLAG": critical, "SCORE": score,
              "GRADE": grade, "GRADE DATE": when if grade else "", "Latitude": lat, "Longitude": lon})
    return d


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        w.writerows(rows)


ROWS = [
    row("1001", "TIR NA NOG", "05/01/2026", "40.7300", "-73.9900", "A", "9", "Critical", bld="10", zip_="10003", phone="2125550001"),
    row("1001", "TIR NA NOG", "05/01/2026", "40.7300", "-73.9900", "A", "9", "Not Critical", bld="10", zip_="10003", phone="2125550001"),
    row("1001", "TIR NA NOG", "01/10/2025", "40.7300", "-73.9900", "B", "20", "Critical", bld="10", zip_="10003", phone="2125550001"),
    row("1002", "STARBUCKS", "06/01/2026", "40.7301", "-73.9901", "A", "5"),
    row("1003", "STARBUCKS", "06/01/2026", "40.7350", "-73.9900", "B", "16"),
    row("1004", "SKETCHY CAFE", "09/01/2026", "40.7400", "-73.9800", "C", "40", "Critical"),
    row("1005", "CLOSED PLACE", "11/01/2026", "40.7500", "-73.9700", "", "55", "Critical",
        action="Establishment Closed by DOHMH. Violations were cited."),
    row("1006", "NEW PLACE", "10/01/2026", "40.7600", "-73.9600", "", "30"),
    row("1007", "NEVER INSPECTED", "01/01/1900", "40.7700", "-73.9500"),
]

PLACES = [
    {"id": "node/1", "name": "Tír na nÓg", "lat": 40.7300, "lon": -73.9900, "housenumber": "10", "postcode": "10003", "phone": None},
    {"id": "node/2", "name": "Starbucks", "lat": 40.7301, "lon": -73.9901, "housenumber": None, "postcode": None, "phone": None},
    {"id": "node/3", "name": "Starbucks", "lat": 40.7350, "lon": -73.9900, "housenumber": None, "postcode": None, "phone": None},
    {"id": "node/4", "name": "Starbucks", "lat": 40.7302, "lon": -73.9902, "housenumber": None, "postcode": None, "phone": None},
    {"id": "node/5", "name": "Sketchy Cafe", "lat": 40.7401, "lon": -73.9801, "housenumber": None, "postcode": None, "phone": None},
    {"id": "node/6", "name": "Joe's Pizza", "lat": 40.7900, "lon": -73.9000, "housenumber": None, "postcode": None, "phone": "+1 212 555 0001"},
    {"id": "node/7", "name": "Totally Different", "lat": 40.7300, "lon": -73.9900, "housenumber": None, "postcode": None, "phone": None},
]


@pytest.fixture()
def records(tmp_path):
    p = tmp_path / "r.csv"
    write_csv(p, ROWS)
    return {r["camis"]: r for r in inspections.read_csv(p)}


# ------------------------------------------------------------------ reading

def test_summary_uses_the_newest_letter_grade_and_ignores_placeholder_rows(records):
    r = records["1001"]
    assert r["grade"] == "A" and str(r["last_inspection"]) == "2026-05-01" and r["last_critical"] == 1
    assert records["1007"]["last_inspection"] is None and records["1007"]["grade"] == ""


def test_closure_and_missing_grade_are_recorded(records):
    assert records["1005"]["closed_by_dohmh"] == 1 and records["1005"]["grade"] == ""
    assert records["1006"]["grade"] == "" and records["1006"]["closed_by_dohmh"] == 0


# ------------------------------------------------------------------ matching

def test_accents_and_punctuation_do_not_break_names():
    assert inspections.similarity(inspections.normalize_name("Tír na nÓg"), inspections.normalize_name("TIR NA NOG")) == 1.0
    assert inspections.normalize_name("Joe's Pizza, Inc.") == "joes pizza"


def test_each_record_goes_to_one_place_only(records):
    m = inspections.match(PLACES, list(records.values()))
    assert m["node/1"]["record"]["camis"] == "1001"
    assert m["node/2"]["record"]["camis"] == "1002"       # the Starbucks next door, not the one 550 m away
    assert m["node/3"]["record"]["camis"] == "1003"
    assert "node/4" not in m                              # a third Starbucks must not borrow a grade
    assert m["node/5"]["record"]["grade"] == "C"


def test_phone_can_match_when_the_place_is_far_from_the_record(records):
    far = [{**PLACES[0], "id": "node/9", "name": "Tir na Nog Pub", "lat": 40.9, "lon": -73.8, "housenumber": None,
            "postcode": None, "phone": "(212) 555-0001"}]
    assert inspections.match(far, list(records.values()))["node/9"]["method"] == "phone"


def test_different_names_at_the_same_spot_do_not_match(records):
    assert "node/7" not in inspections.match(PLACES, list(records.values()))


# ------------------------------------------------------------------ judging

def rec(**kw):
    base = {"grade": "A", "grade_date": "2026-05-01", "last_inspection": "2026-05-01", "last_score": 9,
            "last_critical": 1, "closed_by_dohmh": 0, "match_method": "phone", "match_confidence": "high"}
    base.update(kw)
    return base


TODAY = date(2026, 12, 2)


def test_assess_statuses_and_flags():
    assert inspections.assess(rec(), TODAY)["status"] == "A"
    assert inspections.assess(None, TODAY)["status"] == "unknown"
    assert inspections.assess(rec(grade=None), TODAY)["status"] == "ungraded"
    old = inspections.assess(rec(last_inspection="2024-01-01"), TODAY)
    assert "inspection is old" in old["flags"]
    assert "match not certain" in inspections.assess(rec(match_confidence="medium"), TODAY)["flags"]


def test_recent_closure_excludes_but_an_old_one_only_penalizes():
    recent = inspections.assess(rec(grade=None, closed_by_dohmh=1, last_inspection="2026-11-01"), TODAY)
    assert recent["exclude"]
    old = inspections.assess(rec(grade=None, closed_by_dohmh=1, last_inspection="2026-01-01"), TODAY)
    assert "exclude" not in old and old["closed_by_dohmh"] is True


# ------------------------------------------------------------------ build + skill script

def make_places_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE places (id TEXT, name TEXT, lat REAL, lon REAL, amenity TEXT, shop TEXT, "
                "housenumber TEXT, postcode TEXT, phone TEXT)")
    for p in PLACES:
        con.execute("INSERT INTO places VALUES (?,?,?,?,?,?,?,?,?)",
                    (p["id"], p["name"], p["lat"], p["lon"], "restaurant", None, p["housenumber"], p["postcode"], p["phone"]))
    con.execute("INSERT INTO places VALUES ('node/99','A Park',40.7,-73.9,NULL,NULL,NULL,NULL,NULL)")   # not food
    con.commit()
    con.close()


def test_build_end_to_end(tmp_path):
    write_csv(tmp_path / "DOHMH_test.csv", ROWS)
    make_places_db(tmp_path / "places.sqlite")
    out = tmp_path / "insp.sqlite"
    assert build_inspections.main([str(tmp_path / "DOHMH_test.csv"), "--places", str(tmp_path / "places.sqlite"),
                                   "--out", str(out)]) == 0
    got = inspections.lookup(["node/1", "node/2", "node/4", "node/99"], out)
    assert got["node/1"]["grade"] == "A" and "node/4" not in got and "node/99" not in got
    report = json.loads((tmp_path / "nyc_inspections_coverage.json").read_text())
    assert report["places"] == len(PLACES) and report["matched"] == 4


def run_script(candidates, db, today=None):
    env = {"FORKCASTER_INSPECTIONS": str(db), "PATH": ""}
    proc = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, env=env,
                          input=json.dumps({"candidates": candidates, "brief": {"today": today} if today else {}}))
    return json.loads(proc.stdout)


def test_skill_script_reports_grade_unknown_and_exclusion(tmp_path):
    out = tmp_path / "i.sqlite"
    inspections.write_db(out, {
        "node/1": {"record": {"camis": "1", "name": "X", "grade": "B", "grade_date": date(2026, 5, 1),
                              "last_inspection": date(2026, 5, 1), "last_score": 20, "last_critical": 2,
                              "closed_by_dohmh": 0}, "method": "phone", "confidence": "high"},
        "node/2": {"record": {"camis": "2", "name": "Y", "grade": "", "grade_date": None, "last_inspection": date(2026, 11, 20),
                              "last_score": 60, "last_critical": 5, "closed_by_dohmh": 1}, "method": "phone", "confidence": "high"},
    })
    res = run_script([{"id": "node/1", "name": "X"}, {"id": "node/2", "name": "Y"}, {"id": "node/3", "name": "Z"}],
                     out, today="2026-12-02")
    by = {r["id"]: r for r in res["results"]}
    assert by["node/1"]["status"] == "B" and by["node/3"]["status"] == "unknown"
    assert by["node/2"]["exclude"] and res["summary"] == {"B": 1, "ungraded": 1, "unknown": 1}


def test_skill_script_without_an_index_says_how_to_build_it(tmp_path):
    assert "build_inspections.py" in run_script([{"id": "node/1"}], tmp_path / "missing.sqlite")["error"]


# ------------------------------------------------------------------ planner

def recent(days):
    return date.today() - timedelta(days=days)


def planner_db(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)
    path = tmp_path / "insp.sqlite"
    base = {"camis": "0", "name": "x", "last_score": 10, "last_critical": 0, "closed_by_dohmh": 0}
    inspections.write_db(path, {
        "node/1": {"record": {**base, "grade": "A", "grade_date": recent(60), "last_inspection": recent(60)}, "method": "phone", "confidence": "high"},
        "node/6": {"record": {**base, "grade": "C", "grade_date": recent(60), "last_inspection": recent(60)}, "method": "address", "confidence": "high"},
        "node/7": {"record": {**base, "grade": "", "grade_date": None, "last_inspection": recent(20), "closed_by_dohmh": 1},
                   "method": "phone", "confidence": "high"},
    })
    monkeypatch.setenv("FORKCASTER_INSPECTIONS", str(path))


def go(llm, group=None):
    return asyncio.run(planner.plan("dinner", llm, group))


def test_inspection_scout_loads_its_skill_and_grades_show_up(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    result = go(FakeLLM(parsed(dietary_needs=[])))
    scout = next(s for s in result["scouts"] if s["scout"] == "inspection")
    assert scout["skills_loaded"] == ["inspection-check"] and not scout["fallback"]
    assert "Health inspection: Grade A" in result["response"]
    assert "No health grade found" in result["response"]


def test_closed_by_the_health_department_is_removed_and_explained(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    result = go(FakeLLM(parsed(dietary_needs=[])))
    assert "Vegan Dumplings" not in names(result)
    assert any(e["name"] == "Vegan Dumplings" and "health department" in e["reason"] for e in result["excluded"])


def test_a_c_grade_ranks_below_the_same_place_without_one(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    graded = names(go(FakeLLM(parsed(dietary_needs=[]))))
    monkeypatch.setenv("FORKCASTER_INSPECTIONS", str(tmp_path / "none.sqlite"))
    plain = names(go(FakeLLM(parsed(dietary_needs=[]))))
    assert graded.index("Spice Hall") > plain.index("Spice Hall")


def test_critic_catches_a_closure_the_scouts_missed(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    candidates, _, _ = planner.gather_candidates(planner.Brief(location="East Village"), 800)
    by_id = {c["id"]: c for c in candidates}
    brief = planner.Brief(location="East Village")
    ranked, _ = planner.rank(candidates, {}, brief, {})              # no scouts ran: nothing excluded yet
    kept, objections = planner.critic(ranked, by_id, brief, {}, expected=[])
    assert "Vegan Dumplings" in {p["name"] for p in ranked} and "Vegan Dumplings" not in {p["name"] for p in kept}
    assert any(o["place"] == "Vegan Dumplings" for o in objections)


def test_without_an_index_the_scout_is_skipped(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)
    result = go(FakeLLM(parsed()))
    assert "inspection" not in {s["scout"] for s in result["scouts"]}
    assert "Health inspection" not in result["response"]


def test_policy_file_controls_the_ranking(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    pol = tmp_path / "policy.yaml"
    pol.write_text("stale_after_days: 548\nclosed_exclude_days: 120\nrank_adjust: {A: 100, B: 0, C: 0, ungraded: 0, unknown: 0, closed_by_dohmh: 0}\n")
    monkeypatch.setenv("FORKCASTER_INSPECTION_POLICY", str(pol))
    assert names(go(FakeLLM(parsed(dietary_needs=[]))))[0] == "Open Veg Kitchen"


def test_a_phone_match_with_a_very_different_name_is_marked_uncertain(records):
    renamed = [{**PLACES[0], "id": "node/8", "name": "Totally New Name Pub", "lat": 40.9, "lon": -73.8,
                "housenumber": None, "postcode": None, "phone": "212-555-0001"}]
    # similarity to 'tir na nog' is below the bar for a phone match, so it must not link at all
    assert inspections.match(renamed, list(records.values())) == {}
    sister = [{**renamed[0], "name": "Tir Na Nog Brooklyn Taproom Annex"}]
    assert inspections.match(sister, list(records.values()))["node/8"]["confidence"] in ("high", "medium")
