import json

import pytest

import skill_runtime
from skills import RunState, load_skill_impl, run_script_impl

# A small skill built just for these tests, so they check the loading mechanics (catalog, load first, run a script,
# block path tricks) without depending on which real skills the project ships.
ROUTE_SCRIPT = 'import json, math, sys\n\ndef haversine_m(a_lat, a_lon, b_lat, b_lon):\n    r = 6371000\n    p1, p2 = math.radians(a_lat), math.radians(b_lat)\n    dp, dl = p2 - p1, math.radians(b_lon - a_lon)\n    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2\n    return 2 * r * math.asin(math.sqrt(h))\n\ndata = json.load(sys.stdin)\norigin = data["brief"]["origin"]\nmax_min = data["params"].get("max_minutes", 15)\nout = []\nfor p in data["candidates"]:\n    minutes = haversine_m(origin["lat"], origin["lon"], p["lat"], p["lon"]) / 80\n    if minutes <= max_min:\n        out.append({"id": p["id"], "name": p["name"], "walk_minutes": round(minutes, 1)})\nprint(json.dumps(sorted(out, key=lambda x: x["walk_minutes"])))\n\n'


@pytest.fixture(autouse=True)
def walking_route(tmp_path, monkeypatch):
    folder = tmp_path / "walking-route"
    (folder / "scripts").mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: walking-route\ndescription: Walking minutes from the origin.\n---\nRun route.py.\n")
    (folder / "scripts" / "route.py").write_text(ROUTE_SCRIPT)
    monkeypatch.setitem(skill_runtime.SKILLS, "walking-route", skill_runtime.Skill("walking-route", "Walking minutes from the origin.", folder))


def make_state():
    return RunState(
        brief={"origin": {"lat": 40.7265, "lon": -73.9815}},
        candidates=[{"id": "a", "name": "Near", "lat": 40.7270, "lon": -73.9820},
                    {"id": "b", "name": "Far", "lat": 40.7600, "lon": -73.9500}])

def test_unknown_skill():
    assert "error" in json.loads(load_skill_impl(make_state(), "nope"))

def test_script_requires_load():
    out = run_script_impl(make_state(), "walking-route", "route.py", "{}")
    assert "error" in json.loads(out)

def test_happy_path():
    s = make_state(); load_skill_impl(s, "walking-route")
    out = json.loads(run_script_impl(s, "walking-route", "route.py", '{"max_minutes": 10}'))
    assert [p["id"] for p in out] == ["a"]

def test_path_traversal_blocked():
    s = make_state(); load_skill_impl(s, "walking-route")
    assert "error" in json.loads(run_script_impl(s, "walking-route", "../SKILL.md", "{}"))

def test_bad_json():
    s = make_state(); load_skill_impl(s, "walking-route")
    assert "error" in json.loads(run_script_impl(s, "walking-route", "route.py", "{oops"))

def test_a_skill_lists_its_bundled_resources_and_serves_them_only_once_loaded():
    from skill_runtime import read_resource_impl, resources
    s = make_state()
    assert "references/evidence-guide.md" in resources("menu-evidence")
    assert "error" in json.loads(read_resource_impl(s, "menu-evidence", "references/evidence-guide.md"))
    assert "references/evidence-guide.md" in load_skill_impl(s, "menu-evidence")
    assert "Quote the sentence" in read_resource_impl(s, "menu-evidence", "references/evidence-guide.md")
    assert s.resources_read == [{"skill": "menu-evidence", "path": "references/evidence-guide.md"}]


def test_resources_cannot_escape_the_skill_folder():
    from skill_runtime import read_resource_impl
    s = make_state(); load_skill_impl(s, "menu-evidence")
    for bad in ("../../planner.py", "SKILL.md", "/etc/passwd", "references/../SKILL.md"):
        assert "error" in json.loads(read_resource_impl(s, "menu-evidence", bad))
