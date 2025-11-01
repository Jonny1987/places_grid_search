from decimal import Decimal
import math

from google_place_review_finder.google_maps_grid_search import (
    compute_bounding_box,
    generate_grid_cell_rectangles,
    subdivide_rectangle,
)


# --- compute_bounding_box ---


def test_compute_bounding_box_snaps_to_step_at_equator():
    min_lat, max_lat, min_lon, max_lon = compute_bounding_box(
        0.00211, 0.00211, 1000, step_deg=0.002
    )
    assert math.isclose(min_lat, -0.008, abs_tol=1e-12)
    assert math.isclose(max_lat, 0.012, abs_tol=1e-12)
    assert math.isclose(min_lon, -0.008, abs_tol=1e-12)
    assert math.isclose(max_lon, 0.012, abs_tol=1e-12)


def test_compute_bounding_box_invalid_step_defaults_to_0_002():
    a = compute_bounding_box(0.0, 0.0, 1000, step_deg=0.0)
    b = compute_bounding_box(0.0, 0.0, 1000, step_deg=0.002)
    assert all(math.isclose(x, y, abs_tol=1e-12) for x, y in zip(a, b))


# --- generate_grid_cell_rectangles ---


def test_generate_grid_cell_rectangles_2x2():
    rects = generate_grid_cell_rectangles(
        min_lat=-0.008, max_lat=0.012, min_lon=-0.008, max_lon=0.012, step_deg=0.01
    )
    expected = [
        (
            Decimal(str(-0.008)),
            Decimal(str(-0.008)),
            Decimal(str(0.002)),
            Decimal(str(0.002)),
        ),
        (
            Decimal(str(-0.008)),
            Decimal(str(0.002)),
            Decimal(str(0.002)),
            Decimal(str(0.012)),
        ),
        (
            Decimal(str(0.002)),
            Decimal(str(-0.008)),
            Decimal(str(0.012)),
            Decimal(str(0.002)),
        ),
        (
            Decimal(str(0.002)),
            Decimal(str(0.002)),
            Decimal(str(0.012)),
            Decimal(str(0.012)),
        ),
    ]
    assert rects == expected


def test_generate_grid_cell_rectangles_invalid_step_returns_empty():
    rects = generate_grid_cell_rectangles(0.0, 0.01, 0.0, 0.01, step_deg=0.0)
    assert rects == []


def test_generate_grid_cell_rectangles_trims_last_cells():
    rects = generate_grid_cell_rectangles(
        min_lat=0.0, max_lat=0.015, min_lon=0.0, max_lon=0.025, step_deg=0.01
    )
    expected = [
        (Decimal(str(0.0)), Decimal(str(0.0)), Decimal(str(0.01)), Decimal(str(0.01))),
        (Decimal(str(0.0)), Decimal(str(0.01)), Decimal(str(0.01)), Decimal(str(0.02))),
        (
            Decimal(str(0.0)),
            Decimal(str(0.02)),
            Decimal(str(0.01)),
            Decimal(str(0.025)),
        ),
        (
            Decimal(str(0.01)),
            Decimal(str(0.0)),
            Decimal(str(0.015)),
            Decimal(str(0.01)),
        ),
        (
            Decimal(str(0.01)),
            Decimal(str(0.01)),
            Decimal(str(0.015)),
            Decimal(str(0.02)),
        ),
        (
            Decimal(str(0.01)),
            Decimal(str(0.02)),
            Decimal(str(0.015)),
            Decimal(str(0.025)),
        ),
    ]
    assert rects == expected


# --- subdivide_rectangle ---


def test_subdivide_rectangle_quadrants_in_order():
    rects = subdivide_rectangle(min_lat=0.0, max_lat=2.0, min_lon=0.0, max_lon=2.0)
    expected = [
        (Decimal(str(0.0)), Decimal(str(0.0)), Decimal(str(1.0)), Decimal(str(1.0))),
        (Decimal(str(0.0)), Decimal(str(1.0)), Decimal(str(1.0)), Decimal(str(2.0))),
        (Decimal(str(1.0)), Decimal(str(0.0)), Decimal(str(2.0)), Decimal(str(1.0))),
        (Decimal(str(1.0)), Decimal(str(1.0)), Decimal(str(2.0)), Decimal(str(2.0))),
    ]
    assert rects == expected
