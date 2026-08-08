#!/usr/bin/env python3
"""
CLI to fetch places using the Google Places API Text Search (New) v1.

- Query is free-text (for example, "pizza in Lisbon").
- Latitude and longitude are loaded from config; radius provides location bias.
- Uses POST to v1 with a response field mask and paginates via nextPageToken.
"""

import argparse
import json
import time
from typing import Any, Dict, List, Optional, Set

import requests

from google_place_review_finder.utils import (
    default_config_path,
    read_config,
    read_google_api_key,
    rectangle_from_center_radius,
)


TEXT_SEARCH_ENDPOINT = "https://places.googleapis.com/v1/places:searchText"


def collect_local_results(
    query: str,
    min_latitude: float,
    min_longitude: float,
    max_latitude: float,
    max_longitude: float,
    limit: int = 60,  # the api only returns 60 results maximum
    hl: str = "en",
    config_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if limit <= 0:
        return []

    results: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    api_key = read_google_api_key(config_path or default_config_path())

    next_page_token: Optional[str] = None

    while len(results) < limit:
        rectangle: Dict[str, Dict[str, float]] = {
            "low": {"latitude": float(min_latitude), "longitude": float(min_longitude)},
            "high": {
                "latitude": float(max_latitude),
                "longitude": float(max_longitude),
            },
        }
        body: Dict[str, Any] = {
            "textQuery": query,
            "pageSize": 20,
            "languageCode": hl,
            "locationRestriction": {
                "rectangle": rectangle,
            },
        }
        if next_page_token:
            body["pageToken"] = next_page_token

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            # Field mask controls returned fields and billing
            "X-Goog-FieldMask": ",".join(
                [
                    "places.displayName",
                    "places.id",
                    "places.businessStatus",
                    "places.types",
                    "places.websiteUri",
                    "places.nationalPhoneNumber",
                    "places.rating",
                    "places.userRatingCount",
                    "places.formattedAddress",
                    "places.primaryType",
                    "places.googleMapsUri",
                    "nextPageToken",
                ]
            ),
        }

        response = requests.post(
            TEXT_SEARCH_ENDPOINT, headers=headers, json=body, timeout=30
        )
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
                if len(results) >= limit:
                    break
                display_name = item.get("displayName") or {}
                name = display_name.get("text")

                normalized: Dict[str, Any] = {
                    "name": name,
                    "place_id": item.get("id"),
                    "business_status": businessStatus,
                    "types": item.get("types"),
                    "website": item.get("websiteUri"),
                    "phone": item.get("nationalPhoneNumber"),
                    "rating": item.get("rating"),
                    "review_count": item.get("userRatingCount"),
                    "address": item.get("formattedAddress"),
                    "primary_type": item.get("primaryType"),
                    "google_maps_uri": item.get("googleMapsUri"),
                }

                uid = normalized.get("place_id")
                if uid and uid in seen_ids:
                    continue
                if uid:
                    seen_ids.add(uid)
                results.append(normalized)

        next_page_token = page.get("nextPageToken")
        if not isinstance(next_page_token, str) or not next_page_token:
            break
        # Small delay between page fetches is safe practice
        time.sleep(1)

    return results


def collect_local_results_from_center_radius(
    query: str,
    latitude: float,
    longitude: float,
    radius: int,
    limit: int = 60,
    hl: str = "en",
    config_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    rect = rectangle_from_center_radius(latitude, longitude, radius)
    return collect_local_results(
        query=query,
        min_latitude=rect["low"]["latitude"],
        min_longitude=rect["low"]["longitude"],
        max_latitude=rect["high"]["latitude"],
        max_longitude=rect["high"]["longitude"],
        limit=limit,
        hl=hl,
        config_path=config_path,
    )


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch places using Google Places Text Search (v1) with pagination until limit."
        )
    )
    parser.add_argument(
        "query",
        help=("Free-text place query (e.g., 'pizza in Lisbon' or 'coffee near me')."),
    )
    parser.add_argument(
        "--radius",
        required=True,
        type=int,
        help="Location bias radius in meters for Text Search (default: 1500)",
    )
    parser.add_argument(
        "--limit",
        required=True,
        type=int,
        help="Total number of results to return (default: 20)",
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
            query=args.query,
            latitude=latitude,
            longitude=longitude,
            radius=args.radius,
            limit=args.limit,
            hl=args.hl,
            config_path=args.config,
        )
    except Exception as exc:
        raise SystemExit(f"Error fetching results: {exc}")

    print(json.dumps(items, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
