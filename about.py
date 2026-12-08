"""What the 'about' agent can look up when someone asks how ForkCaster decides or what it knows about them.

Plain functions, no model: the rules come straight from the same files the ranking uses (so an answer cannot drift from
what the code does), and the person's data comes from the group the page sent. Each returns text or JSON-able data.
"""

from __future__ import annotations

import json
from pathlib import Path

import memory_files

ROOT = Path(__file__).parent
TOPICS = {
    "occasions": ("What makes a place right for an occasion: the criteria, how much each counts for each occasion, "
                  "and the adjustments for party size, long visits and rain.",
                  [ROOT / "skills" / "occasion-scoring" / "profiles.yaml"]),
    "ranking": ("How the final ranking score (0 to 100) is built: points for hours, dietary fit, favorite cuisines, "
                "outdoor seating, group size, taste match and website evidence, plus the health-inspection adjustments.",
                [ROOT / "ranking.yaml", ROOT / "skills" / "inspection-check" / "policy.yaml"]),
    "taste": ("How a person's own ratings and notes predict whether they will like a place: what counts as a favorite or "
              "something to avoid, and how similarity is judged.",
              [ROOT / "skills" / "taste-match" / "taste.yaml"]),
    "website_evidence": ("What ForkCaster looks for on a restaurant's own website (dietary, vibe and group words).",
                         [ROOT / "skills" / "menu-evidence" / "evidence.yaml"]),
}


def explain(topic: str) -> dict:
    """The real rules for one topic, as written in the configuration files the ranking runs on."""
    key = (topic or "").strip().lower().replace(" ", "_")
    if key not in TOPICS:
        return {"error": f"unknown topic {topic!r}", "topics": {k: v[0] for k, v in TOPICS.items()}}
    what, files = TOPICS[key]
    return {"topic": key, "what_it_covers": what,
            "rules": "\n\n".join(f"# {p.name}\n{p.read_text(encoding='utf-8')}" for p in files)}


def profiles_view(group: dict, max_ratings: int = 12) -> dict:
    """The saved profile of each person in the chat, their ratings, and what the ratings taught ForkCaster."""
    profiles = group.get("profiles") or []
    if not profiles:
        return {"note": "No profile is selected in this chat, so there are no saved preferences to show."}
    ratings = group.get("ratings") or []
    people = []
    for p in profiles:
        mine = [r for r in ratings if r.get("member") == p.get("name")]
        mine.sort(key=lambda r: -r["rating"])
        people.append({
            "name": p.get("name"),
            "favorite_cuisines": p.get("favorite_cuisines") or [],
            "dietary_restrictions": p.get("dietary_restrictions") or [],
            "dislikes": p.get("dislikes") or [],
            "budget": p.get("budget") or "",
            "atmosphere": p.get("atmosphere") or "",
            "ratings_count": len(mine),
            "top_rated": [{"place": r["name"], "rating": r["rating"], "note": r.get("note") or ""} for r in mine[:max_ratings]],
            "lowest_rated": [{"place": r["name"], "rating": r["rating"], "note": r.get("note") or ""}
                             for r in mine[-3:] if mine and r["rating"] <= 5],
        })
    return {"people": people,
            "combined_for_planning": {"dietary_needs": group.get("dietary_needs") or [],
                                      "cuisines_in_order": (group.get("cuisines") or [])[:8],
                                      "avoid": group.get("avoid_names") or []}}


def memory_view(group: dict, max_chars: int = 600) -> dict:
    """The memory notes ForkCaster has saved for each person in the chat (what the page shows under 'What ForkCaster remembers')."""
    out = {}
    for m in group.get("members") or []:
        notes = []
        for entry in memory_files.manifest(m["id"]):
            got = memory_files.read(m["id"], entry["file"]) or {}
            notes.append({"name": entry.get("name") or entry["file"], "about": entry.get("description") or "", "updated": entry.get("updated") or "",
                          "text": str(got.get("text") or "")[:max_chars]})
        out[m["name"]] = notes
    return out or {"note": "No profile is selected in this chat, so there are no memory notes to show."}


def as_text(data) -> str:
    return data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
