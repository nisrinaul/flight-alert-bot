"""Reference data from Travelpayouts' free static files (no token, no quota).

- airlines.json: airline code -> name
- cities.json:   city code -> country code (to tell domestic from international)

Each file is fetched at most once a month and cached in state/. If a fetch
fails, the cached copy (or a small built-in fallback) is used instead.
"""
from __future__ import annotations

import json
import logging
import os

from . import ProviderError, get_json

AIRLINES_URL = "https://api.travelpayouts.com/data/en/airlines.json"
CITIES_URL = "https://api.travelpayouts.com/data/en/cities.json"
log = logging.getLogger("flightbot")

# Used only if cities.json can't be fetched: common Indonesian city codes.
FALLBACK_ID_CITIES = {
    "JKT", "CGK", "HLP", "DPS", "SUB", "KNO", "UPG", "JOG", "YIA", "SRG", "SOC", "BTH", "PKU", "PLM", "BPN",
    "BDJ", "PNK", "MDC", "LOP", "LBJ", "KOE", "DJJ", "AMQ", "BTJ", "PDG", "TKG", "DTB", "BDO", "MLG", "BWX",
    "TNJ", "DJB", "BKS", "PGK", "TRK", "SOQ", "TTE", "GTO", "PKY", "BMU", "KDI", "LUW", "TJQ", "FLZ", "SQG",
}


def parse_airlines(rows) -> dict[str, str]:
    names = {}
    for r in rows or []:
        code = r.get("code") or r.get("iata")
        name = r.get("name") or (r.get("name_translations") or {}).get("en")
        if code and name:
            names[code] = name
    return names


def parse_cities(rows) -> dict[str, dict]:
    """city code -> {"country": "ID", "name": "Denpasar"}."""
    out = {}
    for r in rows or []:
        code, country = r.get("code"), r.get("country_code")
        if not code or not country:
            continue
        name = r.get("name") or (r.get("name_translations") or {}).get("en") or code
        out[code] = {"country": country, "name": name}
    return out


def _cached_fetch(state_dir: str, filename: str, url: str, parser, month: str, write: bool) -> dict:
    path = os.path.join(state_dir, filename)
    cached = {}
    try:
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    if cached.get("fetched") == month and cached.get("data"):
        return cached["data"]
    try:
        data = parser(get_json(url, {}))
    except ProviderError as e:
        log.warning("%s fetch failed (%s); using cached copy", filename, e)
        return cached.get("data", {})
    if data and write:
        os.makedirs(state_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"fetched": month, "data": data}, f, sort_keys=True, separators=(",", ":"))
    return data or cached.get("data", {})


def load_airline_names(state_dir: str, month: str, write: bool = True) -> dict[str, str]:
    return _cached_fetch(state_dir, "airlines.json", AIRLINES_URL, parse_airlines, month, write)


def load_cities(state_dir: str, month: str, write: bool = True) -> dict[str, dict]:
    """city code -> {"country", "name"}; falls back to known Indonesian codes if unavailable."""
    data = _cached_fetch(state_dir, "cities_v2.json", CITIES_URL, parse_cities, month, write)
    return data or {c: {"country": "ID", "name": c} for c in FALLBACK_ID_CITIES}


AIRPORTS_URL = "https://api.travelpayouts.com/data/en/airports.json"


def parse_airports(rows) -> dict[str, str]:
    """airport code -> city code (NRT -> TYO), so Google results line up with Travelpayouts routes."""
    return {r["code"]: r["city_code"] for r in rows or [] if r.get("code") and r.get("city_code")}


def load_airport_cities(state_dir: str, month: str, write: bool = True) -> dict[str, str]:
    return _cached_fetch(state_dir, "airports.json", AIRPORTS_URL, parse_airports, month, write)


def city_countries(cities: dict[str, dict]) -> dict[str, str]:
    return {code: c["country"] for code, c in cities.items()}


def place_label(code: str, cities: dict[str, dict]) -> str:
    """'Denpasar (DPS)', or just the code if unknown."""
    name = (cities.get(code) or {}).get("name")
    return f"{name} ({code})" if name and name != code else code


def airline_label(code: str, names: dict[str, str], fallback_name: str = "") -> str:
    if not code:
        return fallback_name or "unknown airline"
    name = names.get(code) or fallback_name
    return f"{name} ({code})" if name else code
