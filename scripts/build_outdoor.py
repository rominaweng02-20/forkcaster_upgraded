"""Match the NYC Dining Out license list to the OSM places and save data/nyc_outdoor.sqlite.

    python3 scripts/build_outdoor.py                  # newest Dining_Out*.csv in data/
    python3 scripts/build_outdoor.py path/to/file.csv

Build step, like build_inspections.py. Data: NYC Open Data, Dining Out NYC Locations.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # run from anywhere: the modules live one folder up


import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import outdoor
from build_inspections import load_places


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?")
    ap.add_argument("--places", default="data/nyc_places.sqlite")
    ap.add_argument("--out", default=str(outdoor.DEFAULT_DB))
    args = ap.parse_args(argv)

    csv_path = Path(args.csv) if args.csv else None
    if csv_path is None:
        found = sorted(Path("data").glob("Dining_Out*.csv"), key=lambda p: p.stat().st_mtime)
        if not found:
            print("No Dining_Out*.csv in data/. Pass the file path.", file=sys.stderr)
            return 1
        csv_path = found[-1]
    if not Path(args.places).is_file():
        print(f"{args.places} not found. Run build_osm_index.py first.", file=sys.stderr)
        return 1

    records = outdoor.read_csv(csv_path)
    places = load_places(Path(args.places))
    print(f"{len(records):,} licensed addresses, {len(places):,} OSM food places. Matching ...", flush=True)
    matches = outdoor.match(places, records)
    n = outdoor.write_db(args.out, matches, {"source_file": csv_path.name})

    tagged = {p["id"] for p in places if p.get("outdoor_seating") == "yes"}
    licensed = set(matches)
    report = {
        "places": len(places), "licensed_addresses": len(records), "matched": n,
        "matched_pct_of_licensed": round(100 * n / max(len(records), 1), 1),
        "by_confidence": dict(Counter(m["confidence"] for m in matches.values())),
        "by_method": dict(Counter(m["method"] for m in matches.values())),
        "osm_tag_yes": len(tagged), "licensed_matched": len(licensed),
        "either_source": len(tagged | licensed), "new_from_license": len(licensed - tagged),
        "outdoor_pct_before": round(100 * len(tagged) / len(places), 1),
        "outdoor_pct_after": round(100 * len(tagged | licensed) / len(places), 1),
    }
    Path(args.out).with_name("nyc_outdoor_coverage.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"\nWrote {args.out}. Numbers saved to data/nyc_outdoor_coverage.json (use them in DESIGN.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
