"""Travelpayouts (Aviasales) Data API: cached cheapest fares. Free with an affiliate token.

Endpoint: GET https://api.travelpayouts.com/aviasales/v3/prices_for_dates
Data is fares found by Aviasales users in roughly the last 48 hours, so it is a
cache, not a live quote. One call covers a whole departure month.
"""
from __future__ import annotations

from datetime import date

from . import Offer, get_json

URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
NAME = "travelpayouts"


def months_in_window(start: date, end: date) -> list[str]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def fetch_month(route: dict, month: str, currency: str, market: str, token: str) -> list[Offer]:
    """One API call: every cached fare departing in `month` for this route."""
    one_way = route.get("trip", "round_trip") == "one_way"
    params = {
        "origin": route["origin"],
        "destination": route["destination"],
        "departure_at": month,
        "one_way": "true" if one_way else "false",
        "direct": "true" if route.get("direct_only") else "false",
        "sorting": "price",
        "currency": currency,
        "market": market,
        "limit": 1000,
        "page": 1,
    }
    # Token goes in a header so it never shows up in logged URLs.
    data = get_json(URL, params, headers={"X-Access-Token": token})
    if not data.get("success", True):
        from . import ProviderError

        raise ProviderError(f"travelpayouts error: {data.get('error')}")
    return parse(data, route, currency)


def parse(data: dict, route: dict, currency: str) -> list[Offer]:
    rname = f"{route['origin']}-{route['destination']}"
    one_way = route.get("trip", "round_trip") == "one_way"
    lo, hi = (route.get("trip_length_days") or [0, 365])[:2]
    offers = []
    for row in data.get("data") or []:
        dep = (row.get("departure_at") or "")[:10]
        ret = "" if one_way else (row.get("return_at") or "")[:10]
        price = row.get("price")
        if not dep or price is None:
            continue
        if not one_way:
            if not ret:
                continue
            nights = (date.fromisoformat(ret) - date.fromisoformat(dep)).days
            if not lo <= nights <= hi:
                continue
        link = row.get("link") or ""
        if link and not link.startswith("http"):
            link = "https://www.aviasales.com" + link
        offers.append(
            Offer(
                route=rname,
                origin=route["origin"],
                destination=route["destination"],
                depart_date=dep,
                return_date=ret,
                price=float(price),
                currency=(data.get("currency") or currency).upper(),
                source=NAME,
                link=link,
                extra={"airline": row.get("airline", ""), "transfers": row.get("transfers")},
            )
        )
    return offers
