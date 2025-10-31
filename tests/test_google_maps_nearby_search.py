import math

from google_place_review_finder.google_maps_nearby_search import circle_from_rectangle
from google_place_review_finder.utils import (
    meters_per_degree_lat,
    meters_per_degree_lon_at_lat,
)


# --- circle_from_rectangle ---


def test_circle_from_rectangle_center_and_radius_equator_square():
    circle = circle_from_rectangle(-1.0, -1.0, 1.0, 1.0)
    assert math.isclose(circle["center"]["latitude"], 0.0, abs_tol=1e-12)
    assert math.isclose(circle["center"]["longitude"], 0.0, abs_tol=1e-12)

    lat_m = meters_per_degree_lat()
    lon_m = meters_per_degree_lon_at_lat(0.0)
    expected_radius = math.ceil(math.hypot(1.0 * lat_m, 1.0 * lon_m))
    assert circle["radius"] == expected_radius


def test_circle_from_rectangle_center_and_radius_general_case():
    min_lat, max_lat = 10.0, 10.01
    min_lon, max_lon = 20.0, 20.01
    circle = circle_from_rectangle(min_lat, min_lon, max_lat, max_lon)

    center_lat = (min_lat + max_lat) / 2.0
    center_lon = (min_lon + max_lon) / 2.0
    assert math.isclose(circle["center"]["latitude"], center_lat, abs_tol=1e-12)
    assert math.isclose(circle["center"]["longitude"], center_lon, abs_tol=1e-12)

    lat_m = meters_per_degree_lat()
    lon_m = meters_per_degree_lon_at_lat(center_lat)
    dlat_deg = max_lat - center_lat
    dlon_deg = max_lon - center_lon
    expected_radius = math.ceil(math.hypot(dlat_deg * lat_m, dlon_deg * lon_m))
    assert circle["radius"] == expected_radius
