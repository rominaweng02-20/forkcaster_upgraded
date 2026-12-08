"""Smoke test: does Gemini really act as a specialist, loading skills itself and running their scripts?
Needs real credentials.

    gcloud auth application-default login      (once)
    uv run python scripts/live_check_skills.py

What to look for: `loaded:` lists the skills each specialist chose to load, and `script_calls` shows
the parameters it passed. A skill missing from `outputs` means the model skipped it (code would run it).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # run from anywhere: the modules live one folder up


import asyncio

import planner
from llm_agents import AgentsLLM
from skill_runtime import RunState

CANDIDATES = [
    {"id": "node/1", "name": "Open Late", "opening_hours": "Mo-Su 11:00-23:00", "lat": 40.727, "lon": -73.982,
     "diet": {"vegetarian": "yes"}, "cuisine": "italian", "kind": "restaurant"},
    {"id": "node/2", "name": "Closed Early", "opening_hours": "Mo-Su 11:00-17:00", "lat": 40.728, "lon": -73.981,
     "diet": {}, "cuisine": "thai", "kind": "restaurant"},
]


async def main():
    brief = planner.Brief(location="East Village", when="2026-12-04T19:00", dietary_needs=["vegetarian"])
    llm = AgentsLLM()
    assigned = planner.by_specialist(planner.scouts_for(brief, {}))
    for specialist, scouts in assigned.items():
        state = RunState(candidates=CANDIDATES, brief=brief.model_dump())
        jobs = [{"scout": n, "skill": planner.SCOUTS[n].skill, "script": planner.SCOUTS[n].script,
                 "task": planner.SCOUTS[n].task, "params": planner.scout_params(n, brief)} for n in scouts]
        note = await llm.run_specialist(specialist, jobs, state)
        print(f"\n[{planner.SPECIALISTS[specialist].title}] model said: {note}")
        print("  loaded:", state.loaded_skills)
        print("  script_calls:", state.script_calls)
        print("  outputs:", {k: (v or {}).get("summary") for k, v in state.outputs.items()})
    print("\ntokens:", llm.usage)


asyncio.run(main())
