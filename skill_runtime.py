"""Skill loading without any model dependency: catalog -> load SKILL.md -> run a script.

Same three steps as the lecture: the catalog (name + description) is the only thing always in
context, `load_skill` brings in the full instructions, `run_script` executes a bundled script.
skills.py wraps these functions as Agents SDK tools. Keeping them here makes them testable
without the SDK, and lets the pipeline run a script itself when a model skips it.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SKILLS_DIR = Path(__file__).parent / "skills"
MAX_OUTPUT_CHARS, SCRIPT_TIMEOUT_S = 8000, 30


@dataclass
class RunState:
    """Run context: your code sees it, the model never does."""
    group_id: str = ""
    group: dict = field(default_factory=dict)
    brief: dict = field(default_factory=dict)
    candidates: list[dict] = field(default_factory=list)
    loaded_skills: list[str] = field(default_factory=list)      # evals read this
    outputs: dict = field(default_factory=dict)                 # skill name -> parsed script output
    script_calls: list[dict] = field(default_factory=list)      # what the model actually ran
    resources_read: list[dict] = field(default_factory=list)    # reference files the model opened


@dataclass
class Skill:
    name: str
    description: str
    folder: Path


def discover(skills_dir: Path | None = None) -> dict[str, Skill]:
    skills = {}
    for md in sorted((skills_dir or SKILLS_DIR).glob("*/SKILL.md")):
        m = re.match(r"^---\n(.*?)\n---\n", md.read_text(), re.S)
        if m:
            meta = yaml.safe_load(m.group(1))
            skills[meta["name"]] = Skill(meta["name"], meta["description"], md.parent)
    return skills


SKILLS = discover()


def catalog(names: list[str] | None = None) -> str:
    """The always-in-context index. Pass names to show a scout only the skills it may use."""
    chosen = [s for s in SKILLS.values() if names is None or s.name in names]
    items = "\n".join(
        f"  <skill><name>{s.name}</name><description>{s.description}</description></skill>"
        for s in chosen)
    return f"<available_skills>\n{items}\n</available_skills>"


def load_skill_impl(state: RunState, name: str) -> str:
    skill = SKILLS.get(name)
    if skill is None:
        return json.dumps({"error": f"Unknown skill '{name}'.", "available": sorted(SKILLS)})
    if name not in state.loaded_skills:
        state.loaded_skills.append(name)
    body = (skill.folder / "SKILL.md").read_text()
    files = resources(name)
    if files:                                   # level 3: the skill says which extra files it bundles
        body += "\n\nBundled resources (read with read_skill_resource): " + ", ".join(files)
    return body


RESOURCE_DIRS = ("references", "assets")
RESOURCE_SUFFIXES = (".md", ".txt", ".yaml", ".yml", ".json")


def resources(name: str) -> list[str]:
    """Reference and asset files a skill bundles, as paths relative to its folder."""
    skill = SKILLS.get(name)
    if skill is None:
        return []
    return sorted(str(f.relative_to(skill.folder)) for d in RESOURCE_DIRS
                  for f in (skill.folder / d).glob("*") if f.is_file() and f.suffix in RESOURCE_SUFFIXES)


def read_resource_impl(state: RunState, skill: str, path: str) -> str:
    s = SKILLS.get(skill)
    if s is None or skill not in state.loaded_skills:
        return json.dumps({"error": "Call load_skill for this skill first."})
    if path not in resources(skill):
        return json.dumps({"error": f"No resource '{path}' in skill '{skill}'.", "available": resources(skill)})
    state.resources_read.append({"skill": skill, "path": path})
    return (s.folder / path).read_text()[:MAX_OUTPUT_CHARS]


def run_script_impl(state: RunState, skill: str, script: str, params_json: str) -> str:
    s = SKILLS.get(skill)
    if s is None or skill not in state.loaded_skills:
        return json.dumps({"error": "Call load_skill for this skill first."})
    scripts_dir = (s.folder / "scripts").resolve()
    path = (scripts_dir / script).resolve()
    if path.parent != scripts_dir or path.suffix != ".py" or not path.is_file():
        return json.dumps({"error": f"No script '{script}' in skill '{skill}'."})
    try:
        params = json.loads(params_json)
    except json.JSONDecodeError:
        return json.dumps({"error": "params_json is not valid JSON."})
    payload = {"params": params, "candidates": state.candidates, "brief": state.brief,
               "group": state.group}
    try:
        proc = subprocess.run([sys.executable, str(path)], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=SCRIPT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return json.dumps({"error": "Script timed out."})
    if proc.returncode != 0:
        return json.dumps({"error": proc.stderr[-500:]})
    state.script_calls.append({"skill": skill, "script": script, "params": params})
    try:                                    # keep the full result for the pipeline, not the model
        state.outputs[skill] = json.loads(proc.stdout)
    except json.JSONDecodeError:
        pass
    return proc.stdout[:MAX_OUTPUT_CHARS]
