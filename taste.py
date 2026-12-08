"""Guess how much a group will like a place from the places its members rated before.

Pure functions, no model and no network. The taste-match skill runs this; the planner only reads
the numbers. Every number that matters is in skills/taste-match/taste.yaml.
"""

import math
import os
import re
from functools import lru_cache
from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).resolve().parent / "skills" / "taste-match" / "taste.yaml"


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)


def config() -> dict:
    return _load(os.environ.get("FORKCASTER_TASTE") or str(CONFIG_PATH))


def _cuisines(value) -> set[str]:
    return {c.strip().lower().replace("_", " ") for c in (value or "").split(";") if c.strip()}


def _name(value) -> str:
    return " ".join((value or "").lower().split())


def _haversine_m(a_lat, a_lon, b_lat, b_lon) -> float:
    r = 6371000
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b_lon - a_lon) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def meal_of(meal: str | None, when: str | None) -> str:
    """The meal a visit was for: the named meal, else the part of the day (from 'YYYY-MM-DDTHH:MM')."""
    if meal:
        return meal.strip().lower()
    try:
        hour = int(str(when)[11:13])
    except (TypeError, ValueError):
        return ""
    return ("breakfast" if hour < 11 else "lunch" if hour < 15 else "afternoon" if hour < 17
            else "dinner" if hour < 22 else "late night")


def _note_theme(place: dict, rated: dict, cfg: dict) -> tuple[str, set] | None:
    """Why the person liked the rated place (their own note), if this place has the same thing. Returns the reason text."""
    note = (rated.get("note") or "").strip()
    if not note:
        return None
    low = note.lower()
    place_cuisines, kind = _cuisines(place.get("cuisine")), (place.get("kind") or "").lower()
    for theme in (cfg.get("note_themes") or {}).values():
        if not any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low) for w in theme["words"]):
            continue
        has = (theme.get("has") and place.get(theme["has"]) == "yes") \
            or (place_cuisines & {c.lower() for c in theme.get("cuisines", [])}) \
            or (kind and kind in theme.get("kinds", []))
        if has:
            return theme["phrase"], place_cuisines & {c.lower() for c in theme.get("cuisines", [])}
    return None


SIMILAR_MAX = 0.95     # a place that is merely very alike never reaches 1.0: only the very same place does


def is_same_place(place: dict, rated: dict) -> bool:
    """The exact place the person rated (same map id), not one that is merely alike."""
    return bool(place.get("id")) and place.get("id") == rated.get("osm_id")


def similarity_detail(place: dict, rated: dict, cfg: dict, context: dict | None = None) -> tuple[float, list[str]]:
    """(0 to 1, reasons): how alike a candidate is to a place the person rated, and what the likeness rests on."""
    if place.get("id") and place.get("id") == rated.get("osm_id"):
        return 1.0, []
    if _name(place.get("name")) and _name(place.get("name")) == _name(rated.get("name")):
        return cfg["same_name"], ["same name"]
    w, reasons, score = cfg["similarity"], [], 0.0
    a, b = _cuisines(place.get("cuisine")), _cuisines(rated.get("cuisine"))
    if a & b:
        score += w["cuisine"] * (len(a & b) / len(a | b))
    kind = place.get("kind")
    if kind and kind == rated.get("kind") and kind not in cfg.get("generic_kinds", []):
        score += w["kind"]
        reasons.append(f"both are {kind.replace('_', ' ')}s")
    why, covers = _note_theme(place, rated, cfg) or (None, set())
    if why:
        score += w["note"]
    if a & b and not (why and (a & b) <= covers):          # "same cuisine (ramen)" is not repeated by "also serves ramen"
        reasons.append("same cuisine (" + ", ".join(sorted(a & b)) + ")")
    if why:
        reasons.append(why)
    if not score:
        return 0.0, []                                   # nothing substantive in common: no likeness, whatever else matches
    if place.get("outdoor_seating") == "yes" and rated.get("outdoor") == "yes" and not (why and "outdoor" in why):
        score += w["outdoor"]
        reasons.append("both have outdoor seating")
    try:
        d = _haversine_m(float(place["lat"]), float(place["lon"]), float(rated["lat"]), float(rated["lon"]))
        if d <= cfg.get("area_radius_m", 800):
            score += w["area"]
            reasons.append(f"about {int(round(d, -1))} m away from it" if d >= 50 else "right next door to it")
    except (KeyError, TypeError, ValueError):
        pass                                             # an older rating without a location
    meal, then = (context or {}).get("meal"), rated.get("meal")
    if meal and then and meal == then:
        score += w["meal"]
        reasons.append(f"also a {meal} spot")
    return round(min(score, SIMILAR_MAX), 4), reasons


def similarity(place: dict, rated: dict, cfg: dict, context: dict | None = None) -> float:
    return similarity_detail(place, rated, cfg, context)[0]


def member_score(place: dict, ratings: list[dict], cfg: dict, context: dict | None = None) -> dict | None:
    """One person's guess for one place: -1 (will dislike) to +1 (will love), or None with no evidence."""
    total = num = 0.0
    best = None
    for r in ratings:
        sim, reasons = similarity_detail(place, r, cfg, context)
        if sim <= 0:
            continue
        lift = (r["rating"] - cfg["neutral"]) / cfg["scale"]
        same = is_same_place(place, r)
        mass = sim * (cfg["same_place_weight"] if same else 1)    # the very same place says the most
        total += mass
        num += mass * lift
        pull = sim * abs(lift)
        if best is None or pull > best[0]:
            best = (pull, r, sim, reasons, same)
    if best is None or total < cfg["min_similarity"]:
        return None
    _, r, sim, reasons, same = best
    return {"score": round(num / (total + cfg["prior"]), 3),
            "because": {"name": r["name"], "rating": r["rating"], "member": r.get("member"),
                        "similarity": round(sim, 2), "same_place": same, "reasons": reasons}}


def group_scores(place: dict, ratings: list[dict], cfg: dict | None = None, context: dict | None = None) -> dict:
    """The group's guess: the average over members who rated something comparable."""
    cfg = cfg or config()
    by_member: dict[str, list[dict]] = {}
    for r in ratings:
        by_member.setdefault(r.get("member") or "", []).append(r)
    guesses = [g for g in (member_score(place, rs, cfg, context) for rs in by_member.values()) if g]
    if not guesses:
        return {"status": "no_history", "score": None}
    score = round(sum(g["score"] for g in guesses) / len(guesses), 3)
    lead = max(guesses, key=lambda g: abs(g["score"]))
    return {"status": "ok", "score": score, "because": lead["because"], "members_with_history": len(guesses)}
