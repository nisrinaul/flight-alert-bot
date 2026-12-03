"""Destination filters and regions for 'anywhere' searches.

Regions are fixed lists of ISO country codes. Use them in config.yaml to keep
only some parts of the world (include_regions), to drop countries or cities,
and to set a per-region price cap that triggers an alert.
"""
from __future__ import annotations

import logging

log = logging.getLogger("flightbot")

REGIONS: dict[str, set[str]] = {
    "southeast_asia": {"ID", "SG", "MY", "TH", "VN", "PH", "KH", "LA", "MM", "BN", "TL"},
    "east_asia": {"JP", "KR", "CN", "HK", "MO", "TW", "MN"},
    "south_asia": {"IN", "LK", "NP", "BD", "MV", "PK", "BT"},
    "oceania": {"AU", "NZ", "FJ", "PG", "NC", "PF", "VU", "WS", "TO"},
    "middle_east": {"AE", "QA", "SA", "OM", "BH", "KW", "JO", "TR", "IL", "IR", "IQ", "LB"},
    "europe": {"GB", "FR", "DE", "NL", "IT", "ES", "PT", "CH", "AT", "BE", "IE", "DK", "SE", "NO", "FI", "PL",
               "CZ", "HU", "GR", "HR", "RO", "BG", "IS", "LU", "SK", "SI", "EE", "LV", "LT", "RS", "MT", "CY",
               "UA", "AL", "ME", "BA", "MK", "GE", "AM", "AZ"},
    "americas": {"US", "CA", "MX", "BR", "AR", "CL", "PE", "CO", "EC", "UY", "CR", "PA", "CU", "DO", "JM"},
    "africa": {"EG", "MA", "ZA", "KE", "TZ", "ET", "MU", "SC", "NG", "GH", "TN", "RW", "UG", "MG", "NA"},
}


def region_of(country: str) -> str:
    for name, codes in REGIONS.items():
        if country in codes:
            return name
    return "other"


def annotate(offers, cities: dict[str, dict]) -> None:
    """Add extra['country'] and extra['region'] for each offer's destination."""
    for o in offers:
        country = (cities.get(o.destination) or cities.get(o.extra.get("destination_airport", "")) or {}).get("country", "")
        o.extra["country"] = country
        o.extra["region"] = region_of(country) if country else "unknown"


def filter_offers(offers, dcfg: dict):
    """Apply include/exclude rules. Offers must be annotated first. Unknown countries are kept
    unless an include list is set (we can't tell where they are)."""
    regions = [r.lower() for r in dcfg.get("include_regions") or []]
    for r in regions:
        if r not in REGIONS:
            log.warning("unknown region %r in config (known: %s)", r, ", ".join(REGIONS))
    inc_c = {c.upper() for c in dcfg.get("include_countries") or []}
    exc_c = {c.upper() for c in dcfg.get("exclude_countries") or []}
    exc_city = {c.upper() for c in dcfg.get("exclude_cities") or []}
    allowed = set().union(*(REGIONS.get(r, set()) for r in regions)) | inc_c

    kept = []
    for o in offers:
        country = o.extra.get("country", "")
        if o.destination.upper() in exc_city or (country and country in exc_c):
            continue
        if allowed and country not in allowed:
            continue
        kept.append(o)
    if len(kept) != len(offers):
        log.info("destination filters kept %d of %d fares", len(kept), len(offers))
    return kept
