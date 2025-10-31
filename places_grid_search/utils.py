#!/usr/bin/env python3
"""
Shared utilities for SerpApi requests with API key rotation on HTTP 429.
"""

from typing import Any, Dict, List, Optional, Tuple

import json
import os
import threading
import math
import requests
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
import sqlite3
from datetime import datetime, timezone


SERPAPI_ENDPOINT = "https://serpapi.com/search.json"


_CONFIG_PATH: Optional[str] = None
_API_KEYS: List[str] = []
_API_KEY_INDEX: int = 0
_API_KEYS_LOCK = threading.Lock()


def default_config_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(here)
    return os.path.join(project_root, "config.json")


def set_api_keys_config_path(config_path: str) -> None:
    global _CONFIG_PATH
    _CONFIG_PATH = config_path


def _load_api_keys_from_config() -> List[str]:
    path = _CONFIG_PATH or default_config_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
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


def ensure_api_keys_loaded() -> None:
    global _API_KEYS, _API_KEY_INDEX
    with _API_KEYS_LOCK:
        if _API_KEYS:
            return
        keys = _load_api_keys_from_config()
        if not keys:
            raise RuntimeError(
                "No SerpApi API keys found. Add 'api_keys' (list) or 'api_key' to config.json."
            )
        _API_KEYS = keys
        _API_KEY_INDEX = 0


def _current_api_key() -> str:
    if not _API_KEYS:
        raise RuntimeError(
            "API keys not initialized. Call ensure_api_keys_loaded() first."
        )
    return _API_KEYS[_API_KEY_INDEX]


def _advance_api_key() -> None:
    global _API_KEY_INDEX
    if not _API_KEYS:
        return
    _API_KEY_INDEX = (_API_KEY_INDEX + 1) % len(_API_KEYS)


def fetch_page(
    params: Optional[Dict[str, Any]] = None, next_url: Optional[str] = None
) -> Dict[str, Any]:
    ensure_api_keys_loaded()

    attempts = 0
    max_attempts = max(1, len(_API_KEYS))

    while attempts < max_attempts:
        key = _current_api_key()
        if next_url:
            parsed = urlparse(next_url)
            q = dict(parse_qsl(parsed.query, keep_blank_values=True))
            q["api_key"] = key
            request_url = urlunparse(parsed._replace(query=urlencode(q, doseq=True)))
            response = requests.get(request_url, timeout=30)
        else:
            req_params: Dict[str, Any] = dict(params or {})
            req_params["api_key"] = key
            response = requests.get(SERPAPI_ENDPOINT, params=req_params, timeout=30)

        # Rotate on 429 (Too Many Requests)
        if response.status_code == 429:
            attempts += 1
            with _API_KEYS_LOCK:
                _advance_api_key()
            continue

        response.raise_for_status()
        data: Dict[str, Any] = response.json()
        if (
            "search_information" in data
            and data["search_information"].get("reviews_results_state") == "Fully empty"
        ):
            is_empty = True
        if "error" in data and not is_empty:
            # SerpApi errors are returned as JSON with an 'error' key
            raise RuntimeError(str(data["error"]))
        return data

    raise RuntimeError("All API keys exhausted due to HTTP 429 responses.")


def meters_per_degree_lat() -> float:
    """Average meters per degree latitude; good global approximation."""
    return 111_320.0


def meters_per_degree_lon_at_lat(latitude_deg: float) -> float:
    """Meters per degree longitude varies with latitude."""
    return 111_320.0 * math.cos(math.radians(latitude_deg))


def read_config(config_path: str) -> Tuple[float, float]:
    """Read latitude and longitude from JSON config.

    Expected keys: 'latitude', 'longitude'. Returns (lat, lon) as floats.
    """
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    try:
        latitude = float(cfg["latitude"])  # type: ignore[arg-type]
        longitude = float(cfg["longitude"])  # type: ignore[arg-type]
    except (KeyError, ValueError, TypeError):
        raise SystemExit("Config must contain numeric 'latitude', 'longitude'")

    return latitude, longitude


def read_google_api_key(config_path: str) -> str:
    """Read Google Maps API key from config under 'google_maps_api_key'."""
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    key = cfg.get("google_maps_api_key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    raise SystemExit(
        "Missing Google API key in config. Add 'google_maps_api_key' to config.json."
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


# moved to google_maps_nearby_search.py


# --- SQLite logging for grid searches ---


def default_db_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(here)
    return os.path.join(project_root, "search_log.sqlite3")


def _ensure_search_log_tables(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nearby_searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            min_lat REAL NOT NULL,
            min_lon REAL NOT NULL,
            max_lat REAL NOT NULL,
            max_lon REAL NOT NULL,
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
            text TEXT NOT NULL,
            FOREIGN KEY(place_id) REFERENCES places(place_id) ON DELETE CASCADE,
            UNIQUE(place_id, text)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_queries (
            review_id INTEGER NOT NULL,
            review_query TEXT NOT NULL,
            FOREIGN KEY(review_id) REFERENCES reviews(id) ON DELETE CASCADE,
            UNIQUE(review_id, review_query)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS text_searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            min_lat REAL NOT NULL,
            min_lon REAL NOT NULL,
            max_lat REAL NOT NULL,
            max_lon REAL NOT NULL,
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
            types TEXT
        )
        """
    )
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
                float(min_lat),
                float(min_lon),
                float(max_lat),
                float(max_lon),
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
                float(min_lat),
                float(min_lon),
                float(max_lat),
                float(max_lon),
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
) -> str:
    name_val = name or None
    types_str = None
    if isinstance(types, list):
        # store as comma-separated string preserving order
        types_str = ",".join([str(t) for t in types if isinstance(t, str)]) or None

    # Try insert, on conflict update name/types
    cur = conn.execute(
        """
        INSERT INTO places (place_id, name, types)
        VALUES (?, ?, ?)
        ON CONFLICT(place_id) DO UPDATE SET
            name=excluded.name,
            types=excluded.types
        """,
        (place_id, name_val, types_str),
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
                conn, pid, name if isinstance(name, str) else None, types_list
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
                conn, pid, name if isinstance(name, str) else None, types_list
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
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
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
            (
                float(min_lat),
                float(min_lon),
                float(max_lat),
                float(max_lon),
                str(types),
            ),
        )
        row = cur.fetchone()
        return int(row[0]) if row else None


def find_existing_text_search(
    *,
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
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
            (
                float(min_lat),
                float(min_lon),
                float(max_lat),
                float(max_lon),
                str(query),
            ),
        )
        row = cur.fetchone()
        return int(row[0]) if row else None


def _row_to_place(row: Tuple[Any, Any, Any]) -> Dict[str, Any]:
    pid, name, types_str = row
    types_list: Optional[List[str]] = None
    if isinstance(types_str, str) and types_str:
        types_list = [t for t in types_str.split(",") if t]
    return {"place_id": pid, "name": name, "types": types_list}


def get_places_for_nearby_search(
    nearby_search_id: int, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            SELECT p.place_id, p.name, p.types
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
    review_texts: List[str],
    review_query: str,
    db_path: Optional[str] = None,
) -> None:
    """Persist reviews for a place and associate them with the given review_query.

    - Ensures tables exist (including places and reviews tables)
    - Upserts place row (name/types unknown here)
    - Inserts each review text into reviews with UNIQUE(place_id, text)
    - Associates each inserted/existing review with the review_query in review_queries
    """
    if not isinstance(place_id, str) or not place_id:
        return
    # Normalize and de-duplicate incoming texts
    clean_texts: List[str] = []
    seen: set = set()
    for t in review_texts or []:
        txt = t.strip()
        if txt in seen:
            continue
        seen.add(txt)
        clean_texts.append(txt)

    if not clean_texts:
        return

    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        # Ensure place exists to satisfy FK constraint
        _upsert_place(conn, place_id, None, None)

        for txt in clean_texts:
            # Try insert review; on conflict, fetch existing id
            cur = conn.execute(
                """
                INSERT INTO reviews (place_id, text)
                VALUES (?, ?)
                ON CONFLICT(place_id, text) DO NOTHING
                """,
                (place_id, txt),
            )
            review_id: Optional[int] = None
            if cur.lastrowid:
                review_id = int(cur.lastrowid)
            if review_id is None:
                row = conn.execute(
                    "SELECT id FROM reviews WHERE place_id = ? AND text = ?",
                    (place_id, txt),
                ).fetchone()
                if row:
                    review_id = int(row[0])

            if review_id is not None:
                # Link review to the query string idempotently
                conn.execute(
                    """
                    INSERT OR IGNORE INTO review_queries (review_id, review_query)
                    VALUES (?, ?)
                    """,
                    (review_id, str(review_query)),
                )

        conn.commit()


def get_places_for_text_search(
    text_search_id: int, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        _ensure_search_log_tables(conn)
        cur = conn.execute(
            """
            SELECT p.place_id, p.name, p.types
            FROM text_search_places AS tsp
            JOIN places AS p ON p.place_id = tsp.place_id
            WHERE tsp.text_search_id = ?
            """,
            (int(text_search_id),),
        )
        return [_row_to_place(r) for r in cur.fetchall()]
