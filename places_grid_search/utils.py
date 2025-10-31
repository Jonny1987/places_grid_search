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
        if "error" in data:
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


def extract_unique_id(item: Dict[str, Any]) -> Optional[str]:
    """Create a stable unique id from place reference data.

    Prefers place_id; falls back to title+address when absent.
    """
    place_id = item.get("place_id")
    if isinstance(place_id, str) and place_id:
        return f"place_id:{place_id}"
    title = item.get("title")
    address = item.get("address")
    if isinstance(title, str) and isinstance(address, str):
        return f"fallback:{title}|{address}"
    return None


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
