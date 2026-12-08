"""Live check: read a few real restaurant websites from the East Village and report what was found.
Run:  uv run python scratch_test_evidence.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # run from anywhere: the modules live one folder up

import sqlite3
import time

import site_evidence as se

cfg = se.config()
db = sqlite3.connect("file:data/nyc_places.sqlite?mode=ro", uri=True)
rows = db.execute(
    "select name, website from places where amenity='restaurant' and website like 'http%' "
    "and lat between 40.722 and 40.732 and lon between -73.992 and -73.980 limit 12").fetchall()
total = 0.0
for name, site in rows:
    start = time.time()
    r = se.scan_site(site, cfg)
    took = time.time() - start
    total += took
    found = {k: len(v) for k, v in r["evidence"].items()}
    print(f"{name[:28]:28} {took:5.1f}s pages={len(r['pages'])} error={str(r['error'])[:40]!r} found={found}")
    for topic, quotes in r["evidence"].items():
        print(f"    {topic}: “{quotes[0]['quote'][:110]}”")
print(f"total {total:.1f}s for {len(rows)} sites")
