"""Group dinner planner: parallel skill-loading scouts, an independent critic, a grounded writer.

    request -> parse (gatekeeper) -> candidates (offline OSM index)
            -> scouts in parallel, each loads ONE skill and runs its script   [fan-out]
            -> rank, then the critic re-checks every pick against the raw data [generator/critic]
            -> too few survivors? widen the search and go again (capped)       [loop cap in code]
            -> writer picks and explains; code prints every fact itself

Models decide which skill to load and write the "why". Code does everything else: the numbers
come from skill scripts, the critic re-derives hours and diet itself, and the final text is
assembled from data so it cannot state a fact that no tool returned.

The model calls live behind the small `LLM` interface (llm_agents.py is the real one), so the
whole pipeline is testable with a fake.
"""

from __future__ import annotations

import asyncio
import time
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import yaml

from pydantic import BaseModel, Field

import inspections
import memory_layer
import taste
import occasion_profiles
import osm_diet
import osm_hours
import outdoor
import site_evidence
import tools
from skill_runtime import RunState, load_skill_impl, run_script_impl

MAX_ROUNDS = 2            # initial search + one widened retry
SHORTLIST_SIZE = 5
MIN_SHORTLIST = 3
MAX_CANDIDATES = 60
PER_CATEGORY = 30         # the model-facing search tool returns 8; the pipeline wants a wider pool
MAX_RADIUS_M = 2500
FOOD_CATEGORIES = ("restaurant", "bar", "cafe", "bakery", "dessert_shop", "fast_food")
RANKING_PATH = Path(__file__).parent / "ranking.yaml"


@lru_cache(maxsize=4)
def _ranking(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text())


def ranking() -> dict:
    """The ranking adjustments from ranking.yaml (FORKCASTER_RANKING overrides the path)."""
    return _ranking(os.environ.get("FORKCASTER_RANKING") or str(RANKING_PATH))


# ------------------------------------------------------------------ data shapes

class ParsedRequest(BaseModel):
    """What the gatekeeper returns. Flat on purpose: empty string / 0 means 'not said'."""
    location: str = ""
    when: str = ""                      # YYYY-MM-DDTHH:MM, local New York time
    duration_hours: float = 0
    party_size: int = 0
    occasions: list[str] = Field(default_factory=list)
    dietary_needs: list[str] = Field(default_factory=list)
    cuisine: str = ""
    wants_outdoor: bool = False         # asked for outdoor seating, a patio, a garden
    clarify: str = ""                   # a question for the user, when the request cannot be planned
    meal: str = ""                      # breakfast, brunch, lunch, dinner, drinks, coffee, dessert (from profiles.yaml)
    skills: list[str] = Field(default_factory=list)   # optional skills the orchestrator wants loaded (empty = all)
    same_outing: bool = False           # this message adjusts or answers the earlier request (not a different meal)
    any_time: bool = False              # the user said the time does not matter
    party_unknown: bool = False         # speaks of a group of people ("group dinner", "my friends") without a count
    follow_on: bool = False             # a NEW stop tied to the earlier outing ("after dinner, dessert nearby")
    after_previous: bool = False        # the message says it comes after the earlier plan, so its time follows from it
    more: bool = False                  # "more options", "something else": different places for the SAME search
    seen_ids: list[str] = Field(default_factory=list)   # places already listed for this search; "more" skips them
    no_preference: bool = False         # "surprise me", "anything", "you pick": the user waived the vague-request question
    route: str = ""                     # "discuss" = a question about places already shown; "about" = a question about
                                        # ForkCaster itself (its data, how it was built); anything else = plan


class Brief(BaseModel):
    location: str
    when: str | None = None
    duration_hours: float = 2.0
    party_size: int = 2
    occasions: list[str] = Field(default_factory=lambda: ["group_meal"])
    dietary_needs: list[str] = Field(default_factory=list)
    cuisine: str | None = None
    wants_outdoor: bool = False
    meal: str = ""
    radius_m: int = 800


class Pick(BaseModel):
    osm_id: str
    why: str = ""


class Writeup(BaseModel):
    picks: list[Pick] = Field(default_factory=list)


class Objection(BaseModel):
    osm_id: str = ""
    type: str = "unsupported_claim"     # unsupported_claim | conflict | other | repetitive (added by code)
    detail: str = ""


class Review(BaseModel):
    """The reviewer's verdict on the writer's draft. It may flag and request rewrites; it never removes places."""
    objections: list[Objection] = Field(default_factory=list)


@dataclass
class Discussion:
    answer: str = ""
    new_search: bool = False            # the user wants new or changed results, so planning takes over
    calls: list = field(default_factory=list)        # the tools the discuss agent used, for the trace
    skills_loaded: list = field(default_factory=list)


class LLM(Protocol):
    async def parse_request(self, message: str, group: dict, previous: ParsedRequest | None = None) -> ParsedRequest: ...
    async def run_specialist(self, specialist: str, jobs: list[dict], state: RunState) -> str: ...
    async def write(self, brief: Brief, shortlist: list[dict], group: dict, critique: list | None = None) -> Writeup: ...
    async def discuss(self, message: str, group: dict, previous: dict) -> "Discussion": ...    # optional: a fake without it always plans
    async def about(self, message: str, group: dict) -> str: ...    # optional: answers questions about ForkCaster itself
    async def review(self, brief: Brief, picks: list[dict], whys: dict[str, str], saved_memories: str | None = None) -> Review: ...
    # memory (optional: a fake without these simply has no memory)
    async def select_memories(self, message: str, member: str, manifest: list[dict]) -> memory_layer.MemorySelection: ...
    async def extract_memories(self, member: str, event: dict, manifest: list[dict], today) -> memory_layer.MemoryUpdates: ...
    async def consolidate_memories(self, member: str, files: dict, today) -> memory_layer.MemoryUpdates: ...


@dataclass(frozen=True)
class Specialist:
    title: str
    question: str                       # the perspective this agent investigates the shared pool from


SPECIALISTS: dict[str, Specialist] = {
    "food": Specialist("Food Scout", "Can this group eat here, and will they like the food? Cuisine, dietary options, past taste."),
    "atmosphere": Specialist("Atmosphere Scout", "Does it suit the occasion? Kind of place, seating and vibe."),
    "logistics": Specialist("Logistics Scout", "Can the group actually go? Opening hours, distance, health grade, room for the group."),
}


@dataclass(frozen=True)
class ScoutSpec:
    skill: str
    script: str
    task: str
    specialist: str


SCOUTS: dict[str, ScoutSpec] = {
    "fit": ScoutSpec("occasion-scoring", "score.py",
                     "Rank the candidates for the group's occasion and party size.", "atmosphere"),
    "hours": ScoutSpec("hours-check", "check_hours.py",
                       "Check which candidates are open for the whole visit.", "logistics"),
    "diet": ScoutSpec("dietary-check", "check_diet.py",
                      "Check which candidates can meet the group's dietary needs.", "food"),
    "inspection": ScoutSpec("inspection-check", "check_inspection.py",
                            "Look up the NYC health inspection grade of each candidate.", "logistics"),
    "taste": ScoutSpec("taste-match", "taste.py",
                       "Predict how much the group will like each candidate from the places they rated before.", "food"),
    # Stage two: each specialist reads the best few places' own websites for its own topics.
    "evidence_food": ScoutSpec("menu-evidence", "find_evidence.py",
                               "Read the websites of the best candidates for the group's dietary needs.", "food"),
    "evidence_atmosphere": ScoutSpec("menu-evidence", "find_evidence.py",
                                     "Read the websites of the best candidates for the vibe and seating that suit the occasion.", "atmosphere"),
    "evidence_logistics": ScoutSpec("menu-evidence", "find_evidence.py",
                                    "Read the websites of the best candidates for room for a large group.", "logistics"),
}
OPTIONAL_SKILLS = ("inspection-check", "menu-evidence")     # the orchestrator may drop these; the rest are required
LARGE_GROUP = 4


def vibe_topics(brief: Brief) -> list[str]:
    """Which vibe words are worth looking for on a website, from the occasion and meal (see evidence.yaml)."""
    cfg = site_evidence.config().get("vibes") or {}
    topics: list[str] = []
    for key in [*brief.occasions, brief.meal or ""]:
        for t in (cfg.get("by_occasion", {}).get(key) or []) + (cfg.get("by_meal", {}).get(key) or []):
            if t not in topics:
                topics.append(t)
    return topics


def evidence_topics(brief: Brief) -> dict[str, list[str]]:
    """What each specialist looks for on websites. A specialist with nothing to look for does not read any."""
    atmosphere = (["outdoor"] if brief.wants_outdoor else []) + vibe_topics(brief)
    return {"food": list(brief.dietary_needs), "atmosphere": atmosphere,
            "logistics": ["groups"] if brief.party_size >= LARGE_GROUP else []}


def allowed_skills(parsed_skills: list[str]) -> set[str]:
    """The orchestrator's optional skills, checked against the catalog. Empty or unknown means all of them."""
    chosen = {s for s in parsed_skills if s in OPTIONAL_SKILLS}
    return chosen or set(OPTIONAL_SKILLS)


def mode_for(group: dict, brief: Brief) -> str:
    return "group" if len(group.get("members", [])) > 1 or brief.party_size > 2 else "individual"


def scouts_for(brief: Brief, group: dict | None = None, allowed: set[str] | None = None) -> list[str]:
    allowed = allowed if allowed is not None else set(OPTIONAL_SKILLS)
    names = ["fit"]
    if brief.when:
        names.append("hours")
    if brief.dietary_needs:
        names.append("diet")
    if inspections.available() and "inspection-check" in allowed:
        names.append("inspection")
    if (group or {}).get("ratings"):
        names.append("taste")
    return names


def by_specialist(scouts: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for n in scouts:
        out.setdefault(SCOUTS[n].specialist, []).append(n)
    return out


def scout_params(name: str, brief: Brief) -> dict:
    if name == "fit":
        return {"limit": MAX_CANDIDATES}
    if name == "hours":
        return {"when": brief.when, "duration_hours": brief.duration_hours}
    if name in ("inspection", "taste"):
        return {}
    return {"needs": brief.dietary_needs}


# ------------------------------------------------------------------ group memory

def merge_group(profile_ids: list[str], get_profile, get_feedback, get_ratings=None) -> dict:
    """Combine several saved profiles into one set of constraints. Needs are unioned (everyone
    must be able to eat), cuisines are counted, disliked places are remembered."""
    members, needs, unverifiable, dislikes = [], [], [], []
    cuisines: dict[str, int] = {}
    avoid, liked, ratings = set(), set(), []
    rule = taste.config()
    for pid in profile_ids:
        profile = get_profile(pid)
        if not profile:
            continue
        members.append({"id": pid, "name": profile["name"]})
        for r in profile.get("dietary_restrictions") or []:
            need = osm_diet.normalize_need(r)
            if need and need not in needs:
                needs.append(need)
            elif not need and r.strip().lower() not in ("", "none", "any") and r not in unverifiable:
                unverifiable.append(r)          # e.g. "nut allergy": the map data cannot verify it
        for c in profile.get("favorite_cuisines") or []:
            cuisines[c.strip().lower()] = cuisines.get(c.strip().lower(), 0) + 1
        for d in profile.get("dislikes") or []:
            if d.strip().lower() not in dislikes:
                dislikes.append(d.strip().lower())
        for fb in get_feedback(pid) or []:
            (avoid if fb["sentiment"] == "negative" else liked if fb["sentiment"] == "positive"
             else set()).add(fb["restaurant"].strip().lower())
        for r in (get_ratings(pid) if get_ratings else []) or []:
            if r["rating"] >= rule["favorite_at_or_above"]:         # what they rate highly joins their favorites
                for tag in (r.get("cuisine") or "").split(";"):
                    if tag.strip():
                        cuisines[tag.strip().lower()] = cuisines.get(tag.strip().lower(), 0) + 1
            ratings.append({"member": profile["name"], "osm_id": r.get("osm_id"), "name": r["restaurant"],
                            "cuisine": r.get("cuisine"), "kind": r.get("kind"), "outdoor": r.get("outdoor"),
                            "rating": r["rating"], "note": r.get("note"), "lat": r.get("lat"), "lon": r.get("lon"),
                            "meal": r.get("meal")})
            if r["rating"] <= rule["avoid_at_or_below"]:
                avoid.add(r["restaurant"].strip().lower())
    return {"members": members, "dietary_needs": needs, "unverifiable": unverifiable,
            "dislikes": dislikes, "ratings": ratings,
            "cuisines": [c for c, _ in sorted(cuisines.items(), key=lambda kv: -kv[1])],
            "avoid_names": sorted(avoid), "liked_names": sorted(liked)}


# ------------------------------------------------------------------ candidates

def gather_candidates(brief: Brief, radius_m: int, exclude: frozenset | set = frozenset()) -> tuple[list[dict], dict, list[str]]:
    """Geocode and search the local index. Returns (places, origin, notes) or raises ValueError.
    exclude: places already shown for this search ("more options"); they are left out before the pool is cut."""
    geo = json.loads(tools.geocode_location(brief.location))
    if "error" in geo:
        raise ValueError(geo.get("hint") or geo["error"])
    origin = {"lat": geo["lat"], "lon": geo["lon"], "name": geo.get("name", brief.location)}
    categories: list[str] = []
    meal = occasion_profiles.meals().get(brief.meal or "")
    for cat in (meal["categories"] if meal else
                [c for occ in brief.occasions for c in occasion_profiles.categories_for(occ)]):
        if cat in FOOD_CATEGORIES and cat not in categories:
            categories.append(cat)
    categories = categories or ["restaurant"]
    notes, seen, places = [], set(), []

    def search(cuisine, radius=radius_m):
        for cat in categories:
            out = json.loads(tools.search_places(origin["lat"], origin["lon"], cat, radius, cuisine, PER_CATEGORY + len(exclude)))
            for p in out.get("places", []):
                key = p.get("osm_id") or p["name"]
                if key not in seen and key not in exclude:
                    seen.add(key)
                    places.append({**p, "id": key})

    search(brief.cuisine)                     # a category with no match for the cuisine contributes nothing
    wide = radius_m
    while not places and brief.cuisine and wide < MAX_RADIUS_M:      # asked for something specific: look further out first
        wide = min(wide * 2, MAX_RADIUS_M)
        search(brief.cuisine, wide)
        if places:
            notes.append(f"No {brief.cuisine} places within {radius_m} m, so the search was widened to {wide} m.")
    # still nothing: the caller says so and offers what is nearby; showing other cuisines here would not answer the request
    places.sort(key=lambda p: p.get("distance_m", 0))
    return places[:MAX_CANDIDATES], origin, notes


def nearby_cuisines(brief: Brief, radius_m: int, limit: int = 4) -> list[str]:
    """What the area does have, most common first, for when the cuisine asked for is not there at all."""
    try:
        places, _, _ = gather_candidates(brief.model_copy(update={"cuisine": None}), radius_m)
    except ValueError:
        return []
    counts: dict[str, int] = {}
    for p in places:
        for c in (p.get("cuisine") or "").split(";"):
            c = c.strip().replace("_", " ").lower()
            if c and c != (brief.cuisine or "").lower():
                counts[c] = counts.get(c, 0) + 1
    return [c.capitalize() for c, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:limit]]


# ------------------------------------------------------------------ scouts

@dataclass
class ScoutReport:
    name: str
    skills_loaded: list[str]
    fallback: bool = False              # True when the model skipped the script and code ran it
    note: str = ""
    output: dict | None = None
    error: str = ""
    specialist: str = ""

    def public(self) -> dict:
        return {"scout": self.name, "specialist": self.specialist, "skills_loaded": self.skills_loaded,
                "fallback": self.fallback, "note": self.note, "error": self.error,
                "summary": (self.output or {}).get("summary")}


async def run_specialist(llm: LLM, specialist: str, scouts: list[str], brief: Brief, candidates: list[dict],
                         origin: dict, group: dict, params: dict[str, dict] | None = None) -> dict[str, ScoutReport]:
    """One specialist agent looks at the shared pool with its own skills. Whatever it skips, code runs."""
    params = params or {}
    state = RunState(group=group, candidates=candidates, brief={**brief.model_dump(), "origin": origin})
    jobs = [{"scout": n, "skill": SCOUTS[n].skill, "script": SCOUTS[n].script, "task": SCOUTS[n].task,
             "params": params[n] if n in params else scout_params(n, brief)} for n in scouts]
    note, model_error = "", ""
    try:
        note = await llm.run_specialist(specialist, jobs, state)
    except Exception as exc:                        # a flaky model must not sink the whole plan
        model_error = f"{type(exc).__name__}: {str(exc)[:200]}"
    reports: dict[str, ScoutReport] = {}
    for job in jobs:
        skill = job["skill"]
        fallback = skill not in state.outputs
        if fallback:                                # the model skipped the script: code runs it
            await asyncio.to_thread(load_skill_impl, state, skill)
            await asyncio.to_thread(run_script_impl, state, skill, job["script"], json.dumps(job["params"]))
        output = state.outputs.get(skill)
        loaded = [skill] if skill in state.loaded_skills else []
        if output is None or "error" in output:
            error = (output or {}).get("error") or model_error or "script produced no output"
            reports[job["scout"]] = ScoutReport(job["scout"], loaded, fallback, note, None, error, specialist)
        else:
            reports[job["scout"]] = ScoutReport(job["scout"], loaded, fallback, note or model_error, output, "", specialist)
    return reports


# ------------------------------------------------------------------ rank + critic

def _by_id(report: ScoutReport | None) -> dict:
    if not report or not report.output:
        return {}
    return {r["id"]: r for r in report.output.get("results", [])}


def _with_menu_evidence(d: dict | None, ev: dict, needs: list[str]) -> dict | None:
    """Upgrade a need from unknown/inferred/limited to 'menu' when the website mentions it.
    A vegan mention also covers vegetarian."""
    if not d or not ev:
        return d
    upgraded = {k: dict(v) for k, v in d["needs"].items()}
    for need in needs:
        topics = [need] + (["vegan"] if need == "vegetarian" else [])
        for t in topics:
            if t in ev and upgraded[need]["status"] in ("unknown", "inferred", "limited"):
                hit = ev[t][0]
                upgraded[need] = {"status": "menu", "evidence": hit["quote"], "url": hit["url"]}
                break
    overall = min((r["status"] for r in upgraded.values()), key=osm_diet._RANK.__getitem__, default="confirmed")
    return {"overall": overall, "needs": upgraded}


def merge_evidence(reports: dict[str, ScoutReport], keys: list[str]) -> dict[str, dict]:
    """Combine what the specialists read from the same websites: id -> {evidence, about, website}."""
    merged: dict[str, dict] = {}
    for key in keys:
        report = reports.get(key)
        for r in ((report.output or {}).get("results") or []) if report else []:
            m = merged.setdefault(r["id"], {"id": r["id"], "evidence": {}, "about": "", "website": r.get("website")})
            for topic, quotes in (r.get("evidence") or {}).items():
                m["evidence"].setdefault(topic, quotes)
            m["about"] = m["about"] or r.get("about") or ""
            m["website"] = m["website"] or r.get("website")
    return merged


def rank(candidates: list[dict], reports: dict[str, ScoutReport], brief: Brief, group: dict,
         evidence: dict | None = None) -> tuple[list[dict], list[dict]]:
    """Merge scout results into one record per place. Returns (ranked, excluded).
    `evidence` is the website-evidence scout's results by id, when it has run."""
    evidence = evidence or {}
    fit, hours, diet, insp, tastes = (_by_id(reports.get(n)) for n in ("fit", "hours", "diet", "inspection", "taste"))
    inspection_ran = bool(reports.get("inspection") and reports["inspection"].output)
    adjust = inspections.policy()["rank_adjust"] if inspection_ran else {}
    rk = ranking()
    ranked, excluded = [], []
    favorites = set(group.get("cuisines", []))
    for place in candidates:
        pid = place["id"]
        name = place["name"]
        flags: list[str] = []
        ev = (evidence.get(pid) or {}).get("evidence") or {}
        h, d = hours.get(pid), _with_menu_evidence(diet.get(pid), ev, brief.dietary_needs)
        if h and h["status"] == "closed":
            excluded.append({"osm_id": pid, "name": name, "reason": "closed at the requested time"})
            continue
        if d and d["overall"] == "conflict":
            excluded.append({"osm_id": pid, "name": name, "reason": "map data says it cannot meet a dietary need"})
            continue
        i = insp.get(pid) if inspection_ran else None
        if inspection_ran and i is None:
            i = {"status": "unknown"}
        if i and i.get("exclude"):
            excluded.append({"osm_id": pid, "name": name, "reason": i["exclude"]})
            continue
        if name.strip().lower() in group.get("avoid_names", []):
            excluded.append({"osm_id": pid, "name": name, "reason": "a group member disliked it before"})
            continue
        cuisines = set((place.get("cuisine") or "").split(";"))
        hated = cuisines & set(group.get("dislikes", []))
        if hated:
            excluded.append({"osm_id": pid, "name": name, "reason": f"someone dislikes {sorted(hated)[0]}"})
            continue
        f = fit.get(pid, {})
        score = f.get("score", 50)
        if h:
            score += rk["hours"].get(h["status"], 0)
            if h["status"] == "unknown":
                flags.append("hours not listed")
            elif h["status"] == "closes_during_visit":
                flags.append(f"closes at {h.get('closes_at')}")
        if d:
            score += rk["diet"].get(d["overall"], 0)
            if d["overall"] == "menu":
                flags.append("diet mentioned on website")
            elif d["overall"] in ("unknown", "inferred", "limited"):
                flags.append(f"diet {d['overall']}")
        if i:
            score += adjust.get(i["status"], 0) + (adjust.get("closed_by_dohmh", 0) if i.get("closed_by_dohmh") else 0)
            if i["status"] in ("B", "C"):
                flags.append(f"health grade {i['status']}")
        if cuisines & favorites:
            score += rk["group"]["favorite_cuisine"]
        if name.strip().lower() in group.get("liked_names", []):
            score += rk["group"]["liked_before"]
        t = tastes.get(pid)
        if t and t.get("score") is not None:
            score += rk["taste"]["weight"] * t["score"]
        if brief.wants_outdoor:
            if place.get("outdoor_seating") == "yes":
                score += rk["outdoor_requested"]["confirmed"]
            elif "outdoor" in ev:
                score += rk["outdoor_requested"]["website_mention"]
            else:
                flags.append("outdoor not confirmed")
        if brief.party_size >= LARGE_GROUP and "groups" in ev:
            score += rk["large_group"]["website_mention"]
        vibes = [{"topic": t, **ev[t][0]} for t in vibe_topics(brief) if t in ev]
        if vibes:
            score += rk["vibe"]["website_mention"]
        ranked.append({
            "osm_id": pid, "name": name, "address": place.get("address"),
            "lat": place.get("lat"), "lon": place.get("lon"),
            "distance_m": place.get("distance_m"), "cuisine": place.get("cuisine"),
            "opening_hours": place.get("opening_hours"), "diet_tags": place.get("diet"),
            "score": f.get("score"), "confidence": f.get("confidence"),
            "matched": f.get("matched", []), "missed": f.get("missed", []), "unknown": f.get("unknown", []),
            "outdoor_seating": place.get("outdoor_seating"), "outdoor_license": place.get("outdoor_license"),
            "website": place.get("website"), "evidence": ev,
            "kind": place.get("kind"), "about": (evidence.get(pid) or {}).get("about") or "",
            "site": (evidence.get(pid) or {}).get("website"), "vibe": vibes,
            "taste": {**t, "solo": len(group.get("members", [])) <= 1} if t and t.get("score") is not None else None,
            "hours": h, "diet": d, "inspection": i, "flags": flags, "rank_score": score,
        })
    ranked.sort(key=lambda r: (-r["rank_score"], r["distance_m"] or 0))
    return ranked, excluded


def critic(shortlist: list[dict], candidates: dict[str, dict], brief: Brief,
           reports: dict[str, ScoutReport], expected: list[str]) -> tuple[list[dict], list[dict]]:
    """Independent check. Re-derives hours and diet from the raw place data instead of trusting
    the scouts, so a scout that misbehaves cannot slip a bad place through.
    Returns (picks that survive, objections)."""
    objections, kept = [], []
    health = inspections.lookup([p["osm_id"] for p in shortlist]) if inspections.available() else {}
    when = datetime.fromisoformat(brief.when) if brief.when else None
    for pick in shortlist:
        raw = candidates[pick["osm_id"]]
        bad = None
        if when:
            real = osm_hours.status(raw.get("opening_hours"), when, brief.duration_hours)["status"]
            if real == "closed":
                bad = "closed at the requested time"
        if brief.dietary_needs and not bad:
            if osm_diet.check_place(raw, brief.dietary_needs)["overall"] == "conflict":
                bad = "map data says it cannot meet a dietary need"
        if not bad and pick["osm_id"] in health:
            bad = inspections.assess(health[pick["osm_id"]]).get("exclude")
        if bad:
            objections.append({"type": "violation", "place": pick["name"], "detail": bad})
        else:
            kept.append(pick)
    for name in expected:
        if reports.get(name) is None or reports[name].output is None:
            label = SPECIALISTS[SCOUTS[name].specialist].title if name in SCOUTS else name
            objections.append({"type": "scout_failed", "detail": f"part of the {label}'s work ({name.replace('_', ' ')}) did not run"})
    if kept and brief.when:
        unknown = sum(1 for p in kept if (p["hours"] or {}).get("status") == "unknown")
        if unknown:
            objections.append({"type": "hours_unverified", "detail": f"{unknown} of {len(kept)} picks have no hours data"})
    if kept and brief.dietary_needs:
        unknown = sum(1 for p in kept if (p["diet"] or {}).get("overall") in ("unknown", "inferred", "limited"))
        if unknown:
            objections.append({"type": "diet_unverified", "detail": f"{unknown} of {len(kept)} picks are not confirmed for the dietary needs"})
    if len(kept) < MIN_SHORTLIST:
        objections.append({"type": "too_few", "detail": f"only {len(kept)} places survive"})
    return kept, objections


# ------------------------------------------------------------------ writing

def _hours_line(p: dict, brief: Brief) -> str:
    h = p["hours"]
    if not brief.when:
        return "No time given, so hours were not checked."
    if not h or h["status"] == "unknown":
        return "Hours not listed. Call ahead to confirm."
    if h["status"] == "open":
        return f"Open for your visit (until {h.get('closes_at')}). Listed hours: {h.get('opening_hours')}"
    return f"Closes at {h.get('closes_at')}, before your visit ends. Listed hours: {h.get('opening_hours')}"


def _host(url: str) -> str:
    return url.split("//")[-1].split("/")[0].removeprefix("www.")


def _evidence_lines(p: dict, brief: Brief) -> list[str]:
    ev = p.get("evidence") or {}
    lines = []
    if brief.wants_outdoor and p.get("outdoor_seating") != "yes" and "outdoor" in ev:
        q = ev["outdoor"][0]
        lines.append(f"   Outdoor: the website mentions \u201c{q['quote']}\u201d ({_host(q['url'])}), confirm when booking")
    if p.get("vibe"):
        v = p["vibe"][0]
        lines.append(f"   Vibe ({v['topic'].replace('_', ' ')}): the website mentions \u201c{v['quote']}\u201d ({_host(v['url'])})")
    if brief.party_size >= LARGE_GROUP and "groups" in ev:
        q = ev["groups"][0]
        lines.append(f"   Groups: the website mentions \u201c{q['quote']}\u201d ({_host(q['url'])})")
    return lines


def _plain_tag(text: str) -> str:
    """'diet:vegan=yes' is a map tag, not something to show a person."""
    def one(m):
        diet, val = m.group(1).replace("_", " "), m.group(2)
        return {"yes": f"tagged {diet} in the map data", "only": f"tagged {diet} only in the map data",
                "limited": f"tagged limited {diet} options in the map data"}.get(val, f"tagged {diet}={val} in the map data")
    return re.sub(r"diet:([a-z_]+)=([a-z]+)", one, text or "")


def _diet_line(p: dict, brief: Brief) -> str | None:
    if not brief.dietary_needs:
        return None
    d = p["diet"]
    if not d:
        return "Dietary needs were not checked."
    parts = []
    for need, r in d["needs"].items():
        label = need.replace("_", " ")
        if r["status"] == "confirmed":
            parts.append(f"{label}: confirmed ({_plain_tag(r['evidence'])})")
        elif r["status"] == "menu":
            parts.append(f"{label}: the website mentions \u201c{r['evidence']}\u201d ({_host(r['url'])}), confirm with the restaurant")
        elif r["status"] in ("limited", "inferred"):
            parts.append(f"{label}: {r['status']} ({_plain_tag(r['evidence'])}), confirm with the restaurant")
        else:
            parts.append(f"{label}: not listed, ask the restaurant")
    return "; ".join(parts)


def _taste_line(p: dict) -> str | None:
    """How a place connects to what the person rated before, in their own voice: 'you' for one person,
    names for a group. The reasons are the likeness (cuisine, kind, what the note said they liked, nearby), never a quote."""
    t = p.get("taste")
    if not t:
        return None
    b, floor = t["because"], taste.config()["mention_at"]
    solo = t.get("solo", False)
    who = "you" if solo else (b.get("member") or "someone in the group")
    liked = "you liked" if solo else f"{who} liked"
    if b.get("same_place"):
        return f"{who} rated this {b['rating']:g}/10 before"
    reasons = "; ".join(r.replace("{liked}", liked) for r in b.get("reasons") or [])
    why = f": {reasons}" if reasons else ""
    base = f"similar to {b['name']}, which {who} rated {b['rating']:g}/10{why}"
    if t["score"] >= floor:
        return base
    if t["score"] <= -floor:
        return base + ", so ranked lower"
    return None


def _health_line(p: dict) -> str | None:
    i = p.get("inspection")
    if not i:
        return None
    if i["status"] in ("A", "B", "C"):
        extra = f" ({'; '.join(i['flags'])})" if i.get("flags") else ""
        return f"Grade {i['status']}, graded {i['grade_date']}{extra}"
    if i["status"] == "ungraded":
        return "Inspected, no letter grade yet"
    return "No health grade found"


def _cuisine_text(p: dict) -> str:
    """'thai;dessert' -> 'Thai, dessert'. Empty when the map has no cuisine for the place."""
    items = [c.strip().replace("_", " ") for c in (p.get("cuisine") or "").split(";") if c.strip()]
    return (", ".join(items)).capitalize() if items else ""


def _kind_text(p: dict) -> str:
    kind = (p.get("kind") or "").replace("_", " ")
    return "" if kind and kind == _cuisine_text(p).lower() else kind     # "ice cream (ice cream)" says it twice


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


_GROUP_WORDS = re.compile(r"\b(group|groups|big table|large party|party of)\b", re.I)


def clean_why(text: str, brief) -> str:
    """A reason that talks about a group when only one or two people are going is dropped (the plain default is used)."""
    text = re.sub(r"\b([a-z]+(?:_[a-z]+)+)\b", lambda m: m.group(1).replace("_", " "), (text or "").strip())  # group_meal -> group meal
    if brief.party_size <= 2 and _GROUP_WORDS.search(text):
        text = " ".join(x for x in _sentences(text) if not _GROUP_WORDS.search(x))     # keep the sentences that do not talk about a group
    return text


FILLER = ("stands out", "stand out", "distinguishes itself", "functions as", "operates as", "proves notable",
          "sets it apart", "sets this", "distinguished from", "serves as the")
_HEALTH = re.compile(r"health|inspect|\bgrade\b", re.I)


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x]


def grade_claim_ok(sentence: str, p: dict) -> bool:
    """A sentence about health inspection is kept only when the place has a B or C grade and any letter it names matches."""
    if not _HEALTH.search(sentence):
        return True
    actual = _worth_saying(p)
    letters = {m.upper() for m in re.findall(r"\bgrade\s+([abc])\b", sentence, re.I)}
    return bool(actual) and (not letters or letters == {actual}) and not re.search(r"\b(lack|lacks|no|without|missing)\b", sentence, re.I)


def enforce_health_claims(whys: dict[str, str], picks: list[dict]) -> dict[str, str]:
    """Deterministic guard: the health line is printed under every place from the data, so a reason may mention
    inspection only for a B or C grade, and only with the right letter. Any other such sentence is dropped."""
    by_id = {p["osm_id"]: p for p in picks}
    out = {}
    for oid, text in whys.items():
        p = by_id.get(oid)
        kept = [x for x in _sentences(text) if p is None or grade_claim_ok(x, p)]
        out[oid] = " ".join(kept)
    return out


# A reason may name a cuisine only if the map data (or the place's own website text) says the place serves it. The
# group's favorite cuisines are about the people, never about the place: "serving Italian food" for a Portuguese
# restaurant came from mixing the two up.
CUISINE_WORDS = ("italian", "french", "portuguese", "spanish", "greek", "mexican", "chinese", "japanese", "korean", "thai",
                 "vietnamese", "indian", "turkish", "lebanese", "mediterranean", "american", "german", "ethiopian", "peruvian",
                 "brazilian", "cuban", "caribbean", "jamaican", "african", "middle eastern", "russian", "polish", "irish",
                 "british", "georgian", "israeli", "moroccan", "persian", "filipino", "indonesian", "malaysian", "taiwanese",
                 "cantonese", "szechuan", "sichuan", "argentinian", "colombian", "venezuelan", "nepalese", "afghan")
_CUISINE_RE = re.compile(r"\b(" + "|".join(sorted(CUISINE_WORDS, key=len, reverse=True)) + r")\b", re.I)
_DISH_TO_CUISINE = {"sushi": "japanese", "ramen": "japanese", "udon": "japanese", "izakaya": "japanese", "pizza": "italian",
                    "pasta": "italian", "tex-mex": "mexican", "taco": "mexican", "tacos": "mexican", "dim_sum": "chinese",
                    "noodle": "chinese", "dumpling": "chinese", "burger": "american", "steak_house": "american",
                    "tapas": "spanish", "crepe": "french", "gyro": "greek", "kebab": "turkish", "bibimbap": "korean",
                    "pho": "vietnamese", "curry": "indian", "arab": "middle eastern", "lebanese": "middle eastern"}


def served_cuisines(p: dict) -> set[str]:
    """The cuisines the data supports for this place: its map tags (and what those dishes imply) plus any cuisine its own
    website text names."""
    out: set[str] = set()
    for tag in re.split(r"[;,]", (p.get("cuisine") or "").lower()):
        tag = tag.strip()
        if not tag:
            continue
        out.add(tag.replace("_", " "))
        if tag in _DISH_TO_CUISINE:
            out.add(_DISH_TO_CUISINE[tag])
    out |= {m.lower() for m in _CUISINE_RE.findall(p.get("about") or "")}
    return out


def enforce_cuisine_claims(whys: dict[str, str], picks: list[dict]) -> dict[str, str]:
    """Deterministic guard: a sentence that names a cuisine the place is not tagged with (or its website does not name) is dropped."""
    by_id = {p["osm_id"]: p for p in picks}
    out = {}
    for oid, text in whys.items():
        p = by_id.get(oid)
        if p is None:
            out[oid] = text
            continue
        ok = served_cuisines(p)
        kept = [x for x in _sentences(text) if all(w.lower() in ok for w in _CUISINE_RE.findall(x))]
        out[oid] = " ".join(kept)
    return out


_CLAIMS = (("closest", re.compile(r"\bclosest\b", re.I)), ("farthest", re.compile(r"\bfarthest\b", re.I)),
           ("open latest", re.compile(r"\blatest\b", re.I)), ("only pick with", re.compile(r"\bonly\b.*\boutdoor\b", re.I)))


def enforce_contrast_claims(whys: dict[str, str], picks: list[dict]) -> dict[str, str]:
    """A sentence that says a place is the closest, the farthest, open latest or the only one with outdoor seating is
    kept only when the code worked out that contrast for that place (its stands_out list); otherwise it is dropped."""
    by_id = {p["osm_id"]: p for p in picks}
    out = {}
    for oid, text in whys.items():
        p = by_id.get(oid)
        stands = " ".join((p or {}).get("stands_out") or [])
        kept = [x for x in _sentences(text) if p is None or all(key in stands for key, rx in _CLAIMS if rx.search(x))]
        out[oid] = " ".join(kept)
    return out


def style_objections(whys: dict[str, str], picks: list[dict]) -> list["Objection"]:
    """Things the reader would notice and the reviewer model might not: filler phrases, naming another pick, a health claim
    that does not match the data. They go back to the writer once (the health claim is also dropped by code)."""
    found, names = [], {p["osm_id"]: _plain(p["name"]) for p in picks}
    by_id = {p["osm_id"]: p for p in picks}
    for oid, text in whys.items():
        low = _plain(text)
        hit = next((f for f in FILLER if f in low), None)
        if hit:
            found.append(Objection(osm_id=oid, type="repetitive",
                                   detail=f"Avoid the phrase '{hit}'. Say the contrast plainly, e.g. 'Closest of the picks at 141 m'."))
        other = next((n for i, n in names.items() if i != oid and n and n in low), None)
        if other:
            found.append(Objection(osm_id=oid, type="repetitive",
                                   detail="Do not name another place from the list; say 'the other picks' if you must compare."))
        if any(not grade_claim_ok(x, by_id[oid]) for x in _sentences(text) if oid in by_id):
            found.append(Objection(osm_id=oid, type="repetitive",
                                   detail="Do not mention the health inspection unless health_grade is given; use its exact letter."))
    return found


def default_why(p: dict, brief=None) -> str:
    """Used when the writer model gives no reason: what the place is, then why it fits."""
    what = " ".join(x for x in (_cuisine_text(p).lower(), _kind_text(p)) if x) or "place"
    head = _a(what).capitalize() + ("" if _cuisine_text(p) else " (cuisine not listed)")
    stands = (" Compared with the other picks: " + "; ".join(p["stands_out"][:2]) + ".") if p.get("stands_out") else ""
    fits = [m.replace("_", " ") for m in p["matched"] if m not in ("walkable", "kind_fits")]
    if fits:
        return head + (". Fits your request: " if brief is not None and brief.party_size <= 2 else ". Fits the group: ") + ", ".join(fits) + "." + stands
    return head + "." + stands


def _close_minutes(h: dict | None) -> int | None:
    """Closing time as minutes after 6am, so 01:00 counts as later than 23:00."""
    t = (h or {}).get("closes_at")
    try:
        hh, mm = (int(x) for x in str(t).split(":")[:2])
    except (TypeError, ValueError):
        return None
    return ((hh - 6) % 24) * 60 + mm


def differentiators(picks: list[dict], brief: Brief, group: dict | None = None) -> dict[str, list[str]]:
    """What sets each place apart from the OTHER picks, worked out in code from the specialists' findings, so the
    writer has real contrasts to use and the reviewer can check them. A single pick has nothing to contrast with."""
    out: dict[str, list[str]] = {p["osm_id"]: [] for p in picks}
    if len(picks) < 2:
        return out
    favorites = {c.lower() for c in (group or {}).get("cuisines", [])}

    def unique(match) -> list[dict]:
        hit = [p for p in picks if match(p)]
        return hit if len(hit) == 1 else []

    def cuisines(p):
        return {c.strip().replace("_", " ").lower() for c in (p.get("cuisine") or "").split(";") if c.strip()}

    for p in unique(lambda p: p["distance_m"] == min(q["distance_m"] or 9e9 for q in picks)):
        if len({q["distance_m"] for q in picks}) > 1:
            out[p["osm_id"]].append(f"the closest of these picks ({p['distance_m']} m)")
    far = max(picks, key=lambda q: q["distance_m"] or 0)
    if (far["distance_m"] or 0) - min(q["distance_m"] or 0 for q in picks) >= 150:
        out[far["osm_id"]].append(f"the farthest of these picks ({far['distance_m']} m)")
    for p in unique(lambda p: p.get("outdoor_seating") == "yes"):
        out[p["osm_id"]].append("the only pick with " + ("licensed " if p.get("outdoor_license") else "") + "outdoor seating")
    for p in unique(lambda p: favorites & cuisines(p)):
        out[p["osm_id"]].append("the only pick matching a favorite cuisine of the group")
    for p in picks:
        mine = cuisines(p)
        if mine and not any(mine & cuisines(q) for q in picks if q is not p):
            out[p["osm_id"]].append(f"the only {'/'.join(sorted(mine))} place in this list")
    for p in unique(lambda p: (p.get("hours") or {}).get("opening_hours") == "24/7"):
        out[p["osm_id"]].append("open 24 hours")
    closes = {p["osm_id"]: _close_minutes(p.get("hours")) for p in picks if (p.get("hours") or {}).get("status") == "open"}
    if len(closes) > 1 and len(set(closes.values())) > 1:
        latest = max(closes, key=closes.get)
        if sum(1 for v in closes.values() if v == closes[latest]) == 1 and not any("24 hours" in d for d in out[latest]):
            out[latest].append(f"open latest of these picks (until {next(p for p in picks if p['osm_id'] == latest)['hours']['closes_at']})")
    for p in picks:
        h = p.get("hours") or {}
        if h.get("status") == "closes_early":
            out[p["osm_id"]].append(f"closes at {h.get('closes_at')}, before the visit ends")
        if _worth_saying(p):
            out[p["osm_id"]].append(f"health inspection grade {_worth_saying(p)}")
    return {k: v[:4] for k, v in out.items()}


def repeated_wording(whys: dict[str, str], opening_words: int = 3, shared_run: int = 4, shared_by: int = 3) -> dict[str, str]:
    """Reasons that read alike: two start with the same words, or three share a run of words. Returns
    osm_id -> the phrase it repeats, so the writer can be sent back once to vary them."""
    def words(t):
        return re.findall(r"[a-z0-9']+", t.lower())
    tokens = {i: words(t) for i, t in whys.items() if t}
    found: dict[str, str] = {}
    openings: dict[tuple, list[str]] = {}
    for i, w in tokens.items():
        if len(w) >= opening_words:
            openings.setdefault(tuple(w[:opening_words]), []).append(i)
    for phrase, ids in openings.items():
        if len(ids) >= 2:
            for i in ids[1:]:                    # the first keeps its wording
                found.setdefault(i, " ".join(phrase) + " ...")
    runs: dict[tuple, list[str]] = {}
    for i, w in tokens.items():
        for k in {tuple(w[j:j + shared_run]) for j in range(len(w) - shared_run + 1)}:
            runs.setdefault(k, []).append(i)
    for phrase, ids in runs.items():
        if len(ids) >= shared_by:
            for i in ids[1:]:
                found.setdefault(i, " ".join(phrase))
    return found


def _worth_saying(p: dict):
    """The writer only hears about a health grade when it is a real caution (B or C); A and ungraded are printed separately."""
    status = str((p.get("inspection") or {}).get("status") or "").strip().upper()
    return status if status in ("B", "C") else None


def _relevant_criteria(brief: Brief | None) -> set[str]:
    """Criteria worth telling the writer about when the map data is silent or says no: only what the group asked for."""
    if brief is None:
        return set()
    wanted = {n.replace("-", "_") for n in brief.dietary_needs} | {"kind_fits"}
    if brief.wants_outdoor:
        wanted.add("outdoor_seating")
    if brief.party_size >= LARGE_GROUP:
        wanted.add("large_party")
    return wanted


def writer_facts(p: dict, brief: Brief | None = None) -> dict:
    """What the writer model may know about one place. Nothing else reaches it. With a brief, gaps in the data
    (an unknown wheelchair tag, a missing Wi-Fi tag) are left out unless the group asked about them, and empty
    fields are dropped, so the model has nothing irrelevant to repeat."""
    keep = _relevant_criteria(brief)
    facts = {"osm_id": p["osm_id"], "name": p["name"], "cuisine": p["cuisine"], "kind": p.get("kind"),
             "taste_note": _taste_line(p), "website_says": p.get("about") or None,
             "vibe_quotes": [v["quote"] for v in p.get("vibe") or []],
             "distance_m": p["distance_m"], "stands_out_for": p.get("stands_out") or [],
             "fits": [m for m in p["matched"] if m != "walkable"],
             "does_not_fit": [m for m in p["missed"] if brief is None or m in keep],
             "no_data_for": [m for m in p["unknown"] if brief is None or m in keep],
             "hours": (p["hours"] or {}).get("status"),
             "diet": (p["diet"] or {}).get("overall") if brief is None or brief.dietary_needs else None,
             "health_grade": _worth_saying(p),
             "outdoor": p.get("outdoor_seating") == "yes"}
    return facts if brief is None else {k: v for k, v in facts.items() if v not in (None, "", [], False) or k == "osm_id"}


def maps_url(p: dict) -> str | None:
    """A Google Maps search link for the place (name and address find the business; coordinates are the fallback)."""
    from urllib.parse import quote_plus
    if p.get("name"):
        where = p.get("address") or (f"{p['lat']},{p['lon']}" if p.get("lat") is not None and p.get("lon") is not None else "")
        return "https://www.google.com/maps/search/?api=1&query=" + quote_plus(f"{p['name']} {where}".strip())
    if p.get("lat") is not None and p.get("lon") is not None:
        return f"https://www.google.com/maps/search/?api=1&query={p['lat']},{p['lon']}"
    return None


def place_card(p: dict, brief: Brief, whys: dict[str, str], rank: int) -> dict:
    """Everything the shortlist says about one place, as separate fields. compose() prints it as text;
    the page draws it as a card. One source, so the two never disagree."""
    kind = _kind_text(p)
    cuisine = _cuisine_text(p)
    seating = outdoor.describe(p)
    evid = [e.strip() for e in _evidence_lines(p, brief)]
    if seating:
        outdoor_line = seating
    elif brief.wants_outdoor and not any("Outdoor:" in e for e in evid):
        outdoor_line = "not confirmed, ask when you book"
    else:
        outdoor_line = None
    return {"rank": rank, "osm_id": p["osm_id"], "name": p["name"], "address": p.get("address"),
            "distance_m": p.get("distance_m"), "lat": p.get("lat"), "lon": p.get("lon"),
            "why": whys.get(p["osm_id"]) or default_why(p, brief),
            "cuisine": cuisine or None, "kind": kind or None,
            "hours": _hours_line(p, brief), "hours_status": (p.get("hours") or {}).get("status"),
            "diet": _diet_line(p, brief) or None, "outdoor": outdoor_line, "evidence": evid,
            "taste": _taste_line(p), "health": _health_line(p),
            "grade": (p.get("inspection") or {}).get("status") if (p.get("inspection") or {}).get("status") in ("A", "B", "C") else None,
            "website": p.get("website"), "maps_url": maps_url(p)}


def extra_notes(group: dict, notes: list[str], objections: list[dict]) -> list[str]:
    extra = list(notes)
    if group.get("unverifiable"):
        extra.append("The map data cannot check: " + ", ".join(group["unverifiable"]) + ". Ask each restaurant.")
    extra += [o["detail"] for o in objections if o["type"] == "scout_failed"]
    return extra


def cards_for(brief: Brief, picks: list[dict], whys: dict[str, str]) -> list[dict]:
    return [place_card(p, brief, whys, i) for i, p in enumerate(picks, 1)]


def shortlist_heading(brief: Brief, more: bool = False) -> str:
    when = f" on {brief.when.replace('T', ' at ')}" if brief.when else ""
    return f"{'More places' if more else 'Shortlist'} for {brief.party_size} near {brief.location}{when}:"


def compose(brief: Brief, picks: list[dict], whys: dict[str, str], group: dict, notes: list[str],
            objections: list[dict], more: bool = False) -> str:
    lines = [shortlist_heading(brief, more), ""]
    for c in cards_for(brief, picks, whys):
        dist = f" ({c['distance_m']} m away)" if c.get("distance_m") is not None else ""
        lines.append(f"{c['rank']}. **{c['name']}**" + (f", {c['address']}" if c.get("address") else "") + dist)
        lines.append(f"   {c['why']}")
        lines.append(f"   Cuisine: {c['cuisine'] or 'not listed in the map data'}" + (f" ({c['kind']})" if c["kind"] else ""))
        lines.append(f"   Hours: {c['hours']}")
        if c["diet"]:
            lines.append(f"   Diet: {c['diet']}")
        if c["outdoor"]:
            lines.append(f"   Outdoor: {c['outdoor']}")
        lines += [f"   {e}" for e in c["evidence"]]
        if c["taste"]:
            lines.append(f"   Your taste: {c['taste']}")
        if c["health"]:
            lines.append(f"   Health inspection: {c['health']}")
        lines.append("")
    extra = extra_notes(group, notes, objections)
    if extra:
        lines += ["Notes:"] + [f"- {e}" for e in extra] + [""]
    lines.append("Place data: (c) OpenStreetMap contributors. No ratings or reviews are available.")
    return "\n".join(lines)


# ------------------------------------------------------------------ the pipeline

def _usage(llm) -> dict:
    return dict(getattr(llm, "usage", {}) or {})


def carry_over(parsed: ParsedRequest, previous: ParsedRequest | None) -> ParsedRequest:
    """How a message relates to the earlier request decides what it inherits. The model judges the relation;
    this is the safety net for facts it dropped.

    same_outing  adjusts or answers the earlier request ("add Sam", "make it 8pm"): keeps place, time, party, meal.
    follow_on    a new stop tied to the same outing ("after dinner, dessert nearby"): keeps the place, the people and
                 the occasion, but not the meal; its time is the earlier plan's end only if the message says "after".
    neither      a different outing: inherits nothing, so the planner asks instead of assuming.
    """
    if previous is None or not (parsed.same_outing or parsed.follow_on or parsed.more):
        return parsed.model_copy(update={"seen_ids": []})            # a different search starts with nothing seen
    if parsed.same_outing or parsed.more:
        fields = ("location", "when", "party_size", "duration_hours", "meal")
        if parsed.more:                                              # "more options" keeps everything about the search itself
            fields += ("cuisine", "dietary_needs", "occasions", "wants_outdoor")
    else:
        fields = ("location", "party_size", "occasions", "dietary_needs")
    fill = {f: getattr(previous, f) for f in fields if not getattr(parsed, f) and getattr(previous, f)}
    fill["seen_ids"] = list(previous.seen_ids) if (parsed.same_outing or parsed.more) else []
    if (parsed.same_outing or parsed.more) and parsed.when and "T" not in parsed.when and previous.when and previous.when.startswith(parsed.when):
        fill["when"] = previous.when          # a bare date that restates the earlier day keeps the earlier hour
    if parsed.follow_on and parsed.after_previous and "T" not in (parsed.when or "") and "T" in (previous.when or ""):
        try:
            end = datetime.fromisoformat(previous.when) + timedelta(hours=previous.duration_hours or 2.0)
            fill["when"] = end.strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            pass
    return parsed.model_copy(update=fill)


def missing_details(parsed: ParsedRequest, group: dict | None = None) -> list[str]:
    """What must be known before planning. Never guessed: the user is asked."""
    missing = []
    if not parsed.party_size and ("group_meal" in parsed.occasions or parsed.party_unknown) \
            and len((group or {}).get("members", [])) <= 1:
        missing.append("party")                    # "a group dinner" with nobody counted is not a table for two
    if not parsed.location:
        missing.append("location")
    if not parsed.any_time and "T" not in (parsed.when or ""):
        missing.append("time" if parsed.when else "when")
    return missing


MOODS = ["Dinner", "Drinks", "Brunch", "Coffee", "Dessert", "Surprise me, anything works"]
SURPRISE = MOODS[-1]
# What is worth offering at each hour, so a 7pm request is never offered brunch. No time given: every choice.
MOODS_BY_HOUR = [(range(5, 9), ["Breakfast", "Coffee"]), (range(9, 11), ["Breakfast", "Brunch", "Coffee"]),
                 (range(11, 14), ["Brunch", "Lunch", "Coffee"]), (range(14, 15), ["Lunch", "Coffee", "Dessert"]),
                 (range(15, 17), ["Coffee", "Dessert", "Drinks"]), (range(17, 22), ["Dinner", "Drinks"])]


def mood_choices(when: str | None) -> list[str]:
    """The quick answers to "what are you in the mood for", limited to what fits the hour asked about."""
    try:
        hour = datetime.fromisoformat(when).hour if when and "T" in when else None
    except ValueError:
        hour = None
    if hour is None:
        return list(MOODS)
    for hours, moods in MOODS_BY_HOUR:
        if hour in hours:
            return [*moods, SURPRISE]
    return ["Drinks", "Dessert", SURPRISE]                      # late night, 10pm to 5am


def too_vague(parsed: ParsedRequest, previous: ParsedRequest | None = None) -> bool:
    """A request that names no meal, cuisine, specific occasion, diet or seating cannot be told apart from any other
    outing ("somewhere nice on Friday"), so the user is asked what they are in the mood for. Asked once: a reply to
    that question, or "surprise me", always goes through."""
    if parsed.no_preference or (previous is not None and previous.clarify):
        return False
    specific_occasion = [o for o in parsed.occasions if o != "group_meal"]
    return not (parsed.meal or parsed.cuisine or specific_occasion or parsed.dietary_needs or parsed.wants_outdoor)


def ask_for(parsed: ParsedRequest, missing: list[str]) -> str:
    asks = []
    if "location" in missing:
        asks.append("which neighborhood should we look in")
    if "party" in missing:
        asks.append("how many people are coming")
    if "when" in missing:
        asks.append("what day and time")
    if "time" in missing:
        try:
            day = datetime.fromisoformat(parsed.when[:10]).strftime("%A %b %-d")
        except ValueError:
            day = parsed.when
        asks.append(f"what time on {day}")
    if "mood" in missing:
        ask = "what are you in the mood for (a meal like dinner or drinks, a cuisine, or a vibe)"
        asks.append(ask)
    return "To plan this, " + " and ".join(asks) + "?"


def shown_context(picks: list[dict], origin: dict | None) -> dict:
    """What the page sends back next turn so a question about 'the second one' or 'Cafe Paradiso' can be answered
    without planning again: the facts behind each listed place, no model prose."""
    places = []
    for rank_no, p in enumerate(picks, 1):
        ev = {t: [q["quote"] for q in qs[:2]] for t, qs in (p.get("evidence") or {}).items() if qs}
        h, i, d = p.get("hours") or {}, p.get("inspection") or {}, p.get("diet") or {}
        facts = {"rank": rank_no, "osm_id": p["osm_id"], "id": p["osm_id"], "name": p["name"], "address": p.get("address"),
                 "lat": p.get("lat"), "lon": p.get("lon"), "distance_m": p.get("distance_m"),
                 "cuisine": p.get("cuisine"), "kind": p.get("kind"), "opening_hours": p.get("opening_hours"),
                 "website": p.get("website"), "outdoor_seating": p.get("outdoor_seating"),
                 "hours_status": h.get("status"), "closes_at": h.get("closes_at"),
                 "health_grade": i.get("status") if i.get("status") not in (None, "unknown") else None,
                 "diet": d.get("overall"), "website_says": p.get("about") or None,
                 "website_quotes": ev or None, "stands_out_for": p.get("stands_out") or None,
                 "fits": [m for m in p.get("matched", []) if m != "walkable"] or None}
        places.append({k: v for k, v in facts.items() if v not in (None, "", [], {})})
    return {"places": places, "origin": origin or {}}


ABOUT_PATH = Path(__file__).parent / "about.md"


def about_facts() -> str:
    """The fact sheet the 'about' agent answers from: the data sources, how the agents work, the limits."""
    return ABOUT_PATH.read_text(encoding="utf-8")


async def about(message: str, llm: LLM, group: dict, previous: ParsedRequest | None, memory_trace: dict) -> dict:
    """A question about ForkCaster itself ("what data are you using?", "how were you built?"). It never plans, and it
    leaves the earlier request untouched, so a question the app asked is still waiting for its answer."""
    try:
        answer = (await llm.about(message, group)).strip()
    except Exception:
        answer = ""
    return {"status": "answer", "route": "about", "memory": memory_trace,
            "about": {"calls": list(getattr(llm, "last_about_calls", []) or [])},
            "request": previous.model_dump() if previous else None, "usage": _usage(llm),
            "response": answer or "I could not look that up just now. Please ask again."}


async def discuss(message: str, llm: LLM, group: dict, previous: ParsedRequest | None, memory_trace: dict) -> dict | None:
    """A question about places already shown. The discuss agent answers from their stored facts and may research with the
    same skills the planning team uses. Returns None when the user actually wants a new or changed search."""
    try:
        d = await llm.discuss(message, group, previous.model_dump() if previous else {})
    except Exception as exc:
        return {"status": "answer", "route": "discuss", "memory": memory_trace, "discussion": {"calls": [], "error": str(exc)[:200]},
                "request": previous.model_dump() if previous else None, "usage": _usage(llm),
                "response": "I could not look that up just now. Please ask again, or tell me what to search for."}
    if d.new_search:
        return None
    return {"status": "answer", "route": "discuss", "memory": memory_trace,
            "discussion": {"calls": d.calls, "skills_loaded": d.skills_loaded},
            "request": previous.model_dump() if previous else None, "usage": _usage(llm),
            "response": d.answer.strip() or "I do not have anything on that in the data. Want me to search again?"}


class Timeline:
    """When each agent started and finished (milliseconds from the start of the request). Agents that ran at the same
    time overlap, which is how the page draws the fan-out. Recorded for the trace only; nothing else reads it."""

    def __init__(self):
        self.t0 = time.perf_counter()
        self.spans: list[dict] = []

    def now(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)

    async def run(self, stage: str, agent: str, coro, parallel: bool = False, detail: str = ""):
        start = self.now()
        try:
            return await coro
        finally:
            self.spans.append({"stage": stage, "agent": agent, "start": start, "end": self.now(),
                               "parallel": parallel, "detail": detail})


async def plan(message: str, llm: LLM, group: dict | None = None, previous: ParsedRequest | None = None,
               allow_discuss: bool = True, _tl: Timeline | None = None) -> dict:
    """previous: the request from the last turn of this chat, so 'add Sam's profile' keeps the place and time.
    group["shown"] / group["history"]: what the last answer listed and the last few turns, so the gatekeeper can
    route a question about those places to the discuss agent instead of planning again."""
    group = group or {}
    base_group = group
    tl = _tl or Timeline()
    memories = await tl.run("Memory", "Memory retrieval (one call per person)", memory_layer.retrieve(llm, group, message))
    group = {**group, "memories": memories}
    memory_trace = {"retrieved": memory_layer.trace_retrieved(memories)}
    raw = await tl.run("Gatekeeper", "Gatekeeper: reads the request and routes it", llm.parse_request(message, group, previous))
    if raw.route == "about" and hasattr(llm, "about"):
        answered = await tl.run("About", "About agent: answers from ForkCaster's fact sheet", about(message, llm, group, previous, memory_trace))
        answered["timeline"] = tl.spans
        return answered
    if allow_discuss and raw.route == "discuss" and (group.get("shown") or {}).get("places") and hasattr(llm, "discuss"):
        answered = await tl.run("Discuss", "Discuss agent: answers from the places already shown",
                                discuss(message, llm, group, previous, memory_trace))
        if answered is not None:
            answered["timeline"] = tl.spans
            return answered
        return await plan(message, llm, base_group, previous, allow_discuss=False, _tl=tl)    # they want a new search: hand off to the team
    parsed = carry_over(raw, previous)
    missing = missing_details(parsed, group)
    if too_vague(parsed, previous):
        missing.append("mood")                     # asked together with anything else that is missing, in one question
    if parsed.clarify or missing:
        question = parsed.clarify or ask_for(parsed, missing)
        out = {"status": "clarify", "response": question,        # kept, so the model knows what the next reply answers
               "request": parsed.model_copy(update={"clarify": question}).model_dump(), "memory": memory_trace,
               "usage": _usage(llm), "timeline": tl.spans}
        if "mood" in missing and not parsed.clarify:
            out["choices"] = mood_choices(parsed.when)   # tap-to-answer buttons, only the ones that fit the hour
        return out

    when = parsed.when or None
    if when:
        try:
            datetime.fromisoformat(when)
        except ValueError:
            return {"status": "clarify", "response": f"I could not read the time '{when}'. What day and time is it?",
                    "request": parsed.model_copy(update={"when": ""}).model_dump(), "usage": _usage(llm)}
    needs = list(group.get("dietary_needs", []))
    for n in parsed.dietary_needs:
        norm = osm_diet.normalize_need(n)
        if norm and norm not in needs:
            needs.append(norm)
    brief = Brief(
        location=parsed.location, when=when, duration_hours=parsed.duration_hours or 2.0,
        party_size=parsed.party_size or max(1, len(group.get("members", []))),
        occasions=parsed.occasions or ["group_meal"], dietary_needs=needs,
        cuisine=parsed.cuisine or None, wants_outdoor=parsed.wants_outdoor,
        meal=occasion_profiles.normalize_meal(parsed.meal))

    optional = allowed_skills(parsed.skills)
    notes: list[str] = []
    if raw.follow_on and parsed.when and parsed.when != raw.when:
        notes.append(f"Timed for right after your earlier plan ({parsed.when.replace('T', ' at ')}). Tell me if you want a different time.")
    if not brief.when:
        notes.append("No date or time was given, so opening hours were not checked.")
    exclude: set[str] = set()
    if parsed.more:                                  # different places from the ones already listed
        exclude = set(parsed.seen_ids) | {str(s.get("osm_id")) for s in (group.get("shown") or {}).get("places", []) if s.get("osm_id")}
    radius, rounds = brief.radius_m, 0
    reports: dict[str, ScoutReport] = {}
    picks: list[dict] = []
    excluded: list[dict] = []
    objections: list[dict] = []
    by_id: dict[str, dict] = {}
    while rounds < MAX_ROUNDS:
        rounds += 1
        try:
            candidates, origin, cand_notes = await asyncio.to_thread(gather_candidates, brief, radius, exclude)
        except ValueError as exc:
            return {"status": "clarify", "response": f"I could not place '{brief.location}'. {exc}",
                    "usage": _usage(llm)}
        if not candidates and brief.cuisine:
            if exclude:                                  # "more options" and the cuisine has nothing left
                return {"status": "no_results", "brief": brief.model_dump(), "rounds": rounds,
                        "request": parsed.model_copy(update={"more": False}).model_dump(),
                        "response": (f"That is every {brief.cuisine} place I found near {brief.location}, and you have seen all of it. "
                                     "Try a bigger area, a different cuisine or a different time for more."),
                        "excluded": excluded, "objections": objections, "timeline": tl.spans,
                        "scouts": [], "usage": _usage(llm)}
            options = nearby_cuisines(brief, radius)
            ask = (f" Nearby I did find {', '.join(options[:-1]) + ' and ' + options[-1] if len(options) > 1 else options[0]} places. "
                   "Would you like one of those?") if options else " Try a different area or a different kind of food."
            out = {"status": "clarify",
                   "response": f"I could not find any {brief.cuisine} places within {MAX_RADIUS_M} m of {brief.location} in my map data.{ask}",
                   "request": parsed.model_copy(update={"cuisine": "", "clarify": ""}).model_dump(),
                   "usage": _usage(llm), "timeline": tl.spans}
            if options:
                out["choices"] = [f"{o} food" for o in options]
            return out
        if outdoor.available():
            await asyncio.to_thread(outdoor.enrich, candidates)
        by_id = {c["id"]: c for c in candidates}
        notes = [n for n in notes if n not in cand_notes] + cand_notes
        expected = scouts_for(brief, group, optional)
        stage_one = await asyncio.gather(*(
            tl.run("Stage 1", SPECIALISTS[sp].title, run_specialist(llm, sp, keys, brief, candidates, origin, group),
                   parallel=True, detail=", ".join(keys))
            for sp, keys in by_specialist(expected).items()))
        reports = {k: r for done in stage_one for k, r in done.items()}
        ranked, excluded = rank(candidates, reports, brief, group)
        evidence_by_id: dict = {}
        evidence_note = ""
        want_sites = False
        topics_by = evidence_topics(brief) if "menu-evidence" in optional else {}
        active = {sp: t for sp, t in topics_by.items() if t or sp == "atmosphere"}
        if ranked and active:                       # stage two: the specialists read the best few places' own websites
            want_sites = any(t for sp, t in active.items() if sp != "atmosphere") or brief.wants_outdoor
            limit = site_evidence.config()["fetch"]["max_sites_per_run"]
            ids = [p["osm_id"] for p in ranked if by_id[p["osm_id"]].get("website")][:limit]
            if ids:
                try:
                    await tl.run("Website reading", f"Fetch {len(ids)} restaurant websites (code, cached)",
                                 asyncio.to_thread(site_evidence.scan_many, {i: by_id[i]["website"] for i in ids}))   # fetch once; all read the cache
                except Exception as exc:      # website reading is a bonus: if it fails the plan goes on without it
                    notes.append(f"Could not read restaurant websites just now ({type(exc).__name__}), so menus were not checked.")
                stage_two = await asyncio.gather(*(
                    tl.run("Stage 2", f"{SPECIALISTS[sp].title} reads the websites",
                           run_specialist(llm, sp, [f"evidence_{sp}"], brief, candidates, origin, group,
                                          {f"evidence_{sp}": {"ids": ids, "topics": t}}),
                           parallel=True, detail=f"evidence_{sp}") for sp, t in active.items()))
                for done in stage_two:
                    reports.update(done)
                keys = [f"evidence_{sp}" for sp in active]
                expected = expected + keys
                evidence_by_id = merge_evidence(reports, keys)
                if want_sites:
                    named = [t for sp, ts in active.items() for t in ts if t not in vibe_topics(brief)]
                    seen = sum(1 for r in evidence_by_id.values() if any(t in r["evidence"] for t in named))
                    evidence_note = (f"Read the websites of {len(ids)} nearby places for "
                                     + ", ".join(dict.fromkeys(t.replace("_", " ") for t in named))
                                     + f"; {seen} mentioned something.")
                ranked, excluded = rank(candidates, reports, brief, group, evidence_by_id)
        began = tl.now()
        picks, objections = critic(ranked[:SHORTLIST_SIZE + 3], by_id, brief, reports, expected)
        tl.spans.append({"stage": "Critic", "agent": "Code critic: re-checks hours and diet, removes places",
                         "start": began, "end": tl.now(), "parallel": False, "detail": ""})
        picks = picks[:SHORTLIST_SIZE]
        if not any(o["type"] == "too_few" for o in objections) or radius >= MAX_RADIUS_M:
            break
        radius = min(radius * 2, MAX_RADIUS_M)
        notes.append(f"Too few good matches, so the search was widened to {radius} m.")

    if exclude and len(picks) < SHORTLIST_SIZE:
        notes.append(f"Only {len(picks)} new place{'s' * (len(picks) != 1)} fit{'s' * (len(picks) == 1)} that you have not seen yet; "
                     "that is all I found for this search.")
    if evidence_note:
        notes.append(evidence_note)
    elif want_sites and not any(by_id[p["osm_id"]].get("website") for p in ranked):
        notes.append("None of the top places list a website, so their menus could not be checked.")

    if not picks:
        return {"status": "no_results", "brief": brief.model_dump(), "rounds": rounds,
                "request": parsed.model_copy(update={"more": False}).model_dump(),
                "response": (f"That is everything I found near {brief.location} that fits, and you have seen all of it. "
                             "Try a bigger area, a different cuisine or a different time for more."
                             if exclude else
                             "I could not find a place that fits everyone within "
                             f"{radius} m of {brief.location}. Try a larger area, a different time, "
                             "or fewer restrictions."),
                "excluded": excluded, "objections": objections, "timeline": tl.spans,
                "scouts": [r.public() for r in reports.values()], "usage": _usage(llm)}

    for p, diff in zip(picks, differentiators(picks, brief, group).values()):
        p["stands_out"] = diff                       # what sets it apart from the other picks (the writer and reviewer read it)
    writeup, writer_error = Writeup(), ""
    for attempt in range(2):                        # one retry: a flaky model call should not cost the reasons
        try:
            writeup, writer_error = await tl.run("Writer", "Writer: one reason per place", llm.write(brief, picks, group)), ""
            break
        except Exception as exc:
            writer_error = f"{type(exc).__name__}: {str(exc)[:200]}"
    valid = {p["osm_id"] for p in picks}
    whys, order = {}, []
    for pick in writeup.picks:                      # citation check: only places the tools returned
        if pick.osm_id in valid and pick.osm_id not in whys:
            whys[pick.osm_id] = clean_why(pick.why, brief)
            order.append(pick.osm_id)
    if writer_error or not whys:
        notes.append("The writer model did not return reasons, so these descriptions come straight from the data."
                     + (f" ({writer_error})" if writer_error else ""))

    # The reviewer checks the writer's claims against the specialists' findings. It may flag a claim and
    # send the writer back once; it never removes a place (the code critic above owns that).
    review, rewritten = Review(), []
    if whys:
        try:
            saved = memory_layer.reminder(group.get("memories") or {})
            review = await tl.run("Reviewer", "Reviewer: checks the writer's claims against the findings",
                                  llm.review(brief, [p for p in picks if p["osm_id"] in whys], whys,
                                             **({"saved_memories": saved} if saved else {})))
        except Exception as exc:
            notes.append(f"The reviewer did not run ({type(exc).__name__}), so the reasons were not cross-checked.")
        review.objections = [o for o in review.objections if o.osm_id in valid or not o.osm_id]
        for oid, phrase in repeated_wording(whys).items():       # reasons that read alike are sent back once
            review.objections.append(Objection(osm_id=oid, type="repetitive",
                                               detail=f"This reason repeats wording used for other places ('{phrase}'). "
                                                      "Rewrite it with a different opening and a different main fact, "
                                                      "using this place's stands_out_for."))
        review.objections += style_objections(whys, picks)
        redo_ids = list(dict.fromkeys(o.osm_id for o in review.objections
                                      if o.type in ("unsupported_claim", "repetitive") and o.osm_id in whys))
        if redo_ids:
            try:
                redo = await tl.run("Writer", "Writer: rewrite after the reviewer's flag",
                                    llm.write(brief, [p for p in picks if p["osm_id"] in redo_ids], group,
                                              [o for o in review.objections if o.osm_id in redo_ids]))
                for pick in redo.picks:
                    if pick.osm_id in redo_ids and pick.why.strip():
                        whys[pick.osm_id] = clean_why(pick.why, brief)
                        rewritten.append(pick.osm_id)
            except Exception:
                pass                                 # the first draft stands, with the reviewer's flag below
        whys = enforce_cuisine_claims(enforce_contrast_claims(enforce_health_claims(whys, picks), picks), picks)     # whatever the writer did, no wrong grade reaches the reader
        whys = {i: t for i, t in whys.items() if t}
        names_by_id = {p["osm_id"]: p["name"] for p in picks}
        for o in review.objections:
            if o.type == "repetitive":
                continue                              # a style fix, not something the reader needs a note about
            if o.type != "unsupported_claim" or o.osm_id not in rewritten:
                notes.append(f"Reviewer flag{' for ' + names_by_id[o.osm_id] if o.osm_id in names_by_id else ''}: {o.detail}")
    order += [p["osm_id"] for p in picks if p["osm_id"] not in order]        # a place whose reason was dropped keeps its slot once
    lookup = {p["osm_id"]: p for p in picks}
    final = [lookup[i] for i in order]
    if brief.dietary_needs and not any((p["diet"] or {}).get("overall") == "confirmed" for p in final):
        mention = sum(1 for p in final if (p["diet"] or {}).get("overall") == "menu")
        notes.append("None of these are confirmed for " + ", ".join(n.replace("_", " ") for n in brief.dietary_needs)
                     + " in the map data" + (f"; {mention} mention it on their own websites" if mention else "")
                     + ". Ask before booking.")
    text = compose(brief, final, whys, group, notes, objections, parsed.more)
    seen_now = list(dict.fromkeys([*parsed.seen_ids, *[p["osm_id"] for p in final]]))[-80:]
    return {"status": "ok", "response": text, "request": parsed.model_copy(update={"more": False, "seen_ids": seen_now}).model_dump(),
            "view": {"heading": shortlist_heading(brief, parsed.more), "cards": cards_for(brief, final, whys),
                     "notes": extra_notes(group, notes, objections), "origin": origin}, "writer_error": writer_error,
            "review": {"objections": [o.model_dump() for o in review.objections], "rewritten": rewritten},
            "orchestrator": {"mode": mode_for(group, brief), "members": [m["name"] for m in group.get("members", [])],
                             "ratings_loaded": len(group.get("ratings", [])), "optional_skills": sorted(optional),
                             "specialists": {sp: keys for sp, keys in by_specialist(scouts_for(brief, group, optional)).items()}}, "brief": brief.model_dump(), "group": {k: v for k, v in group.items() if k not in ("memories", "shown", "history")},
            "shown": shown_context(final, origin),
            "memory": memory_trace, "recommendations": final, "rounds": rounds, "excluded": excluded, "timeline": tl.spans,
            "objections": objections, "notes": notes,
            "scouts": [r.public() for r in reports.values()], "usage": _usage(llm)}


def _brief(summary, limit: int = 6) -> str:
    """A scout's summary dict as one short phrase: {'diet': {'unknown': 2}, 'taste': {'likely_like': 12}} -> 'diet: 2 unknown; taste: 12 likely like'."""
    if not isinstance(summary, dict):
        return str(summary) if summary not in (None, "") else ""
    parts = []
    for key, val in list(summary.items())[:limit]:
        if isinstance(val, dict):
            inner = ", ".join(f"{n} {str(k).replace('_', ' ')}" for k, n in val.items() if isinstance(n, (int, float)))
            parts.append(f"{str(key).replace('_', ' ')}: {inner}" if inner else str(key).replace("_", " "))
        elif isinstance(val, (int, float)):
            parts.append(f"{val} {str(key).replace('_', ' ')}")
        elif val not in (None, "", [], {}):
            parts.append(f"{str(key).replace('_', ' ')}: {val}")
    return "; ".join(parts)


def trace_for_ui(result: dict) -> list[dict]:
    """The pipeline as steps, so the page can show who did what. Each step names the agent, what it did, a one-line
    summary (the activity feed) and the full arguments and result (the expandable 'work')."""
    rows = []

    def step(agent: str, action: str, summary: str, args, res, name: str | None = None):
        rows.append({"name": name or agent, "agent": agent, "action": action, "summary": summary, "args": args, "result": res})

    if result.get("route") == "about":
        step("Gatekeeper", "routed the message", "Sent this to the about agent, since it asks about ForkCaster itself.",
             {"route": "about"}, {"handled_by": "about agent"}, name="router")
        step("About agent", "answered", "Answered from the ForkCaster fact sheet (data sources, how it was built, limits).",
             {}, {"source": "about.md"}, name="about agent")
        for c in (result.get("about") or {}).get("calls", []):
            step("About agent", f"looked up {c['name']}", f"Looked up {c['name'].replace('_', ' ')}.",
                 c.get("args", {}), c.get("result", ""), name=f"about agent: {c['name']}")
        return rows
    if result.get("route") == "discuss":
        step("Gatekeeper", "routed the message", "Sent this to the discuss agent, since it is about places already shown.",
             {"route": "discuss"}, {"handled_by": "discuss agent"}, name="router")
    m = result.get("memory") or {}
    if any((m.get("retrieved") or {}).values()) or m.get("written"):
        read = sum(len(v) for v in (m.get("retrieved") or {}).values())
        wrote = sum(len(v) for v in (m.get("written") or {}).values())
        step("Memory", "read and saved notes", f"Read {read} saved note{'s' * (read != 1)} and wrote {wrote} for this outing.",
             {"retrieved": m.get("retrieved", {})}, {"written": m.get("written", {})}, name="memory")
    if result.get("orchestrator"):
        o = result["orchestrator"]
        who = ", ".join(o["members"]) or "one person"
        team = ", ".join(SPECIALISTS[s].title for s in o["specialists"] if s in SPECIALISTS)
        step("Orchestrator", "planned the work",
             f"Planning for {who} ({o['mode']}); handed the pool of places to {team} to work at the same time.",
             {"mode": o["mode"], "members": o["members"], "ratings_loaded": o["ratings_loaded"]},
             {"optional_skills": o["optional_skills"], "specialists": o["specialists"]}, name="orchestrator")
    grouped: dict[str, list[dict]] = {}
    for s in result.get("scouts", []):
        grouped.setdefault(s.get("specialist") or s["scout"], []).append(s)
    for sp, items in grouped.items():
        title = SPECIALISTS[sp].title if sp in SPECIALISTS else f"{sp} scout"
        skills = [k for i in items for k in i["skills_loaded"]]
        found = "; ".join(x for x in (_brief(i["summary"]) if not i["error"] else f"{i['scout']} failed" for i in items) if x)
        step(title, "loaded skills and ran their scripts",
             f"Loaded {', '.join(dict.fromkeys(skills)) or 'no skills'}." + (f" Found: {found}." if found else ""),
             {"skills_loaded": skills, "code_ran_script_instead": [i["scout"] for i in items if i["fallback"]]},
             {i["scout"]: (i["summary"] if not i["error"] else {"error": i["error"]}) for i in items}, name=title)
    disc = result.get("discussion") or {}
    for c in disc.get("calls", []):
        step("Discuss agent", c["name"].replace("_", " "), f"Used {c['name'].replace('_', ' ')} to look this up.",
             c.get("args", {}), c.get("result", ""), name=f"discuss agent: {c['name']}")
    if disc.get("error"):
        step("Discuss agent", "failed", "Could not look that up.", {}, {"error": disc["error"]}, name="discuss agent")
    if result.get("writer_error"):
        step("Writer", "failed", "The model did not return reasons, so the descriptions come straight from the data.",
             {}, {"error": result["writer_error"]}, name="writer")
    if result.get("review"):
        r = result["review"]
        step("Reviewer", "checked the writer's claims",
             f"Checked each reason against the findings: {len(r['objections'])} flagged, {len(r['rewritten'])} rewritten.",
             {"rewritten": r["rewritten"]}, {"objections": r["objections"]}, name="reviewer")
    if "excluded" in result or "objections" in result:
        gone = result.get("excluded", [])
        step("Code critic", "re-checked and removed places",
             f"Re-derived hours and diet from the raw data: removed {len(gone)} place{'s' * (len(gone) != 1)}"
             + (f" ({gone[0]['reason']}" + (", …)" if len(gone) > 1 else ")") if gone else "")
             + f", {len(result.get('objections', []))} note{'s' * (len(result.get('objections', [])) != 1)}.",
             {"rounds": result.get("rounds")},
             {"removed": gone, "objections": result.get("objections", [])}, name="code critic")
    return rows

