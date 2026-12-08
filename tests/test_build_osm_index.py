"""The builder's pure-Python parts. Reading a real .pbf needs pyosmium and is run by hand."""

import json

import build_osm_index as builder
import osm_index
from osm_sample import SAMPLE


def test_collect_and_write_end_to_end(tmp_path, capsys):
    places, gaz, seen = builder.collect(iter(SAMPLE), report_every=5)
    assert seen == len(SAMPLE)
    out = tmp_path / "idx.sqlite"
    summary = osm_index.write_index(out, places, gaz, meta={"source_file": "fake.pbf"})
    assert summary["places"] == 7                    # 8 named venues/parks, minus 1 duplicate mapping
    assert summary["gazetteer"] >= 8
    assert "objects read" in capsys.readouterr().out
    assert osm_index.coverage(out)["all_places"]["count"] == summary["places"]


def test_missing_input_file_is_reported_not_raised(tmp_path, capsys):
    assert builder.main([str(tmp_path / "nope.osm.pbf")]) == 1
    assert "File not found" in capsys.readouterr().err
