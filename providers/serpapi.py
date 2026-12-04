"""SerpApi: Google Travel Explore (country-wide live prices) and Google Flights (optional confirm).

Free plan: 250 searches/month, no card. Every request here counts as one search,
and the bot's own cap (config providers.serpapi.monthly_call_cap) stops well below that.

Travel Explore: one search = "from Jakarta to anywhere in <country>, 1-week trip in
<month>". It returns each destination in that country with Google's current cheapest
round trip (price, dates, airline, stops).
"""
from __future__ import annotations

from datetime import date, timedelta

from . import Offer, ProviderError, get_json

URL = "https://serpapi.com/search.json"
NAME = "serpapi"
SOURCE = "google_explore"


def explore(departure_id: str, area_id: str, month: int, api_key: str, currency: str,
            travel_duration: int = 2, gl: str = "id", hl: str = "en") -> dict:
    """One Travel Explore search (1 SerpApi credit)."""
    params = {
        "engine": "google_travel_explore",
        "departure_id": departure_id,
        "arrival_area_id": area_id,
        "month": month,
        "travel_duration": travel_duration,   # 1 weekend, 2 one week, 3 two weeks
        "type": 1,                            # round trip
        "travel_mode": 1,                     # flights only
        "currency": currency.upper(),
        "gl": gl,
        "hl": hl,
        "api_key": api_key,
    }
    data = get_json(URL, params)
    if data.get("error"):
        raise ProviderError(f"serpapi: {data['error']}")
    return data


def parse_explore(data: dict, origin: str, airport_city: dict, currency: str,
                  trip_length_days=None, default_nights: int = 7) -> list[Offer]:
    """Turn Travel Explore destinations into Offers keyed by city code (NRT -> TYO)."""
    lo, hi = (trip_length_days or [0, 365])[:2]
    offers = []
    for d in data.get("destinations") or []:
        price = d.get("flight_price")
        airport = ((d.get("destination_airport") or {}).get("code") or "").upper()
        start = (d.get("start_date") or "")[:10]
        if not isinstance(price, (int, float)) or not airport or not start:
            continue
        end = (d.get("end_date") or "")[:10]
        if not end:  # not always returned; Explore's "1 week" trips are 7 nights
            end = (date.fromisoformat(start) + timedelta(days=default_nights)).isoformat()
        nights = (date.fromisoformat(end) - date.fromisoformat(start)).days
        if not lo <= nights <= hi:
            continue
        city = airport_city.get(airport, airport)
        offers.append(
            Offer(
                route=f"{origin}-{city}",
                origin=origin,
                destination=city,
                depart_date=start,
                return_date=end,
                price=float(price),
                currency=currency.upper(),
                source=SOURCE,
                link=d.get("link") or "",
                extra={
                    "airline": (d.get("airline_code") or "").upper(),
                    "airline_name": d.get("airline") or "",
                    "transfers": d.get("number_of_stops"),
                    "destination_airport": airport,
                    "place_name": d.get("name") or "",
                },
            )
        )
    return offers


def explore_targets(countries: dict[str, str], window_start: date, window_end: date,
                    min_days: int = 7) -> list[tuple[str, str, int, int]]:
    """(country, area_id, year, month) for every country x calendar month with >= min_days of window."""
    months, d = [], date(window_start.year, window_start.month, 1)
    while d <= window_end:
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        days = (min(nxt - timedelta(days=1), window_end) - max(d, window_start)).days + 1
        if days >= min_days:
            months.append((d.year, d.month))
        d = nxt
    return [(c, area, y, m) for (y, m) in months for c, area in countries.items()]


def pick_batch(targets: list, cursor: int, n: int) -> tuple[list, int]:
    """Round-robin: the next n targets after `cursor`, and the new cursor."""
    if not targets or n <= 0:
        return [], cursor
    n = min(n, len(targets))
    start = cursor % len(targets)
    batch = [targets[(start + i) % len(targets)] for i in range(n)]
    return batch, (start + n) % len(targets)


def is_free_error(err: Exception) -> bool:
    """SerpApi doesn't charge for searches that error out or come back empty."""
    s = str(err)
    return any(t in s for t in ("Empty results", "hasn't returned any results", "HTTP 4", "HTTP 5"))


def date_pairs(start: date, end: date, nights: int = 7, step_days: int = 4) -> list[tuple[str, str]]:
    """Departure every `step_days` from `start`, returning `nights` later, departure within [start, end]."""
    out, d = [], start
    while d <= end:
        out.append((d.isoformat(), (d + timedelta(days=nights)).isoformat()))
        d += timedelta(days=step_days)
    return out


def flights_search(departure_id: str, arrival_id: str, outbound: str, inbound: str, api_key: str,
                   currency: str, gl: str = "id", hl: str = "en") -> dict:
    """One Google Flights round-trip search for exact dates (1 SerpApi credit)."""
    data = get_json(URL, {
        "engine": "google_flights", "departure_id": departure_id, "arrival_id": arrival_id,
        "outbound_date": outbound, "return_date": inbound, "type": "1",
        "currency": currency.upper(), "gl": gl, "hl": hl, "api_key": api_key,
    })
    if data.get("error"):
        raise ProviderError(f"serpapi: {data['error']}")
    return data


def parse_flights(data: dict, origin: str, city: str, outbound: str, inbound: str, currency: str) -> list[Offer]:
    """Cheapest itinerary from a Google Flights result, with Google's typical price range."""
    options = [f for b in ("best_flights", "other_flights") for f in data.get(b) or []
               if isinstance(f.get("price"), (int, float))]
    if not options:
        return []
    best = min(options, key=lambda f: f["price"])
    legs = best.get("flights") or [{}]
    flight_no = (legs[0].get("flight_number") or "").split(" ")[0]
    insights = data.get("price_insights") or {}
    typical = insights.get("typical_price_range")
    return [Offer(
        route=f"{origin}-{city}", origin=origin, destination=city, depart_date=outbound, return_date=inbound,
        price=float(best["price"]), currency=currency.upper(), source="google_flights",
        extra={
            "airline": flight_no.upper() if 2 <= len(flight_no) <= 3 else "",
            "airline_name": legs[0].get("airline", ""),
            "transfers": max(len(legs) - 1, 0),
            "destination_airport": ((legs[-1].get("arrival_airport") or {}).get("id") or ""),
            "google_typical": typical if isinstance(typical, list) and len(typical) == 2 else None,
            "google_price_level": insights.get("price_level", ""),
        },
    )]


def confirm(offer: Offer, currency: str, api_key: str, hl: str = "en", gl: str = "us") -> float | None:
    """Google Flights: lowest live price for this offer's exact dates, or None."""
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
