#!/usr/bin/env python3
"""
Shared utilities for the Google Places searches: config reading, grid
geometry helpers, and the SQLite search log (searches and places).
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

import os
import yaml
import math
import sqlite3
from datetime import datetime, timezone


def default_config_path() -> str:
    # config.yaml in the directory the command is run from. The package is
    # installed into site-packages, so a path next to this file would point
    # inside the virtualenv, not at the project using it.
    return os.path.join(os.getcwd(), "config.yaml")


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
    # on a hosted server); fall back to search_log.sqlite3 in the directory
    # the command is run from.
    env_path = os.environ.get("DB_PATH")
    if env_path:
        return env_path
    return os.path.join(os.getcwd(), "search_log.sqlite3")


def coord_key(x: Any) -> str:
    """Canonical text form of a grid coordinate, used for every search-log
    write and lookup: six decimal places (about ten centimetres), built via
    Decimal(str(x)) so float representation noise can never leak in. Every
    value the grid produces has at most a few decimals, so the key is exact
    for cells and sub-cells at any depth; both sides of a lookup go through
    this function, so a match is exact by construction."""
    return str(Decimal(str(x)).quantize(Decimal("0.000001")))


def ensure_search_log_tables(conn: sqlite3.Connection) -> None:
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
        ensure_search_log_tables(conn)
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
        ensure_search_log_tables(conn)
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
    conn.execute(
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
        ensure_search_log_tables(conn)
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
        ensure_search_log_tables(conn)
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
        ensure_search_log_tables(conn)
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
        ensure_search_log_tables(conn)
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
        ensure_search_log_tables(conn)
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


def get_places_for_text_search(
    text_search_id: int, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    path = db_path or default_db_path()
    with sqlite3.connect(path) as conn:
        ensure_search_log_tables(conn)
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
