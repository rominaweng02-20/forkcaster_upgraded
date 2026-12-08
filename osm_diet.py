"""Can this place meet a dietary need? Answers with how sure we are, never a bare yes.

OpenStreetMap only knows a diet when a mapper tagged it (diet:vegan=yes and so on), so most
places come back "unknown". That is the honest answer, and callers must show it as such.

    confirmed  an explicit diet:* tag says yes/only
    limited    tagged as limited (some options)
    inferred   no tag, but the cuisine or name strongly suggests it (e.g. cuisine=vegan)
    conflict   an explicit tag says no
    unknown    nothing in the data

Standard library only.
"""

from __future__ import annotations

NEEDS = ("vegetarian", "vegan", "halal", "kosher", "gluten_free")

# need -> cuisine values / name words that make it likely, without being a guarantee
_INFERRED_CUISINE = {
    "vegetarian": {"vegetarian", "vegan"},
    "vegan": {"vegan"},
    "halal": {"halal"},
    "kosher": {"kosher", "jewish"},
    "gluten_free": set(),
}
_INFERRED_NAME = {
    "vegetarian": ("vegetarian", "vegan"),
    "vegan": ("vegan",),
    "halal": ("halal",),
    "kosher": ("kosher",),
    "gluten_free": ("gluten free", "gluten-free"),
}
# "menu" is added by the pipeline when the restaurant's own website mentions the need (see site_evidence.py)
_RANK = {"conflict": 0, "unknown": 1, "inferred": 2, "limited": 3, "menu": 4, "confirmed": 5}


def normalize_need(need: str) -> str | None:
    n = (need or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {"veg": "vegetarian", "veggie": "vegetarian", "glutenfree": "gluten_free", "gf": "gluten_free"}
    n = aliases.get(n, n)
    return n if n in NEEDS else None


def check_need(place: dict, need: str) -> dict:
    """Status of one need for one place, with the evidence it rests on."""
    diet = place.get("diet") or {}
    # vegan food is vegetarian food
    tags = [need] + (["vegan"] if need == "vegetarian" else [])
    for tag in tags:
        value = diet.get(tag)
        if value in ("yes", "only"):
            return {"status": "confirmed", "evidence": f"diet:{tag}={value}"}
    if diet.get(need) == "limited":
        return {"status": "limited", "evidence": f"diet:{need}=limited"}
    if diet.get(need) == "no":
        return {"status": "conflict", "evidence": f"diet:{need}=no"}

    cuisines = set((place.get("cuisine") or "").split(";"))
    hit = cuisines & _INFERRED_CUISINE[need]
    if hit:
        return {"status": "inferred", "evidence": f"cuisine={sorted(hit)[0]}"}
    name = (place.get("name") or "").lower()
    for word in _INFERRED_NAME[need]:
        if word in name:
            return {"status": "inferred", "evidence": f"name contains '{word}'"}
    return {"status": "unknown", "evidence": None}


def check_place(place: dict, needs: list[str]) -> dict:
    """Combine all needs: overall is the weakest link."""
    per_need = {n: check_need(place, n) for n in needs}
    overall = min((r["status"] for r in per_need.values()), key=_RANK.__getitem__, default="confirmed")
    return {"overall": overall, "needs": per_need}
