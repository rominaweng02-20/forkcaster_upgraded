"""Agents SDK tools for dynamically loaded skills. The logic lives in skill_runtime.py."""

from agents import RunContextWrapper, function_tool

from skill_runtime import (  # noqa: F401  (re-exported: tests and the pipeline import from here)
    SKILLS, SKILLS_DIR, RunState, Skill, catalog, discover, load_skill_impl, read_resource_impl, resources, run_script_impl,
)


@function_tool
def load_skill(ctx: RunContextWrapper[RunState], name: str) -> str:
    """Load a skill's full instructions. Call this when a skill's description
    matches your task, before running any of its scripts.

    Args:
        name: Exact skill name from the catalog.
    """
    return load_skill_impl(ctx.context, name)


@function_tool
def run_skill_script(ctx: RunContextWrapper[RunState], skill: str, script: str,
                     params_json: str = "{}") -> str:
    """Run a script from a loaded skill. It automatically receives the current
    candidate places; pass only small parameters.

    Args:
        skill: Name of a skill you have already loaded.
        script: Script file name in the skill's scripts folder, e.g. 'check_hours.py'.
        params_json: JSON object string of parameters for the script.
    """
    return run_script_impl(ctx.context, skill, script, params_json)


@function_tool
def read_skill_resource(ctx: RunContextWrapper[RunState], skill: str, path: str) -> str:
    """Read a reference file bundled with a skill you have loaded (listed at the end of its instructions).

    Args:
        skill: Name of a skill you have already loaded.
        path: File path as listed, e.g. 'references/evidence-guide.md'.
    """
    return read_resource_impl(ctx.context, skill, path)
