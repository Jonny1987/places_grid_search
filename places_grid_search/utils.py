#!/usr/bin/env python3
"""
Shared utilities for SerpApi requests.
"""

from typing import Any, Dict, Optional

import requests
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse


# Replace with your actual SerpApi key
API_KEY = "REMOVED_SERPAPI_KEY"


SERPAPI_ENDPOINT = "https://serpapi.com/search.json"


def fetch_page(
    params: Optional[Dict[str, Any]] = None, next_url: Optional[str] = None
) -> Dict[str, Any]:
    if next_url:
        parsed = urlparse(next_url)
        q = dict(parse_qsl(parsed.query, keep_blank_values=True))
        q["api_key"] = API_KEY
        next_with_key = urlunparse(parsed._replace(query=urlencode(q, doseq=True)))
        response = requests.get(next_with_key, timeout=30)
    else:
        response = requests.get(SERPAPI_ENDPOINT, params=params, timeout=30)
    response.raise_for_status()
    data: Dict[str, Any] = response.json()
    if "error" in data:
        # SerpApi errors are returned as JSON with an 'error' key
        raise RuntimeError(str(data["error"]))
    return data
