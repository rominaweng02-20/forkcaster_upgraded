"""Beli-style ratings: stored per profile, turned into a taste guess, used to rank new places."""

import asyncio

import pytest

import memory
import planner
import taste
from test_planner import FakeLLM, NEAR, build, parsed

CFG = taste.config()
SAM = {"member": "Sam", "osm_id": "n/9", "name": "Katz", "cuisine": "deli;sandwich", "kind": "restaurant", "rating": 9}
BAD_PUB = {"member": "Sam", "osm_id": "n/8", "name": "Sad Pub", "cuisine": None, "kind": "pub", "rating": 2}


# ------------------------------------------------------------------ the guess

def test_a_similar_place_to_a_loved_one_scores_positive_and_names_why():
    g = taste.group_scores({"id": "n/1", "name": "Deli Two", "cuisine": "deli", "kind": "restaurant"}, [SAM], CFG)
    assert g["score"] > CFG["mention_at"] and g["because"]["name"] == "Katz" and g["because"]["member"] == "Sam"


def test_a_similar_place_to_a_hated_one_scores_negative():
    g = taste.group_scores({"id": "n/2", "name": "Other Pub", "kind": "pub"}, [BAD_PUB], CFG)
    assert g["score"] < -CFG["mention_at"]


def test_nothing_comparable_means_no_guess_not_a_zero():
    g = taste.group_scores({"id": "n/3", "name": "Thai Cafe", "cuisine": "thai", "kind": "cafe"}, [SAM, BAD_PUB], CFG)
    assert g == {"status": "no_history", "score": None}


def test_the_same_place_counts_more_than_a_similar_one():
    same = taste.group_scores({"id": "n/9", "name": "Katz", "cuisine": "deli;sandwich", "kind": "restaurant"}, [SAM], CFG)
    like = taste.group_scores({"id": "n/1", "name": "Deli Two", "cuisine": "deli", "kind": "restaurant"}, [SAM], CFG)
    assert same["because"]["same_place"] and same["score"] > like["score"]


def test_a_chain_with_the_same_name_is_recognized_elsewhere():
    g = taste.group_scores({"id": "n/77", "name": "katz", "cuisine": None, "kind": None}, [SAM], CFG)
    assert g["status"] == "ok" and g["because"]["similarity"] == CFG["same_name"]


def test_the_group_averages_over_members_who_have_history():
    ann = {**SAM, "member": "Ann", "rating": 2}
    place = {"id": "n/1", "name": "Deli Two", "cuisine": "deli", "kind": "restaurant"}
    both = taste.group_scores(place, [SAM, ann], CFG)
    assert both["members_with_history"] == 2 and abs(both["score"]) < taste.group_scores(place, [SAM], CFG)["score"]


# ------------------------------------------------------------------ memory

@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    memory.init_db()
    return memory.create_profile("Sam", ["thai"], "Any", [], "Any", [])


def test_ratings_come_back_best_first_and_rerating_replaces(store):
    memory.add_rating(store, "Katz", 9, osm_id="n/9", cuisine="deli", kind="restaurant")
    memory.add_rating(store, "Sad Pub", 2, osm_id="n/8", kind="pub")
    memory.add_rating(store, "Katz", 7, osm_id="n/9", cuisine="deli", kind="restaurant", note="line was long")
    rows = memory.get_ratings(store)
    assert [(r["restaurant"], r["rating"]) for r in rows] == [("Katz", 7.0), ("Sad Pub", 2.0)]
    assert rows[0]["note"] == "line was long"


def test_ratings_outside_one_to_ten_are_refused(store):
    for bad in (0, 11, -3):
        with pytest.raises(ValueError):
            memory.add_rating(store, "Katz", bad)
    with pytest.raises(ValueError):
        memory.add_rating(store, "  ", 5)


def test_a_place_without_an_id_is_remembered_by_name(store):
    memory.add_rating(store, "Corner Bistro", 8)
    memory.add_rating(store, "corner  bistro", 4)
    assert [(r["restaurant"], r["rating"]) for r in memory.get_ratings(store)] == [("corner  bistro", 4.0)]
    assert memory.delete_rating(store, None, "Corner Bistro") and memory.get_ratings(store) == []


def test_an_old_database_gets_the_ratings_table(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.db"
    sqlite3.connect(path).executescript("create table profiles(profile_id text primary key, name text, favorite_cuisines text,"
                                        " budget text, dietary_restrictions text, atmosphere text, dislikes text, created_at text)")
    monkeypatch.setattr(memory, "DB_PATH", path)
    assert memory.get_ratings("nobody") == []


def test_merge_group_carries_ratings_and_drops_what_someone_hated(store):
    memory.add_rating(store, "Sad Pub", 2, osm_id="n/8", kind="pub")
    memory.add_rating(store, "Katz", 9, osm_id="n/9")
    group = planner.merge_group([store], memory.get_profile, memory.get_feedback, memory.get_ratings)
    assert {r["name"] for r in group["ratings"]} == {"Sad Pub", "Katz"} and group["ratings"][0]["member"] == "Sam"
    assert group["avoid_names"] == ["sad pub"]


# ------------------------------------------------------------------ in the plan

def thai(rating):
    return {"member": "Sam", "osm_id": "node/99", "name": "Bangkok Place", "cuisine": "thai",
            "kind": "restaurant", "rating": rating}


def go(monkeypatch, group):
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 8)
    llm = FakeLLM(parsed(dietary_needs=[], party_size=2))
    return asyncio.run(planner.plan("dinner", llm, group)), llm


@pytest.fixture()
def db(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)


def test_no_ratings_no_taste_scout(db, monkeypatch):
    result, llm = go(monkeypatch, {})
    assert "taste" not in llm.scout_tasks and "Your taste" not in result["response"]


def test_a_loved_cuisine_moves_similar_places_up_and_says_why(db, monkeypatch):
    base, _ = go(monkeypatch, {})
    result, llm = go(monkeypatch, {"ratings": [thai(10)]})
    assert "taste" in llm.scout_tasks
    score = lambda r, name: next(p for p in r["recommendations"] if p["name"] == name)["rank_score"]
    assert score(result, "Late Thai") > score(base, "Late Thai")
    assert "Your taste: similar to Bangkok Place, which you rated 10/10" in result["response"]


def test_a_disliked_cuisine_moves_similar_places_down(db, monkeypatch):
    base, _ = go(monkeypatch, {})
    result, _ = go(monkeypatch, {"ratings": [thai(1)]})
    score = lambda r, name: next(p for p in r["recommendations"] if p["name"] == name)["rank_score"]
    assert score(result, "Late Thai") < score(base, "Late Thai")
    assert "so ranked lower" in result["response"]


def test_a_place_rated_very_low_is_dropped(db, monkeypatch):
    result, _ = go(monkeypatch, {"avoid_names": ["late thai"]})
    assert "Late Thai" not in [p["name"] for p in result["recommendations"]]
    assert any(e["name"] == "Late Thai" for e in result["excluded"])


def test_the_taste_scout_failing_does_not_break_the_plan(db, monkeypatch):
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 8)
    llm = FakeLLM(parsed(dietary_needs=[], party_size=2), crash=["taste"])
    result = asyncio.run(planner.plan("dinner", llm, {"ratings": [thai(10)]}))
    scout = next(s for s in result["scouts"] if s["scout"] == "taste")
    assert result["status"] == "ok" and scout["fallback"]          # the code ran the skill's script itself
    assert "Your taste:" in result["response"]


# ------------------------------------------------------------------ the profile learns

def test_the_profile_learns_what_a_person_rates_highly_and_low(store):
    memory.add_rating(store, "Lucia", 9, osm_id="n/1", cuisine="italian;pizza", kind="restaurant")
    memory.add_rating(store, "Luigi", 8.5, osm_id="n/2", cuisine="italian", kind="restaurant")
    memory.add_rating(store, "Sad Pub", 2, osm_id="n/3", cuisine="pub_food", kind="pub")
    memory.add_rating(store, "Okay Place", 6, osm_id="n/4", cuisine="thai", kind="restaurant")     # middling: no signal
    learned = memory.learned_profile(store)
    assert learned["rated"] == 4
    assert learned["loves"][0] == {"name": "italian", "count": 2} and {"name": "pizza", "count": 1} in learned["loves"]
    assert learned["avoids"] == [{"name": "pub_food", "count": 1}] and learned["kinds_loved"] == [{"name": "restaurant", "count": 2}]
    assert not any(x["name"] == "thai" for x in learned["loves"] + learned["avoids"])


def test_high_ratings_join_the_group_favorites_and_lift_those_cuisines(store):
    memory.add_rating(store, "Lucia", 9, osm_id="n/1", cuisine="italian;pizza", kind="restaurant")
    group = planner.merge_group([store], memory.get_profile, memory.get_feedback, memory.get_ratings)
    assert group["cuisines"][:3] == ["thai", "italian", "pizza"] or {"italian", "pizza"} <= set(group["cuisines"])


# ------------------------------------------------------------------ only say "like X" when it is substantive

def test_both_being_restaurants_is_not_a_likeness():
    cowgirl = {"member": "Ro", "osm_id": "n/5", "name": "Cowgirl", "cuisine": "tex-mex", "kind": "restaurant", "rating": 10}
    g = taste.group_scores({"id": "n/6", "name": "Thai Place", "cuisine": "thai", "kind": "restaurant"}, [cowgirl], CFG)
    assert g == {"status": "no_history", "score": None}


def test_a_shared_patio_or_nearby_alone_is_not_enough():
    rated = {"member": "Ro", "osm_id": "n/5", "name": "Cowgirl", "cuisine": "tex-mex", "kind": "restaurant", "outdoor": "yes",
             "lat": 40.7, "lon": -74.0, "rating": 10}
    place = {"id": "n/6", "name": "Thai Place", "cuisine": "thai", "kind": "restaurant", "outdoor_seating": "yes", "lat": 40.7, "lon": -74.0}
    assert taste.similarity(place, rated, CFG) == 0.0


def test_the_note_carries_over_when_the_new_place_has_what_they_liked():
    rated = {"member": "Ro", "osm_id": "n/5", "name": "Cowgirl", "cuisine": "tex-mex", "kind": "restaurant", "rating": 10,
             "note": "amazing patio"}
    place = {"id": "n/6", "name": "Corner Bistro", "cuisine": "french", "kind": "restaurant", "outdoor_seating": "yes"}
    g = taste.group_scores(place, [rated], CFG)
    assert g["status"] == "ok" and any("outdoor seating" in r and "{liked}" in r for r in g["because"]["reasons"])
    assert not any("amazing" in r for r in g["because"]["reasons"])        # the note is never quoted back
    assert taste.group_scores({**place, "outdoor_seating": "no"}, [rated], CFG)["score"] is None


def test_cuisine_plus_area_and_meal_are_named_as_reasons():
    rated = {"member": "Ro", "osm_id": "n/5", "name": "Cowgirl", "cuisine": "tex-mex;mexican", "kind": "restaurant", "rating": 9,
             "lat": 40.7300, "lon": -74.0000, "meal": "dinner"}
    place = {"id": "n/6", "name": "Taco Spot", "cuisine": "mexican", "kind": "restaurant", "lat": 40.7305, "lon": -74.0000}
    g = taste.group_scores(place, [rated], CFG, {"meal": "dinner"})
    reasons = " ".join(g["because"]["reasons"])
    assert "same cuisine (mexican)" in reasons and "away from it" in reasons and "dinner" in reasons


def test_meal_of_uses_the_named_meal_else_the_hour():
    assert taste.meal_of("Brunch", None) == "brunch"
    assert taste.meal_of(None, "2026-12-04T17:00") == "dinner"
    assert taste.meal_of(None, None) == ""


def test_ratings_remember_where_and_for_which_meal(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "r.db")
    memory.init_db()
    memory.init_ratings()
    import sqlite3
    cols = {r[1] for r in sqlite3.connect(tmp_path / "r.db").execute("PRAGMA table_info(ratings)")}
    assert {"lat", "lon", "meal"} <= cols


def test_a_ramen_note_matches_a_ramen_place_by_name_of_the_dish_not_a_vague_country():
    rated = {"member": "Ro", "osm_id": "n/5", "name": "Jin Ramen", "cuisine": None, "kind": "restaurant", "rating": 7.5,
             "note": "Amazing vegetarian ramen"}
    g = taste.group_scores({"id": "n/6", "name": "Kyuramen", "cuisine": "ramen", "kind": "restaurant"}, [rated], CFG)
    assert "also serves ramen" in " ".join(g["because"]["reasons"]) and "same cuisine" not in " ".join(g["because"]["reasons"])
    sushi = taste.group_scores({"id": "n/7", "name": "Dragon", "cuisine": "sushi;ramen", "kind": "restaurant"}, [rated], CFG)
    assert "also serves ramen" in " ".join(sushi["because"]["reasons"])


def _pick(solo, member="Romina"):
    return {"taste": {"score": 0.6, "solo": solo, "because": {"name": "Jin Ramen", "rating": 7.5, "member": member, "same_place": False,
            "reasons": ["same cuisine (ramen)", "also has outdoor seating, which {liked} there"]}}}


def test_one_person_is_addressed_as_you():
    line = planner._taste_line(_pick(True))
    assert line == "similar to Jin Ramen, which you rated 7.5/10: same cuisine (ramen); also has outdoor seating, which you liked there"


def test_a_group_uses_names():
    line = planner._taste_line(_pick(False, "Jude"))
    assert "which Jude rated 7.5/10" in line and "which Jude liked there" in line and "you" not in line


def test_a_very_alike_place_is_never_called_the_place_you_rated():
    """Regression: cuisine + kind + note + area + meal could add up to 1.0, which was read as 'the very same place',
    so a new sushi spot said 'you rated this 10/10 before'."""
    rated = {"name": "Sushi Nakazawa", "osm_id": "node/1", "cuisine": "japanese;sushi", "kind": "sushi_bar", "outdoor": "yes",
             "rating": 10, "note": "amazing omakase", "lat": 40.7, "lon": -74.0, "meal": "dinner", "member": "Romina"}
    new = {"id": "node/2", "name": "Different Sushi", "cuisine": "japanese;sushi", "kind": "sushi_bar", "outdoor_seating": "yes",
           "lat": 40.7005, "lon": -74.0005}
    sim, _ = taste.similarity_detail(new, rated, CFG, {"meal": "dinner"})
    assert 0.8 < sim < 1.0                                                        # very alike, but not the same place
    g = taste.group_scores(new, [rated], CFG, {"meal": "dinner"})
    assert g["status"] == "ok" and g["because"]["same_place"] is False
    again = taste.group_scores({**new, "id": "node/1"}, [rated], CFG, {"meal": "dinner"})
    assert again["because"]["same_place"] is True


def test_the_card_line_says_rated_this_only_for_the_place_actually_rated():
    import planner
    alike = {"taste": {"score": 0.8, "solo": True, "because": {"name": "Sushi Nakazawa", "rating": 10, "member": "Romina",
                                                                "same_place": False, "reasons": ["same cuisine (sushi)"]}}}
    line = planner._taste_line(alike)
    assert line.startswith("similar to Sushi Nakazawa") and "rated this" not in line
    same = {"taste": {"score": 0.8, "solo": True, "because": {"name": "Sushi Nakazawa", "rating": 10, "member": "Romina",
                                                               "same_place": True, "reasons": []}}}
    assert planner._taste_line(same) == "you rated this 10/10 before"
