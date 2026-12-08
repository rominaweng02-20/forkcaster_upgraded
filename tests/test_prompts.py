"""Every model-facing prompt builds without a model: a typo in a prompt expression only shows up live otherwise."""

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

import llm_agents
import memory_layer as ml
import planner
from skill_runtime import RunState


class Done:
    def __init__(self, out):
        self.final_output = out
        self.context_wrapper = SimpleNamespace(usage=SimpleNamespace(input_tokens=1, output_tokens=1, requests=1))


@pytest.fixture()
def seen(monkeypatch):
    """Capture each agent's instructions and the input it was run with; answer with an empty result."""
    log = []

    async def fake_run(agent, payload, **kw):
        ins = agent.instructions
        if callable(ins):
            ins = ins(SimpleNamespace(context=kw.get("context")), agent)
        assert isinstance(ins, str) and ins
        log.append((agent.name, ins, payload))
        out = {"gatekeeper": planner.ParsedRequest(), "writer": planner.Writeup(), "reviewer": planner.Review(),
               "memory retrieval": ml.MemorySelection(), "memory extractor": ml.MemoryUpdates(),
               "memory consolidator": ml.MemoryUpdates()}.get(agent.name, "ok")
        return Done(out)

    monkeypatch.setattr(llm_agents.Runner, "run", staticmethod(fake_run))
    monkeypatch.setattr(llm_agents, "_model", lambda: None)
    return log


MEMORIES = {"a": {"name": "Ana", "memories": [{"file": "f.md", "name": "Patios", "type": "feedback",
                                               "text": "Likes patios.", "stale": "saved 3 days ago, may be out of date"}]}}
GROUP = {"members": [{"id": "a", "name": "Ana"}], "memories": MEMORIES, "cuisines": ["italian"]}


def test_gatekeeper_prompt_builds_with_and_without_memories(seen):
    llm = llm_agents.AgentsLLM()
    asyncio.run(llm.parse_request("dinner", {"members": []}))
    asyncio.run(llm.parse_request("dinner", GROUP, planner.ParsedRequest(location="East Village")))
    plain, with_memory = seen[0][1], seen[1][1]
    assert "<system-reminder>" not in plain and "<available_skills>" in plain
    assert "<system-reminder>" in with_memory and "Likes patios." in with_memory and "never to invent a location" in with_memory


def test_writer_and_reviewer_get_the_reminder_but_only_when_there_is_one(seen):
    llm = llm_agents.AgentsLLM()
    brief = planner.Brief(location="West Village")
    asyncio.run(llm.write(brief, [], GROUP))
    asyncio.run(llm.write(brief, [], {"cuisines": []}))
    assert "Likes patios." in seen[0][2] and '"saved_memories": null' in seen[1][2]
    asyncio.run(llm.review(brief, [], {}, saved_memories="<system-reminder>x</system-reminder>"))
    assert "<system-reminder>x" in seen[2][2]


def test_specialist_prompt_lists_goals_and_the_shared_catalog(seen):
    jobs = [{"scout": "hours", "skill": "hours-check", "script": "check_hours.py", "task": "Check opening hours.", "params": {}}]
    asyncio.run(llm_agents.AgentsLLM().run_specialist("logistics", jobs, RunState()))
    ins = seen[0][1]
    assert "Check opening hours." in ins and "<name>hours-check</name>" in ins and "<name>dietary-check</name>" in ins
    assert "check_hours.py" not in ins                    # the model learns the script name from SKILL.md, not the prompt


def test_memory_prompts_build(seen):
    llm = llm_agents.AgentsLLM()
    asyncio.run(llm.select_memories("dinner", "Ana", [{"file": "f.md", "description": "d"}]))
    asyncio.run(llm.extract_memories("Ana", {"event": "message", "text": "remember x"}, [], date(2026, 12, 3)))
    asyncio.run(llm.consolidate_memories("Ana", {"f.md": "text"}, date(2026, 12, 3)))
    assert [n for n, _, _ in seen] == ["memory retrieval", "memory extractor", "memory consolidator"]
    assert "2026-12-03" in seen[1][1]


def test_the_gatekeeper_is_told_the_three_ways_a_message_can_relate_to_the_earlier_request(seen):
    asyncio.run(llm_agents.AgentsLLM().parse_request("after the date night, dessert nearby", {"members": []},
                                                     planner.ParsedRequest(location="West Village", when="2026-12-04T18:00")))
    ins = seen[0][1]
    assert "same_outing=true" in ins and "follow_on=true" in ins and "after_previous=true" in ins
    assert "West Village" in ins and "follow_on" not in ins.split("earlier request in this chat:")[1].split("Decide")[0]


def test_the_writer_is_asked_for_two_contrasting_sentences_and_not_the_stock_phrase(seen):
    asyncio.run(llm_agents.AgentsLLM().write(planner.Brief(location="West Village"), [], {"cuisines": []}))
    ins = seen[0][1]
    assert "TWO sentences" in ins and "stands_out_for" in ins and "no two reasons may open with the same words" in ins
    assert "a drink and a bite'" in ins and "suits a drink and a bite" in ins      # named only as something NOT to reuse


def test_the_memory_extractor_never_saves_who_someone_dines_with_or_a_person_without_a_profile(seen):
    llm = llm_agents.AgentsLLM()
    asyncio.run(llm.extract_memories("Ana", {"event": "message", "text": "I'd like to dine with Amy"}, [], date(2026, 12, 7)))
    rule = seen[0][1]
    assert "Never save who they are dining with" in rule and "no saved profile" in rule and "who they usually eat with" not in rule
