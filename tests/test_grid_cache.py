"""Stubbed-API regression test of the grid cache: subdivided cells replay completely,
and an interrupted cell is redone next time. Run: python3 tests/test_grid_cache.py"""
import os, sys, sqlite3, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import places_grid_search.utils as utils
import places_grid_search.google_maps_grid_search as gms

def fresh_db():
    d = tempfile.mkdtemp(); db = os.path.join(d, "log.sqlite3")
    utils.default_db_path = lambda: db
    return db

gms.read_config = lambda path: (-32.90, 151.75)   # centre of one 0.04° lattice cell
calls = []
crash_on_call = None
def place(i): return {"place_id": f"p{i}", "name": f"Biz {i}", "types": ["plumber"]}
def fake_nearby(*, types, min_latitude, min_longitude, max_latitude, max_longitude, hl, config_path):
    calls.append((float(min_latitude), float(min_longitude), float(max_latitude), float(max_longitude)))
    if crash_on_call is not None and len(calls) == crash_on_call:
        raise RuntimeError("simulated network failure")
    if float(max_longitude) - float(min_longitude) > 0.03:       # top-level cell: full page
        return [place(i) for i in range(20)]
    q = (1 if float(min_latitude) >= -32.90 else 0) * 2 + (1 if float(min_longitude) >= 151.74 else 0)
    return [place(19)] + [place(100 + q * 10 + j) for j in range(4)]   # quarter: 4 new + 1 overlap
gms.nearby_collect = fake_nearby
def run():
    return gms.collect_grid_results(query=None, types="plumber", radius=100, config_path="unused", cell_step_degrees=0.04)
def top_level_rows(db):
    with sqlite3.connect(db) as c:
        return [r for r in c.execute("SELECT min_lon, max_lon FROM nearby_searches") if float(r[1]) - float(r[0]) > 0.03]
def all_rows(db):
    with sqlite3.connect(db) as c:
        return c.execute("SELECT COUNT(*) FROM nearby_searches").fetchone()[0]

# --- run 1: live, subdivides once ---
db = fresh_db(); calls.clear()
r1 = run()
ids1 = {p["place_id"] for p in r1}
assert len(calls) == 5, calls                      # parent + 4 quarters
assert len(ids1) == 36, len(ids1)                  # 20 parent + 4x4 new (p19 overlaps)
assert len(top_level_rows(db)) == 1 and all_rows(db) == 5
# --- run 2: cache only ---
calls.clear()
r2 = run()
assert len(calls) == 0, "second run must make no API calls"
assert {p["place_id"] for p in r2} == ids1, "replay must return the full subtree"
print("replay: 0 API calls, 36/36 places returned from the cell's row")

# --- interrupted run: die on the 3rd call (inside the quarters) ---
db = fresh_db(); calls.clear(); crash_on_call = 3
try:
    run(); raise AssertionError("expected the simulated failure to propagate")
except RuntimeError:
    pass
assert len(top_level_rows(db)) == 0, "a crashed cell must not have a top-level row"
assert all_rows(db) == 1, "only the one completed quarter is logged"
# --- next run redoes the cell ---
crash_on_call = None; calls.clear()
r3 = run()
assert len(calls) == 5 and {p["place_id"] for p in r3} == ids1
assert len(top_level_rows(db)) == 1
print("interrupted cell: no row written, redone in full on the next run")
print("ALL GRID CACHE CHECKS PASSED")
