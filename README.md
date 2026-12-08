# places_grid_search

Find every business of a given kind in an area with the Google Places API (New).

A single Places request returns at most 20 places, so one request cannot cover a
town. This package splits the area into a grid of cells, searches each cell, and
splits any cell that comes back full into four smaller ones until nothing is
cut off. Every cell searched is recorded in a SQLite search log, so repeating a
search, or widening it, only pays for the cells that have not been searched
before.

## Install

```bash
pip install "places-grid-search @ git+https://github.com/Jonny1987/places_grid_search"
```

Python 3.11 or newer. In a project's requirements, pin a commit so installs
are repeatable: add `@<commit>` to the end of that address.

## Configuration

The searches read a YAML file with the centre of the area and a Google Maps
Platform key that has the Places API (New) enabled. Copy `config.yaml.example`
to `config.yaml` and fill it in:

```yaml
latitude: 38.72
longitude: -9.14
google_maps_api_key: "your-key"
```

By default the file is `config.yaml` in the directory you run from; pass another
path with `--config` or `config_path=`.

The search log is `search_log.sqlite3` in the directory you run from. Set the
`DB_PATH` environment variable to keep it somewhere else.

## Use from Python

```python
from places_grid_search.google_maps_grid_search import collect_grid_results

places = collect_grid_results(
    query=None,
    types="plumber,electrician",   # or query="pizza in Lisbon", types=None
    radius=5000,                   # metres around the configured centre
    config_path="config.yaml",
)
```

Each result is a dict with the place id, name, address, types, website, phone,
rating, review count and Google Maps link.

With `types`, the grid is searched once per type (Nearby Search), and each
(cell, type) is cached on its own, so a later search for a subset or a superset
of those types reuses what is already there. With `query`, Text Search is used.

## Use from the command line

```bash
places-grid-search --types plumber,electrician --radius 5000
```

```bash
places-grid-search --query "pizza in Lisbon" --radius 3000
```

`places-nearby-search` and `places-text-search` run a single search without the
grid. All three print the results as JSON.

## Search log

`places_grid_search.utils` holds the SQLite search log: the `nearby_searches`
and `text_searches` tables (one row per cell searched), the `places` table, and
the tables linking them. A project that keeps its own tables in the same
database can call `ensure_search_log_tables(conn)` to create them.

## Tests

```bash
pip install -e . pytest
```

```bash
pytest
```
