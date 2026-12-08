"""Fake OpenStreetMap objects shared by the index tests."""

EAST_VILLAGE = (40.7265, -73.9815)


def _obj(osm_id, lat, lon, **tags):
    return osm_id, tags, lat, lon


SAMPLE = [
    # places near the East Village
    _obj("node/1", 40.7270, -73.9820, name="Test Trattoria", amenity="restaurant",
         cuisine="Italian; Pizza", outdoor_seating="yes", opening_hours="Mo-Su 11:00-23:00",
         **{"addr:housenumber": "12", "addr:street": "E 7th St", "diet:vegetarian": "yes"}),
    _obj("node/2", 40.7300, -73.9800, name="Not Italian Grill", amenity="restaurant", cuisine="non_italian"),
    _obj("node/3", 40.7280, -73.9790, name="Joe's Coffee", amenity="cafe", internet_access="wlan"),
    _obj("node/4", 40.7250, -73.9830, name="Corner Bakery", shop="bakery"),
    _obj("node/5", 40.7255, -73.9812, name="Bubble Tea House", amenity="cafe", cuisine="bubble_tea"),
    _obj("node/6", 40.7266, -73.9816, amenity="restaurant"),                         # unnamed: dropped
    _obj("node/7", 40.7500, -73.9000, name="Far Sushi", amenity="restaurant", cuisine="japanese"),
    _obj("way/8", 40.7271, -73.9821, name="Test Trattoria", amenity="restaurant", cuisine="italian"),  # duplicate
    # names people search for
    _obj("node/20", 40.7265, -73.9815, name="East Village", place="neighbourhood"),
    _obj("node/21", 40.7150, -73.9843, name="Lower East Side", place="neighbourhood"),
    _obj("node/22", 40.7158, -73.9970, name="Chinatown", place="neighbourhood"),       # Manhattan
    _obj("node/23", 40.6420, -74.0010, name="Chinatown", place="neighbourhood"),       # Brooklyn
    _obj("way/24", 40.8075, -73.9626, name="Columbia University", amenity="university"),
    _obj("node/25", 40.7359, -73.9906, name="Union Square", public_transport="station"),
    _obj("way/26", 40.7308, -73.9973, name="Washington Square Park", leisure="park"),
    _obj("node/27", 40.7081, -73.9571, name="Williamsburg", place="neighbourhood"),
    _obj("node/28", 40.7580, -73.9900, name="Hell's Kitchen", place="neighbourhood"),
    _obj("node/29", 40.7831, -73.9712, name="Manhattan", place="borough"),
]
