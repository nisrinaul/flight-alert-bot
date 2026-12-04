"""Diagnostic for SerpApi Google Flights / Travel Explore: try parameter variants.

Manual only (Probe data coverage workflow, mode=explore). Each successful search uses
1 SerpApi credit; empty/errored searches are not counted by SerpApi.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers import ProviderError, get_json  # noqa: E402

KEY = os.environ["SERPAPI_KEY"]
FLIGHTS = [
    ("GF CGK->ICN Apr 4-11 2027", {"departure_id": "CGK", "arrival_id": "ICN",
                                    "outbound_date": "2027-04-04", "return_date": "2027-04-11"}),
    ("GF CGK,HLP->ICN,GMP Feb 4-11 2027", {"departure_id": "CGK,HLP", "arrival_id": "ICN,GMP",
                                            "outbound_date": "2027-02-04", "return_date": "2027-02-11"}),
    ("GF CGK->ICN Apr 4-11, no gl", {"departure_id": "CGK", "arrival_id": "ICN", "gl": None,
                                     "outbound_date": "2027-04-04", "return_date": "2027-04-11"}),
]
EXPLORE = [
    ("EX CGK->Uzbekistan month 5", {"departure_id": "CGK", "arrival_area_id": "/m/07t_x", "month": 5}),
    ("EX CGK->Uzbekistan month 0 (any)", {"departure_id": "CGK", "arrival_area_id": "/m/07t_x", "month": 0}),
]


def run(label, engine, extra):
    p = {"engine": engine, "currency": "IDR", "gl": "id", "hl": "en", "api_key": KEY, "type": 1}
    if engine == "google_travel_explore":
        p.update({"travel_duration": 2, "travel_mode": 1})
    p.update(extra)
    p = {k: v for k, v in p.items() if v is not None}
    try:
        d = get_json("https://serpapi.com/search.json", p)
    except ProviderError as e:
        print(f"{label}: ERROR {e}")
        return
    if engine == "google_flights":
        opts = (d.get("best_flights") or []) + (d.get("other_flights") or [])
        cheapest = min((o.get("price") for o in opts if o.get("price")), default=None)
        print(f"{label}: {len(opts)} itineraries, cheapest={cheapest} typical="
              f"{(d.get('price_insights') or {}).get('typical_price_range')} {d.get('error', '')}")
    else:
        dests = d.get("destinations") or []
        print(f"{label}: {len(dests)} destinations "
              + ", ".join(f"{x.get('name')}={x.get('flight_price')}@{x.get('start_date')}" for x in dests[:5])
              + f" {d.get('error', '')}")


for label, extra in FLIGHTS:
    run(label, "google_flights", extra)
for label, extra in EXPLORE:
    run(label, "google_travel_explore", extra)
