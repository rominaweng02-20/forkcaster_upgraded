"""Editing a saved profile keeps what belongs to it (ratings, feedback) and changes only the profile's own fields."""

import pytest

import memory


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "profiles.db")
    memory.init_db()
    return memory


def make(store, name="Romina"):
    return store.create_profile(name, ["Italian"], "Any", ["Vegetarian"], "Quiet", ["Loud rooms"])


def test_an_edit_replaces_the_profile_fields(store):
    pid = make(store)
    assert store.update_profile(pid, "Romina W", ["Thai", "Korean"], "$$", [], "Any", [])
    saved = store.get_profile(pid)
    assert saved["name"] == "Romina W" and saved["favorite_cuisines"] == ["Thai", "Korean"]
    assert saved["budget"] == "$$" and saved["dietary_restrictions"] == [] and saved["dislikes"] == []
    assert saved["created_at"]                                                # not reset by an edit


def test_an_edit_keeps_ratings_and_feedback(store):
    pid = make(store)
    store.add_rating(pid, "Cowgirl", 10, note="loved the patio")
    store.add_feedback(pid, "Cowgirl", "positive", "patio")
    store.update_profile(pid, "Romina W", [], "Any", [], "Any", [])
    assert [r["restaurant"] for r in store.get_ratings(pid)] == ["Cowgirl"]
    assert [f["restaurant"] for f in store.get_feedback(pid)] == ["Cowgirl"]


def test_an_edit_touches_only_that_profile(store):
    a, b = make(store, "Romina"), make(store, "Jude")
    store.update_profile(a, "Romina W", [], "Any", [], "Any", [])
    assert store.get_profile(b)["name"] == "Jude" and store.get_profile(b)["favorite_cuisines"] == ["Italian"]


def test_editing_a_missing_profile_changes_nothing(store):
    pid = make(store)
    assert store.update_profile("no-such-id", "X", [], "Any", [], "Any", []) is False
    assert store.get_profile(pid)["name"] == "Romina"


def test_the_endpoint_updates_and_reports_missing_profiles(store):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    import app as app_module
    client = TestClient(app_module.app)
    pid = make(store)
    body = {"name": " Romina W ", "cuisines": ["Thai"], "budget": "Any", "restrictions": [], "atmosphere": "Any", "dislikes": []}
    ok = client.put(f"/profiles/{pid}", json=body)
    assert ok.status_code == 200 and ok.json()["profile"]["name"] == "Romina W"
    assert client.put("/profiles/nope", json=body).status_code == 404
    assert client.put(f"/profiles/{pid}", json={**body, "name": "   "}).status_code == 400


def test_a_profile_can_carry_an_avatar_and_an_edit_without_one_keeps_it(store):
    pid = store.create_profile("Romina", [], "Any", [], "Any", [], avatar="🦊")
    assert store.get_profile(pid)["avatar"] == "🦊"
    store.update_profile(pid, "Romina W", [], "Any", [], "Any", [])                 # no avatar sent: unchanged
    assert store.get_profile(pid)["avatar"] == "🦊"
    store.update_profile(pid, "Romina W", [], "Any", [], "Any", [], avatar="🐼")
    assert store.get_profile(pid)["avatar"] == "🐼"
    store.update_profile(pid, "Romina W", [], "Any", [], "Any", [], avatar="")      # cleared: the page picks one from the id
    assert store.get_profile(pid)["avatar"] == ""


def test_only_listed_avatars_are_saved(store):
    pid = store.create_profile("Sam", [], "Any", [], "Any", [], avatar="<script>")
    assert store.get_profile(pid)["avatar"] == ""


def test_an_older_database_without_the_avatar_column_is_upgraded(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE profiles (profile_id TEXT PRIMARY KEY, name TEXT NOT NULL, favorite_cuisines TEXT, budget TEXT, "
                  "dietary_restrictions TEXT, atmosphere TEXT, dislikes TEXT, created_at TEXT NOT NULL)")
        c.execute("INSERT INTO profiles VALUES ('p1','Old','[]','Any','[]','Any','[]','2026-01-01')")
    monkeypatch.setattr(memory, "DB_PATH", path)
    memory.init_db()
    assert memory.get_profile("p1")["name"] == "Old" and memory.get_profile("p1")["avatar"] is None


def test_asking_to_add_someone_with_no_profile_returns_a_create_offer_without_planning(store):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    import app as app_module
    client = TestClient(app_module.app)
    pid = make(store)
    out = client.post("/plan", json={"message": "can you add sam to my dinner plan", "profile_ids": [pid]}).json()
    assert out["status"] == "unknown_profile" and out["new_profile_names"] == ["Sam"] and "not an existing profile" in out["response"]
    assert out["tool_calls"] == [] and out["usage"] == {}


def test_bundled_profiles_load_once_into_an_empty_database_and_never_overwrite(store, tmp_path, monkeypatch):
    import shutil
    pid = make(store)
    store.add_feedback(pid, "Cafe Mud", "positive", "good for groups")
    seed = tmp_path / "seed.sqlite"
    shutil.copy(memory.DB_PATH, seed)
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "fresh.db")                  # a fresh Cloud Run disk
    store.init_db()
    assert store.list_profiles() == []
    assert store.seed_profiles(seed) == 1
    assert store.get_profile(pid)["name"] == "Romina" and store.get_profile(pid)["profile_id"] == pid
    assert store.seed_profiles(seed) == 0                                          # not empty any more: nothing is added
    store.update_profile(pid, "Edited", ["Thai"], "Any", [], "Any", [])
    store.seed_profiles(seed)
    assert store.get_profile(pid)["name"] == "Edited"                              # and nothing is overwritten
    assert store.seed_profiles(tmp_path / "missing.sqlite") == 0


def test_the_app_loads_the_bundled_profiles_at_startup():
    source = open("app.py", encoding="utf-8").read()
    assert "seed_profiles()" in source[source.index("def startup"):source.index("class ProfileCreate")]
