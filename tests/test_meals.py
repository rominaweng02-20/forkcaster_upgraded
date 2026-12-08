"""'Italian dinner' must return restaurants, not cafes or ice cream. The meal decides what is searched."""

import asyncio

import pytest

import occasion_profiles as op
import planner
from test_planner import EV, FakeLLM, FRIDAY_7PM, NEAR, build, obj, parsed

MIXED = NEAR + [
    obj("node/40", 0.0012, "Lucia Trattoria", amenity="restaurant", cuisine="italian", opening_hours="Mo-Su 11:00-23:00"),
    obj("node/41", 0.0013, "Caffe Italia", amenity="cafe", cuisine="italian", opening_hours="Mo-Su 07:00-23:00"),
    obj("node/42", 0.0014, "Gelato Bello", amenity="ice_cream", opening_hours="Mo-Su 11:00-23:00"),
    obj("node/43", 0.0016, "Cupcake Hut", shop="pastry", opening_hours="Mo-Su 11:00-23:00"),
    obj("node/44", 0.0017, "Taps Bar", amenity="bar", opening_hours="Mo-Su 11:00-23:00"),
    obj("node/45", 0.0018, "Plain Cafe", amenity="cafe", opening_hours="Mo-Su 07:00-23:00"),
]


@pytest.fixture()
def db(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, MIXED)
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 20)


def plan(**kw):
    base = dict(dietary_needs=[], party_size=2)
    base.update(kw)
    return asyncio.run(planner.plan("msg", FakeLLM(parsed(**base)), {}))


def kinds(result):
    return {p["kind"] for p in result["recommendations"]}


def test_dinner_means_restaurants_even_for_a_date_night(db):
    result = plan(occasions=["date_night"], meal="dinner")          # date_night alone searches cafes, bars, sweets
    assert result["status"] == "ok" and kinds(result) == {"restaurant"}


def test_without_a_meal_the_occasion_still_decides(db):
    assert "cafe" in kinds(plan(occasions=["date_night"]))


def test_drinks_means_bars(db):
    assert kinds(plan(occasions=["group_meal"], meal="drinks")) <= {"bar", "pub"}


def test_dessert_means_sweets(db):
    got = kinds(plan(occasions=["date_night"], meal="dessert"))
    assert {"ice_cream", "pastry"} <= got and "restaurant" not in got


def test_italian_dinner_returns_italian_restaurants_and_no_dessert_dump(db):
    result = plan(occasions=["date_night"], meal="dinner", cuisine="italian")
    assert [p["name"] for p in result["recommendations"]] == ["Open Veg Kitchen", "Lucia Trattoria"]
    assert not any("showing all" in n for n in result["notes"])


def test_a_category_with_no_cuisine_match_adds_nothing_when_another_has_one(db):
    # with no meal, date_night searches cafes, bars and sweets: only the Italian cafe matches
    result = plan(occasions=["date_night"], cuisine="italian")
    assert {p["name"] for p in result["recommendations"]} == {"Caffe Italia"}


def test_a_cuisine_that_is_nowhere_nearby_is_said_so_and_alternatives_offered(db):
    result = plan(occasions=["group_meal"], meal="dinner", cuisine="ethiopian")
    assert result["status"] == "clarify" and not result.get("recommendations")
    assert "could not find any ethiopian places" in result["response"]
    assert result["request"]["cuisine"] == ""            # the next answer picks a different cuisine for the same outing


def test_no_cuisine_asked_still_shows_the_area(db):
    result = plan(occasions=["group_meal"], meal="dinner")
    assert result["status"] == "ok" and result["recommendations"]


def test_meal_names_are_checked_not_trusted():
    assert op.normalize_meal("Dinner") == "dinner" and op.normalize_meal("midnight snack") == "" and op.normalize_meal(None) == ""


def test_the_meal_sets_the_kinds_that_fit():
    dinner = op.build_profile(["date_night"], 2, 2, False, "dinner")
    assert dinner["kinds"] == ["restaurant"] and dinner["suggested_categories"] == ["restaurant"]
    assert "cafe" in op.build_profile(["date_night"], 2, 2, False)["kinds"]


def test_a_follow_up_keeps_the_meal(db):
    previous = planner.ParsedRequest(location="East Village", when=FRIDAY_7PM, meal="dinner")
    result = asyncio.run(planner.plan("add Sam", FakeLLM(planner.ParsedRequest(same_outing=True, dietary_needs=[])), {}, previous))
    assert result["brief"]["meal"] == "dinner"


# ------------------------------------------------------------------ what the writer is told, and how places read

def test_writer_facts_carry_taste_and_never_crash(db):
    result = plan(meal="dinner")
    pick = {**result["recommendations"][0], "taste": {"score": 0.5, "because": {"name": "Katz", "rating": 9, "member": "Sam",
                                                                                "similarity": 0.8, "same_place": False}}}
    facts = planner.writer_facts(pick)
    assert facts["taste_note"] == "similar to Katz, which Sam rated 9/10" and facts["osm_id"] == pick["osm_id"]


def test_default_reasons_read_naturally():
    assert planner.default_why({"cuisine": "italian", "kind": "cafe", "matched": []}).startswith("An italian cafe.")
    assert planner.default_why({"cuisine": "ice_cream", "kind": "ice cream", "matched": []}).startswith("An ice cream.")
    assert planner.default_why({"cuisine": None, "kind": "ice cream", "matched": []}).startswith("An ice cream (cuisine not listed)")


def test_the_alternatives_are_offered_as_buttons_and_leave_out_the_cuisine_asked_for(db):
    result = plan(occasions=["group_meal"], meal="dinner", cuisine="ethiopian")
    assert "Italian food" in result["choices"] and "Ethiopian food" not in result["choices"]
    assert "Italian" in result["response"]


def test_a_specific_cuisine_is_looked_for_further_out_before_giving_up(tmp_path, monkeypatch):
    far = obj("node/90", 0.015, "Far Burger Joint", amenity="restaurant", cuisine="burger", opening_hours="Mo-Su 11:00-23:00")
    build(tmp_path, monkeypatch, MIXED + [far])                    # about 1.7 km out, beyond the default 800 m
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 20)
    result = plan(occasions=["group_meal"], meal="dinner", cuisine="burger")
    assert result["status"] == "ok" and [p["name"] for p in result["recommendations"]] == ["Far Burger Joint"]
    assert any("No burger places within 800 m" in n and "widened" in n for n in result["notes"])
