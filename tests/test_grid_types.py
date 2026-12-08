"""A multi-type Nearby request runs one grid pass per type, each with its own
(cell, type) cache row. Run: python3 tests/test_grid_types.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import places_grid_search.utils as utils
import places_grid_search.google_maps_grid_search as gms

db = os.path.join(tempfile.mkdtemp(), "log.sqlite3")
utils.default_db_path = lambda: db
gms.read_config = lambda path: (-32.90, 151.75)   # one 0.04° lattice cell

calls = []
def fake_nearby(*, types, min_latitude, min_longitude, max_latitude, max_longitude, hl, config_path):
    assert "," not in types and types == types.strip().lower(), f"multi-type or un-normalised call: {types!r}"
    calls.append(types)
    return [{"place_id": f"{types}-{i}", "name": f"{types} {i}", "types": [types]} for i in range(5)]
gms.nearby_collect = fake_nearby
def run(types):
    return gms.collect_grid_results(query=None, types=types, radius=100, config_path="unused", cell_step_degrees=0.04)
ids = lambda r: {p["place_id"] for p in r}

assert gms.normalise_types("Plumber, electrician,plumber") == ["plumber", "electrician"]

r1 = run("plumber,electrician")
assert calls == ["plumber", "electrician"], calls           # one live call per type
assert len(ids(r1)) == 10

calls.clear(); r2 = run("electrician")
assert calls == [], "a subset of searched types must make no API calls"
assert ids(r2) == {f"electrician-{i}" for i in range(5)}

calls.clear(); r3 = run("electrician, Roofer")
assert calls == ["roofer"], calls                           # only the missing type is fetched
assert ids(r3) == {f"electrician-{i}" for i in range(5)} | {f"roofer-{i}" for i in range(5)}

calls.clear(); r4 = run("ROOFER,plumber,electrician")
assert calls == [] and len(ids(r4)) == 15                   # superset, all cached, de-duplicated
print("ALL GRID TYPE-SPLIT CHECKS PASSED")
