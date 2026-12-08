
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # run from anywhere: the modules live one folder up

# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["osmium>=4.0"]
# ///
"""Build data/nyc_places.sqlite from an OpenStreetMap .osm.pbf extract.

Run it once on your own computer (it is a build step, not part of the app):

    uv run scripts/build_osm_index.py                       # newest data/*.osm.pbf
    uv run scripts/build_osm_index.py data/new-york-261201.osm.pbf

`uv run` reads the block above, makes a throwaway environment with pyosmium and a
compatible Python, and leaves your project's pyproject.toml and uv.lock alone.
Expect a few minutes for a state-sized file. Only the small .sqlite output goes
into git and the Docker image, never the .pbf.

Data: (c) OpenStreetMap contributors, ODbL.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import osm_index

# Objects must carry at least one of these keys to be looked at in Python.
# Filtering happens inside pyosmium (C++), so the rest of the file is skipped quickly.
KEYS = ("amenity", "shop", "leisure", "office", "place", "public_transport", "tourism")


def read_objects(pbf: Path, bbox):
    """Yield (osm_id, tags, lat, lon) for nodes and ways that carry one of KEYS."""
    import osmium  # imported here so the pure-Python parts of this file stay testable

    min_lat, min_lon, max_lat, max_lon = bbox
    try:
        processor = osmium.FileProcessor(str(pbf), osmium.osm.NODE | osmium.osm.WAY)
    except Exception:
        processor = osmium.FileProcessor(str(pbf))
    # Order matters: locations must be recorded for every node BEFORE the filter drops them,
    # otherwise ways could not be placed on the map.
    processor = processor.with_locations().with_filter(osmium.filter.KeyFilter(*KEYS))

    for obj in processor:
        if obj.is_node():
            loc = obj.location
            if not loc.valid():
                continue
            lat, lon, osm_id = loc.lat, loc.lon, f"node/{obj.id}"
        elif obj.is_way():
            points = []
            for ref in obj.nodes:
                loc = ref.location
                if loc.valid():
                    points.append((loc.lat, loc.lon))
            if not points:
                continue
            lat = sum(p[0] for p in points) / len(points)   # centroid of the outline
            lon = sum(p[1] for p in points) / len(points)
            osm_id = f"way/{obj.id}"
        else:
            continue
        if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
            continue
        yield osm_id, {t.k: t.v for t in obj.tags}, lat, lon


def collect(objects, report_every: int = 50_000):
    """Classify every object. Takes any iterable of (osm_id, tags, lat, lon), so tests can use fakes."""
    places, gaz, seen = [], [], 0
    started = time.time()
    for osm_id, tags, lat, lon in objects:
        seen += 1
        place, gaz_rows = osm_index.classify(osm_id, tags, lat, lon)
        if place:
            places.append(place)
        gaz.extend(gaz_rows)
        if seen % report_every == 0:
            print(f"  {seen:>9,} objects read, {len(places):,} places, {len(gaz):,} names "
                  f"({time.time() - started:.0f}s)", flush=True)
    return places, gaz, seen


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pbf", nargs="?", help="Path to the .osm.pbf (default: newest in data/)")
    parser.add_argument("--out", default=str(osm_index.DEFAULT_DB), help="Output SQLite file")
    parser.add_argument("--bbox", nargs=4, type=float, default=list(osm_index.NYC_BBOX),
                        metavar=("MIN_LAT", "MIN_LON", "MAX_LAT", "MAX_LON"))
    args = parser.parse_args(argv)

    if args.pbf:
        pbf = Path(args.pbf)
    else:
        found = sorted(Path("data").glob("*.osm.pbf"), key=lambda p: p.stat().st_mtime)
        if not found:
            print("No .osm.pbf found in data/. Pass the file path as an argument.", file=sys.stderr)
            return 1
        pbf = found[-1]
    if not pbf.is_file():
        print(f"File not found: {pbf}", file=sys.stderr)
        return 1

    print(f"Reading {pbf} ({pbf.stat().st_size / 1e6:.0f} MB). This takes a few minutes.", flush=True)
    started = time.time()
    places, gaz, seen = collect(read_objects(pbf, args.bbox))
    print(f"Done reading: {seen:,} objects in {time.time() - started:.0f}s. Writing index...", flush=True)

    out = Path(args.out)
    summary = osm_index.write_index(out, places, gaz, meta={
        "source_file": pbf.name, "bbox": json.dumps(args.bbox),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"), "attribution": "(c) OpenStreetMap contributors, ODbL",
    })
    report = osm_index.coverage(out)
    (out.parent / "nyc_places_coverage.json").write_text(json.dumps(report, indent=2))

    print(f"\nWrote {out} ({out.stat().st_size / 1e6:.1f} MB): "
          f"{summary['places']:,} places, {summary['gazetteer']:,} searchable names\n")
    print("Share of places that have each tag (percent). This is how sparse the data is:")
    fields = [f for f in next(iter(report.values())) if f != "count"]
    print(f"  {'group':<12}{'count':>8}" + "".join(f"{f[:10]:>12}" for f in fields))
    for group, row in report.items():
        print(f"  {group:<12}{row['count']:>8,}" + "".join(f"{row[f]:>12}" for f in fields))
    print("\nSaved the same table to data/nyc_places_coverage.json (use it in DESIGN.md's Risks section).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
