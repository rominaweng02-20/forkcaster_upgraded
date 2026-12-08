"""The discuss route: questions about places the last answer already listed.

The planning team (planner.py) finds and ranks places. When the user then asks about one of them ("what's the vibe at
Cafe Paradiso?", "which is closest?"), planning again would throw away the conversation. Instead the gatekeeper routes
the turn to a discuss agent that holds the shown places' facts and can research further with the same skills.

This file holds the agent's plain-code tools; llm_agents.py wraps them for the Agents SDK.
"""

from __future__ import annotations

import json
import re
import unicodedata

import site_evidence
import tools

ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
            "fifth": 5, "5th": 5, "last": -1}
NEARBY_LIMIT = 6
HISTORY_TURNS = 6
HISTORY_CHARS = 600


def _plain(text: str) -> str:
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text).lower()) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", text).strip()


def find_place(places: list[dict], query: str) -> list[dict]:
    """Resolve 'Cafe Paradiso', 'paradiso', 'the second one', '2' or an osm_id to shown places (empty = no match)."""
    q = _plain(query)
    if not q or not places:
        return []
    for p in places:
        if q == _plain(p.get("osm_id", "")):
            return [p]
    words = q.split()
    for w in words:
        n = ORDINALS.get(w) or (int(w) if w.isdigit() else None)
        if n:
            idx = len(places) if n == -1 else n
            return [places[idx - 1]] if 1 <= idx <= len(places) else []
    exact = [p for p in places if _plain(p["name"]) == q]
    if exact:
        return exact
    return [p for p in places if q in _plain(p["name"]) or _plain(p["name"]) in q
            or any(len(w) > 3 and w in _plain(p["name"]).split() for w in words)]


def mentioned(message: str, places: list[dict]) -> list[dict]:
    """The listed places the message names by a distinctive word of their name ('nobu' for 'Nobu Fifty Seven'). A word
    like 'sushi' or 'bar' is not distinctive: 'any of the sushi places' names none of them."""
    words = set(_plain(message).split())
    out = []
    for p in places:
        mine = [w for w in _plain(p["name"]).split() if len(w) > 3 and w not in site_evidence.GENERIC_NAME_WORDS]
        if mine and any(w in words for w in mine):
            out.append(p)
    return out


def search_websites(places: list[dict], terms: list[str], place: str = "") -> dict:
    """Look for a dish or ingredient on the listed places' own websites: all of them, or just the one named."""
    terms = [t.strip() for t in terms if str(t).strip()][:4]
    if not terms:
        return {"error": "Give at least one dish or word to look for."}
    chosen = find_place(places, place) if place else places
    if place and not chosen:
        return {"error": f"No shown place matches '{place}'.", "shown": [p["name"] for p in places]}
    urls = {p["osm_id"]: p["website"] for p in chosen if p.get("website")}
    found = site_evidence.search_many(urls, terms)
    results = []
    for p in chosen:
        r = found.get(p["osm_id"])
        if r is None:
            results.append({"name": p["name"], "checked": False, "note": "no website listed"})
        else:
            results.append({"name": p["name"], "checked": not r["error"], "website": r["url"],
                            "mentions": {t: [f"{q['quote']} ({q['url']})" for q in qs] for t, qs in r["matches"].items()},
                            **({"note": r["error"]} if r["error"] else {})})
    return {"terms": terms, "results": results,
            "note": "A term that is not mentioned is only 'not found on the pages read', never proof the place does not serve it."}


def place_facts(places: list[dict], query: str) -> dict:
    """The stored facts for one shown place, or the names to choose from."""
    hits = find_place(places, query)
    if len(hits) == 1:
        return hits[0]
    if hits:
        return {"error": "More than one place matches.", "matches": [h["name"] for h in hits]}
    return {"error": f"No shown place matches '{query}'.", "shown": [p["name"] for p in places]}


def nearby(shown: dict, category: str, cuisine: str = "", near: str = "", radius_m: int = 600) -> dict:
    """Places of one category near a shown place (or the search area) that are NOT on the shortlist. Read-only: the
    shortlist is not changed."""
    places = shown.get("places") or []
    origin = shown.get("origin") or {}
    anchor = None
    if near:
        hits = find_place(places, near)
        anchor = hits[0] if len(hits) == 1 else None
    lat = (anchor or {}).get("lat") or origin.get("lat")
    lon = (anchor or {}).get("lon") or origin.get("lon")
    if lat is None or lon is None:
        return {"error": "No location to search around."}
    out = json.loads(tools.search_places(lat, lon, category, max(100, min(int(radius_m), 1500)),
                                         cuisine or None, NEARBY_LIMIT))
    if "error" in out:
        return out
    listed = {p["osm_id"] for p in places}
    found = [{k: p.get(k) for k in ("osm_id", "name", "kind", "cuisine", "distance_m", "address", "opening_hours", "website")
              if p.get(k) not in (None, "")} for p in out.get("places", []) if p.get("osm_id") not in listed]
    return {"around": (anchor or {}).get("name") or origin.get("name") or "the search area",
            "category": category, "places": found, "note": "Map data only; not ranked or checked against the group's needs."}


def clean_history(history: list | None) -> list[dict]:
    """The last few turns as plain text, trimmed, so the discuss agent knows what was just said."""
    out = []
    for turn in (history or [])[-HISTORY_TURNS:]:
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant") and isinstance(turn.get("text"), str):
            out.append({"role": turn["role"], "text": turn["text"][:HISTORY_CHARS]})
    return out


def clean_shown(shown: dict | None) -> dict:
    """What the page sends back is untrusted input: keep only expected, small fields."""
    if not isinstance(shown, dict):
        return {}
    keep = ("rank", "osm_id", "id", "name", "address", "lat", "lon", "distance_m", "cuisine", "kind", "opening_hours",
            "website", "outdoor_seating", "hours_status", "closes_at", "health_grade", "diet", "website_says",
            "website_quotes", "stands_out_for", "fits", "earlier")
    places = [{k: p[k] for k in keep if k in p} for p in (shown.get("places") or [])[:15] if isinstance(p, dict) and p.get("osm_id") and p.get("name")]
    origin = shown.get("origin") if isinstance(shown.get("origin"), dict) else {}
    return {"places": places, "origin": {k: origin[k] for k in ("lat", "lon", "name") if k in origin}} if places else {}
