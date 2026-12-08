"""Dining companions named in a message ("give me more options, I'm dining with Jude").

The page lets you tick friends under "Who's joining you?". This does the same from what you type, so a saved profile named
after a cue word ("with", "bringing", "joined by", "plus", "add") joins the table. Pure code, no model call: a name only
counts when it exactly matches one saved profile, so "Sam's Diner" or an unknown name never adds anyone."""
import re

import occasion_profiles

CUES = r"(?:with|bringing|joined\s+by|joining|plus|adding|add)"


def find_companions(message: str, profiles: list[dict], current_ids) -> list[dict]:
    """Saved profiles named after a cue word, in the order mentioned, leaving out anyone already at the table."""
    counts: dict[str, int] = {}
    for p in profiles:
        key = (p.get("name") or "").strip().lower()
        if key:
            counts[key] = counts.get(key, 0) + 1
    by_name = {(p.get("name") or "").strip().lower(): p for p in profiles
               if counts.get((p.get("name") or "").strip().lower()) == 1}       # two profiles with one name: too ambiguous to guess
    if not by_name:
        return []
    name = "(?:" + "|".join(re.escape(n) for n in sorted(by_name, key=len, reverse=True)) + r")(?![\w'’])"
    pattern = re.compile(rf"\b{CUES}\s+({name}(?:\s*(?:,|and|&)\s*{name})*)", re.I)
    found: list[dict] = []
    for m in pattern.finditer(message or ""):
        for piece in re.finditer(name, m.group(1), re.I):
            p = by_name[piece.group(0).strip().lower()]
            pid = p.get("profile_id")
            if pid and pid not in current_ids and all(pid != f.get("profile_id") for f in found):
                found.append(p)
    return found


def add_companions(message: str, profile_ids: list[str], profiles: list[dict]) -> tuple[list[str], list[dict]]:
    """(ids with the named friends added, [{id, name}] for the ones added just now)."""
    new = find_companions(message, profiles, set(profile_ids))
    return list(profile_ids) + [p["profile_id"] for p in new], [{"id": p["profile_id"], "name": p["name"]} for p in new]


# ---------------------------------------------------------------- names with no saved profile
# "Can you add Sam to my dinner plan" when nobody called Sam is saved: the page offers a button to create that profile.
# Only clear cues count, so a cuisine, a diet, a day or "friends" is never mistaken for a person.
_NAME = r"[A-Za-z][A-Za-z'’\-]{1,24}"
_NOT_NAMES = {
    "a", "an", "the", "my", "our", "your", "this", "that", "more", "some", "another", "other", "others", "one", "two", "three", "four",
    "five", "six", "him", "her", "them", "us", "me", "it", "everyone", "anyone", "someone", "somebody", "friend", "friends", "family",
    "kids", "kid", "people", "person", "guest", "guests", "group", "team", "crew", "date", "partner", "outdoor", "indoor", "seating",
    "vegetarian", "vegan", "halal", "kosher", "gluten", "dinner", "lunch", "brunch", "breakfast", "drinks", "dessert", "coffee",
    "wine", "beer", "cocktails", "music", "view", "views", "patio", "garden", "dog", "dogs", "pets", "parents", "colleagues", "coworkers",
    "classmates", "roommates", "siblings", "cousins", "tonight", "today", "tomorrow", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "options",
}
_ADD = re.compile(rf"\b(?:add|adding|include|including|invite|inviting)\s+((?:{_NAME})(?:\s*(?:,|and|&)\s*{_NAME})*)\s+"
                  rf"(?:to|into|in|onto)\s+(?:my|the|our|this)\b", re.I)
# "dinner with sam", "I'd like to dine with Sam", "bringing Taylor": the name has to end the phrase, so "with Hudson River views",
# "with Sam's family" and "with a view" are never read as a person.
_END = r"(?=\s*(?:$|[.,!?;]|\s(?:on|at|for|in|near|around|tonight|tomorrow|today|this|next|before|after|to)\b))"
_LIST = rf"((?:{_NAME})(?:\s*(?:,|and|&)\s*{_NAME})*)"
_WITH = re.compile(rf"\b(?:dine|dining|eat|eating|go|going|out|dinner|lunch|brunch|drinks|coffee|dessert)\s+with\s+{_LIST}{_END}"
                   rf"|\b(?:joined\s+by|bringing|bring)\s+{_LIST}{_END}", re.I)

# "can you add Amy" (no "to my plan"): a capitalised name, or any case after "can you / please / also / let's".
_CAP = r"[A-Z][a-z'’\-]{1,24}"
_CAP_LIST = rf"({_CAP}(?:\s*(?:,|and|&)\s*{_CAP})*)"
_ADD_CAP = re.compile(rf"\b(?i:add|adding|include|invite)\s+{_CAP_LIST}{_END}")
_ADD_LEAD = re.compile(rf"\b(?:(?:can|could|would|will)\s+you(?:\s+(?:also|please))?|please|also|let'?s|lets)\s+(?:add|include|invite)\s+{_LIST}{_END}", re.I)


def find_unknown(message: str, profiles: list[dict]) -> list[str]:
    """Names asked to join the table that match no saved profile, in the order mentioned ("add Sam to my dinner plan")."""
    saved = {(p.get("name") or "").strip().lower() for p in profiles}
    skip = _NOT_NAMES | set(occasion_profiles.cuisines())
    found: list[str] = []
    for pattern in (_ADD, _WITH, _ADD_CAP, _ADD_LEAD):
        for m in pattern.finditer(message or ""):
            for piece in re.split(r"\s*(?:,|\band\b|&)\s*", (m.group(1) or m.group(2) or "").strip()):
                if not piece or "'" in piece or "’" in piece or piece.lower() in saved or piece.lower() in skip:
                    continue
                name = piece[:1].upper() + piece[1:]
                if name not in found:
                    found.append(name)
    return found
