"""Diagnostic: how many fares does Travelpayouts return for a few routes under different settings?

Run from the 'Probe data coverage' workflow (manual only). Read-only, ~30 API calls.
Prints counts only (no prices needed) to find why coverage is thin.
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers import ProviderError, get_json  # noqa: E402
from providers.travelpayouts import URL  # noqa: E402

TOKEN = os.environ["TRAVELPAYOUTS_TOKEN"]
DESTS = ["TYO", "SEL", "SHA", "ALA", "TAS", "CMN", "SIN", ""]   # "" = anywhere
MONTHS = ["2027-04", "2027-05"]


def call(params):
    try:
        d = get_json(URL, params, headers={"X-Access-Token": TOKEN})
        return d.get("data") or []
    except ProviderError as e:
        return f"ERR {e}"


def nights(r):
    try:
        return (date.fromisoformat(r["return_at"][:10]) - date.fromisoformat(r["departure_at"][:10])).days
    except Exception:
        return None


def summarize(rows):
    if isinstance(rows, str):
        return rows
    n = Counter(nights(r) for r in rows)
    in_range = sum(v for k, v in n.items() if k is not None and 5 <= k <= 8)
    dests = len({r.get("destination") for r in rows})
    return f"rows={len(rows):4d} dests={dests:3d} nights5-8={in_range:4d}"


LATEST = "https://api.travelpayouts.com/aviasales/v3/get_latest_prices"
print("== get_latest_prices (cache up to ~7 days), round trip")
for m in ["2027-04-01", "2027-05-01"]:
    for dest in DESTS:
        p = {"origin": "JKT", "currency": "idr", "period_type": "month", "beginning_of_period": m,
             "one_way": "false", "sorting": "price", "limit": 1000, "page": 1}
        if dest:
            p["destination"] = dest
        try:
            rows = get_json(LATEST, p, headers={"X-Access-Token": TOKEN}).get("data") or []
            rows = [{"departure_at": r.get("depart_date", ""), "return_at": r.get("return_date", ""),
                     "destination": r.get("destination")} for r in rows]
        except ProviderError as e:
            rows = f"ERR {e}"
        print(f"latest month={m[:7]} dest={dest or 'ANY':4s} {summarize(rows)}")

base = {"origin": "JKT", "sorting": "price", "limit": 1000, "currency": "idr", "direct": "false"}
if os.getenv("PROBE_ALL"):
    pass
else:
    sys.exit(0)
print("== round trip, by market (month 2027-04)")
for market in ["id", "us", "ru", None]:
    for dest in DESTS:
        p = {**base, "departure_at": "2027-04", "one_way": "false"}
        if market:
            p["market"] = market
        if dest:
            p["destination"] = dest
        print(f"market={market or '-':3s} dest={dest or 'ANY':4s} {summarize(call(p))}")

print("== one-way, market id, by month")
for m in MONTHS:
    for dest in ["TYO", "SEL", ""]:
        p = {**base, "departure_at": m, "one_way": "true", "market": "id"}
        if dest:
            p["destination"] = dest
        rows = call(p)
        print(f"month={m} dest={dest or 'ANY':4s} rows={len(rows) if not isinstance(rows, str) else rows}")
