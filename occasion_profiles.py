"""Occasion profiles and scoring rules, read from skills/occasion-scoring/profiles.yaml.

Nothing about what makes a place right for an occasion is written in Python. This module only
loads the file, checks it is consistent, and applies the rules. The scoring skill's script, the
planner and the classic chat tools all use it, so they cannot disagree.

True = met, False = not met, None = unknown (the place has no data for that field).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).parent / "skills" / "occasion-scoring" / "profiles.yaml"
OPERATORS = ("eq", "in", "not_in", "gte", "lte")
REFS = ("party_size", "max_walk_m", "kinds")
WHEN_KEYS = ("party_size_gte", "duration_hours_gte", "rainy", "has_criterion")
DO_KEYS = ("add", "set_min", "remove", "set")


class ProfileError(ValueError):
    """profiles.yaml is inconsistent. The message says what to fix."""


def path() -> Path:
    return Path(os.environ.get("FORKCASTER_PROFILES") or DEFAULT_PATH)


def _validate(data: dict) -> None:
    crit = data.get("criteria") or {}
    for name, rule in crit.items():
        ops = [k for k in OPERATORS if k in rule]
        if "field" not in rule or len(ops) != 1:
            raise ProfileError(f"criterion '{name}' needs 'field' and exactly one of {OPERATORS}")
        value = rule[ops[0]]
        if isinstance(value, dict) and value.get("ref") not in REFS:
            raise ProfileError(f"criterion '{name}' refers to unknown value {value}. Known: {REFS}")
    occasions = data.get("occasions") or {}
    if not occasions:
        raise ProfileError("no occasions defined")
    for occ, p in occasions.items():
        if not p.get("criteria"):
            raise ProfileError(f"occasion '{occ}' has no criteria")
        for name, weight in p["criteria"].items():
            if name not in crit:
                raise ProfileError(f"occasion '{occ}' uses criterion '{name}' that has no rule")
            if not isinstance(weight, (int, float)) or weight <= 0:
                raise ProfileError(f"occasion '{occ}': weight of '{name}' must be a positive number")
        for key in ("kinds", "categories"):
            if not p.get(key):
                raise ProfileError(f"occasion '{occ}' needs a non-empty '{key}' list")
    for meal, m in (data.get("meals") or {}).items():
        for key in ("kinds", "categories"):
            if not m.get(key):
                raise ProfileError(f"meal '{meal}' needs a non-empty '{key}' list")
    for i, adj in enumerate(data.get("adjustments") or []):
        if set(adj.get("when", {})) - set(WHEN_KEYS) or set(adj.get("do", {})) - set(DO_KEYS):
            raise ProfileError(f"adjustment {i} uses an unknown key. when: {WHEN_KEYS}, do: {DO_KEYS}")
        named = [adj.get("when", {}).get("has_criterion")]
        named += list(adj.get("do", {}).get("add", {})) + list(adj.get("do", {}).get("set_min", {}))
        named += list(adj.get("do", {}).get("remove", []))
        for n in named:
            if n and n not in crit:
                raise ProfileError(f"adjustment {i} names unknown criterion '{n}'")
    if not data.get("cuisines"):
        raise ProfileError("no cuisines defined")


@lru_cache(maxsize=4)
def _load(path_str: str) -> dict:
    data = yaml.safe_load(Path(path_str).read_text())
    _validate(data)
    return data


def load() -> dict:
    return _load(str(path()))


def reload() -> None:
    _load.cache_clear()


def occasions() -> dict:
    return load()["occasions"]


def cuisines() -> dict:
    return load()["cuisines"]


def meals() -> dict:
    return load().get("meals") or {}


def normalize_meal(value) -> str:
    """A known meal name, or '' (never guessed)."""
    v = (value or "").strip().lower()
    return v if v in meals() else ""


def categories_for(occasion: str) -> list[str]:
    return list(occasions().get(occasion, {}).get("categories", []))


def to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def normalize_occasions(raw):
    """Turn user input into a list of known occasion names. Returns (names, error)."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return None, "occasions must be a non-empty list."
    cleaned = [str(o).strip().lower().replace(" ", "_").replace("-", "_") for o in raw]
    bad = [o for o in cleaned if o not in occasions()]
    if bad:
        return None, f"Unknown occasion(s): {bad}."
    return cleaned, None


def build_profile(occs: list[str], party_size: int, duration_hours: float, is_rainy: bool, meal: str = "") -> dict:
    """Merge occasions into one weighted profile, then apply the adjustments from the file."""
    data = load()
    criteria: dict[str, float] = {}
    kinds: set[str] = set()
    categories: list[str] = []
    for occ in occs:
        p = data["occasions"][occ]
        for name, weight in p["criteria"].items():
            criteria[name] = max(criteria.get(name, 0), weight)    # overlapping occasions: stronger wins
        kinds |= set(p["kinds"])
        categories += [c for c in p["categories"] if c not in categories]
    chosen = (data.get("meals") or {}).get(meal or "")
    if chosen:                                   # the meal decides the kinds of place, the occasion the rest
        kinds, categories = set(chosen["kinds"]), list(chosen["categories"])
    rainy = bool(is_rainy) or any(data["occasions"][o].get("implies_rainy") for o in occs)
    values = dict(data.get("defaults", {}))
    for adj in data.get("adjustments") or []:
        when, do = adj.get("when", {}), adj.get("do", {})
        if "party_size_gte" in when and party_size < when["party_size_gte"]:
            continue
        if "duration_hours_gte" in when and duration_hours < when["duration_hours_gte"]:
            continue
        if "rainy" in when and bool(when["rainy"]) != rainy:
            continue
        if "has_criterion" in when and when["has_criterion"] not in criteria:
            continue
        for name, amount in (do.get("add") or {}).items():
            criteria[name] = criteria.get(name, 0) + amount
        for name, floor in (do.get("set_min") or {}).items():
            criteria[name] = max(criteria.get(name, 0), floor)
        for name in do.get("remove") or []:
            criteria.pop(name, None)
        values.update(do.get("set") or {})
    return {"occasions": occs, "party_size": party_size, "duration_hours": duration_hours,
            "rainy": rainy, "criteria": criteria, "kinds": sorted(kinds),
            "suggested_categories": categories, "max_walk_m": values.get("max_walk_m", 800)}


def _resolve(value, profile: dict):
    return profile[value["ref"]] if isinstance(value, dict) else value


def evaluate(name: str, place: dict, profile: dict):
    """Apply one criterion's rule to one place. None means the place has no data for it."""
    rule = load()["criteria"][name]
    have = place.get(rule["field"])
    if have is None:
        return None
    op = next(k for k in OPERATORS if k in rule)
    want = _resolve(rule[op], profile)
    if op == "eq":
        return have == want
    if op == "in":
        return have in want
    if op == "not_in":
        return have not in want
    try:
        have, want = float(have), float(want)
    except (TypeError, ValueError):
        return None                                  # e.g. capacity="many": treat as unknown
    return have >= want if op == "gte" else have <= want


def meaning(name: str) -> str:
    return load()["criteria"][name].get("meaning", name)


def score_places(places: list[dict], profile: dict) -> list[dict]:
    """Score 0-100 per place. Unknown criteria earn half credit and lower the confidence."""
    total = sum(profile["criteria"].values()) or 1
    out = []
    for place in places:
        points, known = 0.0, 0.0
        matched, missed, unknown = [], [], []
        for name, weight in profile["criteria"].items():
            outcome = evaluate(name, place, profile)
            if outcome is None:
                unknown.append(name)
                points += 0.5 * weight
            elif outcome:
                matched.append(name)
                points += weight
                known += weight
            else:
                missed.append(name)
                known += weight
        out.append({"id": place.get("id") or place.get("osm_id") or place.get("name"),
                    "name": place.get("name", "(unnamed)"),
                    "score": round(100 * points / total), "confidence": round(known / total, 2),
                    "matched": matched, "missed": missed, "unknown": unknown,
                    "distance_m": place.get("distance_m")})
    out.sort(key=lambda r: (-r["score"], -r["confidence"], r["distance_m"] or 0))
    return out
