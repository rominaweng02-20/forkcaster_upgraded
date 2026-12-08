"""Match the NYC restaurant inspection CSV to the OSM places and save data/nyc_inspections.sqlite.

    python3 scripts/build_inspections.py                 # newest DOHMH_*.csv in data/, places from data/nyc_places.sqlite
    python3 scripts/build_inspections.py path/to/file.csv

A build step, like build_osm_index.py. Only the small .sqlite output ships; the CSV stays out of git.
Data: NYC Open Data, DOHMH Restaurant Inspection Results. Standard library only.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # run from anywhere: the modules live one folder up


import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import inspections


def load_places(db: Path) -> list[dict]:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    amen = ",".join("?" * len(inspections.FOOD_AMENITIES))
    shop = ",".join("?" * len(inspections.FOOD_SHOPS))
    rows = con.execute(f"SELECT * FROM places WHERE amenity IN ({amen}) OR shop IN ({shop})",
                       [*inspections.FOOD_AMENITIES, *inspections.FOOD_SHOPS]).fetchall()
    con.close()
    return [dict(r) for r in rows]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?")
    ap.add_argument("--places", default="data/nyc_places.sqlite")
    ap.add_argument("--out", default=str(inspections.DEFAULT_DB))
    args = ap.parse_args(argv)

    csv_path = Path(args.csv) if args.csv else None
    if csv_path is None:
        found = sorted(Path("data").glob("DOHMH*.csv"), key=lambda p: p.stat().st_mtime)
        if not found:
            print("No DOHMH*.csv in data/. Pass the file path.", file=sys.stderr)
            return 1
        csv_path = found[-1]
    if not Path(args.places).is_file():
        print(f"{args.places} not found. Run build_osm_index.py first.", file=sys.stderr)
        return 1

    print(f"Reading {csv_path} ...", flush=True)
    records = inspections.read_csv(csv_path)
    places = load_places(Path(args.places))
    print(f"{len(records):,} inspected restaurants, {len(places):,} OSM food places. Matching ...", flush=True)
    matches = inspections.match(places, records)
    n = inspections.write_db(args.out, matches, {"source_file": csv_path.name})

    by_conf = Counter(m["confidence"] for m in matches.values())
    by_method = Counter(m["method"] for m in matches.values())
    by_grade = Counter((m["record"]["grade"] or "ungraded") for m in matches.values())
    report = {"places": len(places), "matched": n, "matched_pct": round(100 * n / len(places), 1),
              "by_confidence": dict(by_conf), "by_method": dict(by_method), "grades_of_matched": dict(by_grade),
              "records": len(records), "records_used": n}
    Path(args.out).with_name("nyc_inspections_coverage.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"\nWrote {args.out}. Same numbers saved to data/nyc_inspections_coverage.json (use them in DESIGN.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
