import companions

PEOPLE = [{"profile_id": "me", "name": "Romina"}, {"profile_id": "j", "name": "Jude"},
          {"profile_id": "s", "name": "Sam"}, {"profile_id": "a1", "name": "Alex"}, {"profile_id": "a2", "name": "Alex"}]


def ids(message, current=("me",)):
    return [p["profile_id"] for p in companions.find_companions(message, PEOPLE, set(current))]


def test_dining_with_a_saved_friend_adds_them():
    assert ids("give me more options, I'm dining with Jude") == ["j"]


def test_a_list_of_friends_is_added_in_order():
    assert ids("dinner Friday bringing Sam and Jude") == ["s", "j"]
    assert ids("dinner with Jude, Sam") == ["j", "s"]


def test_case_and_other_cues_work():
    assert ids("DINNER WITH jude") == ["j"] and ids("joined by Sam") == ["s"]


def test_someone_already_at_the_table_is_not_added_twice():
    assert ids("more options, dining with Jude", current=("me", "j")) == []


def test_a_name_without_a_cue_or_inside_a_place_name_adds_nobody():
    assert ids("Jude likes ramen") == [] and ids("dinner at Sam's Diner") == [] and ids("dinner with Sam's family") == []


def test_unknown_or_ambiguous_names_add_nobody():
    assert ids("dinner with Taylor") == [] and ids("dinner with Alex") == []


def test_add_companions_returns_the_new_ids_and_names():
    all_ids, added = companions.add_companions("more options, I'm dining with Jude", ["me"], PEOPLE)
    assert all_ids == ["me", "j"] and added == [{"id": "j", "name": "Jude"}]
    assert companions.add_companions("more options", ["me"], PEOPLE) == (["me"], [])


def test_a_name_with_no_saved_profile_is_reported_so_the_page_can_offer_to_create_it():
    assert companions.find_unknown("can you add sam to my dinner plan", PEOPLE[:2]) == ["Sam"]
    assert companions.find_unknown("add Sam and Taylor to my plan", PEOPLE[:2]) == ["Sam", "Taylor"]
    assert companions.find_unknown("I'm dining with Taylor", PEOPLE[:2]) == ["Taylor"]


def test_saved_names_cuisines_diets_and_ordinary_requests_are_never_reported_as_unknown():
    for text in ("add Jude to my dinner", "add vegetarian to my list", "add sushi to my plan", "add outdoor seating to my plan",
                 "dinner with Sam's family", "add more options to my plan", "bringing Italian friends", "brunch with Hudson River views",
                 "lunch with friends", "dinner with a view", "dinner with wine", "dinner with Sushi Nakazawa", "dinner with Thai food"):
        assert companions.find_unknown(text, PEOPLE) == [], text


def test_dine_with_and_dinner_with_a_new_name_are_reported_in_any_case():
    for text in ("id like to dine with sam", "I'd like to dine with Sam", "dinner with Sam", "dining with Sam near Columbia", "dine with Jude and Sam"):
        assert companions.find_unknown(text, PEOPLE[:2]) == ["Sam"], text


def test_add_with_no_plan_phrase_still_reports_a_new_name():
    for text in ("can you add Amy", "can you add amy", "Add Amy", "please add amy", "also add Amy and Taylor."):
        assert companions.find_unknown(text, PEOPLE[:2])[0] in ("Amy",), text
    for text in ("add chicken", "add Italian", "add more options", "add outdoor seating", "add a vegetarian", "Add Hudson River views"):
        assert companions.find_unknown(text, PEOPLE[:2]) == [], text
