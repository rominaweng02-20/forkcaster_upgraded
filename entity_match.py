"""Link records from an open-data file to OpenStreetMap places. Used for health inspections and
outdoor dining licenses (both NYC Open Data), so the matching rules live in one place.

The two datasets share no id, so a link needs agreement on name AND place. Each OSM place keeps at
most one record and each record at most one place, so a chain like Starbucks cannot borrow the
data of the branch down the street. A place with no confident match is simply left out.

A record is a dict with: name, lat, lon, building (house number), zip, phone (digits, may be empty)
and optionally aliases (other names it trades under). A place is a dict from the OSM index with:
id, name, lat, lon, housenumber, postcode, phone. Standard library only.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher


_STOP = re.compile(r"\b(inc|llc|corp|co|ltd|the|restaurant|nyc|new york)\b")


def normalize_name(name: str | None) -> str:
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", " and ")
    s = re.sub(r"[’'`.]", "", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(_STOP.sub(" ", s).split())


def similarity(a: str, b: str) -> float:
    """0-1. One name inside the other ('Starbucks' / 'Starbucks Reserve') counts as 0.9."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    contained = 0.9 if (ta <= tb or tb <= ta) and min(len(a), len(b)) >= 4 else 0.0
    return max(SequenceMatcher(None, a, b).ratio(), contained)


def distance_m(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    x = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742000 * math.asin(math.sqrt(x))


# rule name, priority (lower wins), confidence
RULES = {"phone": (0, "high"), "address": (1, "high"), "name+distance": (2, "high"), "near+name": (3, "medium")}


def _rule(place: dict, rec: dict, dist: float, sim: float) -> str | None:
    if rec["phone"] and re.sub(r"\D", "", place.get("phone") or "")[-10:] == rec["phone"] and sim >= 0.5:
        return "phone"
    if (place.get("housenumber") and place["housenumber"] == rec["building"]
            and place.get("postcode") and place["postcode"] == rec["zip"] and sim >= 0.7):
        return "address"
    if dist <= 100 and sim >= 0.85:
        return "name+distance"
    if dist <= 150 and sim >= 0.8:
        return "near+name"
    return None


def match(places: list[dict], records: list[dict]) -> dict[str, dict]:
    """osm_id -> {record, method, confidence}. Greedy one-to-one, best rule and closest first."""
    grid: dict[tuple, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        if r["lat"]:
            grid[(round(r["lat"], 3), round(r["lon"], 3))].append(i)
    by_phone: dict[str, list[int]] = defaultdict(list)
    by_addr: dict[tuple, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        if r["phone"]:
            by_phone[r["phone"]].append(i)
        by_addr[(r["building"], r["zip"])].append(i)
    names = [[normalize_name(n) for n in [r["name"], *r.get("aliases", [])]] for r in records]

    pairs = []
    for place in places:
        pn = normalize_name(place["name"])
        near: set[int] = set()
        if place.get("lat"):
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    near.update(grid.get((round(round(place["lat"], 3) + di * 0.001, 3),
                                          round(round(place["lon"], 3) + dj * 0.001, 3)), []))
        if place.get("phone"):
            near.update(by_phone.get(re.sub(r"\D", "", place["phone"])[-10:], []))
        if place.get("housenumber") and place.get("postcode"):
            near.update(by_addr.get((place["housenumber"], place["postcode"]), []))
        for i in near:
            r = records[i]
            dist = distance_m(place["lat"], place["lon"], r["lat"], r["lon"]) if r["lat"] and place.get("lat") else 9999
            sim = max(similarity(pn, n) for n in names[i])
            rule = _rule(place, r, dist, sim)
            if rule:
                pairs.append((RULES[rule][0], dist, place["id"], i, rule, sim))
    pairs.sort()
    taken_place, taken_rec, out = set(), set(), {}
    for _, _, pid, i, rule, sim in pairs:
        if pid in taken_place or i in taken_rec:
            continue
        taken_place.add(pid)
        taken_rec.add(i)
        # A shared phone number or street address is strong, but if the names only loosely agree
        # (a rename, a sister shop next door) the link is marked uncertain so the answer can say so.
        confidence = RULES[rule][1]
        if (rule == "phone" and sim < 0.7) or (rule == "address" and sim < 0.8):
            confidence = "medium"
        out[pid] = {"record": records[i], "method": rule, "confidence": confidence}
    return out


