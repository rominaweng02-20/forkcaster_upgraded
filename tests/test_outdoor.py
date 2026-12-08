"""Outdoor dining licenses: reading the city file, matching, enriching places, and the planner."""

import asyncio
import csv
import json
import sqlite3
from datetime import date

import pytest

import build_outdoor
import outdoor
import planner
from test_planner import FakeLLM, NEAR, build, names, parsed

HEADER = ["Business Legal Name", "Assumed Name(s)", "Street", "City", "Borough", "Postcode", "License Type",
          "License Status", "License Issue Date", "License Expiration Date", "Latitude", "Longitude"]


def row(legal, assumed, street, zip_, kind, status="Issued", expires="09/18/2030 11:59:59 PM", lat="40.7300", lon="-73.9900"):
    return dict(zip(HEADER, [legal, assumed, street, "NEW YORK", "Manhattan", zip_, kind, status,
                             "09/18/2026 10:04:37 AM", expires, lat, lon]))


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        w.writerows(rows)


ROWS = [
    row("SOFIAS 143 INC.", "SOFIA'S OF LITTLE ITALY", "143 MULBERRY STREET", "10013", "Sidewalk", lat="40.7188", lon="-73.9976"),
    row("SOFIAS 143 INC.", "SOFIA'S OF LITTLE ITALY", "143 MULBERRY STREET", "10013", "Roadway", expires="10/01/2030 11:59:59 PM",
        lat="40.7188", lon="-73.9976"),
    row("OLD LLC", "OLD PLACE", "1 EXPIRED AVENUE", "10001", "Sidewalk", expires="01/01/2020 11:59:59 PM"),
    row("REVOKED LLC", "REVOKED PLACE", "2 REVOKED AVENUE", "10001", "Sidewalk", status="Revoked"),
    row("QUEENS CORP", "QUEENS GRILL", "50-22 39 AVENUE", "11104", "Sidewalk", lat="40.7440", lon="-73.9200"),
]


@pytest.fixture()
def records(tmp_path):
    p = tmp_path / "d.csv"
    write_csv(p, ROWS)
    return outdoor.read_csv(p, today=date(2026, 12, 2))


def test_one_record_per_address_with_all_seating_types(records):
    assert len(records) == 2                                        # expired and revoked licenses are dropped
    sofia = next(r for r in records if r["building"] == "143")
    assert sofia["types"] == {"sidewalk", "roadway"} and str(sofia["expires"]) == "2030-10-01"
    assert next(r for r in records if r["zip"] == "11104")["building"] == "50-22"


def place(pid, name, **kw):
    return {"id": pid, "name": name, "lat": 40.7300, "lon": -73.9900, "housenumber": None, "postcode": None,
            "phone": None, "outdoor_seating": None, **kw}


def test_matches_by_address_or_by_name_and_distance(records):
    places = [place("node/1", "Sofia's of Little Italy", housenumber="143", postcode="10013", lat=40.7188, lon=-73.9976),
              place("node/2", "Queens Grill", lat=40.7441, lon=-73.9201),
              place("node/3", "Some Other Cafe", lat=40.7188, lon=-73.9976)]
    got = outdoor.match(places, records)
    assert got["node/1"]["method"] == "address" and got["node/2"]["method"] == "name+distance"
    assert "node/3" not in got


def test_the_legal_name_counts_as_an_alias(records):
    p = [place("node/1", "Sofias 143", lat=40.7188, lon=-73.9976)]
    assert "node/1" in outdoor.match(p, records)


def build_db(tmp_path, matched):
    path = tmp_path / "o.sqlite"
    rec = {"name": "X", "types": {"sidewalk"}, "expires": date(2030, 9, 18), "issued": date(2026, 9, 18)}
    outdoor.write_db(path, {pid: {"record": {**rec, **extra}, "method": "address", "confidence": conf}
                            for pid, (extra, conf) in matched.items()})
    return path


def test_enrich_fills_gaps_but_keeps_the_osm_tag_and_records_the_source(tmp_path):
    path = build_db(tmp_path, {"a": ({}, "high"), "b": ({}, "high"), "c": ({}, "high")})
    cands = [place("a", "A"), place("b", "B", outdoor_seating="yes"), place("c", "C", outdoor_seating="no"),
             place("d", "D"), place("e", "E", outdoor_seating="yes")]
    assert outdoor.enrich(cands, path) == 2                          # a (no tag) and c (tag said no)
    src = {c["id"]: c.get("outdoor_source") for c in cands}
    assert src == {"a": "nyc_license", "b": "osm+nyc_license", "c": "nyc_license", "d": None, "e": "osm"}
    assert cands[3]["outdoor_seating"] is None                       # no evidence: stays unknown, not "no"


def test_descriptions_say_what_the_license_means(tmp_path):
    path = build_db(tmp_path, {"a": ({"types": {"sidewalk", "roadway"}}, "high"), "b": ({}, "medium")})
    cands = [place("a", "A"), place("b", "B"), place("e", "E", outdoor_seating="yes"), place("f", "F")]
    outdoor.enrich(cands, path)
    assert outdoor.describe(cands[0]) == "Licensed by the city for roadway and sidewalk seating, license runs to 2030-09"
    assert "match not certain" in outdoor.describe(cands[1])
    assert outdoor.describe(cands[2]) == "Outdoor seating listed in OpenStreetMap"
    assert outdoor.describe(cands[3]) is None


def test_build_end_to_end(tmp_path):
    write_csv(tmp_path / "Dining_Out_test.csv", [row("S INC", "SOFIAS", "143 MULBERRY STREET", "10013", "Sidewalk", expires="09/18/2030 11:59:59 PM")])
    con = sqlite3.connect(tmp_path / "places.sqlite")
    con.execute("CREATE TABLE places (id TEXT, name TEXT, lat REAL, lon REAL, amenity TEXT, shop TEXT, housenumber TEXT, "
                "postcode TEXT, phone TEXT, outdoor_seating TEXT)")
    con.execute("INSERT INTO places VALUES ('node/1','Sofias',40.73,-73.99,'restaurant',NULL,'143','10013',NULL,NULL)")
    con.execute("INSERT INTO places VALUES ('node/2','Tagged Place',40.7,-73.9,'restaurant',NULL,NULL,NULL,NULL,'yes')")
    con.commit()
    con.close()
    out = tmp_path / "out.sqlite"
    assert build_outdoor.main([str(tmp_path / "Dining_Out_test.csv"), "--places", str(tmp_path / "places.sqlite"), "--out", str(out)]) == 0
    assert "node/1" in outdoor.lookup(["node/1", "node/2"], out)
    report = json.loads((tmp_path / "nyc_outdoor_coverage.json").read_text())
    assert report["new_from_license"] == 1 and report["either_source"] == 2


# ------------------------------------------------------------------ planner

def planner_db(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)
    monkeypatch.setenv("FORKCASTER_OUTDOOR", str(build_db(tmp_path, {"node/6": ({"types": {"sidewalk"}}, "high")})))


def go(llm):
    return asyncio.run(planner.plan("dinner", llm, {}))


def test_licensed_outdoor_seating_is_shown_with_its_source(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    result = go(FakeLLM(parsed(dietary_needs=[])))
    spice = next(p for p in result["recommendations"] if p["name"] == "Spice Hall")
    assert spice["outdoor_seating"] == "yes"
    assert "Outdoor: Licensed by the city for sidewalk seating" in result["response"]


def test_asking_for_outdoor_lifts_licensed_places_and_flags_the_rest(tmp_path, monkeypatch):
    planner_db(tmp_path, monkeypatch)
    plain = names(go(FakeLLM(parsed(dietary_needs=[]))))
    wanted = go(FakeLLM(parsed(dietary_needs=[], wants_outdoor=True)))
    assert names(wanted).index("Spice Hall") <= plain.index("Spice Hall") and names(wanted)[0] == "Spice Hall"
    other = next(p for p in wanted["recommendations"] if p["name"] != "Spice Hall")
    assert "outdoor not confirmed" in other["flags"]
    assert "Outdoor: not confirmed, ask when you book" in wanted["response"]


def test_without_the_index_nothing_changes(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)
    result = go(FakeLLM(parsed(dietary_needs=[])))
    assert "Outdoor:" not in result["response"]


def test_ranking_yaml_controls_the_hours_adjustments(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)
    pol = tmp_path / "ranking.yaml"
    pol.write_text("hours: {open: 0, closes_during_visit: 0, unknown: 60}\ndiet: {}\ngroup: {favorite_cuisine: 0, liked_before: 0}\n"
                   "outdoor_requested: {confirmed: 0}\n")
    monkeypatch.setenv("FORKCASTER_RANKING", str(pol))
    assert names(go(FakeLLM(parsed(dietary_needs=[]))))[0] == "No Hours Diner"
