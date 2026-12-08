"""The tools the harness can run, and the JSON that describes them to the model."""

import json
import os

import requests

import math

import occasion_profiles
import osm_index

# Open-Meteo, Nominatim and Overpass is free and needs no API key.
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
HEADERS = {"User-Agent": "dont-know-what-to-eat-project/0.1 (rw2748@columbia.edu)"}


# Public Overpass servers, tried in order. Only used when there is no local index.
OVERPASS_URLS = [
    OVERPASS_URL,
    "https://overpass.kumi.systems/api/interpreter",
]


def _online_fallback() -> bool:
    """Tools may call Nominatim/Overpass when the local index misses. Set FORKCASTER_ONLINE_FALLBACK=0 to forbid."""
    return os.environ.get("FORKCASTER_ONLINE_FALLBACK", "1") != "0"


# Maps the category the model picks to an OpenStreetMap tag.
CATEGORY_TAGS = {
    "cafe": ("amenity", "cafe"),
    "restaurant": ("amenity", "restaurant"),
    "bar": [("amenity", "bar"), ("amenity", "pub")],
    "bakery": ("shop", "bakery"),
    "pub": ("amenity", "pub"),
    "fast_food": ("amenity", "fast_food"),
    "dessert_shop": [
        ("shop", "pastry"),
        ("shop", "confectionery"),
        ("amenity", "ice_cream"),
        ("shop", "chocolate"),
    ],
    "tea_shop": [("shop", "tea"), ("cuisine", "bubble_tea")],
    "library": ("amenity", "library"),
    "park": ("leisure", "park"),
    "cinema": ("amenity", "cinema"),
    "bookstore": ("shop", "books"),
    "work_spot": [
        ("amenity", "library"),
        ("office", "coworking"),
        ("amenity", "coworking_space"),
    ],
    "water_fountain": ("amenity", "drinking_water"),
    "food_court": ("amenity", "food_court"), 
}

# Occasion profiles, criterion rules and cuisine aliases live in
# skills/occasion-scoring/profiles.yaml. This module only reads them.
OCCASION_PROFILES = occasion_profiles.occasions()
CUISINE_ALIASES = occasion_profiles.cuisines()
_to_int = occasion_profiles.to_int
_normalize_occasions = occasion_profiles.normalize_occasions
_build_profile = occasion_profiles.build_profile
_eval_criterion = occasion_profiles.evaluate



def _distance_m(lat1, lon1, lat2, lon2) -> int:
    """Straight-line distance in meters (haversine)."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)))

def geocode_location(place_name: str) -> str:
    """Converts a place name or address into map coordinates (local NYC index first)."""
    local_error = None
    if osm_index.available():
        local = osm_index.geocode(place_name)
        if "error" not in local:
            return json.dumps(local)
        local_error = local
    if not _online_fallback():
        return json.dumps(local_error or {
            "error": "No local place index found.",
            "hint": "Run: uv run scripts/build_osm_index.py",
        })
    result = _nominatim_geocode(place_name)
    if local_error and "error" in json.loads(result):
        return json.dumps(local_error)   # the local suggestions are more useful than a network error
    return result


def _nominatim_geocode(place_name: str) -> str:
    """Online fallback: any address, but needs the network."""
    try:
        resp = requests.get(
            NOMINATIM_URL,
            params={"q": place_name, "format": "json", "limit": 1},
            headers=HEADERS,
            timeout=10,
        )
        resp.raise_for_status()
        results = resp.json()
    except (requests.RequestException, ValueError) as e:
        return json.dumps({"error": f"Geocoding service failed: {e}",
                           "hint": "Try again in a few minutes."})

    if not results:
        return json.dumps({
            "error": f"Could not find '{place_name}'.",
            "hint": "Try adding a specific city or state, e.g. 'Columbia University, New York'.",
        })

    top = results[0]
    return json.dumps({
        "name": top["display_name"],
        "lat": float(top["lat"]),
        "lon": float(top["lon"]),
    })


def search_places(lat: float, lon: float, category: str, radius_m: int = 800, cuisine: str | None= None,
                  limit: int = 8) -> str:
    """Find nearby places of one category or cuisine type using OpenStreetMap data."""
    if category not in CATEGORY_TAGS:
        return json.dumps({
            "error": f"Unknown category '{category}'.",
            "hint": f"Use one of: {list(CATEGORY_TAGS)}",
        })

    radius_m = max(100, min(int(radius_m), 3000))  # keep queries small and fast
    cuisine_filter = ""
    cuisine_values = None
    if cuisine:
        cuisine_key = cuisine.strip().lower().replace(" ", "_")
        values = CUISINE_ALIASES.get(cuisine_key)
        if not values:
            return json.dumps({
                "error": f"Unknown cuisine '{cuisine}'.",
                "hint": f"Use one of: {list(CUISINE_ALIASES)}, or omit cuisine to search all.",
            })
        cuisine_values = values
        # Matches "italian" and also "italian;pizza", but not "non_italian".
        cuisine_filter = f'["cuisine"~"(^|;)({"|".join(values)})(;|$)"]'

# Works with one (key, value) tuple or a list of them.
    tag_pairs = CATEGORY_TAGS[category]
    if isinstance(tag_pairs, tuple):
        tag_pairs = [tag_pairs]

    # Local index first: instant, repeatable, no network.
    if osm_index.available():
        local = osm_index.search(lat, lon, radius_m, tag_pairs, cuisine_values, limit=limit)
        return _places_payload(category, local, radius_m, cuisine, "osm_local", limit)
    if not _online_fallback():
        return json.dumps({
            "error": "No local place index found.",
            "hint": "Run: uv run scripts/build_osm_index.py",
        })

    # One line per tag; Overpass returns the union of all of them.
    tag_lines = "\n".join(
        f'  nwr["{key}"="{value}"]{cuisine_filter}(around:{radius_m},{lat},{lon});'
        for key, value in tag_pairs
    )    
    query = f"""
        [out:json][timeout:20];
        (
        {tag_lines}
        );
        out center tags 60;
    """
    elements = []
    errors = []
    successful_server = None

    for url in OVERPASS_URLS:
        try:
            resp = requests.post(
                url,
                data={"data": query},
                headers=HEADERS,
                timeout=15,
            )
            resp.raise_for_status()
            elements = resp.json().get("elements", [])
            successful_server = url
            break

        except (requests.RequestException, ValueError) as e:
            errors.append(f"{url}: {type(e).__name__}: {e}")
            continue

    if successful_server is None:
        return json.dumps({
            "error": "All restaurant search providers are temporarily unavailable.",
            "provider_errors": errors,
            "retryable": False,
            "hint": "Do not retry the same search. Explain that restaurant data is temporarily unavailable."
        })

    places = []
    for el in elements:
        tags = el.get("tags", {})
        if "name" not in tags:
            continue  # skip unnamed places, they're useless to the user
        # Nodes have lat/lon directly; ways and relations have a "center".
        p_lat = el.get("lat") or el.get("center", {}).get("lat")
        p_lon = el.get("lon") or el.get("center", {}).get("lon")
        if p_lat is None or p_lon is None:
            continue
        places.append({
            "name": tags["name"],
            "distance_m": _distance_m(lat, lon, p_lat, p_lon),
            "lat": p_lat,
            "lon": p_lon,
            "address": " ".join(filter(None, [tags.get("addr:housenumber"), tags.get("addr:street")])) or None,
            "opening_hours": tags.get("opening_hours"),
            "outdoor_seating": tags.get("outdoor_seating"),
            "internet_access": tags.get("internet_access"),
            "wheelchair": tags.get("wheelchair"),
            "cuisine": tags.get("cuisine"),
        "reservation": tags.get("reservation"),
        "capacity": tags.get("capacity"),
        "kind": tags.get("amenity") or tags.get("shop") or tags.get("leisure") or tags.get("office"),
     })
    return _places_payload(category, places, radius_m, cuisine, "overpass", limit)


def _places_payload(category, places, radius_m, cuisine, source, limit: int = 8) -> str:
    """Shared by the local index and Overpass so the model always sees the same shape."""
    if not places:
        extra = f" with cuisine '{cuisine}'" if cuisine else ""
        return json.dumps({
            "error": f"No {category} places found within {radius_m} m{extra}.",
            "hint": "Try a larger radius_m (up to 3000), a different category, or drop the cuisine filter. "
                    "Cuisine tags are incomplete in OpenStreetMap, so a place may exist but be untagged.",
        })

    places.sort(key=lambda p: p["distance_m"])
    # Drop empty fields and cap the list so the model gets a short, clean result.
    trimmed = [{k: v for k, v in p.items() if v is not None} for p in places[:limit]]
    return json.dumps({"category": category, "count": len(trimmed), "source": source, "places": trimmed})

def get_weather(location: str) -> str:
    """Get the current weather for a location."""
    try:
        places = requests.get(GEOCODE_URL, params={"name": location, "count": 1}, timeout=10).json()
        if not places.get("results"):
            return json.dumps({"error": f"City '{location}' was not found."})
        place = places["results"][0]

        current = requests.get(
            FORECAST_URL,
            params={
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m",
                "temperature_unit": "fahrenheit",
                "wind_speed_unit": "mph",
            },
            timeout=10,
        ).json()["current"]
    except requests.RequestException as e:
        # The model cannot see an exception. Return something it can reason about.
        return json.dumps({"error": f"Weather service failed: {e}"})

    return json.dumps({
        "location": place["name"],
        "temp_f": current["temperature_2m"],
        "humidity": current["relative_humidity_2m"],
        "wind_mph": current["wind_speed_10m"],
    })

def get_occasion_profile(occasions, party_size: int = 2, duration_hours: float = 2, is_rainy: bool = False) -> str:
    """Translate an occasion into weighted place criteria and suggested search categories."""
    occs, err = occasion_profiles.normalize_occasions(occasions)
    if err:
        return json.dumps({"error": err, "hint": f"Valid occasions: {list(occasion_profiles.occasions())}"})
    profile = occasion_profiles.build_profile(occs, _to_int(party_size, 2), float(duration_hours or 2), is_rainy)
    profile["criteria"] = {
        name: {"weight": w, "meaning": occasion_profiles.meaning(name)} for name, w in profile["criteria"].items()
    }
    return json.dumps(profile)


def score_places_for_occasion(places, occasions, party_size: int = 2, duration_hours: float = 2,
                              is_rainy: bool = False) -> str:
    """Score places from search_places (0-100) for an occasion and rank them."""
    occs, err = occasion_profiles.normalize_occasions(occasions)
    if err:
        return json.dumps({"error": err, "hint": f"Valid occasions: {list(occasion_profiles.occasions())}"})
    if not isinstance(places, list) or not places or not all(isinstance(p, dict) for p in places):
        return json.dumps({"error": "places must be a non-empty list of place objects.",
                           "hint": "Pass the places returned by search_places."})
    profile = occasion_profiles.build_profile(occs, _to_int(party_size, 2), float(duration_hours or 2), is_rainy)
    results = [{k: r[k] for k in ("name", "score", "confidence", "matched", "missed", "unknown", "distance_m")}
               for r in occasion_profiles.score_places(places, profile)]
    return json.dumps({
        "occasions": occs,
        "rainy": profile["rainy"],
        "note": "score = matched weight + half credit for unknown criteria, out of 100. Low confidence means little data.",
        "ranked": results[:8],
    })


# What the model sees: the "set notes" in the screenplay.
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the current weather (temperature, humidity, wind) for a city.",
            "parameters": {
                "type": "object",
                "properties": {
                    "location": {"type": "string", "description": "City name, e.g. 'New York'"},
                },
                "required": ["location"],
            },
        }
    },
{
        "type": "function",
        "function": {
            "name": "geocode_location",
            "description": (
                "Convert a place name or address into latitude/longitude. "
                "Call this first whenever the user mentions a location, "
                "before search_places. Returns name, lat, lon."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "place_name": {
                        "type": "string",
                        "description": "Place or address, with city if possible, e.g. 'Columbia University, New York'",
                    },
                },
                "required": ["place_name"],
            },
        },
    },
{
        "type": "function",
        "function": {
            "name": "search_places",
            "description": (
                "Find cafes, restaurants, bars, or bakeries near coordinates, sorted by distance. "
                "Returns up to 6 named places with distance in meters and optional details "
                "(opening_hours, outdoor_seating, internet_access, wheelchair, cuisine). "
                "Missing fields mean the data is unknown, not that the feature is absent. "
                "Get lat/lon from geocode_location first."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "lat": {"type": "number", "description": "Latitude, e.g. 40.8075"},
                    "lon": {"type": "number", "description": "Longitude, e.g. -73.9626"},
                    "category": {
                        "type": "string",
                        "enum": ["cafe", "restaurant", "bar", "bakery"],
                        "description": "Type of place to search for",
                    },
                    "radius_m": {
                        "type": "integer",
                        "description": "Search radius in meters (100-3000). Default 800, roughly a 10-minute walk.",
                    },
                    "cuisine": {
                        "type": "string",
                        "enum": list(CUISINE_ALIASES),
                        "description": "Optional. Only return places serving this cuisine. Omit if not requested.",
                    },
                },
                "required": ["lat", "lon", "category"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_occasion_profile",
            "description": (
                "Explain what matters for an occasion (e.g. first date, work session) and get "
                "suggested search categories for search_places. Supports several occasions "
                "combined, such as ['group_meal', 'rainy_day']. Call this before searching "
                "when the user describes an occasion, to decide which categories to search."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "occasions": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(OCCASION_PROFILES)},
                        "description": "One or more occasions that apply",
                    },
                    "party_size": {"type": "integer", "description": "Number of people. Default 2."},
                    "duration_hours": {"type": "number", "description": "How long they will stay. Default 2."},
                    "is_rainy": {"type": "boolean", "description": "True if rain is forecast or the user mentions rain."},
                },
                "required": ["occasions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "score_places_for_occasion",
            "description": (
                "Score and rank places for an occasion on a 0-100 scale, with which criteria "
                "matched, missed, or were unknown. Call it once with the places returned by "
                "search_places (copy the place objects as-is, including any rating fields from "
                "get_place_details). Unknown means missing data, not a failure. Use the ranked "
                "result to explain recommendations; do not invent details it does not contain."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "places": {
                        "type": "array",
                        "description": "Place objects from search_places",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "distance_m": {"type": "number"},
                                "kind": {"type": "string"},
                                "internet_access": {"type": "string"},
                                "outdoor_seating": {"type": "string"},
                                "wheelchair": {"type": "string"},
                                "capacity": {"type": "string"},
                            },
                            "required": ["name"],
                        },
                    },
                    "occasions": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(OCCASION_PROFILES)},
                        "description": "One or more occasions that apply",
                    },
                    "party_size": {"type": "integer", "description": "Number of people. Default 2."},
                    "duration_hours": {"type": "number", "description": "How long they will stay. Default 2."},
                    "is_rainy": {"type": "boolean", "description": "True if rain is forecast or the user mentions rain."},
                },
                "required": ["places", "occasions"],
            },
        },
    },
]

# What the harness runs: tool name -> Python function.
TOOL_MAP = {"get_weather": get_weather,
    "search_places": search_places,
    "geocode_location": geocode_location,
        "get_occasion_profile": get_occasion_profile,
        "score_places_for_occasion": score_places_for_occasion,
}

def run_tool(name: str, args: dict) -> str:
    """Run one tool call. Models invent tool names and arguments; never let that crash the loop."""
    if name not in TOOL_MAP:
        return json.dumps({"error": f"Unknown tool '{name}'. Available: {list(TOOL_MAP)}"})
    try:
        return TOOL_MAP[name](**args)
    except Exception as e:
        return json.dumps({"error": f"Tool {name} failed: {type(e).__name__}: {e}",
                           "hint": "Check the arguments and try again, or continue without this tool."})
