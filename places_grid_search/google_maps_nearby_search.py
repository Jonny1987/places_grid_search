#!/usr/bin/env python3
"""
CLI to fetch places using the Google Places API Nearby Search (New) v1.

- Input is one or more place types via --types
- Latitude and longitude are loaded from config; radius defines the search area.
- Uses POST to v1 with a response field mask; only a single page is returned.
"""

import argparse
import json

from typing import Any, Dict, List, Optional, Set

import requests

from google_place_review_finder.utils import (
    default_config_path,
    read_config,
    read_google_api_key,
    extract_unique_id,
    rectangle_from_center_radius,
)

NEARBY_ENDPOINT = "https://places.googleapis.com/v1/places:searchNearby"


def collect_local_results(
    types: str,
    min_latitude: float,
    min_longitude: float,
    max_latitude: float,
    max_longitude: float,
    hl: str = "en",
    config_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    api_key = read_google_api_key(config_path or default_config_path())

    # Prepare included types from types (comma-separated) for v1 Nearby
    included_types: List[str] = [t.strip() for t in types.split(",") if t.strip()]
    if not included_types:
        raise SystemExit("Nearby Search (v1) requires place types. Provide --types.")

    rectangle: Dict[str, Dict[str, float]] = {
        "low": {"latitude": float(min_latitude), "longitude": float(min_longitude)},
        "high": {"latitude": float(max_latitude), "longitude": float(max_longitude)},
    }

    body: Dict[str, Any] = {
        "includedTypes": included_types,
        "maxResultCount": 20,
        "languageCode": hl,
        "locationRestriction": {
            "rectangle": rectangle,
        },
        "rankPreference": "POPULARITY",
    }

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        # Field mask controls returned fields and billing (single page only)
        "X-Goog-FieldMask": (
            "places.displayName," "places.id," "places.businessStatus"
        ),
    }

    response = requests.post(NEARBY_ENDPOINT, headers=headers, json=body, timeout=30)
    if response.status_code != 200:
        print(response.text)
    response.raise_for_status()
    page: Dict[str, Any] = response.json()

    places_list = page.get("places")
    if isinstance(places_list, list):
        for item in places_list:
            businessStatus = item.get("businessStatus")
            if businessStatus != "OPERATIONAL":
                continue
            display_name = item.get("displayName") or {}
            title = None
            if isinstance(display_name, dict):
                text_val = display_name.get("text")
                if isinstance(text_val, str):
                    title = text_val

            normalized: Dict[str, Any] = {
                "title": title,
                "place_id": item.get("id"),
                "business_status": businessStatus,
            }

            uid = extract_unique_id(normalized)
            if uid and uid in seen_ids:
                continue
            if uid:
                seen_ids.add(uid)
            results.append(normalized)

    return results


def collect_local_results_from_center_radius(
    types: str,
    latitude: float,
    longitude: float,
    radius: int,
    hl: str = "en",
    config_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    rect = rectangle_from_center_radius(latitude, longitude, radius)
    return collect_local_results(
        types=types,
        min_latitude=rect["low"]["latitude"],
        min_longitude=rect["low"]["longitude"],
        max_latitude=rect["high"]["latitude"],
        max_longitude=rect["high"]["longitude"],
        hl=hl,
        config_path=config_path,
    )


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch places using Google Places Nearby Search (v1); single page results."
        )
    )
    parser.add_argument(
        "--types",
        required=True,
        type=str,
        help=("Comma-separated place types for Nearby Search (v1)"),
    )
    parser.add_argument(
        "--radius",
        required=True,
        type=int,
        help="Search radius in meters for Nearby Search",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=default_config_path(),
        help="Path to JSON config file containing latitude, longitude, and Google API key",
    )
    parser.add_argument(
        "--hl",
        type=str,
        default="en",
        help="Interface language (hl) for results (default: en)",
    )
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    latitude, longitude = read_config(args.config)

    try:
        items = collect_local_results_from_center_radius(
            types=args.types,
            latitude=latitude,
            longitude=longitude,
            radius=args.radius,
            hl=args.hl,
            config_path=args.config,
        )
        breakpoint()
        pass
    except Exception as exc:
        raise SystemExit(f"Error fetching results: {exc}")

    print(json.dumps(items, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
