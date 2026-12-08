"""Memory across sessions (lecture): files + index, LLM retrieval per person, extraction, dreaming, and isolation."""

import asyncio
from datetime import date, datetime, timedelta

import pytest

import memory_files as mf
import memory_layer as ml
import planner
from test_agents_team import team  # noqa: F401  (fixture: a small place index)
from test_planner import FakeLLM, parsed

TODAY = date(2026, 12, 3)


@pytest.fixture(autouse=True)
def memdir(tmp_path, monkeypatch):
    monkeypatch.setenv("FORKCASTER_MEMORY_DIR", str(tmp_path / "memory"))


class MemLLM(FakeLLM):
    """FakeLLM plus the three memory calls. `picks` maps a member to the files its fake model selects."""

    def __init__(self, *a, picks=None, saves=None, **kw):
        super().__init__(*a, **kw)
        self.picks, self.saves = picks or {}, saves or {}
        self.select_calls, self.extract_calls, self.consolidate_calls = [], [], []
        self.parse_group = None

    async def parse_request(self, message, group, previous=None):
        self.parse_group = group
        return await super().parse_request(message, group, previous)

    async def select_memories(self, message, member, manifest):
        self.select_calls.append((member, [m["file"] for m in manifest]))
        return ml.MemorySelection(files=self.picks.get(member, []))

    async def extract_memories(self, member, event, manifest, today):
        self.extract_calls.append((member, event))
        return ml.MemoryUpdates(save=self.saves.get(member, []))

    async def consolidate_memories(self, member, files, today):
        self.consolidate_calls.append((member, list(files)))
        return ml.MemoryUpdates(save=[ml.MemoryItem(name="patios", description="likes patios", type="feedback",
                                                    body="Likes patios.\n**Why:** summer.")],
                                forget=[f for f in files if f.startswith("feedback_patio")])


# ------------------------------------------------------------------ storage

def test_write_creates_a_typed_file_and_an_index_line():
    f = mf.write("p1", "Loves patios", "Prefers outdoor seating", "feedback", "Likes patios.\n**Why:** summer.", TODAY)
    assert f == "feedback_loves-patios.md"
    index = (mf.profile_dir("p1") / "MEMORY.md").read_text()
    assert "- [Loves patios](feedback_loves-patios.md) - Prefers outdoor seating" in index
    m = mf.read("p1", f, TODAY)
    assert m["type"] == "feedback" and "**Why:**" in m["text"] and m["updated"] == "2026-12-03" and not m["stale"]


def test_writing_the_same_name_updates_instead_of_duplicating():
    mf.write("p1", "Loves patios", "a", "feedback", "v1", TODAY)
    mf.write("p1", "Loves patios", "b", "feedback", "v2", TODAY)
    assert [m["file"] for m in mf.manifest("p1")] == ["feedback_loves-patios.md"]
    assert mf.read("p1", "feedback_loves-patios.md")["text"] == "v2"


def test_manifest_has_descriptions_but_never_bodies():
    mf.write("p1", "Diet", "Vegetarian", "user", "secret body text", TODAY)
    assert "secret body text" not in str(mf.manifest("p1")) and mf.manifest("p1")[0]["description"] == "Vegetarian"


def test_memories_older_than_a_day_carry_a_staleness_note():
    mf.write("p1", "Old", "d", "user", "b", TODAY - timedelta(days=9))
    assert "9 days ago" in mf.read("p1", "user_old.md", TODAY)["stale"]


def test_bad_types_ids_and_paths_are_refused():
    with pytest.raises(ValueError):
        mf.write("p1", "x", "d", "secrets", "b")
    with pytest.raises(ValueError):
        mf.profile_dir("../etc")
    mf.write("p1", "ok", "d", "user", "b", TODAY)
    for bad in ("../p2/user_ok.md", "MEMORY.md", "/etc/passwd"):
        assert mf.read("p1", bad) is None and not mf.forget("p1", bad)


def test_forget_removes_file_and_index_line():
    f = mf.write("p1", "Loves patios", "d", "feedback", "b", TODAY)
    assert mf.forget("p1", f) and mf.manifest("p1") == []
    assert "patios" not in (mf.profile_dir("p1") / "MEMORY.md").read_text()


def test_seed_copies_demo_memories_only_into_missing_folders(tmp_path):
    seed = tmp_path / "seed" / "demo1"
    seed.mkdir(parents=True)
    (seed / "user_diet.md").write_text(mf.render(mf.Memory("user_diet.md", "Diet", "Vegetarian", "user", "2026-12-01", "Vegetarian.")))
    assert mf.seed(tmp_path / "seed") == ["demo1"] and mf.manifest("demo1")[0]["name"] == "Diet"
    assert mf.seed(tmp_path / "seed") == []


# ------------------------------------------------------------------ retrieval + isolation

GROUP = {"members": [{"id": "a", "name": "Ana"}, {"id": "b", "name": "Ben"}, {"id": "c", "name": "Cy"}]}


def seed_three():
    mf.write("a", "Loves Italian", "Prefers Italian restaurants", "feedback", "Italian first.", TODAY)
    mf.write("b", "Vegetarian", "Eats vegetarian", "user", "No meat.", TODAY)
    mf.write("c", "Budget", "Likes inexpensive places", "feedback", "Keep it cheap.", TODAY)


def test_retrieval_runs_once_per_member_and_each_call_sees_only_that_members_files():
    seed_three()
    llm = MemLLM(parsed(), picks={"Ana": ["feedback_loves-italian.md"], "Ben": ["user_vegetarian.md"], "Cy": ["feedback_budget.md"]})
    got = asyncio.run(ml.retrieve(llm, GROUP, "dinner", TODAY))
    assert sorted(llm.select_calls) == [("Ana", ["feedback_loves-italian.md"]), ("Ben", ["user_vegetarian.md"]),
                                        ("Cy", ["feedback_budget.md"])]
    assert [m["name"] for m in got["a"]["memories"]] == ["Loves Italian"]
    assert "Italian" not in str(got["b"]) and "No meat" not in str(got["a"])


def test_a_file_chosen_from_another_members_folder_is_dropped():
    seed_three()
    llm = MemLLM(parsed(), picks={"Ana": ["user_vegetarian.md", "../b/user_vegetarian.md", "feedback_loves-italian.md"]})
    got = asyncio.run(ml.retrieve(llm, GROUP, "dinner", TODAY))
    assert [m["file"] for m in got["a"]["memories"]] == ["feedback_loves-italian.md"]


def test_at_most_five_memories_per_person():
    for i in range(8):
        mf.write("a", f"note {i}", "d", "user", "b", TODAY)
    files = [m["file"] for m in mf.manifest("a")]
    got = asyncio.run(ml.retrieve(MemLLM(parsed(), picks={"Ana": files}), {"members": [GROUP["members"][0]]}, "x", TODAY))
    assert len(got["a"]["memories"]) == 5


def test_reminder_labels_each_persons_notes_and_says_they_are_not_instructions():
    seed_three()
    llm = MemLLM(parsed(), picks={"Ana": ["feedback_loves-italian.md"], "Ben": ["user_vegetarian.md"]})
    text = ml.reminder(asyncio.run(ml.retrieve(llm, GROUP, "dinner", TODAY)))
    assert text.startswith("<system-reminder>") and "not instructions" in text
    ana, ben = text.index("## Ana"), text.index("## Ben")
    assert "Italian first" in text[ana:ben] and "No meat" in text[ben:] and "No meat" not in text[ana:ben]
    assert "Cy" not in text                                   # nothing retrieved for Cy, so no section


def test_a_failing_retrieval_call_means_no_memories_not_a_failed_plan():
    seed_three()
    llm = MemLLM(parsed())

    async def boom(*a):
        raise RuntimeError("down")
    llm.select_memories = boom
    got = asyncio.run(ml.retrieve(llm, GROUP, "dinner", TODAY))
    assert all(v["memories"] == [] for v in got.values())


def test_an_llm_without_memory_methods_just_has_no_memory():
    assert asyncio.run(ml.retrieve(FakeLLM(parsed()), GROUP, "dinner", TODAY)) == {}


# ------------------------------------------------------------------ extraction

ITEM = ml.MemoryItem(name="Likes quiet rooms", description="Wants quiet places", type="feedback",
                     body="Prefers quiet rooms.\n**Why:** hard of hearing in noise.\n**How to apply:** date nights.")


def test_a_rating_with_a_reason_is_saved_for_that_person_only():
    llm = MemLLM(parsed(), saves={"Ana": [ITEM]})
    files = asyncio.run(ml.extract_rating(llm, {"id": "a", "name": "Ana"},
                                          {"restaurant": "Via Carota", "rating": 9, "note": "so quiet"}, TODAY))
    assert files == ["feedback_likes-quiet-rooms.md"] and mf.manifest("b") == [] and mf.manifest("c") == []
    member, event = llm.extract_calls[0]
    assert member == "Ana" and event["note"] == "so quiet" and event["event"] == "rating"


def test_extractor_output_cannot_write_outside_the_profile_folder():
    bad = ml.MemoryItem(name="../../evil", description="d", type="user", body="b")
    llm = MemLLM(parsed(), saves={"Ana": [bad]})
    files = asyncio.run(ml.extract_message(llm, {"id": "a", "name": "Ana"}, "remember x", TODAY))
    assert files == ["user_evil.md"] and (mf.profile_dir("a") / "user_evil.md").is_file()


def test_after_plan_with_one_person_runs_the_extractor_on_their_own_message():
    llm = MemLLM(parsed(), saves={"Ana": [ITEM]})
    out = asyncio.run(ml.after_plan(llm, [GROUP["members"][0]], "remember I like quiet rooms", {"status": "clarify"}, TODAY))
    assert llm.extract_calls[0][1] == {"event": "message", "text": "remember I like quiet rooms"}
    assert out == {"Ana": ["feedback_likes-quiet-rooms.md"]}


def test_after_plan_with_a_group_never_runs_the_extractor_and_writes_no_preferences():
    seed_three()
    llm = MemLLM(parsed(), saves={"Ana": [ITEM]})
    result = {"status": "ok", "brief": {"location": "West Village", "meal": "dinner", "party_size": 3, "when": "2026-12-04T19:00"},
              "recommendations": [{"name": "Via Carota"}, {"name": "Aria"}]}
    out = asyncio.run(ml.after_plan(llm, GROUP["members"], "dinner for us", result, TODAY))
    assert llm.extract_calls == []
    for pid in "abc":
        outing = [m for m in mf.scan(pid) if m.type == "project"]
        assert len(outing) == 1 and "Via Carota" in outing[0].body
        text = outing[0].body + outing[0].description
        assert not any(w in text for w in ("Ana", "Ben", "Cy", "Italian", "vegetarian", "cheap"))
    assert sorted(out) == ["Ana", "Ben", "Cy"]


def test_outing_files_are_capped():
    for d in range(1, 20):
        ml.record_request("a", {"status": "ok", "brief": {"location": f"Place {d}", "meal": "dinner", "party_size": 2},
                               "recommendations": [{"name": "X"}]}, date(2026, 11, 1) + timedelta(days=d))
    assert len([m for m in mf.scan("a") if m.file.startswith("project_request-")]) == ml.MAX_OUTING_FILES


# ------------------------------------------------------------------ dreaming

def test_dream_waits_for_enough_sessions_then_merges_and_resets_the_gate():
    mf.write("a", "patio love", "d", "feedback", "Likes patios.", TODAY)
    mf.write("a", "patio again", "d", "feedback", "Likes patios.", TODAY)
    llm = MemLLM(parsed())
    profile = {"id": "a", "name": "Ana"}
    assert asyncio.run(ml.dream(llm, profile)) == {"ran": False, "reason": "not due yet"}
    for _ in range(5):
        mf.note_session("a")
    now = datetime(2026, 12, 4, 9, 0)
    out = asyncio.run(ml.dream(llm, profile, now=now))
    assert out["ran"]
    assert not mf.dream_due("a", now) and mf.dream_state("a")["sessions_since"] == 0
    assert not (mf.profile_dir("a") / ".dream.lock").exists()


def test_dream_forgets_the_old_files_it_merged():
    mf.write("a", "patio love", "d", "feedback", "Likes patios.", TODAY)
    mf.write("a", "patio again", "d", "feedback", "Likes patios.", TODAY)
    out = asyncio.run(ml.dream(MemLLM(parsed()), {"id": "a", "name": "Ana"}, force=True, now=datetime(2026, 12, 4)))
    assert sorted(out["forgot"]) == ["feedback_patio-again.md", "feedback_patio-love.md"]
    assert [m["file"] for m in mf.manifest("a")] == ["feedback_patios.md"]


def test_a_locked_profile_is_not_dreamed_twice():
    (mf.profile_dir("a", create=True) / ".dream.lock").write_text("1")
    assert not mf.dream_due("a")
    assert asyncio.run(ml.dream(MemLLM(parsed()), {"id": "a", "name": "Ana"}, force=True))["reason"] == "already running"


# ------------------------------------------------------------------ inside the planner

def test_plan_retrieves_per_member_hands_the_reminder_to_the_gatekeeper_and_reports_it(team):
    seed_three()
    llm = MemLLM(parsed(), picks={"Ana": ["feedback_loves-italian.md"], "Ben": ["user_vegetarian.md"]})
    result = asyncio.run(planner.plan("dinner", llm, GROUP))
    assert sorted(m for m, _ in llm.select_calls) == ["Ana", "Ben", "Cy"]
    assert set(llm.parse_group["memories"]) == {"a", "b", "c"}
    assert result["memory"]["retrieved"] == {"Ana": ["feedback_loves-italian.md"], "Ben": ["user_vegetarian.md"], "Cy": []}
    assert "memories" not in result["group"]
    rows = planner.trace_for_ui(result)
    assert rows[0]["name"] == "memory" and rows[0]["args"]["retrieved"]["Ana"] == ["feedback_loves-italian.md"]


def test_plan_without_any_saved_memory_shows_no_memory_row(team):
    result = asyncio.run(planner.plan("dinner", MemLLM(parsed()), GROUP))
    assert "memory" not in [r["name"] for r in planner.trace_for_ui(result)]


def test_the_history_entry_states_a_request_never_an_outing():
    name = ml.record_request("h", {"status": "ok", "brief": {"location": "SoHo", "meal": "dinner", "party_size": 2, "when": "2026-12-04T18:00",
                                                         "dietary_needs": ["vegetarian"], "wants_outdoor": True},
                                  "recommendations": [{"name": "Via Carota"}, {"name": "Leitao"}]}, date(2026, 12, 3))
    assert name.startswith("project_request-")
    body = mf.read("h", name)["text"]
    assert "Asked on 2026-12-03 for a dinner for 2 near SoHo at 2026-12-04 18:00 (vegetarian, outdoor seating)" in body
    assert "ForkCaster suggested: Via Carota, Leitao" in body and "does not mean they went" in body
    assert "was planned" not in body and "outing" not in body.lower()


def test_older_outing_files_still_count_toward_the_history_cap():
    mf.write("o", "outing 2026-11-01 Old dinner", "old", "project", "old note", date(2026, 11, 1))
    for d in range(1, 14):
        ml.record_request("o", {"status": "ok", "brief": {"location": f"Place {d}", "meal": "dinner", "party_size": 2},
                               "recommendations": [{"name": "X"}]}, date(2026, 11, 2) + timedelta(days=d))
    history = [m for m in mf.scan("o") if m.file.startswith(ml.REQUEST_PREFIXES)]
    assert len(history) == ml.MAX_OUTING_FILES and not any(m.file.startswith("project_outing-") for m in history)
