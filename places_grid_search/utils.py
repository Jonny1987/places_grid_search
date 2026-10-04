#!/usr/bin/env python3
"""
Shared utilities for SerpApi requests with API key rotation on HTTP 429.
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

import os
import yaml
import threading
import math
import sqlite3
from datetime import datetime, timezone, timedelta

from google_place_review_finder.models import ReviewData


SERPAPI_ENDPOINT = "https://serpapi.com/search.json"


_CONFIG_PATH: Optional[str] = None
SERP_API_KEYS: List[str] = []
_API_KEY_INDEX: int = 0
SERP_API_KEYS_LOCK = threading.Lock()

# Cooldown tracking: maps API key to (unlock_time, consecutive_429_count)
# unlock_time is a datetime when the key can be used again
_API_KEY_COOLDOWNS: Dict[str, Tuple[datetime, int]] = {}
# Initial cooldown duration in seconds (doubles with each successive 429)
_INITIAL_COOLDOWN_SECONDS = 60
# Permanently disabled API keys (e.g., account has run out of searches)
_DISABLED_API_KEYS: set[str] = set()


def default_config_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(here)
    return os.path.join(project_root, "config.yaml")


def set_api_keys_config_path(config_path: str) -> None:
    global _CONFIG_PATH
    _CONFIG_PATH = config_path


def _load_api_keys_from_config() -> List[str]:
    path = _CONFIG_PATH or default_config_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
    except Exception:
        return []

    # Prefer a list of keys under 'api_keys'. Fallback to single string 'api_key'.
    keys: List[str] = []
    raw_keys = cfg.get("api_keys")
    if isinstance(raw_keys, list):
        for k in raw_keys:
            if isinstance(k, str) and k.strip():
                keys.append(k.strip())
    if not keys:
        single = cfg.get("api_key") or cfg.get("API_KEY")
        if isinstance(single, str) and single.strip():
            keys = [single.strip()]
    return keys


def get_api_keys() -> List[str]:
    """Get API keys, ensuring they are loaded if not already.

    This function is thread-safe and will load keys from config if needed.
    """
    global SERP_API_KEYS, _API_KEY_INDEX
    with SERP_API_KEYS_LOCK:
        if SERP_API_KEYS:
            return SERP_API_KEYS
        keys = _load_api_keys_from_config()
        if not keys:
            raise RuntimeError(
                "No SerpApi API keys found. Add 'api_keys' (list) or 'api_key' to config.yaml."
            )
        SERP_API_KEYS = keys
        _API_KEY_INDEX = 0
        return SERP_API_KEYS


def current_api_key() -> str:
    """Get the current API key to use."""
    keys = get_api_keys()
    key = keys[_API_KEY_INDEX]
    # If current key is disabled, advance until we find a non-disabled key
    max_iterations = len(keys)
    iterations = 0
    while key in _DISABLED_API_KEYS and iterations < max_iterations:
        advance_api_key()
        keys = get_api_keys()
        key = keys[_API_KEY_INDEX]
        iterations += 1
    return key


def advance_api_key() -> None:
    """Advance to the next API key, skipping keys that are in cooldown.

    This function is thread-safe and acquires SERP_API_KEYS_LOCK internally.
    """
    global _API_KEY_INDEX
    keys = get_api_keys()

    with SERP_API_KEYS_LOCK:
        max_iterations = len(keys)
        iterations = 0

        while iterations < max_iterations:
            _API_KEY_INDEX = (_API_KEY_INDEX + 1) % len(keys)
            iterations += 1

            key = keys[_API_KEY_INDEX]
            # Skip disabled keys
            if key in _DISABLED_API_KEYS:
                continue
            # Check if this key is in cooldown
            if key in _API_KEY_COOLDOWNS:
                unlock_time, _ = _API_KEY_COOLDOWNS[key]
                if datetime.now(timezone.utc) < unlock_time:
                    # Key is still in cooldown, continue to next
                    continue

            # Found a key that's not disabled and not in cooldown (or cooldown expired)
            return

        # All keys are in cooldown, but advance anyway to avoid infinite loop
        # The caller should handle the case where all keys are exhausted
        _API_KEY_INDEX = (_API_KEY_INDEX + 1) % len(keys)


def mark_api_key_cooldown(api_key: str) -> None:
    """Mark an API key for cooldown after a 429 error.

    If the key was already in cooldown, the duration is doubled.
    Otherwise, sets initial cooldown duration.
    This function is thread-safe and acquires SERP_API_KEYS_LOCK internally.
    """
    global _API_KEY_COOLDOWNS
    now = datetime.now(timezone.utc)

    with SERP_API_KEYS_LOCK:
        if api_key in _API_KEY_COOLDOWNS:
            # Key was already in cooldown - double the remaining duration
            unlock_time, consecutive_count = _API_KEY_COOLDOWNS[api_key]
            remaining = unlock_time - now
            if remaining.total_seconds() > 0:
                print(
                    f"Key {api_key} is still in cooldown for {remaining.total_seconds()} seconds"
                )
            else:
                # Cooldown expired but got another 429 - use exponential backoff
                new_duration = _INITIAL_COOLDOWN_SECONDS * (2**consecutive_count)
            consecutive_count += 1
        else:
            # First 429 for this key
            new_duration = _INITIAL_COOLDOWN_SECONDS
            consecutive_count = 1

        unlock_time = now + timedelta(seconds=new_duration)
        _API_KEY_COOLDOWNS[api_key] = (unlock_time, consecutive_count)


def mark_api_key_disabled(api_key: str) -> None:
    """Permanently disable an API key (e.g., account has run out of searches).

    This function is thread-safe and acquires SERP_API_KEYS_LOCK internally.
    """
    global _DISABLED_API_KEYS
    with SERP_API_KEYS_LOCK:
        _DISABLED_API_KEYS.add(api_key)
        print(
            f"API key {api_key} permanently disabled: account has run out of searches"
        )


def meters_per_degree_lat() -> float:
    """Average meters per degree latitude; good global approximation."""
    return 111_320.0


def meters_per_degree_lon_at_lat(latitude_deg: float) -> float:
    """Meters per degree longitude varies with latitude."""
    return 111_320.0 * math.cos(math.radians(latitude_deg))


def read_config(config_path: str) -> Tuple[float, float]:
    """Read latitude and longitude from YAML config.

    Expected keys: 'latitude', 'longitude'. Returns (lat, lon) as floats.
    """
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    try:
        latitude = float(cfg["latitude"])  # type: ignore[arg-type]
        longitude = float(cfg["longitude"])  # type: ignore[arg-type]
    except (KeyError, ValueError, TypeError):
        raise SystemExit("Config must contain numeric 'latitude', 'longitude'")

    return latitude, longitude


def read_google_api_key(config_path: str) -> str:
    """Read Google Maps API key from config under 'google_maps_api_key'."""
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    key = cfg.get("google_maps_api_key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    raise SystemExit(
        "Missing Google API key in config. Add 'google_maps_api_key' to config.yaml."
    )


def rectangle_from_center_radius(
    latitude: float, longitude: float, radius_m: int
) -> Dict[str, Dict[str, float]]:
    """Build a rectangle bounds dict accepted by Places API v1 from center+radius."""
    lat_m_per_deg = meters_per_degree_lat()
    lon_m_per_deg = meters_per_degree_lon_at_lat(latitude)
    if lon_m_per_deg <= 0:
        lon_m_per_deg = 1e-6

    dlat = float(radius_m) / lat_m_per_deg
    dlon = float(radius_m) / lon_m_per_deg

    return {
        "low": {"latitude": latitude - dlat, "longitude": longitude - dlon},
        "high": {"latitude": latitude + dlat, "longitude": longitude + dlon},
    }


# --- SQLite logging for grid searches ---


def default_db_path() -> str:
    # Allow the database location to be set via DB_PATH (e.g. a mounted volume
    # on a hosted server); fall back to the repo-local file for local runs.
    env_path = os.environ.get("DB_PATH")
    if env_path:
        return env_path
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(here)
    return os.path.join(project_root, "search_log.sqlite3")


def coord_key(x: Any) -> str:
    """Canonical text form of a grid coordinate, used for every search-log
    write and lookup: six decimal places (about ten centimetres), built via
    Decimal(str(x)) so float representation noise can never leak in. Every
    value the grid produces has at most a few decimals, so the key is exact
    for cells and sub-cells at any depth; both sides of a lookup go through
    this function, so a match is exact by construction."""
    return str(Decimal(str(x)).quantize(Decimal("0.000001")))


def _ensure_search_log_tables(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nearby_searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            min_lat TEXT NOT NULL,
            min_lon TEXT NOT NULL,
            max_lat TEXT NOT NULL,
            max_lon TEXT NOT NULL,
            types TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        )
        """
    )
    # Reviews storage: reviews table and associated review_query mappings
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            place_id TEXT NOT NULL,
            date DATETIME,
            text TEXT NOT NULL,
            FOREIGN KEY(place_id) REFERENCES places(place_id) ON DELETE CASCADE,
            UNIQUE(place_id, text)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS place_review_query (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            place_id TEXT NOT NULL,
            review_query TEXT NOT NULL,
            FOREIGN KEY(place_id) REFERENCES places(place_id) ON DELETE CASCADE,
            UNIQUE(place_id, review_query)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS place_review_query_review (
            place_review_query_id INTEGER NOT NULL,
            review_id INTEGER NOT NULL,
            FOREIGN KEY(place_review_query_id) REFERENCES place_review_query(id) ON DELETE CASCADE,
            FOREIGN KEY(review_id) REFERENCES reviews(id) ON DELETE CASCADE,
            UNIQUE(place_review_query_id, review_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS text_searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            min_lat TEXT NOT NULL,
            min_lon TEXT NOT NULL,
            max_lat TEXT NOT NULL,
            max_lon TEXT NOT NULL,
            query TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        )
        """
    )
    # Places storage and linking tables
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS places (
            place_id TEXT PRIMARY KEY,
            name TEXT,
            types TEXT,
            website TEXT,
            phone TEXT,
            rating REAL,
            user_rating_count INTEGER,
            address TEXT,
            business_status TEXT,
            primary_type TEXT,
            google_maps_uri TEXT,
            business_type TEXT
        )
        """
    )
    # Migrate existing databases: add newer columns if they are missing
    existing_place_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(places)").fetchall()
    }
    for col, col_type in (
        ("website", "TEXT"),
        ("phone", "TEXT"),
        ("rating", "REAL"),
        ("user_rating_count", "INTEGER"),
        ("address", "TEXT"),
        ("business_status", "TEXT"),
        ("primary_type", "TEXT"),
        ("google_maps_uri", "TEXT"),
        ("business_type", "TEXT"),
    ):
        if col not in existing_place_cols:
            conn.execute(f"ALTER TABLE places ADD COLUMN {col} {col_type}")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nearby_search_places (
            nearby_search_id INTEGER NOT NULL,
            place_id TEXT NOT NULL,
            FOREIGN KEY(nearby_search_id) REFERENCES nearby_searches(id) ON DELETE CASCADE,
            FOREIGN KEY(place_id) REFERENCES places(place_id) ON DELETE CASCADE,
            UNIQUE(nearby_search_id, place_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS text_search_places (
            text_search_id INTEGER NOT NULL,
            place_id TEXT NOT NULL,
            FOREIGN KEY(text_search_id) REFERENCES text_searches(id) ON DELETE CASCADE,
            FOREIGN KEY(place_id) REFERENCES places(place_id) ON DELETE CASCADE,
            UNIQUE(text_search_id, place_id)
        )
        """
    )
    # The cache lookups are exact matches on the four edges plus the type or
    # query, so give them an index seek instead of a table scan.
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_nearby_searches_cell
        ON nearby_searches (min_lat, min_lon, max_lat, max_lon, types)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_text_searches_cell
        ON text_searches (min_lat, min_lon, max_lat, max_lon, query)
        """
    )


def log_nearby_search(
    *,
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    types: str,
    db_path: Optional[str] = None,
) -> int:
    path = db_path or default_db_path()
    fetched_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO nearby_searches (min_lat, min_lon, max_lat, max_lon, types, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                coord_key(min_lat),
                coord_key(min_lon),
                coord_key(max_lat),
                coord_key(max_lon),
                str(types),
                fetched_at,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def log_text_search(
    *,
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    query: str,
    db_path: Optional[str] = None,
) -> int:
    path = db_path or default_db_path()
    fetched_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO text_searches (min_lat, min_lon, max_lat, max_lon, query, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                coord_key(min_lat),
                coord_key(min_lon),
                coord_key(max_lat),
                coord_key(max_lon),
                str(query),
                fetched_at,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def _upsert_place(
    conn: sqlite3.Connection,
    place_id: str,
    name: Optional[str],
    types: Optional[List[str]],
    website: Optional[str] = None,
    phone: Optional[str] = None,
    rating: Optional[float] = None,
    user_rating_count: Optional[int] = None,
    address: Optional[str] = None,
    business_status: Optional[str] = None,
    primary_type: Optional[str] = None,
    google_maps_uri: Optional[str] = None,
) -> str:
    name_val = name or None
    types_str = None
    if isinstance(types, list):
        # store as comma-separated string preserving order
        types_str = ",".join([str(t) for t in types if isinstance(t, str)]) or None

    # Try insert, on conflict update name/types and contact/rating/detail fields
    cur = conn.execute(
        """
        INSERT INTO places (
            place_id, name, types, website, phone, rating, user_rating_count,
            address, business_status, primary_type, google_maps_uri
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(place_id) DO UPDATE SET
            name=excluded.name,
            types=excluded.types,
            website=excluded.website,
            phone=excluded.phone,
            rating=excluded.rating,
            user_rating_count=excluded.user_rating_count,
            address=excluded.address,
            business_status=excluded.business_status,
            primary_type=excluded.primary_type,
            google_maps_uri=excluded.google_maps_uri
        """,
        (
            place_id,
            name_val,
            types_str,
            website,
            phone,
            rating,
            user_rating_count,
            address,
            business_status,
            primary_type,
            google_maps_uri,
        ),
    )
    # Always return the textual primary key
    return place_id


def save_nearby_search_places(
    *,
    nearby_search_id: int,
    places: List[Dict[str, Any]],
    db_path: Optional[str] = None,
) -> None:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        for item in places or []:
            if not isinstance(item, dict):
                continue
            pid = item.get("place_id") or item.get("placeId")
            if not isinstance(pid, str) or not pid:
                continue
            name = item.get("name")
            types_list: Optional[List[str]] = None
            raw_types = item.get("types")
            if isinstance(raw_types, list):
                types_list = [t for t in raw_types if isinstance(t, str)]
            place_key = _upsert_place(
                conn,
                pid,
                name,
                types_list,
                website=item.get("website"),
                phone=item.get("phone"),
                rating=item.get("rating"),
                user_rating_count=item.get("review_count"),
                address=item.get("address"),
                business_status=item.get("business_status"),
                primary_type=item.get("primary_type"),
                google_maps_uri=item.get("google_maps_uri"),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO nearby_search_places (nearby_search_id, place_id)
                VALUES (?, ?)
                """,
                (nearby_search_id, place_key),
            )
        conn.commit()


def save_text_search_places(
    *,
    text_search_id: int,
    places: List[Dict[str, Any]],
    db_path: Optional[str] = None,
) -> None:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        for item in places or []:
            if not isinstance(item, dict):
                continue
            pid = item.get("place_id") or item.get("placeId")
            if not isinstance(pid, str) or not pid:
                continue
            name = item.get("name")
            types_list: Optional[List[str]] = None
            raw_types = item.get("types")
            if isinstance(raw_types, list):
                types_list = [t for t in raw_types if isinstance(t, str)]
            place_key = _upsert_place(
                conn,
                pid,
                name,
                types_list,
                website=item.get("website"),
                phone=item.get("phone"),
                rating=item.get("rating"),
                user_rating_count=item.get("review_count"),
                address=item.get("address"),
                business_status=item.get("business_status"),
                primary_type=item.get("primary_type"),
                google_maps_uri=item.get("google_maps_uri"),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO text_search_places (text_search_id, place_id)
                VALUES (?, ?)
                """,
                (text_search_id, place_key),
            )
        conn.commit()


# --- Lookup helpers to reuse cached grid squares ---


def find_existing_nearby_search(
    *,
    min_lat: Decimal,
    min_lon: Decimal,
    max_lat: Decimal,
    max_lon: Decimal,
    types: str,
    db_path: Optional[str] = None,
) -> Optional[int]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            SELECT id FROM nearby_searches
            WHERE min_lat = ? AND min_lon = ? AND max_lat = ? AND max_lon = ? AND types = ?
            ORDER BY id DESC LIMIT 1
            """,
            (coord_key(min_lat), coord_key(min_lon), coord_key(max_lat), coord_key(max_lon), str(types)),
        )
        row = cur.fetchone()
        return int(row[0]) if row else None


def find_existing_text_search(
    *,
    min_lat: Decimal,
    min_lon: Decimal,
    max_lat: Decimal,
    max_lon: Decimal,
    query: str,
    db_path: Optional[str] = None,
) -> Optional[int]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            SELECT id FROM text_searches
            WHERE min_lat = ? AND min_lon = ? AND max_lat = ? AND max_lon = ? AND query = ?
            ORDER BY id DESC LIMIT 1
            """,
            (coord_key(min_lat), coord_key(min_lon), coord_key(max_lat), coord_key(max_lon), str(query)),
        )
        row = cur.fetchone()
        return int(row[0]) if row else None


def _row_to_place(row: Tuple[Any, ...]) -> Dict[str, Any]:
    (
        pid,
        name,
        types_str,
        website,
        phone,
        rating,
        user_rating_count,
        address,
        business_status,
        primary_type,
        google_maps_uri,
    ) = row
    types_list: Optional[List[str]] = None
    if isinstance(types_str, str) and types_str:
        types_list = [t for t in types_str.split(",") if t]
    return {
        "place_id": pid,
        "name": name,
        "types": types_list,
        "website": website,
        "phone": phone,
        "rating": rating,
        "review_count": user_rating_count,
        "address": address,
        "business_status": business_status,
        "primary_type": primary_type,
        "google_maps_uri": google_maps_uri,
    }


def get_places_for_nearby_search(
    nearby_search_id: int, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            SELECT p.place_id, p.name, p.types, p.website, p.phone, p.rating, p.user_rating_count, p.address, p.business_status, p.primary_type, p.google_maps_uri
            FROM nearby_search_places AS nsp
            JOIN places AS p ON p.place_id = nsp.place_id
            WHERE nsp.nearby_search_id = ?
            """,
            (int(nearby_search_id),),
        )
        return [_row_to_place(r) for r in cur.fetchall()]


# --- Reviews: save and deduplicate by (place_id, text) ---


def save_reviews_for_place_with_query(
    *,
    place_id: str,
    reviews: List[ReviewData],
    review_query: str,
    db_path: Optional[str] = None,
) -> None:
    """Persist reviews for a place and link them to the review query.

    - Assumes place_review_query entry already exists (created by save_place_review_query)
    - Ensures tables exist (including places and reviews tables)
    - Upserts place row (name/types unknown here)
    - Inserts each review text into reviews with UNIQUE(place_id, text)
    - Links each review to the place_review_query in place_review_query_review
    - Extracts 'extracted_snippet'['translated'] or 'extracted_snippet'['original'] for review text
    - Extracts 'iso_date_of_last_edit' for review date
    """
    if not isinstance(place_id, str) or not place_id:
        return

    # Extract and normalize review data
    review_data: List[Tuple[str, Optional[str]]] = []
    seen: set = set()

    for review in reviews or []:
        # Extract text from 'extracted_snippet' key
        # Prefer "translated" if available, otherwise use "original"
        txt = review.text

        # Skip duplicates based on text
        if not txt or txt in seen:
            continue
        seen.add(txt)

        # Extract date from 'iso_date_of_last_edit' key
        date_val = review.date
        date_val = date_val.strip()

        review_data.append((txt, date_val))

    if not review_data:
        return

    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)

        # Get the place_review_query_id (should already exist)
        row = conn.execute(
            """
            SELECT id FROM place_review_query
            WHERE place_id = ? AND review_query = ?
            """,
            (place_id, str(review_query)),
        ).fetchone()

        if not row:
            # place_review_query doesn't exist - should have been created earlier
            return

        place_review_query_id = int(row[0])

        # Save reviews and link them to the place_review_query
        for txt, date_val in review_data:
            # Try insert review; on conflict, do nothing
            cur = conn.execute(
                """
                INSERT INTO reviews (place_id, text, date)
                VALUES (?, ?, ?)
                ON CONFLICT(place_id, text) DO NOTHING
                """,
                (place_id, txt, date_val),
            )

            # Get the review_id (either newly inserted or existing)
            review_id = None
            if cur.lastrowid:
                review_id = int(cur.lastrowid)
            else:
                # Review already existed, get its ID
                row = conn.execute(
                    """
                    SELECT id FROM reviews
                    WHERE place_id = ? AND text = ?
                    """,
                    (place_id, txt),
                ).fetchone()
                if row:
                    review_id = int(row[0])

            # Link review to the place_review_query
            if review_id is not None:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO place_review_query_review (place_review_query_id, review_id)
                    VALUES (?, ?)
                    """,
                    (place_review_query_id, review_id),
                )

        conn.commit()


def save_place_review_query(
    *,
    place_id: str,
    review_query: str,
    db_path: Optional[str] = None,
) -> None:
    """Create a place_review_query entry for a place and review query.

    - Creates the place_review_query entry idempotently (won't duplicate existing entries)
    - This function only creates the query entry; reviews must be linked separately

    Args:
        place_id: The place ID
        review_query: The review query string
    """
    if not isinstance(place_id, str) or not place_id:
        return

    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)

        # Get or create the place_review_query entry
        conn.execute(
            """
            INSERT INTO place_review_query (place_id, review_query)
            VALUES (?, ?)
            ON CONFLICT(place_id, review_query) DO NOTHING
            """,
            (place_id, str(review_query)),
        )

        conn.commit()


def get_place_ids_with_review_query(
    review_query: str,
    db_path: Optional[str] = None,
) -> set[str]:
    """Get all place_ids that have been queried with a specific review_query.

    Returns a set of place_ids that have reviews for the given review_query.
    """
    path = db_path or default_db_path()
    try:
        with sqlite3.connect(path) as conn:
            _ensure_search_log_tables(conn)
            cur = conn.execute(
                """
                SELECT DISTINCT prq.place_id
                FROM place_review_query AS prq
                WHERE prq.review_query = ?
                """,
                (review_query,),
            )
            rows = cur.fetchall()
            return {row[0] for row in rows if row[0]}
    except Exception:
        return set()


def get_places_for_text_search(
    text_search_id: int, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            SELECT p.place_id, p.name, p.types, p.website, p.phone, p.rating, p.user_rating_count, p.address, p.business_status, p.primary_type, p.google_maps_uri
            FROM text_search_places AS tsp
            JOIN places AS p ON p.place_id = tsp.place_id
            WHERE tsp.text_search_id = ?
            """,
            (int(text_search_id),),
        )
        return [_row_to_place(r) for r in cur.fetchall()]
