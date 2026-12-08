"""The team: an orchestrator, three specialists with their own skills, a reviewer, and the code critic."""

import asyncio

import pytest

import planner
from planner import Objection, Review
from test_planner import FRIDAY_7PM, NEAR, FakeLLM, build, names, parsed

SITES = {"node/1": "https://veg.example/", "node/6": "https://spice.example/"}


@pytest.fixture()
def team(tmp_path, monkeypatch):
    sample = [(i, {**t, "website": SITES[i]} if i in SITES else t, la, lo) for i, t, la, lo in NEAR]
    build(tmp_path, monkeypatch, sample)
    pages = tmp_path / "pages"
    pages.mkdir()
    monkeypatch.setenv("FORKCASTER_FIXTURE_DIR", str(pages))
    (pages / "veg.example.html").write_text("<p>A cozy, candlelit room for two. Vegan options nightly.</p>")
    (pages / "spice.example.html").write_text("<p>Loud and buzzing every night.</p>")
    monkeypatch.setattr(planner, "SHORTLIST_SIZE", 8)


def go(llm, group=None, previous=None):
    return asyncio.run(planner.plan("msg", llm, group or {}, previous))


# ------------------------------------------------------------------ who does what

def test_the_three_specialists_get_different_skills(team):
    llm = FakeLLM(parsed(dietary_needs=["vegetarian"], party_size=2, occasions=["date_night"], meal="dinner"))
    result = go(llm)
    team_of = {s["scout"]: s["specialist"] for s in result["scouts"]}
    assert team_of["diet"] == "food" and team_of["fit"] == "atmosphere" and team_of["hours"] == "logistics"
    assert set(llm.specialist_tasks) == {"food", "atmosphere", "logistics"}
    assert len(set(team_of.values())) == 3


def test_the_orchestrator_records_mode_memory_and_skills(team):
    result = go(FakeLLM(parsed(party_size=2, dietary_needs=[])), {"members": [{"id": "1", "name": "Sam"}], "ratings": []})
    o = result["orchestrator"]
    assert o["mode"] == "individual" and o["members"] == ["Sam"] and set(o["optional_skills"]) == set(planner.OPTIONAL_SKILLS)
    assert "fit" in o["specialists"]["atmosphere"]
    group = go(FakeLLM(parsed(party_size=5, dietary_needs=[])))
    assert group["orchestrator"]["mode"] == "group"


def test_the_orchestrator_can_drop_optional_skills_but_never_required_ones(team):
    llm = FakeLLM(parsed(dietary_needs=["vegetarian"], skills=["menu-evidence"]))      # no inspection-check
    go(llm)
    assert "inspection" not in llm.scout_tasks and {"fit", "hours", "diet"} <= set(llm.scout_tasks)
    off = FakeLLM(parsed(dietary_needs=["vegetarian"], skills=["inspection-check", "made-up-skill"]))
    go(off)
    assert not any(k.startswith("evidence") for k in off.scout_tasks) and {"fit", "hours", "diet"} <= set(off.scout_tasks)


def test_unknown_or_empty_skill_choices_fall_back_to_all():
    assert planner.allowed_skills([]) == set(planner.OPTIONAL_SKILLS) == planner.allowed_skills(["nonsense"])


def test_a_specialist_that_skips_a_skill_is_covered_by_code(team):
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"]), skip=["hours", "diet"]))
    by = {s["scout"]: s for s in result["scouts"]}
    assert by["hours"]["fallback"] and by["diet"]["fallback"] and not by["fit"]["fallback"]
    assert "Early Closer" not in names(result)


def test_a_specialist_crash_costs_only_its_own_skills(team):
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"]), crash=["diet"]))
    by = {s["scout"]: s for s in result["scouts"]}
    assert result["status"] == "ok" and by["diet"]["fallback"] and not by["fit"]["fallback"] and not by["hours"]["fallback"]


# ------------------------------------------------------------------ atmosphere from websites

def test_the_atmosphere_specialist_finds_vibe_that_suits_the_occasion(team):
    result = go(FakeLLM(parsed(dietary_needs=[], party_size=2, occasions=["date_night"], meal="dinner")))
    veg = next(p for p in result["recommendations"] if p["name"] == "Open Veg Kitchen")
    assert {v["topic"] for v in veg["vibe"]} >= {"cozy"} and "Vibe (" in result["response"] and "): the website mentions" in result["response"]
    spice = next(p for p in result["recommendations"] if p["name"] == "Spice Hall")
    assert spice["vibe"] == []                                   # "lively" is not what a date night looks for


def test_a_vibe_match_raises_the_rank_a_little(team):
    quiet = go(FakeLLM(parsed(dietary_needs=[], party_size=2, occasions=["date_night"], meal="dinner", skills=["inspection-check"])))
    vibe = go(FakeLLM(parsed(dietary_needs=[], party_size=2, occasions=["date_night"], meal="dinner")))
    score = lambda r: next(p for p in r["recommendations"] if p["name"] == "Open Veg Kitchen")["rank_score"]
    assert score(vibe) - score(quiet) == pytest.approx(4)


def test_vibe_words_depend_on_the_occasion_and_meal():
    date = planner.Brief(location="x", occasions=["date_night"], meal="dinner")
    drinks = planner.Brief(location="x", occasions=["group_meal"], meal="drinks")
    assert "romantic" in planner.vibe_topics(date) and "lively" not in planner.vibe_topics(date)
    assert {"lively", "live_music"} <= set(planner.vibe_topics(drinks))


# ------------------------------------------------------------------ reviewer

def test_the_reviewer_sends_an_unsupported_claim_back_to_the_writer_once(team):
    llm = FakeLLM(parsed(dietary_needs=[], party_size=2), review=Review(objections=[
        Objection(osm_id="node/1", type="unsupported_claim", detail="says it has a garden; no garden is in the data")]))
    result = go(llm)
    assert result["review"]["rewritten"] == ["node/1"] and len(llm.critiques) == 1
    assert "Rewritten: Open Veg Kitchen" in result["response"] and "Good pick: Spice Hall" in result["response"]
    assert not any("Reviewer flag" in n for n in result["notes"])


def test_a_conflict_is_flagged_in_the_answer_not_hidden(team):
    llm = FakeLLM(parsed(dietary_needs=[], party_size=2), review=Review(objections=[
        Objection(osm_id="node/6", type="conflict", detail="diet is only a website mention but the reason sounds confirmed")]))
    result = go(llm)
    assert any(n.startswith("Reviewer flag for Spice Hall:") for n in result["notes"]) and not llm.critiques


def test_the_reviewer_can_never_remove_a_place(team):
    base = go(FakeLLM(parsed(dietary_needs=[], party_size=2)))
    harsh = go(FakeLLM(parsed(dietary_needs=[], party_size=2), review=Review(objections=[
        Objection(osm_id=p["osm_id"], type="conflict", detail="no") for p in base["recommendations"]])))
    assert names(harsh) == names(base)


def test_objections_about_places_that_are_not_on_the_list_are_dropped(team):
    llm = FakeLLM(parsed(dietary_needs=[], party_size=2), review=Review(objections=[
        Objection(osm_id="node/99999", type="unsupported_claim", detail="ghost")]))
    result = go(llm)
    assert not llm.critiques and result["review"]["objections"] == []


def test_a_broken_reviewer_does_not_break_the_plan(team):
    class Broken(FakeLLM):
        async def review(self, brief, picks, whys):
            raise RuntimeError("quota")

    result = go(Broken(parsed(dietary_needs=[], party_size=2)))
    assert result["status"] == "ok" and any("reviewer did not run" in n for n in result["notes"])


def test_the_code_critic_still_removes_what_breaks_a_hard_rule(team):
    result = go(FakeLLM(parsed(dietary_needs=["vegetarian"])))
    assert "Early Closer" not in names(result) and "Steak House" not in names(result)


# ------------------------------------------------------------------ what the UI shows

def test_trace_rows_show_each_agent_and_what_it_ran(team):
    rows = planner.trace_for_ui(go(FakeLLM(parsed(dietary_needs=["vegetarian"]))))
    by = {r["name"]: r for r in rows}
    assert {"orchestrator", "Food Scout", "Atmosphere Scout", "Logistics Scout", "reviewer", "code critic"} <= set(by)
    assert "dietary-check" in by["Food Scout"]["args"]["skills_loaded"]
    assert "hours-check" in by["Logistics Scout"]["args"]["skills_loaded"]


def test_every_agent_gets_the_same_single_catalog():
    from skill_runtime import SKILLS, catalog
    text = catalog()
    assert all(f"<name>{n}</name>" in text and SKILLS[n].description in text for n in SKILLS)
    assert "Use whenever" in text or "Use " in text          # descriptions say when to use the skill
