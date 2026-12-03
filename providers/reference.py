"""Airline code -> name lookup, from Travelpayouts' free static data file.

The file is fetched at most once a month, and only on runs that have an alert
to send, then cached in state/airlines.json. If the fetch fails, the cached
copy (or the bare IATA code) is used instead.
"""
from __future__ import annotations

import json
import logging
import os

from . import ProviderError, get_json

URL = "https://api.travelpayouts.com/data/en/airlines.json"
log = logging.getLogger("flightbot")


def parse_airlines(rows) -> dict[str, str]:
    names = {}
    for r in rows or []:
        code = r.get("code") or r.get("iata")
        name = r.get("name") or (r.get("name_translations") or {}).get("en")
        if code and name:
            names[code] = name
    return names


def load_airline_names(state_dir: str, month: str, write: bool = True) -> dict[str, str]:
    path = os.path.join(state_dir, "airlines.json")
    cached = {}
    try:
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    if cached.get("fetched") == month and cached.get("names"):
        return cached["names"]
    try:
        names = parse_airlines(get_json(URL, {}))
    except ProviderError as e:
        log.warning("airline names fetch failed (%s); using cached/codes", e)
        return cached.get("names", {})
    if names and write:
        os.makedirs(state_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"fetched": month, "names": names}, f, sort_keys=True)
    return names or cached.get("names", {})


def airline_label(code: str, names: dict[str, str]) -> str:
    if not code:
        return "unknown airline"
    name = names.get(code)
    return f"{name} ({code})" if name else code
