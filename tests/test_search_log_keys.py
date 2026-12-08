"""Search-log lookups match by a canonical coordinate key and bound parameters.
Run: python3 tests/test_search_log_keys.py"""
import os, sys, sqlite3, tempfile
from decimal import Decimal
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import places_grid_search.utils as utils

db = os.path.join(tempfile.mkdtemp(), "log.sqlite3")
utils.default_db_path = lambda: db

# Canonical key: Decimal, float, float-with-noise and short string all agree.
assert utils.coord_key(Decimal("-32.92")) == "-32.920000"
assert utils.coord_key(-32.92) == "-32.920000"
assert utils.coord_key(-32.920000000000002) == "-32.920000"
assert utils.coord_key("151.7") == "151.700000"

# A cell logged with noisy floats is found by a Decimal lookup, and vice versa.
sid = utils.log_nearby_search(min_lat=-32.920000000000002, min_lon=151.72, max_lat=-32.88, max_lon=151.76, types="plumber")
assert utils.find_existing_nearby_search(min_lat=Decimal("-32.92"), min_lon=Decimal("151.72"), max_lat=Decimal("-32.88"), max_lon=Decimal("151.76"), types="plumber") == sid
assert utils.find_existing_nearby_search(min_lat=Decimal("-32.92"), min_lon=Decimal("151.72"), max_lat=Decimal("-32.88"), max_lon=Decimal("151.76"), types="electrician") is None
with sqlite3.connect(db) as c:
    stored = c.execute("SELECT min_lat, max_lon FROM nearby_searches WHERE id = ?", (sid,)).fetchone()
assert stored == ("-32.920000", "151.760000"), stored

# Query text is data: a double quote, and a word that is also a column name, both work.
for q in ('glazier "glass" repair', "query", "types; DROP TABLE text_searches"):
    tid = utils.log_text_search(min_lat=Decimal("-32.92"), min_lon=Decimal("151.72"), max_lat=Decimal("-32.88"), max_lon=Decimal("151.76"), query=q)
    assert utils.find_existing_text_search(min_lat=Decimal("-32.92"), min_lon=Decimal("151.72"), max_lat=Decimal("-32.88"), max_lon=Decimal("151.76"), query=q) == tid
assert utils.find_existing_text_search(min_lat=Decimal("-32.92"), min_lon=Decimal("151.72"), max_lat=Decimal("-32.88"), max_lon=Decimal("151.76"), query="builder") is None

# The lookups are index seeks.
with sqlite3.connect(db) as c:
    plan = " ".join(r[3] for r in c.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM nearby_searches WHERE min_lat=? AND min_lon=? AND max_lat=? AND max_lon=? AND types=?",
        ("a", "b", "c", "d", "e")))
assert "idx_nearby_searches_cell" in plan, plan
print("ALL SEARCH-LOG KEY CHECKS PASSED")
