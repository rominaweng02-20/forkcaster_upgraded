"""Offline NYC place index, built once from an OpenStreetMap extract.

scripts/build_osm_index.py reads the .osm.pbf and writes data/nyc_places.sqlite with this
module's schema. At runtime the tools query that file instead of calling Overpass
and Nominatim, so searches are fast, repeatable and work without a network.

Standard library only, so it runs the same locally, in tests and on Cloud Run.

Data: (c) OpenStreetMap contributors, ODbL. Keep that attribution in the README.
"""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import sqlite3
import unicodedata
from functools import lru_cache
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "nyc_places.sqlite"

# Rough bounding box around the five boroughs (min_lat, min_lon, max_lat, max_lon).
NYC_BBOX = (40.477, -74.260, 40.918, -73.700)

# Which (tag, value) pairs the index keeps. Must cover tools.CATEGORY_TAGS
# (tests/test_osm_index.py checks that).
INDEXED_TAGS: dict[str, set[str]] = {
    "amenity": {"restaurant", "cafe", "bar", "pub", "fast_food", "ice_cream", "food_court",
                "library", "cinema", "coworking_space", "drinking_water"},
    "shop": {"bakery", "pastry", "confectionery", "chocolate", "tea", "deli", "books"},
    "leisure": {"park"},
    "office": {"coworking"},
}
# Columns that tools may filter on. Column names are never taken from user input.
FILTER_COLUMNS = ("amenity", "shop", "leisure", "office", "cuisine")

AREA_PLACES = {"borough", "suburb", "neighbourhood", "neighborhood", "quarter", "city_district"}
KIND_PRIORITY = {"area": 0, "university": 1, "station": 2, "landmark": 3, "park": 4}

# Short names people actually type, mapped to the name used in OpenStreetMap.
ALIASES = {
    "les": "lower east side",
    "ues": "upper east side",
    "uws": "upper west side",
    "bed stuy": "bedford stuyvesant",
    "bedstuy": "bedford stuyvesant",
    "fidi": "financial district",
    "hells kitchen": "hell s kitchen",
    "columbia": "columbia university",
    "nyu": "new york university",
    "wburg": "williamsburg",
    "gv": "greenwich village",
    "bk": "brooklyn",
    "ny": "manhattan",
    "nyc": "manhattan",
    "new york": "manhattan",
    "new york city": "manhattan",
}

_TIMES_SQUARE = (40.7580, -73.9855)  # tie-breaker: prefer the most central match
_LOCALITY_WORDS = ("new york city", "new york", "nyc", "ny", "usa", "manhattan", "brooklyn",
                   "queens", "the bronx", "bronx", "staten island")
_LEADING_FILLER = re.compile(r"^(?:near|around|close to|next to|by|in|at|the)\s+")

SCHEMA = """
CREATE TABLE places (
    id TEXT PRIMARY KEY,            -- e.g. 'node/123' or 'way/456'
    name TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL,
    amenity TEXT, shop TEXT, leisure TEXT, office TEXT,
    cuisine TEXT, opening_hours TEXT, outdoor_seating TEXT, internet_access TEXT,
    wheelchair TEXT, reservation TEXT, capacity TEXT, takeaway TEXT, delivery TEXT,
    diet TEXT,                      -- JSON object from diet:* tags, e.g. {"vegetarian": "yes"}
    housenumber TEXT, street TEXT, postcode TEXT, website TEXT, phone TEXT
);
CREATE TABLE gazetteer (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, norm TEXT NOT NULL, kind TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
INDEXES = """
CREATE INDEX idx_places_lat ON places(lat);
CREATE INDEX idx_gaz_norm ON gazetteer(norm);
"""
PLACE_FIELDS = ("id", "name", "lat", "lon", "amenity", "shop", "leisure", "office", "cuisine",
                "opening_hours", "outdoor_seating", "internet_access", "wheelchair", "reservation",
                "capacity", "takeaway", "delivery", "diet", "housenumber", "street", "postcode",
                "website", "phone")


# ---------------------------------------------------------------- helpers

def db_path() -> Path:
    """Resolved at call time so tests (and Cloud Run) can point FORKCASTER_DB elsewhere."""
    return Path(os.environ.get("FORKCASTER_DB") or DEFAULT_DB)


def available(path: Path | str | None = None) -> bool:
    return Path(path or db_path()).is_file()


def _connect(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path or db_path()).resolve()
    conn = sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)))


def norm(text: str) -> str:
    """Lowercase ASCII words only: "Hell's Kitchen" -> "hell s kitchen"."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


# ---------------------------------------------------------------- build side

def classify(osm_id: str, tags: dict, lat: float, lon: float):
    """Turn one OSM object into (place_row | None, [gazetteer_row, ...]).

    Pure function: the builder calls it for every object pyosmium yields.
    Unnamed objects are dropped, they are useless to a person choosing where to go.
    """
    name = (tags.get("name") or "").strip()
    if not name or lat is None or lon is None:
        return None, []

    place = None
    if any(tags.get(key) in values for key, values in INDEXED_TAGS.items()):
        diet = {k[5:]: v for k, v in tags.items()
                if k.startswith("diet:") and v in ("yes", "only", "limited", "no")}
        cuisine = tags.get("cuisine")
        if cuisine:
            cuisine = ";".join(part.strip().lower() for part in cuisine.split(";") if part.strip())
        place = {
            "id": osm_id, "name": name, "lat": round(lat, 6), "lon": round(lon, 6),
            "amenity": tags.get("amenity"), "shop": tags.get("shop"),
            "leisure": tags.get("leisure"), "office": tags.get("office"),
            "cuisine": cuisine or None,
            "opening_hours": tags.get("opening_hours"),
            "outdoor_seating": tags.get("outdoor_seating"),
            "internet_access": tags.get("internet_access"),
            "wheelchair": tags.get("wheelchair"),
            "reservation": tags.get("reservation"),
            "capacity": tags.get("capacity"),
            "takeaway": tags.get("takeaway"), "delivery": tags.get("delivery"),
            "diet": json.dumps(diet) if diet else None,
            "housenumber": tags.get("addr:housenumber"), "street": tags.get("addr:street"),
            "postcode": tags.get("addr:postcode"),
            "website": tags.get("website") or tags.get("contact:website"),
            "phone": tags.get("phone") or tags.get("contact:phone"),
        }

    kinds = []
    if tags.get("place") in AREA_PLACES:
        kinds.append("area")
    if tags.get("amenity") in ("university", "college"):
        kinds.append("university")
    if tags.get("public_transport") == "station" or tags.get("railway") == "station":
        kinds.append("station")
    if tags.get("leisure") == "park":
        kinds.append("park")
    if tags.get("tourism") in ("attraction", "museum"):
        kinds.append("landmark")
    gaz = [{"name": name, "norm": norm(name), "kind": k, "lat": round(lat, 6), "lon": round(lon, 6)}
           for k in kinds if norm(name)]
    return place, gaz


def write_index(path: Path | str, places: list[dict], gaz: list[dict], meta: dict | None = None) -> dict:
    """Write a fresh index file (atomically) and return its summary counts."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.unlink(missing_ok=True)

    # The same venue is often mapped twice (a point and a building). Keep the first.
    seen, unique_places = set(), []
    for p in places:
        key = (norm(p["name"]), round(p["lat"], 3), round(p["lon"], 3), p["amenity"] or p["shop"] or p["leisure"] or p["office"])
        if key not in seen:
            seen.add(key)
            unique_places.append(p)
    seen, unique_gaz = set(), []
    for g in gaz:
        key = (g["norm"], g["kind"], round(g["lat"], 3), round(g["lon"], 3))
        if key not in seen:
            seen.add(key)
            unique_gaz.append(g)

    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(SCHEMA)
        cols = ",".join(PLACE_FIELDS)
        marks = ",".join("?" for _ in PLACE_FIELDS)
        conn.executemany(f"INSERT OR IGNORE INTO places ({cols}) VALUES ({marks})",
                         [tuple(p.get(f) for f in PLACE_FIELDS) for p in unique_places])
        conn.executemany("INSERT INTO gazetteer (name, norm, kind, lat, lon) VALUES (?,?,?,?,?)",
                         [(g["name"], g["norm"], g["kind"], g["lat"], g["lon"]) for g in unique_gaz])
        summary = {"places": len(unique_places), "gazetteer": len(unique_gaz)}
        conn.executemany("INSERT INTO meta VALUES (?,?)",
                         [(k, str(v)) for k, v in {**(meta or {}), **summary}.items()])
        conn.executescript(INDEXES)
        conn.commit()
    finally:
        conn.close()
    tmp.replace(path)
    return summary


# ---------------------------------------------------------------- search

def search(lat: float, lon: float, radius_m: int, pairs: list[tuple[str, str]],
           cuisine_values: list[str] | None = None, limit: int = 8,
           path: Path | str | None = None) -> list[dict]:
    """Places within radius_m of (lat, lon) matching any (column, value) pair, nearest first."""
    dlat = radius_m / 111_320
    dlon = radius_m / (111_320 * max(math.cos(math.radians(lat)), 0.01))
    conds, params = [], []
    for key, value in pairs:
        if key not in FILTER_COLUMNS:
            continue
        if key == "cuisine":
            conds.append("(cuisine = ? OR cuisine LIKE ? OR cuisine LIKE ? OR cuisine LIKE ?)")
            params += [value, f"{value};%", f"%;{value}", f"%;{value};%"]
        else:
            conds.append(f"{key} = ?")
            params.append(value)
    if not conds:
        return []
    sql = (f"SELECT * FROM places WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
           f"AND ({' OR '.join(conds)})")
    conn = _connect(path)
    try:
        rows = conn.execute(sql, [lat - dlat, lat + dlat, lon - dlon, lon + dlon, *params]).fetchall()
    finally:
        conn.close()

    cuisine_re = None
    if cuisine_values:
        cuisine_re = re.compile(r"(^|;)(" + "|".join(re.escape(v) for v in cuisine_values) + r")(;|$)")
    out = []
    for r in rows:
        d = distance_m(lat, lon, r["lat"], r["lon"])
        if d > radius_m:
            continue
        if cuisine_re and not (r["cuisine"] and cuisine_re.search(r["cuisine"])):
            continue
        address = " ".join(x for x in (r["housenumber"], r["street"]) if x) or None
        out.append({
            "osm_id": r["id"], "name": r["name"], "distance_m": d, "lat": r["lat"], "lon": r["lon"],
            "address": address, "opening_hours": r["opening_hours"],
            "outdoor_seating": r["outdoor_seating"], "internet_access": r["internet_access"],
            "wheelchair": r["wheelchair"], "cuisine": r["cuisine"], "reservation": r["reservation"],
            "capacity": r["capacity"], "takeaway": r["takeaway"], "delivery": r["delivery"],
            "diet": json.loads(r["diet"]) if r["diet"] else None,
            "kind": r["amenity"] or r["shop"] or r["leisure"] or r["office"],
            "website": r["website"],
        })
    out.sort(key=lambda p: p["distance_m"])
    return out[:limit]


# ---------------------------------------------------------------- geocoding

@lru_cache(maxsize=4)
def _load_gazetteer(path: str, mtime_ns: int):
    conn = _connect(path)
    try:
        rows = [dict(r) for r in conn.execute("SELECT name, norm, kind, lat, lon FROM gazetteer")]
    finally:
        conn.close()
    by_norm: dict[str, list[dict]] = {}
    for r in rows:
        by_norm.setdefault(r["norm"], []).append(r)
    return rows, by_norm


def _gazetteer(path: Path | str | None = None):
    p = Path(path or db_path()).resolve()
    return _load_gazetteer(str(p), p.stat().st_mtime_ns)


def _clean_query(query: str) -> str:
    q = norm(query.split(",")[0])
    q = _LEADING_FILLER.sub("", q)
    stripped = True
    while stripped:                       # "williamsburg brooklyn" -> "williamsburg"
        stripped = False
        for word in _LOCALITY_WORDS:
            if q.endswith(" " + word):
                q, stripped = q[: -len(word) - 1].strip(), True
    return q


def _rank(row: dict):
    return (KIND_PRIORITY.get(row["kind"], 9), len(row["norm"]),
            distance_m(row["lat"], row["lon"], *_TIMES_SQUARE))


def geocode(query: str, path: Path | str | None = None) -> dict:
    """Resolve a neighborhood, landmark, station, park or university name to coordinates."""
    if not (query or "").strip():
        return {"error": "No place name was given.", "hint": "Name a neighborhood or landmark in NYC."}
    rows, by_norm = _gazetteer(path)
    q = _clean_query(query)
    how = "exact"
    if q in ALIASES:
        q, how = ALIASES[q], "alias"

    matches = list(by_norm.get(q, []))
    if not matches and len(q) >= 5:
        words = set(q.split())
        matches = [r for r in rows if words <= set(r["norm"].split())]
        how = "partial"
    if not matches and len(q) >= 4:
        close = difflib.get_close_matches(q, list(by_norm), n=5, cutoff=0.8)
        matches = [r for name in close for r in by_norm[name]]
        how = "fuzzy"

    if not matches:
        close = difflib.get_close_matches(q, list(by_norm), n=5, cutoff=0.5)
        names = []
        for c in close:
            if by_norm[c][0]["name"] not in names:
                names.append(by_norm[c][0]["name"])
        return {
            "error": f"Could not find '{query}' in the NYC place index.",
            "hint": "Name a neighborhood, landmark, subway station, park or university, "
                    "for example 'East Village' or 'Columbia University'.",
            "suggestions": names,
        }

    matches.sort(key=_rank)
    best = matches[0]
    alternatives, seen = [], {best["name"]}
    for r in matches[1:]:
        if r["name"] in seen and distance_m(r["lat"], r["lon"], best["lat"], best["lon"]) < 400:
            continue
        seen.add(r["name"])
        alternatives.append({"name": r["name"], "kind": r["kind"], "lat": r["lat"], "lon": r["lon"]})
        if len(alternatives) == 3:
            break
    result = {"name": best["name"], "lat": best["lat"], "lon": best["lon"], "kind": best["kind"],
              "matched": how, "source": "osm_local"}
    if alternatives:
        result["alternatives"] = alternatives
        result["note"] = "Other places share this name. Mention which one you used."
    return result


# ---------------------------------------------------------------- reporting

def coverage(path: Path | str | None = None) -> dict:
    """How much tag data exists per group of places. This is the 'how sparse is OSM' number."""
    groups = {
        "restaurants": "amenity = 'restaurant'",
        "cafes": "amenity = 'cafe'",
        "bars_pubs": "amenity IN ('bar','pub')",
        "bakeries": "shop = 'bakery'",
        "all_places": "1 = 1",
    }
    fields = ("opening_hours", "cuisine", "wheelchair", "outdoor_seating", "internet_access",
              "reservation", "capacity", "diet", "website")
    conn = _connect(path)
    report = {}
    try:
        for label, where in groups.items():
            total = conn.execute(f"SELECT COUNT(*) FROM places WHERE {where}").fetchone()[0]
            row = {"count": total}
            for f in fields:
                have = conn.execute(f"SELECT COUNT(*) FROM places WHERE {where} AND {f} IS NOT NULL").fetchone()[0]
                row[f] = round(100 * have / total, 1) if total else 0.0
            report[label] = row
    finally:
        conn.close()
    return report
