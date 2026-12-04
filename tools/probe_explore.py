"""Diagnostic for Google Travel Explore: try a few parameter variants for one country.

Manual only (Probe data coverage workflow, mode=explore). Each successful search uses
1 SerpApi credit; empty/errored searches are not counted by SerpApi.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers import ProviderError, get_json  # noqa: E402

KEY = os.environ["SERPAPI_KEY"]
VARIANTS = [
    ("KR area, CGK only, month 4", {"departure_id": "CGK", "arrival_area_id": "/m/06qd3", "month": 4}),
    ("KR area, CGK,HLP, month 5", {"departure_id": "CGK,HLP", "arrival_area_id": "/m/06qd3", "month": 5}),
    ("Seoul city (/m/0hsqf), CGK, month 4", {"departure_id": "CGK", "arrival_id": "/m/0hsqf", "month": 4}),
    ("ICN airport, CGK, month 4", {"departure_id": "CGK", "arrival_id": "ICN", "month": 4}),
]

for label, extra in VARIANTS:
    p = {"engine": "google_travel_explore", "travel_duration": 2, "type": 1, "travel_mode": 1,
         "currency": "IDR", "gl": "id", "hl": "en", "api_key": KEY, **extra}
    try:
        d = get_json("https://serpapi.com/search.json", p)
        dests = d.get("destinations") or []
        err = d.get("error", "")
        summary = ", ".join(f"{x.get('name')}={x.get('flight_price')}" for x in dests[:6])
        print(f"{label}: {len(dests)} destinations {summary} {err}")
    except ProviderError as e:
        print(f"{label}: ERROR {e}")
