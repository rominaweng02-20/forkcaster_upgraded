"""The group-dinner pipeline end to end with a fake model and a tiny synthetic NYC index.

No network, no Gemini. The fake model does what a good scout does: load its skill, run the
script. Other tests make it misbehave on purpose (skip the script, crash, invent an id).
"""

import asyncio
import json
from datetime import datetime

import pytest

import osm_index
import planner
from planner import Brief, ParsedRequest, Pick, Writeup
from skill_runtime import load_skill_impl, run_script_impl

ALWAYS = "Mo-Su 11:00-23:00"
EV = (40.7265, -73.9815)


def obj(osm_id, dlat, name, **tags):
    return osm_id, {"name": name, **tags}, EV[0] + dlat, EV[1]


NEAR = [
    obj("node/1", 0.0010, "Open Veg Kitchen", amenity="restaurant", cuisine="italian",
        opening_hours=ALWAYS, **{"diet:vegetarian": "yes"}),
    obj("node/2", 0.0020, "Early Closer", amenity="restaurant", cuisine="thai",
        opening_hours="Mo-Su 11:00-17:00"),
    obj("node/3", 0.0030, "Late Thai", amenity="restaurant", cuisine="thai",
        opening_hours="Mo-Su 11:00-20:00"),
    obj("node/4", 0.0040, "No Hours Diner", amenity="restaurant", cuisine="american"),
    obj("node/5", 0.0050, "Steak House", amenity="restaurant", cuisine="steak_house",
        opening_hours=ALWAYS, **{"diet:vegetarian": "no"}),
    obj("node/6", 0.0015, "Spice Hall", amenity="restaurant", cuisine="indian", opening_hours=ALWAYS),
    obj("node/7", 0.0025, "Vegan Dumplings", amenity="restaurant", cuisine="chinese",
        opening_hours=ALWAYS, **{"diet:vegan": "yes"}),
    obj("node/8", 0.0035, "Old Regret", amenity="restaurant", cuisine="mexican", opening_hours=ALWAYS),
    ("node/20", {"name": "East Village", "place": "neighbourhood"}, EV[0], EV[1]),
]
FAR = [obj(f"node/{30 + i}", 0.012 + i * 0.001, f"Far Place {i}", amenity="restaurant",
           cuisine="french", opening_hours=ALWAYS) for i in range(3)]

FRIDAY_7PM = "2026-12-04T19:00"


def build(tmp_path, monkeypatch, sample):
    places, gaz = [], []
    for osm_id, tags, lat, lon in sample:
        place, g = osm_index.classify(osm_id, tags, lat, lon)
        if place:
            places.append(place)
        gaz.extend(g)
    path = tmp_path / "t.sqlite"
    osm_index.write_index(path, places, gaz, meta={"source_file": "synthetic"})
    monkeypatch.setenv("FORKCASTER_DB", str(path))
    monkeypatch.setenv("FORKCASTER_ONLINE_FALLBACK", "0")
    monkeypatch.setenv("FORKCASTER_INSPECTIONS", str(tmp_path / "no_inspections.sqlite"))   # off unless a test builds one
    monkeypatch.setenv("FORKCASTER_OUTDOOR", str(tmp_path / "no_outdoor.sqlite"))          # same for outdoor licenses
    monkeypatch.setenv("FORKCASTER_CACHE_DIR", str(tmp_path / "evidence_cache"))           # never share a cache between tests
    osm_index._load_gazetteer.cache_clear()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR)


class FakeLLM:
    """Stands in for the model. A specialist does what a good one does: load each skill, run its script."""

    def __init__(self, parsed, skip=(), crash=(), writeup=None, review=None):
        self.parsed, self.skip, self.crash, self.writeup = parsed, set(skip), set(crash), writeup
        self.review_result = review or planner.Review()
        self.usage = {}
        self.scout_tasks = []          # every skill job a specialist was given, by scout name
        self.specialist_tasks = []     # the specialists that ran
        self.critiques = []

    async def parse_request(self, message, group, previous=None):
        self.previous_seen = previous
        return self.parsed

    async def run_specialist(self, specialist, jobs, state):
        self.specialist_tasks.append(specialist)
        for job in jobs:
            scout = job["scout"]
            self.scout_tasks.append(scout)
            if scout in self.crash:
                raise RuntimeError("model unavailable")
            if scout in self.skip:
                continue                                 # "I think they are all fine." (never loads the skill)
            load_skill_impl(state, job["skill"])
            run_script_impl(state, job["skill"], job["script"], json.dumps(job["params"]))
        return "done"

    async def write(self, brief, shortlist, group, critique=None):
        if critique:
            self.critiques.append(critique)
        return self.writeup or Writeup(picks=[Pick(osm_id=p["osm_id"], why=("Rewritten: " if critique else "Good pick: ") + p["name"])
                                              for p in shortlist])

    async def review(self, brief, picks, whys):
        return self.review_result


def parsed(**kw):
    base = dict(location="East Village", when=FRIDAY_7PM, party_size=6, occasions=["group_meal"],
                dietary_needs=["vegetarian"])
    base.update(kw)
    return ParsedRequest(**base)


def run(llm, group=None):
    return asyncio.run(planner.plan("dinner for six", llm, group))


def names(result):
    return [p["name"] for p in result["recommendations"]]


# ------------------------------------------------------------------ happy path

def test_hard_constraints_remove_bad_places(db):
    result = run(FakeLLM(parsed()))
    assert result["status"] == "ok"
    assert "Early Closer" not in names(result)            # closed at 7pm
    assert "Steak House" not in names(result)             # tagged diet:vegetarian=no
    assert {"Early Closer", "Steak House"} <= {e["name"] for e in result["excluded"]}


def test_best_place_is_open_and_confirmed(db):
    result = run(FakeLLM(parsed()))
    assert names(result)[0] in ("Open Veg Kitchen", "Vegan Dumplings")
    top = result["recommendations"][0]
    assert top["hours"]["status"] == "open" and top["diet"]["overall"] == "confirmed"


def test_unknowns_are_flagged_not_hidden(db, monkeypatch):
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 8)       # show everyone, even low-ranked places
    result = run(FakeLLM(parsed()))
    diner = next(p for p in result["recommendations"] if p["name"] == "No Hours Diner")
    assert "hours not listed" in diner["flags"] and "diet unknown" in diner["flags"]
    assert "Hours not listed. Call ahead to confirm." in result["response"]
    late = next(p for p in result["recommendations"] if p["name"] == "Late Thai")
    assert "closes at 20:00" in late["flags"]


def test_every_scout_loaded_its_skill_dynamically(db):
    result = run(FakeLLM(parsed()))
    loaded = {s["scout"]: s["skills_loaded"] for s in result["scouts"]}
    assert loaded == {"fit": ["occasion-scoring"], "hours": ["hours-check"], "diet": ["dietary-check"]}
    assert not any(s["fallback"] for s in result["scouts"])


def test_scouts_only_run_when_needed(db):
    llm = FakeLLM(parsed(when="", any_time=True, dietary_needs=[]))      # "any time is fine": no hours check
    result = run(llm)
    assert sorted(llm.scout_tasks) == ["fit"]
    assert any("hours were not checked" in n for n in result["notes"])
    assert "No time given" in result["response"]


# ------------------------------------------------------------------ misbehaving model

def test_scout_that_skips_its_script_is_covered_by_code(db):
    result = run(FakeLLM(parsed(), skip=["hours"]))
    hours = next(s for s in result["scouts"] if s["scout"] == "hours")
    assert hours["fallback"] is True
    assert "Early Closer" not in names(result)            # constraint still enforced


def test_scout_that_crashes_does_not_sink_the_plan(db):
    result = run(FakeLLM(parsed(), crash=["fit", "hours", "diet"]))
    assert result["status"] == "ok" and "Early Closer" not in names(result)
    assert all(s["fallback"] for s in result["scouts"])


def test_critic_removes_a_violation_the_scouts_missed(db):
    candidates, origin, _ = planner.gather_candidates(Brief(location="East Village"), 800)
    by_id = {c["id"]: c for c in candidates}
    brief = Brief(location="East Village", when=FRIDAY_7PM, dietary_needs=["vegetarian"])
    reports = {}
    ranked, _ = planner.rank(candidates, reports, brief, {})        # no scouts: nothing is excluded yet
    assert {"Early Closer", "Steak House"} <= {p["name"] for p in ranked}
    kept, objections = planner.critic(ranked, by_id, brief, reports, expected=[])
    assert {"Early Closer", "Steak House"}.isdisjoint(p["name"] for p in kept)
    assert {o["place"] for o in objections if o["type"] == "violation"} == {"Early Closer", "Steak House"}


def test_writer_cannot_add_places_the_tools_never_returned(db):
    bad = Writeup(picks=[Pick(osm_id="node/999", why="Invented Bistro is amazing"),
                         Pick(osm_id="node/1", why="Great for vegetarians")])
    result = run(FakeLLM(parsed(), writeup=bad))
    assert "Invented Bistro" not in result["response"]
    assert names(result)[0] == "Open Veg Kitchen"          # the valid pick leads
    assert "Great for vegetarians" in result["response"]


def test_writer_failure_falls_back_to_data_only_text(db):
    llm = FakeLLM(parsed())
    async def boom(*a, **k):
        raise RuntimeError("no model")
    llm.write = boom
    result = run(llm)
    assert result["status"] == "ok"
    assert "An italian restaurant" in result["response"] and "Good pick" not in result["response"]


# ------------------------------------------------------------------ loop cap and edge cases

def test_too_few_results_widens_the_search_once(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, NEAR[:2] + [NEAR[-1]] + FAR)       # 2 near, 3 about 1.3 km away
    result = run(FakeLLM(parsed(dietary_needs=[])))
    assert result["rounds"] == 2 and any("widened" in n for n in result["notes"])
    assert any(n.startswith("Far Place") for n in names(result))


def test_loop_is_capped_when_nothing_fits(db):
    result = run(FakeLLM(parsed(when="2026-12-04T03:00", dietary_needs=["halal"], cuisine="")))
    assert result["rounds"] <= planner.MAX_ROUNDS
    assert result["status"] in ("ok", "no_results")


def test_no_places_at_all_says_so(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, [NEAR[-1]])
    result = run(FakeLLM(parsed(dietary_needs=[])))
    assert result["status"] == "no_results" and result["rounds"] == planner.MAX_ROUNDS


def test_missing_location_asks_a_question(db):
    result = run(FakeLLM(ParsedRequest(clarify="Where should we meet?")))
    assert result["status"] == "clarify" and "Where" in result["response"]


def test_unknown_place_asks_instead_of_guessing(db):
    result = run(FakeLLM(parsed(location="Atlantis")))
    assert result["status"] == "clarify"


def test_unreadable_time_asks_instead_of_crashing(db):
    result = run(FakeLLM(parsed(when="next friday-ish")))
    assert result["status"] == "clarify"


# ------------------------------------------------------------------ group memory

PROFILES = {
    "a": {"name": "Ana", "favorite_cuisines": ["Italian", "Thai"], "dietary_restrictions": ["Vegetarian"],
          "dislikes": []},
    "b": {"name": "Ben", "favorite_cuisines": ["Thai"], "dietary_restrictions": ["Gluten-free", "nut allergy"],
          "dislikes": ["Mexican"]},
}
FEEDBACK = {"a": [{"restaurant": "Old Regret", "sentiment": "negative", "reason": "slow"}],
            "b": [{"restaurant": "Spice Hall", "sentiment": "positive", "reason": ""}]}


def group():
    return planner.merge_group(["a", "b", "missing"], PROFILES.get, lambda pid: FEEDBACK.get(pid, []))


def test_merge_group_unions_needs_and_flags_what_it_cannot_verify():
    g = group()
    assert [m["name"] for m in g["members"]] == ["Ana", "Ben"]
    assert g["dietary_needs"] == ["vegetarian", "gluten_free"]
    assert g["unverifiable"] == ["nut allergy"]
    assert g["cuisines"][0] == "thai" and g["avoid_names"] == ["old regret"]


def test_group_memory_changes_the_plan(db):
    result = run(FakeLLM(parsed(dietary_needs=[])), group())
    shown = names(result)
    assert "Old Regret" not in shown                       # a member said no before
    assert "nut allergy" in result["response"]             # honest about what we cannot check
    assert set(result["brief"]["dietary_needs"]) == {"vegetarian", "gluten_free"}
    assert {"hours", "diet", "fit"} == {s["scout"] for s in result["scouts"]}


def test_trace_rows_for_the_chat_ui(db):
    rows = planner.trace_for_ui(run(FakeLLM(parsed())))
    assert [r["name"] for r in rows] == ["orchestrator", "Atmosphere Scout", "Logistics Scout", "Food Scout",
                                         "reviewer", "code critic"]
    by = {r["name"]: r for r in rows}
    assert by["Logistics Scout"]["args"]["skills_loaded"] == ["hours-check"]


def test_says_so_when_no_place_is_confirmed_for_the_diet(db):
    result = run(FakeLLM(parsed(dietary_needs=["halal"])))
    assert any("None of these are confirmed for halal" in n for n in result["notes"])
    assert "None of these are confirmed for halal" in result["response"]


def test_pipeline_reads_a_wider_pool_than_the_chat_tool(db, monkeypatch):
    seen = []
    real = planner.tools.search_places
    monkeypatch.setattr(planner.tools, "search_places", lambda *a, **k: (seen.append(a[5:] or k), real(*a, **k))[1])
    run(FakeLLM(parsed()))
    assert seen and all(planner.PER_CATEGORY in (s if isinstance(s, tuple) else (s.get("limit"),)) for s in seen)


def test_a_follow_up_keeps_the_place_and_time(db):
    first = run(FakeLLM(parsed()))
    previous = planner.ParsedRequest(**first["request"])
    assert previous.location and previous.when
    # the model returns only what the follow-up changed; the earlier place and time carry over
    llm = FakeLLM(planner.ParsedRequest(dietary_needs=["vegan"], same_outing=True))
    result = asyncio.run(planner.plan("also add Sam", llm, {}, previous))
    assert llm.previous_seen is previous
    assert result["status"] == "ok" and result["brief"]["location"] == previous.location
    assert result["brief"]["when"] == previous.when


def test_without_history_a_missing_place_is_still_asked_for(db):
    result = asyncio.run(planner.plan("also add Sam", FakeLLM(planner.ParsedRequest()), {}, None))
    assert result["status"] == "clarify"


# ------------------------------------------------------------------ ask, never assume

def ask(parsed_request, previous=None):
    return asyncio.run(planner.plan("msg", FakeLLM(parsed_request), {}, previous))


def earlier(**kw):
    return planner.ParsedRequest(**{"location": "East Village", "when": FRIDAY_7PM, "party_size": 4, **kw})


def test_a_different_outing_inherits_nothing_and_is_asked_for_both(db):
    new = planner.ParsedRequest(party_size=10, occasions=["group_meal"])          # "drinks with 10 people"
    result = ask(new, earlier())
    assert result["status"] == "clarify"
    assert "neighborhood" in result["response"] and "day and time" in result["response"]


def test_the_same_outing_keeps_place_and_time(db):
    result = ask(planner.ParsedRequest(party_size=6, same_outing=True), earlier())
    assert result["status"] == "ok" and result["brief"]["location"] == "East Village"
    assert result["brief"]["when"] == FRIDAY_7PM and result["brief"]["party_size"] == 6


def test_a_model_that_wrongly_says_same_outing_cannot_invent_a_time_it_never_had(db):
    result = ask(planner.ParsedRequest(same_outing=True), earlier(when=""))
    assert result["status"] == "clarify" and "day and time" in result["response"] and "neighborhood" not in result["response"]


def test_a_new_message_with_a_place_but_no_time_asks_only_for_the_time(db):
    result = ask(planner.ParsedRequest(location="Chelsea", when="2026-12-05"), earlier())
    assert result["status"] == "clarify" and "what time on Saturday Dec 5" in result["response"]
    assert "neighborhood" not in result["response"]


def test_answering_the_question_completes_the_plan(db):
    first = ask(planner.ParsedRequest(location="East Village", party_size=10), None)
    assert first["status"] == "clarify"
    pending = planner.ParsedRequest(**first["request"])
    assert pending.clarify                                              # the model is told what it asked
    reply = ask(planner.ParsedRequest(when=FRIDAY_7PM, same_outing=True), pending)
    assert reply["status"] == "ok" and reply["brief"]["location"] == "East Village" and reply["brief"]["party_size"] == 10


def test_a_bare_date_that_restates_the_earlier_day_keeps_the_hour(db):
    result = ask(planner.ParsedRequest(when="2026-12-04", same_outing=True), earlier())
    assert result["status"] == "ok" and result["brief"]["when"] == FRIDAY_7PM


def test_the_model_can_still_ask_its_own_question(db):
    result = ask(planner.ParsedRequest(location="East Village", when=FRIDAY_7PM, clarify="Indoors or outdoors?"))
    assert result["status"] == "clarify" and result["response"] == "Indoors or outdoors?"


# ------------------------------------------------------------------ what each place is

def test_every_pick_says_its_cuisine_and_kind(db, monkeypatch):
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 8)
    text = run(FakeLLM(parsed(dietary_needs=[])))["response"]
    assert "Cuisine: Italian (restaurant)" in text and "Cuisine: Thai (restaurant)" in text


def test_a_place_with_no_cuisine_says_so(tmp_path, monkeypatch):
    sample = [(i, {k: v for k, v in t.items() if k != "cuisine"} if t.get("name") == "Spice Hall" else t, la, lo)
              for i, t, la, lo in NEAR]
    build(tmp_path, monkeypatch, sample)
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 8)
    text = run(FakeLLM(parsed(dietary_needs=[])))["response"]
    assert "Cuisine: not listed in the map data (restaurant)" in text


def test_the_fallback_reason_says_what_the_place_is(db):
    place = {"cuisine": "thai;dessert", "kind": "cafe", "matched": ["walkable"]}
    assert planner.default_why(place) == "A thai, dessert cafe."
    assert planner.default_why({"cuisine": None, "kind": "pub", "matched": []}) == \
        "A pub (cuisine not listed)."


def test_a_failed_writer_is_retried_then_reported(db):
    class Flaky(FakeLLM):
        calls = 0

        async def write(self, brief, shortlist, group):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("model hiccup")
            return await super().write(brief, shortlist, group)

    result = run(Flaky(parsed()))
    assert Flaky.calls == 2 and result["writer_error"] == "" and "Good pick:" in result["response"]

    class Broken(FakeLLM):
        async def write(self, brief, shortlist, group):
            raise RuntimeError("quota exceeded")

    result = run(Broken(parsed()))
    assert result["status"] == "ok" and "quota exceeded" in result["writer_error"]
    assert any("writer model did not return reasons" in n for n in result["notes"])
    assert any(r["name"] == "writer" for r in planner.trace_for_ui(result))


def test_clean_why_drops_group_talk_for_a_couple():
    b = planner.Brief(location="x", party_size=2)
    assert planner.clean_why("Great for your group meal.", b) == ""
    assert planner.clean_why("A quiet Italian spot.", b) == "A quiet Italian spot."
    assert planner.clean_why("Fits a big table.", planner.Brief(location="x", party_size=8)) == "Fits a big table."


def test_writer_hears_health_grade_only_when_it_is_a_caution():
    base = {"osm_id": "n1", "name": "A", "cuisine": None, "distance_m": 1, "matched": [], "missed": [], "unknown": [],
            "hours": None, "diet": None}
    assert planner.writer_facts({**base, "inspection": {"status": "A"}})["health_grade"] is None
    assert planner.writer_facts({**base, "inspection": {"status": "B"}})["health_grade"] == "B"


# ------------------------------------------------------------------ same outing / follow-on / different outing

def test_a_follow_on_stop_keeps_place_and_people_and_is_timed_after_the_earlier_plan(db):
    follow = planner.ParsedRequest(meal="dinner", follow_on=True, after_previous=True)      # "after the date night, ..."
    result = ask(follow, earlier(occasions=["date_night"], party_size=2))
    assert result["status"] == "ok"
    assert result["brief"]["location"] == "East Village" and result["brief"]["party_size"] == 2
    assert result["brief"]["occasions"] == ["date_night"] and result["brief"]["meal"] == "dinner"
    assert result["brief"]["when"] == "2026-12-04T21:00"                    # 19:00 dinner + its 2 hours
    assert any("right after your earlier plan" in n for n in result["notes"])


def test_a_follow_on_chains_from_the_stop_before_it():
    first = earlier(occasions=["date_night"], party_size=2, meal="dessert", when="2026-12-04T21:00", duration_hours=1)
    out = planner.carry_over(planner.ParsedRequest(meal="drinks", follow_on=True, after_previous=True), first)
    assert out.when == "2026-12-04T22:00" and out.location == "East Village"


def test_a_follow_on_without_after_asks_only_for_the_time_and_keeps_the_place(db):
    result = ask(planner.ParsedRequest(meal="dessert", follow_on=True), earlier())
    assert result["status"] == "clarify" and "neighborhood" not in result["response"] and "day and time" in result["response"]
    assert result["request"]["location"] == "East Village"


def test_a_follow_on_keeps_an_explicit_time():
    out = planner.carry_over(planner.ParsedRequest(meal="dessert", follow_on=True, when="2026-12-04T22:30", after_previous=True), earlier())
    assert out.when == "2026-12-04T22:30" and out.location == "East Village"


def test_a_follow_on_does_not_inherit_the_earlier_meal_or_cuisine():
    out = planner.carry_over(planner.ParsedRequest(meal="dessert", follow_on=True, after_previous=True),
                             earlier(meal="dinner", cuisine="italian", wants_outdoor=True))
    assert out.meal == "dessert" and out.cuisine == "" and not out.wants_outdoor


def test_neither_flag_still_inherits_nothing(db):
    result = ask(planner.ParsedRequest(meal="dessert"), earlier())
    assert result["status"] == "clarify" and "neighborhood" in result["response"]


# ------------------------------------------------------------------ "a group dinner" with nobody counted

def test_a_group_dinner_with_no_headcount_asks_how_many(db):
    result = ask(planner.ParsedRequest(location="Columbus Circle", when=FRIDAY_7PM, occasions=["group_meal"], meal="dinner"))
    assert result["status"] == "clarify" and "how many people" in result["response"]
    assert "neighborhood" not in result["response"] and "day and time" not in result["response"]


def test_the_question_asks_for_everything_missing_at_once(db):
    result = ask(planner.ParsedRequest(occasions=["group_meal"]))
    assert all(w in result["response"] for w in ("neighborhood", "how many people", "day and time"))


def test_a_headcount_or_several_profiles_or_a_date_night_need_no_question(db):
    assert ask(planner.ParsedRequest(location="East Village", when=FRIDAY_7PM, occasions=["group_meal"], party_size=8))["status"] == "ok"
    two = {"members": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]}
    done = asyncio.run(planner.plan("msg", FakeLLM(planner.ParsedRequest(location="East Village", when=FRIDAY_7PM, occasions=["group_meal"])), two))
    assert done["status"] == "ok" and done["brief"]["party_size"] == 2
    assert ask(planner.ParsedRequest(location="East Village", when=FRIDAY_7PM, occasions=["date_night"], meal="dinner"))["status"] == "ok"


# ------------------------------------------------------------------ what the writer is told

def _place(**kw):
    base = {"osm_id": "n1", "name": "A", "cuisine": "greek", "distance_m": 100, "matched": ["kind_fits", "walkable"],
            "missed": ["wheelchair"], "unknown": ["wheelchair", "outdoor_seating", "reservations"],
            "hours": {"status": "open"}, "diet": {"overall": "unknown"}, "inspection": {"status": "A"}}
    return {**base, **kw}


def test_the_writer_is_not_told_about_gaps_nobody_asked_about():
    facts = planner.writer_facts(_place(), planner.Brief(location="x", party_size=2))
    assert "no_data_for" not in facts and "does_not_fit" not in facts and "diet" not in facts
    assert "health_grade" not in facts and facts["fits"] == ["kind_fits"]


def test_the_writer_hears_about_the_gaps_the_group_asked_about():
    brief = planner.Brief(location="x", party_size=2, wants_outdoor=True, dietary_needs=["vegan"])
    facts = planner.writer_facts(_place(), brief)
    assert facts["no_data_for"] == ["outdoor_seating"] and facts["diet"] == "unknown"
    assert planner.writer_facts(_place(inspection={"status": "B"}), brief)["health_grade"] == "B"


def test_a_group_dinner_that_the_model_flags_as_uncounted_asks_how_many_even_without_the_group_occasion(db):
    result = ask(planner.ParsedRequest(location="Columbus Circle", when=FRIDAY_7PM, occasions=["date_night"], party_unknown=True))
    assert result["status"] == "clarify" and "how many people" in result["response"]
    assert ask(planner.ParsedRequest(location="East Village", when=FRIDAY_7PM, meal="dinner", party_unknown=True, party_size=6))["status"] == "ok"


# ------------------------------------------------------------------ what sets each place apart

def _pick(i, name, dist, cuisine, outdoor="no", hours=None, **kw):
    return {"osm_id": i, "name": name, "distance_m": dist, "cuisine": cuisine, "outdoor_seating": outdoor,
            "hours": hours or {"status": "open", "closes_at": "22:00", "opening_hours": "Mo-Su 11:00-22:00"},
            "matched": [], "missed": [], "unknown": [], "diet": None, "inspection": {"status": "A"}, **kw}


FIVE = [_pick("a", "Brasserie", 268, "french", outdoor="yes"),
        _pick("b", "Flame", 307, "greek;diner", hours={"status": "open", "closes_at": "00:00", "opening_hours": "24/7"}),
        _pick("c", "Guan", 294, "cuban", hours={"status": "open", "closes_at": "01:00", "opening_hours": "Mo-Su 12:00-01:00"}),
        _pick("d", "Donburiya", 331, "japanese"),
        _pick("e", "Robert", 74, "american")]


def test_each_place_gets_contrasts_with_the_other_picks():
    d = planner.differentiators(FIVE, planner.Brief(location="x"), {"cuisines": ["japanese"]})
    assert any("closest" in x and "74" in x for x in d["e"])
    assert "the only pick with outdoor seating" in d["a"]
    assert "open 24 hours" in d["b"] and "open latest" not in " ".join(d["b"])
    assert any("open latest" in x and "01:00" in x for x in d["c"])
    assert "the only pick matching a favorite cuisine of the group" in d["d"] and any("farthest" in x for x in d["d"])
    assert any("only french place in this list" in x for x in d["a"])
    assert all(len(v) <= 4 for v in d.values())


def test_a_single_pick_has_nothing_to_contrast_with():
    assert planner.differentiators(FIVE[:1], planner.Brief(location="x")) == {"a": []}


def test_a_shared_cuisine_is_not_called_the_only_one():
    two = [_pick("a", "A", 100, "thai"), _pick("b", "B", 120, "thai;noodles")]
    assert not any("only" in x for v in planner.differentiators(two, planner.Brief(location="x")).values() for x in v)


def test_the_writer_is_given_the_contrasts_and_can_still_be_told_to_vary(db):
    seen = {}

    class Spy(FakeLLM):
        async def write(self, brief, shortlist, group, critique=None):
            seen.setdefault("facts", [planner.writer_facts(p, brief) for p in shortlist])
            return await super().write(brief, shortlist, group, critique)

    run(Spy(parsed()))
    assert any(f["stands_out_for"] for f in seen["facts"])


def test_reasons_that_read_alike_are_found():
    whys = {"a": "A greek diner suiting a drink and a bite.", "b": "A cuban spot suiting a drink and a bite tonight.",
            "c": "A japanese place suiting a drink and a bite.", "d": "A greek bakery with its own oven."}
    found = planner.repeated_wording(whys)
    assert set(found) == {"b", "c"} or set(found) >= {"c"}
    assert planner.repeated_wording({"a": "Quiet French bistro by the park.", "b": "Late-night Cuban room with live music."}) == {}


def test_two_reasons_that_open_the_same_way_send_the_second_back_once(db):
    class Same(FakeLLM):
        async def write(self, brief, shortlist, group, critique=None):
            if critique:
                self.critiques.append(critique)
                return Writeup(picks=[Pick(osm_id=p["osm_id"], why=f"Rewritten with its own angle for {p['name']}.") for p in shortlist])
            return Writeup(picks=[Pick(osm_id=p["osm_id"], why=f"A lovely place to eat, number {i}.") for i, p in enumerate(shortlist)])

    llm = Same(parsed())
    result = run(llm)
    assert llm.critiques and all(o.type == "repetitive" for c in llm.critiques for o in c)
    assert any("Rewritten with its own angle" in l for l in result["response"].splitlines())
    assert not any("Reviewer flag" in n for n in result["notes"])        # a style fix needs no note for the reader


def test_the_fallback_description_keeps_the_contrast():
    p = _pick("a", "A", 100, "greek", matched=["kind_fits"], stands_out=["open 24 hours"], kind="diner")
    assert "Compared with the other picks: open 24 hours." in planner.default_why(p, planner.Brief(location="x"))


# ------------------------------------------------------------------ writer guards

def test_occasion_codes_never_reach_the_reader():
    b = planner.Brief(location="x", party_size=5)
    assert planner.clean_why("A cuban restaurant suiting group_meal and date_night.", b) == "A cuban restaurant suiting group meal and date night."


def test_a_wrong_or_needless_health_claim_is_dropped_by_code():
    a, b = _pick("a", "Pazza", 610, "italian"), _pick("b", "Bricola", 709, "italian", inspection={"status": "B"})
    a["inspection"] = {"status": "A"}
    whys = {"a": "Wood-fired pizza and pasta. Having outdoor seating, though health inspection grade B applies.",
            "b": "Open late. Health inspection grade B is a trade-off to note.",
            "c": "It lacks the health inspection grade found elsewhere. A French bistro."}
    c = _pick("c", "Cognac", 268, "french", inspection={"status": "A"})
    out = planner.enforce_health_claims(whys, [a, b, c])
    assert out["a"] == "Wood-fired pizza and pasta." and out["c"] == "A French bistro."
    assert "grade B" in out["b"]                                                   # a real B grade may be mentioned


def test_the_wrong_letter_is_dropped_even_for_a_graded_place():
    p = _pick("a", "A", 1, "x", inspection={"status": "C"})
    assert planner.enforce_health_claims({"a": "Fine room. Grade B inspection."}, [p]) == {"a": "Fine room."}


def test_filler_cross_references_and_health_slips_go_back_to_the_writer():
    picks = [_pick("a", "Cafe Paradiso", 1, "italian"), _pick("b", "Bricola", 2, "italian")]
    picks[0]["inspection"] = picks[1]["inspection"] = {"status": "A"}
    found = planner.style_objections({"a": "Pizza. It stands out as the closest.", "b": "Pasta, unlike Café Paradiso. Grade A."}, picks)
    by = {(o.osm_id, o.detail[:12]) for o in found}
    assert ("a", "Avoid the ph") in by and ("b", "Do not name ") in by and ("b", "Do not menti") in by
    assert all(o.type == "repetitive" for o in found)                              # style fixes add no 'Reviewer flag' note


def test_a_bad_health_sentence_from_the_writer_never_reaches_the_response(db):
    class Wrong(FakeLLM):
        async def write(self, brief, shortlist, group, critique=None):
            return Writeup(picks=[Pick(osm_id=p["osm_id"], why=f"Good food at {p['name']}. Health inspection grade B applies.") for p in shortlist])

    result = run(Wrong(parsed()))
    assert "grade B applies" not in result["response"] and "Good food at" in result["response"]


def test_a_false_contrast_claim_is_dropped_and_a_true_one_kept():
    a = _pick("a", "A", 96, "italian", stands_out=["the closest of these picks (96 m)"])
    b = _pick("b", "B", 130, "italian", stands_out=[])
    out = planner.enforce_contrast_claims({"a": "Gelato. Closest of the picks, 96 m away.", "b": "A bakery. Closest of the picks, 130 m away."}, [a, b])
    assert out == {"a": "Gelato. Closest of the picks, 96 m away.", "b": "A bakery."}
    c = _pick("c", "C", 1, "x", stands_out=["open latest of these picks (until 04:00)"])
    assert planner.enforce_contrast_claims({"c": "Pizza. Open latest of these picks, until 04:00. The only pick with outdoor seating."}, [c]) == {"c": "Pizza. Open latest of these picks, until 04:00."}


def test_outdoor_seating_is_called_licensed_only_with_a_city_license():
    osm = _pick("a", "A", 1, "x", outdoor="yes")
    lic = _pick("b", "B", 2, "y", outdoor="yes", outdoor_license="sidewalk")
    none = _pick("c", "C", 3, "z")
    d = planner.differentiators([osm, none], planner.Brief(location="x"))
    assert "the only pick with outdoor seating" in d["a"]
    assert "the only pick with licensed outdoor seating" in planner.differentiators([lic, none], planner.Brief(location="x"))["b"]


def test_a_dropped_reason_never_duplicates_a_place(db):
    """Regression: a reason the code removes (here a wrong health claim) left the place listed twice."""
    class Slips(FakeLLM):
        async def write(self, brief, shortlist, group, critique=None):
            return Writeup(picks=[Pick(osm_id=p["osm_id"], why="Health inspection grade B applies.") for p in shortlist])

    result = run(Slips(parsed()))
    ids = [p["osm_id"] for p in result["recommendations"]]
    assert ids and len(ids) == len(set(ids))
    assert result["response"].count("1. **") == 1 and len(result["response"].split("**")) // 2 == len(ids)


def test_for_two_people_only_the_group_sentence_is_dropped():
    b = planner.Brief(location="x", party_size=2)
    assert planner.clean_why("Handmade pasta in a quiet room. Good for a group meal.", b) == "Handmade pasta in a quiet room."
    assert planner.clean_why("Good for a group meal.", b) == ""


def test_the_fallback_description_has_no_jargon():
    p = _pick("a", "A", 100, "", matched=["kind_fits", "walkable"], kind="restaurant")
    assert planner.default_why(p, planner.Brief(location="x", party_size=2)) == "A restaurant (cuisine not listed)."


def test_a_solo_request_is_planned_for_one_not_a_default_of_two(db):
    out = run(FakeLLM(parsed(party_size=0, occasions=["date"], dietary_needs=[])),
              {"members": [{"id": "p1", "name": "Romina"}], "dietary_needs": [], "ratings": []})
    assert out["response"].startswith("Shortlist for 1 near")


def test_the_answer_carries_structured_cards_with_a_google_maps_link(db):
    out = run(FakeLLM(parsed()), None)
    view = out["view"]
    assert view["cards"] and view["heading"].startswith("Shortlist for")
    first = view["cards"][0]
    assert first["rank"] == 1 and first["name"] and first["hours"]
    assert first["maps_url"].startswith("https://www.google.com/maps/search/?api=1&query=")
    assert all(c["name"] in out["response"] for c in view["cards"])        # the text and the cards say the same thing


def test_maps_url_falls_back_to_coordinates():
    assert planner.maps_url({"name": "", "lat": 40.7, "lon": -74.0}).endswith("query=40.7,-74.0")
    assert planner.maps_url({}) is None


def test_map_tags_are_shown_in_plain_words():
    assert planner._plain_tag("diet:vegan=yes") == "tagged vegan in the map data"
    assert planner._plain_tag("diet:vegetarian=only") == "tagged vegetarian only in the map data"
    assert "diet:" not in planner._plain_tag("diet:gluten_free=limited")


def test_the_answer_records_when_each_agent_ran_so_the_fanout_can_be_drawn(db):
    out = run(FakeLLM(parsed()), None)
    spans = out["timeline"]
    stages = [s["stage"] for s in spans]
    assert "Gatekeeper" in stages and "Stage 1" in stages and "Critic" in stages and "Writer" in stages
    stage_one = [s for s in spans if s["stage"] == "Stage 1"]
    assert len(stage_one) == 3 and all(s["parallel"] for s in stage_one)             # three specialists, side by side
    assert {s["agent"] for s in stage_one} == {"Food Scout", "Atmosphere Scout", "Logistics Scout"}
    assert all(s["end"] >= s["start"] >= 0 for s in spans)


# ------------------------------------------------------------------ a reason may only name cuisines the data supports

LEITAO = {"osm_id": "n/1", "name": "Leitao", "cuisine": "portuguese", "about": ""}


def test_a_cuisine_the_place_is_not_tagged_with_is_dropped():
    whys = {"n/1": "A Portuguese restaurant fitting date night, serving Italian food. It is the only Portuguese place in this list."}
    out = planner.enforce_cuisine_claims(whys, [LEITAO])
    assert out["n/1"] == "It is the only Portuguese place in this list." and "Italian" not in out["n/1"]


def test_cuisines_the_data_supports_are_kept():
    ok = {"osm_id": "n/2", "name": "Sakura", "cuisine": "sushi;ramen", "about": "Family-run Korean-Japanese kitchen"}
    text = "A Japanese spot for sushi and ramen. It also nods to Korean cooking."
    assert planner.enforce_cuisine_claims({"n/2": text}, [ok])["n/2"] == text          # sushi implies Japanese; the site names Korean


def test_a_place_with_no_cuisine_data_cannot_be_given_one():
    bare = {"osm_id": "n/3", "name": "Corner Cafe", "cuisine": None, "about": ""}
    out = planner.enforce_cuisine_claims({"n/3": "A friendly French cafe. Open until midnight."}, [bare])
    assert out["n/3"] == "Open until midnight."


def test_the_writer_is_told_favorites_are_about_people_not_places():
    import llm_agents
    src = open(llm_agents.__file__).read()
    assert "group_favorite_cuisines describe the people" in src


def test_every_step_names_its_agent_what_it_did_and_a_plain_summary(db):
    rows = planner.trace_for_ui(run(FakeLLM(parsed()), None))
    assert rows and all(r["agent"] and r["action"] and r["summary"] and "args" in r and "result" in r for r in rows)
    assert {"Orchestrator", "Food Scout", "Atmosphere Scout", "Logistics Scout", "Reviewer", "Code critic"} <= {r["agent"] for r in rows}
    food = next(r for r in rows if r["agent"] == "Food Scout")
    assert food["summary"].startswith("Loaded ") and "Found:" in food["summary"]
    assert [r["name"] for r in rows if r["agent"] == "Orchestrator"] == ["orchestrator"]      # the old names stay for anything that reads them


def test_a_scout_summary_becomes_a_short_phrase():
    assert planner._brief({"diet": {"unknown": 2}, "taste": {"likely_like": 12, "no_history": 48}}) == "diet: 2 unknown; taste: 12 likely like, 48 no history"


# ------------------------------------------------------------------ vague requests get a clarifying question

@pytest.mark.vague
def test_a_vague_request_asks_what_the_user_is_in_the_mood_for(db):
    result = ask(earlier())                                     # place, time and party, but no meal, cuisine or occasion
    assert result["status"] == "clarify" and "in the mood for" in result["response"]
    assert "Dinner" in result["choices"] and any("Surprise" in c for c in result["choices"])
    assert "neighborhood" not in result["response"]              # only what is missing is asked


@pytest.mark.vague
def test_the_vague_question_is_combined_with_other_missing_details(db):
    result = ask(planner.ParsedRequest(when=FRIDAY_7PM, party_size=2))
    assert result["status"] == "clarify" and "neighborhood" in result["response"] and "in the mood for" in result["response"]


@pytest.mark.vague
@pytest.mark.parametrize("fields", [{"meal": "dinner"}, {"cuisine": "thai"}, {"occasions": ["date_night"]},
                                    {"dietary_needs": ["vegan"]}, {"wants_outdoor": True}, {"no_preference": True}])
def test_a_request_with_any_preference_is_not_vague(db, fields):
    assert not planner.too_vague(earlier(**fields))


@pytest.mark.vague
def test_a_plain_group_meal_is_still_vague_but_a_reply_to_the_question_is_not(db):
    assert planner.too_vague(earlier(occasions=["group_meal"]))
    asked = earlier(clarify="What are you in the mood for?")
    assert not planner.too_vague(earlier(), asked)               # asked once, never twice


def test_the_gatekeeper_is_told_that_surprise_me_waives_the_question():
    import inspect
    import llm_agents
    src = inspect.getsource(llm_agents)
    assert "no_preference" in src and "surprise me" in src.lower()


def test_the_page_shows_the_choices_of_a_clarifying_question_as_buttons():
    html = open(__import__("pathlib").Path(__file__).parent.parent / "index.html").read()
    assert "data.choices" in html


# ------------------------------------------------------------------ questions about ForkCaster itself

class AboutLLM(FakeLLM):
    def __init__(self, parsed, answer="OpenStreetMap and NYC Open Data."):
        super().__init__(parsed)
        self.answer, self.asked = answer, []

    async def about(self, message, group):
        self.asked.append(message)
        return self.answer


def test_a_question_about_the_data_is_answered_without_planning_or_asking_for_a_neighborhood(db):
    llm = AboutLLM(ParsedRequest(route="about"))
    result = asyncio.run(planner.plan("where does the local map data come from?", llm, {}))
    assert result["status"] == "answer" and result["route"] == "about"
    assert "OpenStreetMap" in result["response"] and "neighborhood" not in result["response"]
    assert llm.asked == ["where does the local map data come from?"]
    assert "recommendations" not in result


def test_an_about_question_leaves_a_pending_clarification_waiting_for_its_answer(db):
    waiting = earlier(clarify="What are you in the mood for?")
    result = asyncio.run(planner.plan("what data are you using?", AboutLLM(ParsedRequest(route="about")), {}, waiting))
    assert result["request"]["clarify"] == "What are you in the mood for?" and result["request"]["location"] == "East Village"


def test_the_trace_shows_the_about_agent(db):
    result = asyncio.run(planner.plan("how were you built?", AboutLLM(ParsedRequest(route="about")), {}))
    agents = [r["agent"] for r in planner.trace_for_ui(result)]
    assert agents == ["Gatekeeper", "About agent"]


def test_the_fact_sheet_names_every_data_source_and_the_limits():
    facts = planner.about_facts()
    for must in ("OpenStreetMap", "NYC Open Data", "DOHMH", "sidewalk", "Nominatim", "Gemini", "Cloud Run", "unknown", "Limits"):
        assert must in facts
    assert "Yelp" not in facts                                   # not used, so never claimed


def test_the_gatekeeper_and_the_about_agent_are_told_to_stay_on_the_fact_sheet():
    import inspect
    import llm_agents
    src = inspect.getsource(llm_agents)
    assert "route: 'about'" in src and "FACT SHEET" in src and "Say only what the fact sheet or a tool returned" in src


# ------------------------------------------------------------------ the about agent's lookups

def test_how_it_decides_returns_the_real_rules_from_the_config_files():
    import about
    occ = about.explain("occasions")
    assert "date_night" in occ["rules"] and "kind_fits" in occ["rules"]
    rank = about.explain("ranking")
    assert "taste:" in rank["rules"] and "closed_by_dohmh" in rank["rules"]   # ranking.yaml and the inspection policy
    assert "favorite_at_or_above" in about.explain("taste")["rules"]
    assert "topics" in about.explain("nonsense") and "error" in about.explain("nonsense")


GROUP_WITH_PROFILES = {
    "members": [{"id": "p1", "name": "Romina"}],
    "profiles": [{"name": "Romina", "favorite_cuisines": ["italian"], "dietary_restrictions": ["vegetarian"],
                  "dislikes": ["loud"], "budget": "$$", "atmosphere": "quiet"}],
    "ratings": [{"member": "Romina", "name": "Via Carota", "rating": 9, "note": "great pasta"},
                {"member": "Romina", "name": "Chain Cafe", "rating": 3, "note": "slow"}],
    "dietary_needs": ["vegetarian"], "cuisines": ["italian"], "avoid_names": ["chain cafe"],
}


def test_my_profile_lists_the_saved_preferences_and_ratings():
    import about
    out = about.profiles_view(GROUP_WITH_PROFILES)
    me = out["people"][0]
    assert me["favorite_cuisines"] == ["italian"] and me["dietary_restrictions"] == ["vegetarian"] and me["budget"] == "$$"
    assert me["top_rated"][0] == {"place": "Via Carota", "rating": 9, "note": "great pasta"}
    assert me["lowest_rated"][0]["place"] == "Chain Cafe" and out["combined_for_planning"]["avoid"] == ["chain cafe"]
    assert "No profile" in about.profiles_view({})["note"]


def test_my_memory_lists_the_notes_saved_for_each_person(tmp_path, monkeypatch):
    import about
    import memory_files
    monkeypatch.setenv("FORKCASTER_MEMORY_DIR", str(tmp_path))
    memory_files.write("p1", "quiet rooms", "Prefers quiet rooms", "user", "Likes quiet places for dinner.")
    out = about.memory_view({"members": [{"id": "p1", "name": "Romina"}]})
    assert out["Romina"][0]["name"] == "quiet rooms" and "quiet places" in out["Romina"][0]["text"]
    assert "No profile" in about.memory_view({})["note"]


def test_the_lookups_the_about_agent_made_show_in_the_trace(db):
    class WithCalls(AboutLLM):
        last_about_calls = [{"name": "my_profile", "args": {}, "result": "{}"}]

    result = asyncio.run(planner.plan("what are my preferences?", WithCalls(ParsedRequest(route="about")), {}))
    steps = planner.trace_for_ui(result)
    assert [s["agent"] for s in steps] == ["Gatekeeper", "About agent", "About agent"] and steps[-1]["action"] == "looked up my_profile"


def test_the_about_agent_is_told_to_use_its_lookups():
    import inspect
    import llm_agents
    src = inspect.getsource(llm_agents)
    for name in ("how_it_decides", "my_profile", "my_memory"):
        assert name in src


# ------------------------------------------------------------------ "give me more options" shows different places

def _plan_again(previous_result, parsed_next, group=None):
    prev = ParsedRequest(**previous_result["request"])
    return asyncio.run(planner.plan("give me more options", FakeLLM(parsed_next), group or {}, prev))


def test_more_options_lists_different_places_and_remembers_everything_shown(db, monkeypatch):
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 2)
    first = asyncio.run(planner.plan("dinner", FakeLLM(parsed(party_size=2, dietary_needs=[])), {}))
    second = _plan_again(first, ParsedRequest(more=True, same_outing=True))
    third = _plan_again(second, ParsedRequest(more=True, same_outing=True))
    shown = [set(names(r)) for r in (first, second, third)]
    assert first["status"] == second["status"] == "ok" and shown[0] and shown[1]
    assert not (shown[0] & shown[1]) and not (shown[0] & shown[2]) and not (shown[1] & shown[2])      # nothing repeats
    assert second["view"]["heading"].startswith("More places") and first["view"]["heading"].startswith("Shortlist")
    ids = {p["osm_id"] for r in (first, second, third) for p in r["recommendations"]}
    assert set(third["request"]["seen_ids"]) == ids and third["request"]["more"] is False
    assert second["request"]["location"] == "East Village" and second["request"]["party_size"] == 2   # the search itself is kept


def test_more_options_keeps_the_cuisine_and_needs_of_the_search(db):
    first = asyncio.run(planner.plan("thai", FakeLLM(parsed(party_size=2, dietary_needs=[], cuisine="thai")), {}))
    prev = ParsedRequest(**first["request"])
    carried = planner.carry_over(ParsedRequest(more=True), prev)
    assert carried.cuisine == "thai" and carried.location == "East Village" and carried.seen_ids == prev.seen_ids


def test_more_options_when_everything_was_shown_says_so_instead_of_repeating(db, monkeypatch):
    monkeypatch.setattr(planner, "MAX_RADIUS_M", 800)
    result = asyncio.run(planner.plan("dinner", FakeLLM(parsed(party_size=2, dietary_needs=[])), {}))
    prev = ParsedRequest(**result["request"])
    while True:
        result = asyncio.run(planner.plan("more", FakeLLM(ParsedRequest(more=True, same_outing=True)), {}, prev))
        if result["status"] != "ok":
            break
        assert not (set(names(result)) & set(prev.seen_ids))
        prev = ParsedRequest(**result["request"])
    assert result["status"] == "no_results" and "everything I found" in result["response"]


def test_a_different_search_forgets_what_was_shown(db):
    first = asyncio.run(planner.plan("dinner", FakeLLM(parsed(party_size=2, dietary_needs=[])), {}))
    prev = ParsedRequest(**first["request"])
    assert prev.seen_ids
    assert planner.carry_over(ParsedRequest(location="SoHo", seen_ids=["node/1"]), prev).seen_ids == []


def test_the_gatekeeper_is_told_that_more_options_is_a_new_search():
    import inspect
    import llm_agents
    src = inspect.getsource(llm_agents)
    assert "- more: true when the user asks for additional or different options" in src and "more=true, never a question" in src


def test_a_group_of_four_or_more_gets_the_logistics_scout_reading_for_group_dining():
    brief = lambda n: planner.Brief(location="x", party_size=n)
    assert planner.evidence_topics(brief(4))["logistics"] == ["groups"]
    assert planner.evidence_topics(brief(3))["logistics"] == []


def test_mood_buttons_only_offer_what_fits_the_hour():
    assert planner.mood_choices("2026-12-11T19:00") == ["Dinner", "Drinks", planner.SURPRISE]
    assert "Brunch" not in planner.mood_choices("2026-12-11T19:00") and "Dinner" not in planner.mood_choices("2026-12-11T08:00")
    assert planner.mood_choices("2026-12-11T08:00") == ["Breakfast", "Coffee", planner.SURPRISE]
    assert planner.mood_choices("2026-12-11T10:30") == ["Breakfast", "Brunch", "Coffee", planner.SURPRISE]
    assert planner.mood_choices("2026-12-11T13:00") == ["Brunch", "Lunch", "Coffee", planner.SURPRISE]
    assert planner.mood_choices("2026-12-11T15:30") == ["Coffee", "Dessert", "Drinks", planner.SURPRISE]
    assert planner.mood_choices("2026-12-11T23:00") == ["Drinks", "Dessert", planner.SURPRISE]
    assert planner.mood_choices("2026-12-11T02:00") == ["Drinks", "Dessert", planner.SURPRISE]


def test_mood_buttons_show_everything_when_no_time_is_given():
    assert planner.mood_choices(None) == planner.MOODS and planner.mood_choices("2026-12-11") == planner.MOODS
    assert planner.mood_choices("not a time") == planner.MOODS


@pytest.mark.vague
def test_a_vague_request_at_7pm_is_not_offered_brunch_but_a_dateless_one_gets_every_choice(db):
    evening = ask(earlier())                                              # Friday 7pm
    assert evening["choices"] == ["Dinner", "Drinks", planner.SURPRISE]
    morning = ask(earlier(when=FRIDAY_7PM.replace("19:00", "09:30")))
    assert "Brunch" in morning["choices"] and "Dinner" not in morning["choices"]
