"""profiles.yaml is the single source of truth for occasions, criteria and cuisines."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import occasion_profiles as op
import tools

SCORE = Path(__file__).resolve().parents[1] / "skills" / "occasion-scoring" / "scripts" / "score.py"


@pytest.fixture()
def custom(tmp_path, monkeypatch):
    """Point everything at an edited copy of the real file."""
    data = yaml.safe_load(op.DEFAULT_PATH.read_text())

    def use(edit):
        edit(data)
        path = tmp_path / "profiles.yaml"
        path.write_text(yaml.safe_dump(data))
        monkeypatch.setenv("FORKCASTER_PROFILES", str(path))
        op.reload()
        return path
    yield use
    monkeypatch.delenv("FORKCASTER_PROFILES", raising=False)
    op.reload()


def run_score(places, **params):
    proc = subprocess.run([sys.executable, str(SCORE)], capture_output=True, text=True,
                          input=json.dumps({"params": params, "candidates": places}))
    return json.loads(proc.stdout)


def test_shipped_file_is_valid_and_matches_what_search_supports():
    for occ, p in op.occasions().items():
        for cat in p["categories"]:
            assert cat in tools.CATEGORY_TAGS, f"{occ}: category '{cat}' is not searchable"


def test_tools_have_no_copy_of_the_data():
    assert tools.OCCASION_PROFILES is op.occasions()
    assert tools.CUISINE_ALIASES is op.cuisines()


def test_a_new_occasion_needs_only_a_yaml_edit(custom):
    def add(d):
        d["occasions"]["team_farewell"] = {"criteria": {"large_party": 5, "reservations": 2, "kind_fits": 2},
                                           "kinds": ["restaurant"], "categories": ["restaurant"]}
    custom(add)
    out = run_score([{"id": "a", "name": "A", "kind": "restaurant", "capacity": "30", "reservation": "yes"}],
                    occasions=["team farewell"], party_size=12)
    assert out["results"][0]["score"] == 100 and "team_farewell" in out["occasions"]


def test_changing_a_weight_changes_the_ranking(custom):
    cafe = {"id": "c", "name": "Cafe", "kind": "cafe", "internet_access": "wlan", "distance_m": 2000}
    bar = {"id": "b", "name": "Bar", "kind": "bar", "internet_access": "no", "distance_m": 100}
    before = [r["id"] for r in run_score([cafe, bar], occasions=["work_session"])["results"]]
    custom(lambda d: d["occasions"]["work_session"]["criteria"].update(wifi=0.5, walkable=9))
    after = [r["id"] for r in run_score([cafe, bar], occasions=["work_session"])["results"]]
    assert before[0] == "c" and after[0] == "b"


def test_adjustments_come_from_the_file(custom):
    assert op.build_profile(["group_meal"], 8, 2, False)["criteria"]["large_party"] == 4
    custom(lambda d: d["adjustments"].__setitem__(0, {"when": {"party_size_gte": 5}, "do": {"set_min": {"large_party": 9}}}))
    assert op.build_profile(["group_meal"], 8, 2, False)["criteria"]["large_party"] == 9
    rainy = op.build_profile(["date_night"], 2, 2, True)
    assert "outdoor_seating" not in rainy["criteria"] and rainy["max_walk_m"] == 500


def test_missing_or_garbled_data_is_unknown_not_false():
    profile = op.build_profile(["group_meal"], 6, 2, False)
    assert op.evaluate("large_party", {}, profile) is None
    assert op.evaluate("large_party", {"capacity": "many"}, profile) is None
    assert op.evaluate("large_party", {"capacity": "10"}, profile) is True
    assert op.evaluate("large_party", {"capacity": 4}, profile) is False


@pytest.mark.parametrize("edit, message", [
    (lambda d: d["occasions"]["date_night"]["criteria"].update(karaoke=3), "no rule"),
    (lambda d: d["criteria"]["wifi"].pop("field"), "needs 'field'"),
    (lambda d: d["criteria"]["wifi"].update(eq="yes"), "exactly one"),
    (lambda d: d["criteria"]["walkable"].update(lte={"ref": "nope"}), "unknown value"),
    (lambda d: d["occasions"]["date_night"]["criteria"].update(wifi=0), "positive"),
    (lambda d: d["occasions"]["date_night"].pop("categories"), "categories"),
    (lambda d: d["adjustments"][1]["do"]["add"].update(typo=1), "unknown criterion"),
    (lambda d: d["adjustments"][0]["when"].update(party_sise_gte=1), "unknown key"),
])
def test_a_typo_in_the_file_fails_loudly(custom, edit, message):
    with pytest.raises(op.ProfileError, match=message):
        custom(edit)
        op.load()
