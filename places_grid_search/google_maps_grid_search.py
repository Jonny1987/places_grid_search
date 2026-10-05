#!/usr/bin/env python3
"""
Grid-based place collection over a radius-bounded area.

- Loads latitude/longitude from a JSON config file
- Computes a bounding box around (lat, lon) for the given radius (meters)
- Splits the box into ~4.4km x 4.4km cells (approx via 0.04° steps) by default
- For each cell center, queries Google Places:
  - Nearby Search (v1) if --types is provided
  - Text Search (v1) if --query is provided
- Aggregates all results into a single list and prints JSON

Notes:
- Cell step is approximated as 0.04° for both latitude and longitude by default
"""

from __future__ import annotations

import argparse
import json
from tqdm import tqdm
from typing import Any, Dict, List, Optional, Tuple
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING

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
    center_lat: float, center_lon: float, radius_m: int, step_deg: float = 0.04
) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
    """Compute a snapped bounding box around center with given radius, aligned
    to a global lattice of size step_deg (default 0.04°).

    This ensures overlapping searches with slightly different centers share
    grid lines in their overlapping region.
    """
    lat_m_per_deg = meters_per_degree_lat()
    lon_m_per_deg = meters_per_degree_lon_at_lat(center_lat)
    if lon_m_per_deg <= 0:
        # Extremely high latitude; fall back to small epsilon to avoid div-by-zero
        lon_m_per_deg = 1e-6

    # Use Decimal for precise arithmetic
    d_center_lat = Decimal(str(center_lat))
    d_center_lon = Decimal(str(center_lon))
    d_radius = Decimal(int(radius_m))
    d_lat_m_per_deg = Decimal(str(lat_m_per_deg))
    d_lon_m_per_deg = Decimal(str(lon_m_per_deg))

    d_dlat = d_radius / d_lat_m_per_deg
    d_dlon = d_radius / d_lon_m_per_deg

    # Unsnapped bounds from radius
    d_raw_min_lat = d_center_lat - d_dlat
    d_raw_max_lat = d_center_lat + d_dlat
    d_raw_min_lon = d_center_lon - d_dlon
    d_raw_max_lon = d_center_lon + d_dlon

    # Snap to global step grid using floor/ceil
    d_step = Decimal(str(step_deg if step_deg > 0 else 0.04))

    # floor(x/step)*step and ceil(x/step)*step using Decimal rounding modes
    d_min_lat = (d_raw_min_lat / d_step).to_integral_value(
        rounding=ROUND_FLOOR
    ) * d_step
    d_max_lat = (d_raw_max_lat / d_step).to_integral_value(
        rounding=ROUND_CEILING
    ) * d_step
    d_min_lon = (d_raw_min_lon / d_step).to_integral_value(
        rounding=ROUND_FLOOR
    ) * d_step
    d_max_lon = (d_raw_max_lon / d_step).to_integral_value(
        rounding=ROUND_CEILING
    ) * d_step

    return d_min_lat, d_max_lat, d_min_lon, d_max_lon


def generate_grid_cell_rectangles(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    step_deg: float = 0.04,
) -> List[Tuple[Decimal, Decimal, Decimal, Decimal]]:
    if step_deg <= 0:
        return []

    d_min_lat = Decimal(str(min_lat))
    d_max_lat = Decimal(str(max_lat))
    d_min_lon = Decimal(str(min_lon))
    d_max_lon = Decimal(str(max_lon))
    d_step = Decimal(str(step_deg))

    # Ensure non-negative extents
    d_height = max(Decimal("0"), d_max_lat - d_min_lat)
    d_width = max(Decimal("0"), d_max_lon - d_min_lon)

    # Number of steps using ceiling
    n_lat = int((d_height / d_step).to_integral_value(rounding=ROUND_CEILING)) or 1
    n_lon = int((d_width / d_step).to_integral_value(rounding=ROUND_CEILING)) or 1

    rectangles: List[Tuple[Decimal, Decimal, Decimal, Decimal]] = []
    for i in range(n_lat):
        cell_min_lat = d_min_lat + Decimal(i) * d_step
        cell_max_lat = min(d_min_lat + Decimal(i + 1) * d_step, d_max_lat)
        for j in range(n_lon):
            cell_min_lon = d_min_lon + Decimal(j) * d_step
            cell_max_lon = min(d_min_lon + Decimal(j + 1) * d_step, d_max_lon)
            rectangles.append((cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon))

    return rectangles


def subdivide_rectangle(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
) -> List[Tuple[float, float, float, float]]:
    # Support Decimal inputs without mixing with floats
    if isinstance(min_lat, Decimal) or isinstance(max_lat, Decimal):
        two = Decimal(2)
        d_min_lat = Decimal(min_lat)
        d_max_lat = Decimal(max_lat)
        d_min_lon = Decimal(min_lon)
        d_max_lon = Decimal(max_lon)
        mid_lat = (d_min_lat + d_max_lat) / two
        mid_lon = (d_min_lon + d_max_lon) / two
        return [
            (d_min_lat, d_min_lon, mid_lat, mid_lon),  # SW
            (d_min_lat, mid_lon, mid_lat, d_max_lon),  # SE
            (mid_lat, d_min_lon, d_max_lat, mid_lon),  # NW
            (mid_lat, mid_lon, d_max_lat, d_max_lon),  # NE
        ]

    mid_lat = (min_lat + max_lat) / 2.0
    mid_lon = (min_lon + max_lon) / 2.0
    return [
        (min_lat, min_lon, mid_lat, mid_lon),  # SW
        (min_lat, mid_lon, mid_lat, max_lon),  # SE
        (mid_lat, min_lon, max_lat, mid_lon),  # NW
        (mid_lat, mid_lon, max_lat, max_lon),  # NE
    ]


def _dedupe_by_place_id(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the first occurrence of each place_id, in order; drop non-dicts."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        uid = item.get("place_id")
        if uid and uid in seen:
            continue
        if uid:
            seen.add(uid)
        out.append(item)
    return out


def _collect_rectangle_with_subdivision(
    *,
    query: Optional[str],
    types: Optional[str],
    rect: Tuple[float, float, float, float],
    hl: str,
    config_path: str,
    depth_left: int,
) -> List[Dict[str, Any]]:
    """Fetch ``rect`` and return every place found in it, recursing into its
    quarters when the page comes back full.

    The rectangle's search-log row is written only AFTER its whole subtree has
    completed, and it links the union of the rectangle's own page and
    everything the quarters found. That makes the top-level grid cell the unit
    of the cache: a later run's lookup of the cell returns the complete set,
    and a run interrupted mid-cell leaves no row for it, so the cell is simply
    redone next time. Quarter rectangles are logged the same way, as the audit
    trail of what was actually called, but nothing looks them up.

    The returned list is deduplicated by place_id within this subtree only;
    the caller deduplicates across cells.
    """
    min_lat, min_lon, max_lat, max_lon = rect

    # Base guard: avoid degenerate rectangles
    if max_lat <= min_lat or max_lon <= min_lon:
        return []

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
        cap = 60

    found: List[Dict[str, Any]] = list(results) if isinstance(results, list) else []

    # A full page means the API capped the answer: quarter the rectangle and
    # fetch each part. The rectangle's own page is kept as well — it costs
    # nothing and covers the corners the quarters' circles can miss.
    if depth_left > 0 and len(found) >= cap:
        for sr in subdivide_rectangle(min_lat, max_lat, min_lon, max_lon):
            found.extend(
                _collect_rectangle_with_subdivision(
                    query=query,
                    types=types,
                    rect=sr,
                    hl=hl,
                    config_path=config_path,
                    depth_left=depth_left - 1,
                )
            )

    union = _dedupe_by_place_id(found)

    # Log this rectangle now that its subtree is complete, carrying the union.
    if types and types.strip():
        search_id = log_nearby_search(
            min_lat=min_lat, min_lon=min_lon, max_lat=max_lat, max_lon=max_lon, types=types,
        )
        save_nearby_search_places(nearby_search_id=search_id, places=union)
    else:
        search_id = log_text_search(
            min_lat=min_lat, min_lon=min_lon, max_lat=max_lat, max_lon=max_lon, query=(query or ""),
        )
        save_text_search_places(text_search_id=search_id, places=union)

    return union


def normalise_types(types: Optional[str]) -> List[str]:
    """Split a comma-separated Places types string into single types: trimmed,
    lower-cased, de-duplicated, order kept. "Plumber, electrician,plumber" ->
    ["plumber", "electrician"]."""
    out: List[str] = []
    for t in (types or "").split(","):
        t = t.strip().lower()
        if t and t not in out:
            out.append(t)
    return out


def collect_grid_results(
    *,
    query: Optional[str],
    types: Optional[str],
    radius: int,
    config_path: Optional[str] = None,
    hl: str = "en",
    cell_step_degrees: float = 0.04,
) -> List[Dict[str, Any]]:
    type_list = normalise_types(types)
    text_query = (query or "").strip()
    if not (text_query or type_list):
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

    # One pass over the grid per type (or one text pass). A Nearby Search's
    # 20-place page is shared across every type in the request, so a
    # multi-type call can neither be cached per type nor give each type a full
    # page. One call per type does both: every (cell, type) gets its own
    # search-log row, so a later search for any subset or superset of these
    # types reuses the rows that exist and fetches only the missing ones.
    passes: List[Tuple[Optional[str], Optional[str]]] = (
        [(None, t) for t in type_list] if type_list else [(text_query, None)]
    )

    all_results: List[Dict[str, Any]] = []
    seen_ids: set = set()
    # disable=None: show the bar only on a terminal. Under the server the
    # output is a log stream, where the bar's stderr redraws read as a wall
    # of red lines; the dashboard reports progress through the status strip.
    progress = tqdm(total=len(rectangles) * len(passes), desc="Searching grid square", unit="rect", disable=None)

    def _take(items: List[Dict[str, Any]]) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            uid = item.get("place_id")
            if uid and uid in seen_ids:
                continue
            if uid:
                seen_ids.add(uid)
            all_results.append(item)

    for pass_query, pass_type in passes:
        for cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon in rectangles:
            # Check DB for an existing search of this grid cell with the same
            # input. The cell's row is written only after its subdivisions
            # completed and carries the whole subtree's places, so a hit is the
            # complete answer.
            if pass_type:
                existing_id = find_existing_nearby_search(
                    min_lat=cell_min_lat,
                    min_lon=cell_min_lon,
                    max_lat=cell_max_lat,
                    max_lon=cell_max_lon,
                    types=pass_type,
                )
                cached = get_places_for_nearby_search(existing_id) if existing_id else None
            else:
                existing_id = find_existing_text_search(
                    min_lat=cell_min_lat,
                    min_lon=cell_min_lon,
                    max_lat=cell_max_lat,
                    max_lon=cell_max_lon,
                    query=pass_query or "",
                )
                cached = get_places_for_text_search(existing_id) if existing_id else None

            if cached is not None:
                _take(cached)  # skip the live fetch for this rectangle
            else:
                _take(
                    _collect_rectangle_with_subdivision(
                        query=pass_query,
                        types=pass_type,
                        rect=(cell_min_lat, cell_min_lon, cell_max_lat, cell_max_lon),
                        hl=hl,
                        config_path=cfg_path,
                        depth_left=3,
                    )
                )
            progress.set_postfix_str(f"places={len(all_results)}")
            progress.update(1)
    progress.close()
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
        default=0.04,
        help=(
            "Grid step in degrees for both latitude and longitude (default: 0.04 ~ 4.4km)."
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
