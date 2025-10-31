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
)


def compute_bounding_box(
    center_lat: float, center_lon: float, radius_m: int, step_deg: float = 0.002
) -> Tuple[float, float, float, float]:
    lat_m_per_deg = meters_per_degree_lat()
    lon_m_per_deg = meters_per_degree_lon_at_lat(center_lat)
    if lon_m_per_deg <= 0:
        # Extremely high latitude; fall back to small epsilon to avoid div-by-zero
        lon_m_per_deg = 1e-6

    dlat = float(radius_m) / lat_m_per_deg
    dlon = float(radius_m) / lon_m_per_deg

    # Initial span from radius (degrees)
    lat_span = 2.0 * dlat
    lon_span = 2.0 * dlon

    # Enlarge spans to exact multiples of step size while keeping center fixed
    if step_deg <= 0:
        step_deg = 0.002

    n_lat = max(1, int(math.ceil(lat_span / step_deg)))
    n_lon = max(1, int(math.ceil(lon_span / step_deg)))

    half_lat = (n_lat * step_deg) / 2.0
    half_lon = (n_lon * step_deg) / 2.0

    min_lat = center_lat - half_lat
    max_lat = center_lat + half_lat
    min_lon = center_lon - half_lon
    max_lon = center_lon + half_lon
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
    for cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon in rectangles:
        if types and types.strip():
            batch = nearby_collect(
                types=types,
                min_latitude=cell_min_lat,
                min_longitude=cell_min_lon,
                max_latitude=cell_max_lat,
                max_longitude=cell_max_lon,
                hl=hl,
                config_path=cfg_path,
            )
        else:
            batch = text_collect(
                query=(query or ""),
                min_latitude=cell_min_lat,
                min_longitude=cell_min_lon,
                max_latitude=cell_max_lat,
                max_longitude=cell_max_lon,
                limit=60,
                hl=hl,
                config_path=cfg_path,
            )

        if isinstance(batch, list):
            for item in batch:
                if isinstance(item, dict):
                    all_results.append(item)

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
