
import sqlite3
import json
import uuid
from pathlib import Path
from datetime import datetime, timezone

# Avatars a profile can pick (a profile that picks none gets one from its id on the page).
AVATARS = ["🦊", "🐼", "🐨", "🦁", "🐸", "🐙", "🦄", "🐯", "🐰", "🐻", "🐧", "🦉", "🐳", "🦋", "🐝", "🐢", "🍕", "🌮", "🍣", "🥑"]


def clean_avatar(value):
    """Only an avatar from the list is kept; anything else means 'none picked'."""
    return value if value in AVATARS else ""


# Store the database in the same directory as this file.
DB_PATH = Path(__file__).resolve().parent / "forkcaster_memory.db"


def get_connection():
    """Connect to the SQLite database."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Starting profiles for a fresh deploy (Cloud Run starts with an empty disk): a copy of the demo database is bundled with the
# app and loaded once, only when no profile exists yet. Anything already saved is never touched.
SEED_DB = Path(__file__).resolve().parent / "seed" / "profiles_seed.sqlite"


def seed_profiles(seed_path=None) -> int:
    """Load the bundled profiles, ratings and feedback into an empty database. Returns how many profiles were added."""
    src = Path(seed_path or SEED_DB)
    if not src.is_file():
        return 0
    with get_connection() as conn:
        if conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]:
            return 0
        conn.execute("ATTACH DATABASE ? AS seed", (str(src),))
        try:
            for table in ("profiles", "feedback", "ratings"):
                have = {row[1] for row in conn.execute(f"PRAGMA main.table_info({table})")}
                theirs = {row[1] for row in conn.execute(f"PRAGMA seed.table_info({table})")}
                cols = ", ".join(c for c in (row[1] for row in conn.execute(f"PRAGMA main.table_info({table})")) if c in have & theirs)
                if cols:
                    conn.execute(f"INSERT OR IGNORE INTO main.{table} ({cols}) SELECT {cols} FROM seed.{table}")
            conn.commit()
        finally:
            conn.execute("DETACH DATABASE seed")
        return conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]


def init_db():
    """Create the database tables if they don't already exist."""
    with get_connection() as conn:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS profiles (
                profile_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                favorite_cuisines TEXT,
                budget TEXT,
                dietary_restrictions TEXT,
                atmosphere TEXT,
                dislikes TEXT,
                created_at TEXT NOT NULL
            )
        """)

        if "avatar" not in {row[1] for row in conn.execute("PRAGMA table_info(profiles)")}:
            conn.execute("ALTER TABLE profiles ADD COLUMN avatar TEXT")          # added later; older databases get it here

        conn.execute("""
            CREATE TABLE IF NOT EXISTS feedback (
                feedback_id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                restaurant TEXT NOT NULL,
                sentiment TEXT NOT NULL,
                reason TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id)
                    REFERENCES profiles(profile_id)
                    ON DELETE CASCADE
            )
        """)
    init_ratings()


def init_ratings():
    """Beli-style ratings: one 1-10 score per profile per place, kept with what the place is like so
    later plans can find similar places. Safe to call on an existing database."""
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ratings (
                profile_id TEXT NOT NULL,
                place_key TEXT NOT NULL,
                osm_id TEXT,
                restaurant TEXT NOT NULL,
                cuisine TEXT,
                kind TEXT,
                outdoor TEXT,
                rating REAL NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, place_key),
                FOREIGN KEY (profile_id) REFERENCES profiles(profile_id) ON DELETE CASCADE
            )
        """)
        have = {row[1] for row in conn.execute("PRAGMA table_info(ratings)")}
        for column, kind in (("lat", "REAL"), ("lon", "REAL"), ("meal", "TEXT")):      # added later: where and for which meal
            if column not in have:
                conn.execute(f"ALTER TABLE ratings ADD COLUMN {column} {kind}")


def create_profile(name, cuisines, budget, restrictions, atmosphere, dislikes, avatar=""):
    """Save a new dining profile."""
    profile_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO profiles (
                profile_id, name, favorite_cuisines, budget,
                dietary_restrictions, atmosphere, dislikes, created_at, avatar
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            profile_id,
            name,
            json.dumps(cuisines),
            budget,
            json.dumps(restrictions),
            atmosphere,
            json.dumps(dislikes),
            created_at,
            clean_avatar(avatar)
        ))

    return profile_id


def update_profile(profile_id, name, cuisines, budget, restrictions, atmosphere, dislikes, avatar=None):
    """Replace the editable fields of a saved profile. Ratings, feedback and memory files stay attached to it.
    Returns False when there is no such profile."""
    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE profiles
            SET name = ?, favorite_cuisines = ?, budget = ?, dietary_restrictions = ?, atmosphere = ?, dislikes = ?,
                avatar = CASE WHEN ? IS NULL THEN avatar ELSE ? END
            WHERE profile_id = ?
        """, (name, json.dumps(cuisines), budget, json.dumps(restrictions), atmosphere, json.dumps(dislikes),
              None if avatar is None else clean_avatar(avatar), None if avatar is None else clean_avatar(avatar), profile_id))
    return cursor.rowcount > 0


def get_profile(profile_id):
    """Retrieve a dining profile."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM profiles WHERE profile_id = ?",
            (profile_id,)
        ).fetchone()

    if row is None:
        return None

    profile = dict(row)
    profile["favorite_cuisines"] = json.loads(
        profile["favorite_cuisines"]
    )
    profile["dietary_restrictions"] = json.loads(
        profile["dietary_restrictions"]
    )
    profile["dislikes"] = json.loads(profile["dislikes"])

    return profile


def list_profiles():
    """Retrieve all saved dining profiles."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM profiles ORDER BY created_at DESC"
        ).fetchall()

    return [dict(row) for row in rows]


def add_feedback(profile_id, restaurant, sentiment, reason=""):
    """Save feedback associated with a dining profile."""
    feedback_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO feedback (
                feedback_id, profile_id, restaurant,
                sentiment, reason, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            feedback_id,
            profile_id,
            restaurant,
            sentiment,
            reason,
            created_at
        ))

    return feedback_id


def get_feedback(profile_id):
    """Retrieve past feedback for a dining profile."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT restaurant, sentiment, reason, created_at
            FROM feedback
            WHERE profile_id = ?
            ORDER BY created_at DESC
        """, (profile_id,)).fetchall()

    return [dict(row) for row in rows]
def _place_key(osm_id, restaurant):
    return osm_id or "name:" + " ".join(restaurant.lower().split())


def add_rating(profile_id, restaurant, rating, osm_id=None, cuisine=None, kind=None, outdoor=None, note="",
               lat=None, lon=None, meal=None):
    """Rate a place 1-10. Rating the same place again replaces the earlier rating."""
    rating = float(rating)
    if not 1 <= rating <= 10:
        raise ValueError("rating must be between 1 and 10")
    restaurant = restaurant.strip()
    if not restaurant:
        raise ValueError("restaurant name is required")
    init_ratings()
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO ratings (profile_id, place_key, osm_id, restaurant, cuisine, kind, outdoor, rating, note, created_at,
                                 lat, lon, meal)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id, place_key) DO UPDATE SET
                restaurant = excluded.restaurant, cuisine = excluded.cuisine, kind = excluded.kind,
                outdoor = excluded.outdoor, rating = excluded.rating, note = excluded.note,
                created_at = excluded.created_at, lat = excluded.lat, lon = excluded.lon, meal = excluded.meal
        """, (profile_id, _place_key(osm_id, restaurant), osm_id, restaurant, cuisine, kind, outdoor,
              rating, note, datetime.now(timezone.utc).isoformat(), lat, lon, meal))


def get_ratings(profile_id):
    """A profile's ratings, best first. Each row is a place with its rating (the person's own ranking)."""
    init_ratings()
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT osm_id, restaurant, cuisine, kind, outdoor, rating, note, created_at, lat, lon, meal
            FROM ratings WHERE profile_id = ?
            ORDER BY rating DESC, created_at DESC
        """, (profile_id,)).fetchall()
    return [dict(r) for r in rows]


def delete_rating(profile_id, osm_id=None, restaurant=""):
    init_ratings()
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM ratings WHERE profile_id = ? AND place_key = ?",
                           (profile_id, _place_key(osm_id, restaurant)))
    return cur.rowcount > 0


def learned_profile(profile_id):
    """What the ratings say about this person's taste, so the dining profile grows with use:
    cuisines and kinds of place they rate highly or poorly (thresholds in skills/taste-match/taste.yaml)."""
    import taste
    cfg = taste.config()
    loves, avoids, kinds = {}, {}, {}
    rows = get_ratings(profile_id)
    for r in rows:
        tags = [c.strip().lower() for c in (r["cuisine"] or "").split(";") if c.strip()]
        if r["rating"] >= cfg["favorite_at_or_above"]:
            for t in tags:
                loves[t] = loves.get(t, 0) + 1
            if r["kind"]:
                kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        elif r["rating"] <= cfg["avoid_at_or_below"]:
            for t in tags:
                avoids[t] = avoids.get(t, 0) + 1
    order = lambda d: [{"name": k, "count": v} for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"rated": len(rows), "loves": order(loves), "avoids": order(avoids), "kinds_loved": order(kinds)}


if __name__ == "__main__":
    init_db()
    print("ForkCaster memory database initialized!")