"""Tests for the offline place index and the tools that use it. No network, no model."""

import json

import pytest
import requests

import osm_index
import tools

from osm_sample import EAST_VILLAGE, SAMPLE


@pytest.fixture()
def db(tmp_path, monkeypatch):
    places, gaz = [], []
    for osm_id, tags, lat, lon in SAMPLE:
        place, g = osm_index.classify(osm_id, tags, lat, lon)
        if place:
            places.append(place)
        gaz.extend(g)
    path = tmp_path / "test.sqlite"
    osm_index.write_index(path, places, gaz, meta={"source_file": "synthetic"})
    monkeypatch.setenv("FORKCASTER_DB", str(path))
    osm_index._load_gazetteer.cache_clear()
    return path


# ---------------------------------------------------------------- building

def test_unnamed_objects_are_dropped():
    place, gaz = osm_index.classify("node/6", {"amenity": "restaurant"}, 40.7, -73.9)
    assert place is None and gaz == []


def test_cuisine_is_normalized_and_diet_kept():
    place, _ = osm_index.classify("node/1", SAMPLE[0][1], 40.7270, -73.9820)
    assert place["cuisine"] == "italian;pizza"
    assert json.loads(place["diet"]) == {"vegetarian": "yes"}


def test_duplicate_venues_are_merged(db):
    names = [p["name"] for p in osm_index.search(*EAST_VILLAGE, 800, [("amenity", "restaurant")])]
    assert names.count("Test Trattoria") == 1


def test_every_tools_category_is_indexed():
    """If tools.CATEGORY_TAGS grows, INDEXED_TAGS must too, or searches silently return nothing."""
    for category, pairs in tools.CATEGORY_TAGS.items():
        pairs = [pairs] if isinstance(pairs, tuple) else pairs
        for key, value in pairs:
            if key == "cuisine":
                continue                      # matched on the cuisine column, not indexed by tag
            assert value in osm_index.INDEXED_TAGS.get(key, set()), f"{category}: {key}={value} not indexed"


def test_coverage_report(db):
    report = osm_index.coverage()
    assert report["restaurants"]["count"] == 3
    assert report["restaurants"]["opening_hours"] == pytest.approx(33.3, abs=0.1)


# ---------------------------------------------------------------- searching

def test_search_sorts_by_distance_and_respects_radius(db):
    found = osm_index.search(*EAST_VILLAGE, 800, [("amenity", "restaurant")])
    assert [p["name"] for p in found] == ["Test Trattoria", "Not Italian Grill"]
    assert found[0]["distance_m"] < found[1]["distance_m"]
    assert all(p["name"] != "Far Sushi" for p in found)


def test_search_returns_tag_details(db):
    top = osm_index.search(*EAST_VILLAGE, 800, [("amenity", "restaurant")])[0]
    assert top["address"] == "12 E 7th St"
    assert top["outdoor_seating"] == "yes" and top["diet"] == {"vegetarian": "yes"}
    assert top["osm_id"] == "node/1" and top["kind"] == "restaurant"


def test_cuisine_filter_matches_lists_but_not_lookalikes(db):
    found = osm_index.search(*EAST_VILLAGE, 800, [("amenity", "restaurant")], cuisine_values=["italian", "pizza"])
    assert [p["name"] for p in found] == ["Test Trattoria"]       # "non_italian" must not match


def test_cuisine_pair_for_tea_shops(db):
    found = osm_index.search(*EAST_VILLAGE, 800, [("shop", "tea"), ("cuisine", "bubble_tea")])
    assert [p["name"] for p in found] == ["Bubble Tea House"]


def test_unknown_columns_are_ignored(db):
    assert osm_index.search(*EAST_VILLAGE, 800, [("name; DROP TABLE places", "x")]) == []


# ---------------------------------------------------------------- geocoding

@pytest.mark.parametrize("query, expected", [
    ("East Village", "East Village"),
    ("near East Village, New York", "East Village"),
    ("Williamsburg, Brooklyn", "Williamsburg"),
    ("LES", "Lower East Side"),
    ("hells kitchen", "Hell's Kitchen"),
    ("Columbia", "Columbia University"),
    ("Columbia University, New York", "Columbia University"),
    ("Union Sq", "Union Square"),
    ("Williamsberg", "Williamsburg"),                  # typo
    ("nyc", "Manhattan"),
])
def test_geocode_finds_names_people_type(db, query, expected):
    result = osm_index.geocode(query)
    assert result.get("name") == expected, result
    assert {"lat", "lon"} <= set(result)


def test_ambiguous_name_prefers_central_match_and_lists_the_other(db):
    result = osm_index.geocode("Chinatown")
    assert result["lat"] == pytest.approx(40.7158, abs=0.001)           # Manhattan
    assert any(abs(a["lat"] - 40.6420) < 0.001 for a in result["alternatives"])


def test_geocode_miss_gives_suggestions_not_a_crash(db):
    result = osm_index.geocode("123 Main Street")
    assert "error" in result and "hint" in result and isinstance(result["suggestions"], list)


def test_short_generic_words_do_not_partial_match(db):
    assert "error" in osm_index.geocode("park")


# ---------------------------------------------------------------- tools use the index

@pytest.fixture()
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the tools must not touch the network when the local index answers")
    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(requests, "post", boom)


def test_search_places_tool_uses_local_index(db, no_network):
    out = json.loads(tools.search_places(*EAST_VILLAGE, "restaurant", 800, "italian"))
    assert out["source"] == "osm_local"
    assert [p["name"] for p in out["places"]] == ["Test Trattoria"]


def test_geocode_tool_uses_local_index(db, no_network):
    out = json.loads(tools.geocode_location("East Village"))
    assert out["name"] == "East Village" and out["source"] == "osm_local"


def test_search_places_empty_result_keeps_the_helpful_hint(db, no_network):
    out = json.loads(tools.search_places(*EAST_VILLAGE, "bakery", 100, "thai"))
    assert "error" in out and "hint" in out


def test_geocode_falls_back_to_nominatim_for_addresses(db, monkeypatch):
    class Resp:
        def raise_for_status(self): pass
        def json(self): return [{"display_name": "123 Main St", "lat": "40.7", "lon": "-73.9"}]
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp())
    out = json.loads(tools.geocode_location("123 Main Street"))
    assert out["lat"] == 40.7


def test_online_fallback_can_be_switched_off(db, no_network, monkeypatch):
    monkeypatch.setenv("FORKCASTER_ONLINE_FALLBACK", "0")
    out = json.loads(tools.geocode_location("123 Main Street"))
    assert "error" in out and "suggestions" in out


# ---------------------------------------------------------------- regression: the Overpass NameError

@pytest.fixture()
def no_index(tmp_path, monkeypatch):
    monkeypatch.setenv("FORKCASTER_DB", str(tmp_path / "missing.sqlite"))


def test_overpass_fallback_works_when_there_is_no_index(no_index, monkeypatch):
    """This path used to crash with NameError: name 'OVERPASS_URLS' is not defined."""
    class Resp:
        def raise_for_status(self): pass
        def json(self):
            return {"elements": [{"type": "node", "lat": 40.7270, "lon": -73.9820,
                                  "tags": {"name": "Test Trattoria", "amenity": "restaurant"}}]}
    monkeypatch.setattr(requests, "post", lambda *a, **k: Resp())
    out = json.loads(tools.search_places(*EAST_VILLAGE, "restaurant", 800))
    assert out["source"] == "overpass" and out["places"][0]["name"] == "Test Trattoria"


def test_overpass_tries_the_second_server(no_index, monkeypatch):
    calls = []
    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"elements": []}
    def fake_post(url, **k):
        calls.append(url)
        if len(calls) == 1:
            raise requests.ConnectionError("first server down")
        return Resp()
    monkeypatch.setattr(requests, "post", fake_post)
    tools.search_places(*EAST_VILLAGE, "restaurant", 800)
    assert len(calls) == 2 and calls[0] != calls[1]


def test_all_servers_down_returns_an_error_not_a_crash(no_index, monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(requests, "post", down)
    assert "error" in json.loads(tools.search_places(*EAST_VILLAGE, "restaurant", 800))


def test_search_tool_can_return_a_wider_pool(db, no_network):
    narrow = json.loads(tools.search_places(*EAST_VILLAGE, "restaurant", 800))
    wide = json.loads(tools.search_places(*EAST_VILLAGE, "restaurant", 800, None, 1))
    assert narrow["count"] == 2 and wide["count"] == 1
