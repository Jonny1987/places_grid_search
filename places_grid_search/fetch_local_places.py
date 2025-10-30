#!/usr/bin/env python3
"""
CLI to fetch Google Maps local places via SerpApi, with pagination until a limit.

- Query is provided as a positional argument.
- Latitude, longitude, and zoom are loaded from a JSON config file.
- A limit controls total number of results; multiple requests are made until the limit is reached or no more pages exist.
- API key is hardcoded below; replace with your own key.
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse


# Replace with your actual SerpApi key
API_KEY = "REMOVED_SERPAPI_KEY"


SERPAPI_ENDPOINT = "https://serpapi.com/search.json"


def read_config(config_path: str) -> Tuple[float, float, int]:
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    try:
        latitude = float(cfg["latitude"])  # type: ignore[arg-type]
        longitude = float(cfg["longitude"])  # type: ignore[arg-type]
        zoom = int(cfg["zoom"])  # type: ignore[arg-type]
    except (KeyError, ValueError, TypeError):
        raise SystemExit(
            "Config must contain numeric 'latitude', 'longitude', and integer 'zoom'"
        )

    return latitude, longitude, zoom


def build_params(
    query: str,
    latitude: float,
    longitude: float,
    zoom: int,
    hl: str = "en",
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "engine": "google_maps",
        "type": "search",
        "q": query,
        "hl": hl,
        # Format used by Google Maps: @lat,long,zoomz
        "ll": f"@{latitude},{longitude},{zoom}z",
        "api_key": API_KEY,
    }
    return params


def extract_unique_id(item: Dict[str, Any]) -> Optional[str]:
    # Prefer data_id, then place_id, then provider_id; fall back to title+address
    for key in ("data_id", "place_id", "provider_id"):
        value = item.get(key)
        if isinstance(value, str) and value:
            return f"{key}:{value}"
    title = item.get("title")
    address = item.get("address")
    if isinstance(title, str) and isinstance(address, str):
        return f"fallback:{title}|{address}"
    return None


def fetch_page(
    params: Optional[Dict[str, Any]] = None, next_url: Optional[str] = None
) -> Dict[str, Any]:
    if next_url:
        parsed = urlparse(next_url)
        q = dict(parse_qsl(parsed.query, keep_blank_values=True))
        q["api_key"] = API_KEY
        next_with_key = urlunparse(parsed._replace(query=urlencode(q, doseq=True)))
        response = requests.get(next_with_key, timeout=30)
    else:
        response = requests.get(SERPAPI_ENDPOINT, params=params, timeout=30)
    response.raise_for_status()
    data: Dict[str, Any] = response.json()
    if "error" in data:
        # SerpApi errors are returned as JSON with an 'error' key
        raise RuntimeError(str(data["error"]))
    return data


def collect_local_results(
    query: str,
    latitude: float,
    longitude: float,
    zoom: int,
    limit: int,
    hl: str = "en",
) -> List[Dict[str, Any]]:
    if limit <= 0:
        return []

    results: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    next_url: Optional[str] = None

    while len(results) < limit:
        if next_url:
            page = fetch_page(next_url=next_url)
        else:
            params = build_params(
                query=query,
                latitude=latitude,
                longitude=longitude,
                zoom=zoom,
                hl=hl,
            )
            page = fetch_page(params=params)

        local_results = page.get("local_results")
        if isinstance(local_results, list):
            for item in local_results:
                if len(results) >= limit:
                    break
                if not isinstance(item, dict):
                    continue
                uid = extract_unique_id(item)
                if uid and uid in seen_ids:
                    continue
                if uid:
                    seen_ids.add(uid)
                results.append(item)

        # Pagination handling
        pagination = page.get("serpapi_pagination")
        next_url = None
        if isinstance(pagination, dict):
            nxt = pagination.get("next")
            if isinstance(nxt, str) and nxt:
                next_url = nxt

        if not next_url:
            break

    return results


def default_config_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(here)
    return os.path.join(project_root, "config.json")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch Google Maps local places via SerpApi with pagination until limit."
        )
    )
    parser.add_argument(
        "query", help="Search query, e.g. 'coffee shops' or 'freezers Texas'"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Total number of results to return (default: 20)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=default_config_path(),
        help="Path to JSON config file containing latitude, longitude, zoom",
    )
    parser.add_argument(
        "--hl",
        type=str,
        default="en",
        help="Interface language (hl) for results (default: en)",
    )
    return parser.parse_args(argv)


def main() -> None:
    if API_KEY.startswith("REPLACE_WITH_"):
        raise SystemExit(
            "Please set your SerpApi API key in API_KEY before running this script."
        )

    args = parse_args()
    latitude, longitude, zoom = read_config(args.config)

    try:
        items = collect_local_results(
            query=args.query,
            latitude=latitude,
            longitude=longitude,
            zoom=zoom,
            limit=args.limit,
            hl=args.hl,
        )
    except Exception as exc:
        raise SystemExit(f"Error fetching results: {exc}")

    print(json.dumps(items, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
