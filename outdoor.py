"""NYC outdoor dining licenses (NYC Open Data, "Dining Out NYC Locations") matched to OSM places.

OpenStreetMap tags outdoor seating on only about 17% of restaurants. The city's Dining Out program
licenses sidewalk and roadway seating and publishes who holds a license. This module links those
licenses to OSM places (entity_match.py does the matching) so the planner can say
"licensed for sidewalk seating" with a source.

A license means the place is allowed to seat guests outside. It does not promise a table is free
tonight or that roadway seating is set up in winter, and the wording in answers reflects that.
Standard library only.
"""

from __future__ import annotations

import csv
import os
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from entity_match import match

DEFAULT_DB = Path(__file__).parent / "data" / "nyc_outdoor.sqlite"
ACTIVE_STATUS = "issued"


def db_path() -> Path:
    return Path(os.environ.get("FORKCASTER_OUTDOOR") or DEFAULT_DB)


def available() -> bool:
    return db_path().is_file()


def _date(text: str | None) -> date | None:
    try:
        return datetime.strptime((text or "").strip()[:10], "%m/%d/%Y").date()
    except ValueError:
        return None


def read_csv(path, today: date | None = None) -> list[dict]:
    """One record per business address: which seating types it holds and when the license ends.
    Expired or non-issued licenses are dropped."""
    today = today or date.today()
    groups: dict[tuple, dict] = {}
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if (r["License Status"] or "").strip().lower() != ACTIVE_STATUS:
                continue
            expires = _date(r["License Expiration Date"])
            if expires and expires < today:
                continue
            try:
                lat, lon = float(r["Latitude"]), float(r["Longitude"])
            except ValueError:
                continue
            street = " ".join((r["Street"] or "").split())
            building = street.split(" ")[0] if street and street[0].isdigit() else ""
            key = (street.upper(), (r["Postcode"] or "").strip())
            g = groups.setdefault(key, {
                "name": (r["Assumed Name(s)"] or r["Business Legal Name"]).strip(),
                "aliases": [], "lat": lat, "lon": lon, "building": building, "zip": key[1], "phone": "",
                "types": set(), "expires": None, "issued": None, "street": street})
            for alias in (r["Business Legal Name"], r["Assumed Name(s)"]):
                alias = (alias or "").strip()
                if alias and alias != g["name"] and alias not in g["aliases"]:
                    g["aliases"].append(alias)
            g["types"].add(r["License Type"].strip().lower())
            if expires and (g["expires"] is None or expires > g["expires"]):
                g["expires"] = expires
            issued = _date(r["License Issue Date"])
            if issued and (g["issued"] is None or issued > g["issued"]):
                g["issued"] = issued
    return list(groups.values())


def write_db(path, matches: dict[str, dict], meta: dict | None = None) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.execute("""CREATE TABLE outdoor (osm_id TEXT PRIMARY KEY, listed_as TEXT, license_types TEXT,
        expires TEXT, issued TEXT, match_method TEXT, match_confidence TEXT)""")
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO outdoor VALUES (?,?,?,?,?,?,?)", [
        (pid, m["record"]["name"], ",".join(sorted(m["record"]["types"])),
         str(m["record"]["expires"]) if m["record"]["expires"] else None,
         str(m["record"]["issued"]) if m["record"]["issued"] else None, m["method"], m["confidence"])
        for pid, m in matches.items()])
    meta = {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "attribution": "NYC Open Data, Dining Out NYC Locations", **(meta or {})}
    con.executemany("INSERT INTO meta VALUES (?,?)", list(meta.items()))
    con.commit()
    con.close()
    tmp.replace(path)
    return len(matches)


def lookup(osm_ids: list[str], path=None) -> dict[str, dict]:
    path = Path(path) if path else db_path()
    if not path.is_file() or not osm_ids:
        return {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {}
    for i in range(0, len(osm_ids), 500):
        chunk = osm_ids[i:i + 500]
        for r in con.execute(f"SELECT * FROM outdoor WHERE osm_id IN ({','.join('?' * len(chunk))})", chunk):
            d = dict(r)
            d["types"] = [t for t in d.pop("license_types").split(",") if t]
            out[d["osm_id"]] = d
    con.close()
    return out


def enrich(candidates: list[dict], path=None) -> int:
    """Add outdoor evidence to candidate places in place. Returns how many gained outdoor seating.

    The OSM tag is kept when it says yes. When it says nothing (or no) and the city has licensed
    outdoor seating, the place is marked outdoor_seating=yes and the source is recorded."""
    found = lookup([c["id"] for c in candidates], path)
    gained = 0
    for c in candidates:
        lic = found.get(c["id"])
        if not lic:
            continue
        c["outdoor_license"] = {"types": lic["types"], "expires": lic["expires"],
                                "confidence": lic["match_confidence"]}
        if c.get("outdoor_seating") != "yes":
            c["outdoor_seating"] = "yes"
            c["outdoor_source"] = "nyc_license"
            gained += 1
        else:
            c["outdoor_source"] = "osm+nyc_license"
    for c in candidates:
        if "outdoor_source" not in c and c.get("outdoor_seating") == "yes":
            c["outdoor_source"] = "osm"
    return gained


def describe(c: dict) -> str | None:
    """One honest line about a place's outdoor seating, or None if nothing is known."""
    lic = c.get("outdoor_license")
    if lic:
        kinds = " and ".join(lic["types"]) or "outdoor"
        until = f", license runs to {lic['expires'][:7]}" if lic.get("expires") else ""
        weak = " (match not certain)" if lic.get("confidence") != "high" else ""
        return f"Licensed by the city for {kinds} seating{until}{weak}"
    if c.get("outdoor_seating") == "yes":
        return "Outdoor seating listed in OpenStreetMap"
    return None
