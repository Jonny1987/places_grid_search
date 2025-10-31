#!/usr/bin/env python3
"""
Grid-based place collection over a radius-bounded area.

- Loads latitude/longitude from a JSON config file
- Computes a bounding box around (lat, lon) for the given radius (meters)
- Splits the box into ~200m x 200m cells (approx via 0.002° steps)
- For each cell center, queries Google Places:
  - Nearby Search (v1) if --types is provided
  - Text Search (v1) if --query is provided
- Aggregates all results into a single list and prints JSON

Notes:
- Cell step is approximated as 0.002° for both latitude and longitude as requested
- Per-cell radius defaults to min(input_radius, 150m) to best cover a ~200m cell
"""

from __future__ import annotations

import argparse
import json
import math
from typing import Any, Dict, List, Optional, Tuple

from google_place_review_finder.google_maps_nearby_search import (
    collect_local_results as nearby_collect,
)
from google_place_review_finder.google_maps_text_search import (
    collect_local_results as text_collect,
)
from google_place_review_finder.utils import (
    meters_per_degree_lat,
    meters_per_degree_lon_at_lat,
    default_config_path,
    read_config,
    log_nearby_search,
    log_text_search,
    save_nearby_search_places,
    save_text_search_places,
    find_existing_nearby_search,
    find_existing_text_search,
    get_places_for_nearby_search,
    get_places_for_text_search,
)


def compute_bounding_box(
    center_lat: float, center_lon: float, radius_m: int, step_deg: float = 0.002
) -> Tuple[float, float, float, float]:
    """Compute a snapped bounding box around center with given radius, aligned
    to a global lattice of size step_deg (default 0.002°).

    This ensures overlapping searches with slightly different centers share
    grid lines in their overlapping region.
    """
    lat_m_per_deg = meters_per_degree_lat()
    lon_m_per_deg = meters_per_degree_lon_at_lat(center_lat)
    if lon_m_per_deg <= 0:
        # Extremely high latitude; fall back to small epsilon to avoid div-by-zero
        lon_m_per_deg = 1e-6

    dlat = float(radius_m) / lat_m_per_deg
    dlon = float(radius_m) / lon_m_per_deg

    # Unsnapped bounds from radius
    raw_min_lat = center_lat - dlat
    raw_max_lat = center_lat + dlat
    raw_min_lon = center_lon - dlon
    raw_max_lon = center_lon + dlon

    # Snap to global step grid using floor/ceil
    if step_deg <= 0:
        step_deg = 0.002

    min_lat = math.floor(raw_min_lat / step_deg) * step_deg
    max_lat = math.ceil(raw_max_lat / step_deg) * step_deg
    min_lon = math.floor(raw_min_lon / step_deg) * step_deg
    max_lon = math.ceil(raw_max_lon / step_deg) * step_deg

    return min_lat, max_lat, min_lon, max_lon


def generate_grid_cell_rectangles(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    step_deg: float = 0.002,
) -> List[Tuple[float, float, float, float]]:
    if step_deg <= 0:
        return []

    height_deg = max(0.0, max_lat - min_lat)
    width_deg = max(0.0, max_lon - min_lon)

    n_lat = int(math.ceil(height_deg / step_deg)) or 1
    n_lon = int(math.ceil(width_deg / step_deg)) or 1

    rectangles: List[Tuple[float, float, float, float]] = []
    for i in range(n_lat):
        cell_min_lat = min_lat + i * step_deg
        cell_max_lat = min(min_lat + (i + 1) * step_deg, max_lat)
        for j in range(n_lon):
            cell_min_lon = min_lon + j * step_deg
            cell_max_lon = min(min_lon + (j + 1) * step_deg, max_lon)
            rectangles.append((cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon))

    return rectangles


def subdivide_rectangle(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
) -> List[Tuple[float, float, float, float]]:
    mid_lat = (min_lat + max_lat) / 2.0
    mid_lon = (min_lon + max_lon) / 2.0
    return [
        (min_lat, min_lon, mid_lat, mid_lon),  # SW
        (min_lat, mid_lon, mid_lat, max_lon),  # SE
        (mid_lat, min_lon, max_lat, mid_lon),  # NW
        (mid_lat, mid_lon, max_lat, max_lon),  # NE
    ]


def _collect_rectangle_with_subdivision(
    *,
    query: Optional[str],
    types: Optional[str],
    rect: Tuple[float, float, float, float],
    hl: str,
    config_path: str,
    depth_left: int,
    seen_ids: set,
) -> List[Dict[str, Any]]:
    min_lat, min_lon, max_lat, max_lon = rect

    # Base guard: avoid degenerate rectangles
    if max_lat <= min_lat or max_lon <= min_lon:
        return []

    # Fetch for this rectangle
    if types and types.strip():
        results = nearby_collect(
            types=types,
            min_latitude=min_lat,
            min_longitude=min_lon,
            max_latitude=max_lat,
            max_longitude=max_lon,
            hl=hl,
            config_path=config_path,
        )
        # Log rectangle fetch for Nearby
        try:
            nearby_id = log_nearby_search(
                min_lat=min_lat,
                min_lon=min_lon,
                max_lat=max_lat,
                max_lon=max_lon,
                types=types,
            )
            # Persist batch places and link to this nearby_search row
            if isinstance(results, list):
                save_nearby_search_places(nearby_search_id=nearby_id, places=results)
        except Exception:
            pass
        cap = 20
    else:
        results = text_collect(
            query=(query or ""),
            min_latitude=min_lat,
            min_longitude=min_lon,
            max_latitude=max_lat,
            max_longitude=max_lon,
            limit=60,
            hl=hl,
            config_path=config_path,
        )
        # Log rectangle fetch for Text
        try:
            text_id = log_text_search(
                min_lat=min_lat,
                min_lon=min_lon,
                max_lat=max_lat,
                max_lon=max_lon,
                query=(query or ""),
            )
            # Persist batch places and link to this text_search row
            if isinstance(results, list):
                save_text_search_places(text_search_id=text_id, places=results)
        except Exception:
            pass
        cap = 60

    # If we likely hit a cap, subdivide further (if depth allows)
    if depth_left > 0 and isinstance(results, list) and len(results) >= cap:
        sub_rects = subdivide_rectangle(min_lat, max_lat, min_lon, max_lon)
        aggregated: List[Dict[str, Any]] = []
        for sr in sub_rects:
            aggregated.extend(
                _collect_rectangle_with_subdivision(
                    query=query,
                    types=types,
                    rect=sr,
                    hl=hl,
                    config_path=config_path,
                    depth_left=depth_left - 1,
                    seen_ids=seen_ids,
                )
            )
        return aggregated

    # Deduplicate while returning
    deduped: List[Dict[str, Any]] = []
    for item in results or []:
        if not isinstance(item, dict):
            continue
        uid = item.get("place_id")
        if uid and uid in seen_ids:
            continue
        if uid:
            seen_ids.add(uid)
        deduped.append(item)
    return deduped


def collect_grid_results(
    *,
    query: Optional[str],
    types: Optional[str],
    radius: int,
    config_path: Optional[str] = None,
    hl: str = "en",
    cell_step_degrees: float = 0.002,
) -> List[Dict[str, Any]]:
    if not ((query and query.strip()) or (types and types.strip())):
        raise SystemExit("Provide either 'query' or 'types'.")

    cfg_path = config_path or default_config_path()
    latitude, longitude = read_config(cfg_path)

    min_lat, max_lat, min_lon, max_lon = compute_bounding_box(
        latitude, longitude, radius, cell_step_degrees
    )

    rectangles = generate_grid_cell_rectangles(
        min_lat=min_lat,
        max_lat=max_lat,
        min_lon=min_lon,
        max_lon=max_lon,
        step_deg=cell_step_degrees,
    )

    all_results: List[Dict[str, Any]] = []
    seen_ids: set = set()
    for cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon in rectangles:
        # Check DB for an existing search of this grid cell with the same input
        if types and types.strip():
            existing_id = find_existing_nearby_search(
                min_lat=cell_min_lat,
                min_lon=cell_min_lon,
                max_lat=cell_max_lat,
                max_lon=cell_max_lon,
                types=types,
            )
            if existing_id:
                try:
                    cached = get_places_for_nearby_search(existing_id)
                    for item in cached:
                        if not isinstance(item, dict):
                            continue
                        uid = item.get("place_id")
                        if uid and uid in seen_ids:
                            continue
                        if uid:
                            seen_ids.add(uid)
                        all_results.append(item)
                    # Skip live fetch for this rectangle
                    continue
                except Exception:
                    pass
        else:
            existing_id = find_existing_text_search(
                min_lat=cell_min_lat,
                min_lon=cell_min_lon,
                max_lat=cell_max_lat,
                max_lon=cell_max_lon,
                query=(query or ""),
            )
            if existing_id:
                try:
                    cached = get_places_for_text_search(existing_id)
                    for item in cached:
                        if not isinstance(item, dict):
                            continue
                        uid = item.get("place_id")
                        if uid and uid in seen_ids:
                            continue
                        if uid:
                            seen_ids.add(uid)
                        all_results.append(item)
                    # Skip live fetch for this rectangle
                    continue
                except Exception:
                    pass
        batch = _collect_rectangle_with_subdivision(
            query=query,
            types=types,
            rect=(cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon),
            hl=hl,
            config_path=cfg_path,
            depth_left=3,
            seen_ids=seen_ids,
        )

        if isinstance(batch, list):
            all_results.extend(batch)

    return all_results


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Grid search over a radius-bound area using Google Places (Nearby/Text)."
        )
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--query",
        type=str,
        help=("Free-text place query for Text Search (v1), e.g., 'pizza in Lisbon'."),
    )
    group.add_argument(
        "--types",
        type=str,
        help=(
            "Comma-separated place types for Nearby Search (v1), e.g., 'restaurant,cafe'."
        ),
    )
    parser.add_argument(
        "--radius",
        required=True,
        type=int,
        help="Overall search radius in meters used to form the bounding box.",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=default_config_path(),
        help=(
            "Path to JSON config file containing latitude, longitude, and Google API key"
        ),
    )
    parser.add_argument(
        "--hl",
        type=str,
        default="en",
        help="Interface language (hl) for results (default: en)",
    )
    parser.add_argument(
        "--cell-step",
        type=float,
        default=0.002,
        help=(
            "Grid step in degrees for both latitude and longitude (default: 0.002 ~ 200m)."
        ),
    )
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    try:
        items = collect_grid_results(
            query=args.query,
            types=args.types,
            radius=args.radius,
            config_path=args.config,
            hl=args.hl,
            cell_step_degrees=args.cell_step,
        )
    except Exception as exc:
        raise SystemExit(f"Error collecting grid results: {exc}")

    print(json.dumps(items, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
