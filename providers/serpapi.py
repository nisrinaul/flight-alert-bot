"""SerpApi Google Flights: optional live confirmation. OFF by default.

Only used to double-check the top 1-3 candidate deals per run, inside a hard
monthly cap set below the free plan's quota.
"""
from __future__ import annotations

from . import Offer, get_json

URL = "https://serpapi.com/search.json"
NAME = "serpapi"


def confirm(offer: Offer, currency: str, api_key: str, hl: str = "en", gl: str = "us") -> float | None:
    """Return the lowest live price Google Flights shows for this offer's dates, or None."""
    params = {
        "engine": "google_flights",
        # Prefer the exact airports (CGK) over city codes (JKT), which Google may not accept.
        "departure_id": offer.extra.get("origin_airport") or offer.origin,
        "arrival_id": offer.extra.get("destination_airport") or offer.destination,
        "outbound_date": offer.depart_date,
        "type": "1" if offer.return_date else "2",  # 1 = round trip, 2 = one way
        "currency": currency.upper(),
        "hl": hl,
        "gl": gl,
        "api_key": api_key,
    }
    if offer.return_date:
        params["return_date"] = offer.return_date
    data = get_json(URL, params)
    return lowest_price(data)


def lowest_price(data: dict) -> float | None:
    prices = [
        f.get("price")
        for bucket in ("best_flights", "other_flights")
        for f in data.get(bucket) or []
        if isinstance(f.get("price"), (int, float))
    ]
    insight = (data.get("price_insights") or {}).get("lowest_price")
    if isinstance(insight, (int, float)):
        prices.append(insight)
    return float(min(prices)) if prices else None
