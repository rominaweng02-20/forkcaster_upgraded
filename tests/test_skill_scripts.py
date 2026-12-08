"""Run each skill script the way skills.py does: JSON on stdin, JSON on stdout."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = [
    {"id": "node/1", "name": "Open Late Trattoria", "kind": "restaurant", "distance_m": 120,
     "opening_hours": "Mo-Su 11:00-23:00", "cuisine": "italian", "diet": {"vegetarian": "yes"},
     "outdoor_seating": "yes"},
    {"id": "node/2", "name": "Closed Sundays Grill", "kind": "restaurant", "distance_m": 300,
     "opening_hours": "Mo-Sa 11:00-23:00", "cuisine": "american"},
    {"id": "node/3", "name": "Mystery Cafe", "kind": "cafe", "distance_m": 450},
]


def run(skill, script, params=None, brief=None, candidates=CANDIDATES):
    path = ROOT / "skills" / skill / "scripts" / script
    payload = {"params": params or {}, "brief": brief or {}, "candidates": candidates}
    done = subprocess.run([sys.executable, str(path)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=20, cwd="/")   # cwd elsewhere: imports must still work
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_hours_check_flags_closed_and_unknown():
    out = run("hours-check", "check_hours.py", params={"when": "2026-12-06T19:00"})   # a Sunday evening
    by_name = {r["name"]: r["status"] for r in out["results"]}
    assert by_name == {"Open Late Trattoria": "open", "Closed Sundays Grill": "closed", "Mystery Cafe": "unknown"}
    assert out["summary"] == {"open": 1, "closed": 1, "unknown": 1}


def test_hours_check_reads_when_from_the_brief():
    out = run("hours-check", "check_hours.py", brief={"when": "2026-12-04T19:00", "duration_hours": 2})
    assert {r["status"] for r in out["results"]} == {"open", "unknown"}


def test_hours_check_asks_when_there_is_no_time():
    assert "error" in run("hours-check", "check_hours.py")
    assert "error" in run("hours-check", "check_hours.py", params={"when": "next friday-ish"})


def test_dietary_check_reports_confidence_and_unrecognized_needs():
    out = run("dietary-check", "check_diet.py", params={"needs": ["vegetarian", "peanut allergy"]})
    assert out["needs"] == ["vegetarian"] and out["not_recognized"] == ["peanut allergy"]
    by_name = {r["name"]: r["overall"] for r in out["results"]}
    assert by_name["Open Late Trattoria"] == "confirmed"
    assert by_name["Mystery Cafe"] == "unknown"


def test_dietary_check_reads_needs_from_the_brief():
    out = run("dietary-check", "check_diet.py", brief={"dietary_needs": ["Vegan"]})
    assert out["needs"] == ["vegan"] and out["summary"] == {"unknown": 3}


def test_occasion_scoring_ranks_and_reports_confidence():
    out = run("occasion-scoring", "score.py", brief={"occasions": ["date_night"], "party_size": 2})
    names = [r["name"] for r in out["results"]]
    assert names[0] == "Open Late Trattoria"                                   # fits kind, walkable, has outdoor seating
    top = out["results"][0]
    assert top["score"] >= out["results"][-1]["score"]
    assert 0 <= top["confidence"] <= 1 and "outdoor_seating" in top["matched"]


def test_occasion_scoring_rejects_unknown_occasions_with_options():
    out = run("occasion-scoring", "score.py", params={"occasions": ["picnic"]})
    assert "error" in out and "date_night" in out["valid_occasions"]


def test_every_skill_folder_has_valid_frontmatter_and_its_scripts():
    import re
    import yaml
    for md in sorted((ROOT / "skills").glob("*/SKILL.md")):
        meta = yaml.safe_load(re.match(r"^---\n(.*?)\n---\n", md.read_text(), re.S).group(1))
        assert meta["name"] == md.parent.name, f"{md}: name must match the folder"
        assert len(meta["description"]) > 40
        assert list((md.parent / "scripts").glob("*.py")), f"{md.parent.name} has no scripts"
