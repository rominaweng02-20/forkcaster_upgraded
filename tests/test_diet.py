import osm_diet as d


def place(**kw):
    return {"name": "Some Place", **kw}


def test_explicit_tag_is_confirmed_and_vegan_counts_as_vegetarian():
    assert d.check_need(place(diet={"vegetarian": "yes"}), "vegetarian")["status"] == "confirmed"
    assert d.check_need(place(diet={"vegan": "only"}), "vegetarian")["status"] == "confirmed"
    assert d.check_need(place(diet={"vegetarian": "yes"}), "vegan")["status"] == "unknown"


def test_conflict_and_limited():
    assert d.check_need(place(diet={"halal": "no"}), "halal")["status"] == "conflict"
    assert d.check_need(place(diet={"vegan": "limited"}), "vegan")["status"] == "limited"


def test_inference_is_labelled_inferred_not_confirmed():
    assert d.check_need(place(cuisine="vegan;salad"), "vegetarian")["status"] == "inferred"
    assert d.check_need(place(name="Halal Guys"), "halal")["status"] == "inferred"
    assert d.check_need(place(cuisine="italian"), "vegetarian")["status"] == "unknown"


def test_overall_is_the_weakest_need():
    p = place(diet={"vegetarian": "yes"})
    assert d.check_place(p, ["vegetarian"])["overall"] == "confirmed"
    assert d.check_place(p, ["vegetarian", "kosher"])["overall"] == "unknown"
    assert d.check_place(place(diet={"kosher": "no", "vegetarian": "yes"}), ["vegetarian", "kosher"])["overall"] == "conflict"


def test_need_names_are_forgiving():
    assert d.normalize_need("Gluten-Free") == "gluten_free"
    assert d.normalize_need("veggie") == "vegetarian"
    assert d.normalize_need("peanut allergy") is None
