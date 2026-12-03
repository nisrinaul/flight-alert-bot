"""Split fares into two groups by likely checked-baggage inclusion.

The price data has no baggage field, so this is a rule of thumb by airline:
- "nobag": a low-cost carrier (LCC) on an international route, where the base
  fare usually excludes checked baggage.
- "bag":   everything else: full-service airlines, plus LCCs on domestic
  routes within the home country (in Indonesia, LCC domestic fares usually
  include a checked bag).

Each group is tracked as a separate route (its own usual price, its own
dedupe), so cheap no-bag fares never mask deals on bag-included fares.
"""
from __future__ import annotations

NOBAG, BAG = "nobag", "bag"
NOBAG_SUFFIX = " (LCC)"

GROUP_TITLES = {
    BAG: "🧳 Checked bag usually included",
    NOBAG: "🎒 Low-cost, checked bag usually NOT included",
}


def classify(offers, lcc_codes, city_country: dict, home_country: str = "ID", domestic_lcc_includes_bag: bool = True):
    """Tag each offer with extra['group'], extra['lcc'], extra['domestic'] and set its route key."""
    lcc = {c.upper() for c in lcc_codes or []}
    for o in offers:
        is_lcc = (o.extra.get("airline") or "").upper() in lcc
        o_country = city_country.get(o.origin) or city_country.get(o.extra.get("origin_airport", ""))
        d_country = city_country.get(o.destination) or city_country.get(o.extra.get("destination_airport", ""))
        domestic = bool(o_country) and o_country == d_country == home_country
        group = NOBAG if is_lcc and not (domestic and domestic_lcc_includes_bag) else BAG
        o.extra.update({"group": group, "lcc": is_lcc, "domestic": domestic})
        o.route = f"{o.origin}-{o.destination}" + (NOBAG_SUFFIX if group == NOBAG else "")
    return offers


def bag_fee_estimate(o, bcfg: dict) -> float | None:
    """Estimated round-trip checked-bag fee for a no-bag LCC fare (config values; None if not set)."""
    if o.extra.get("group") != NOBAG:
        return None
    by_airline = {k.upper(): v for k, v in (bcfg.get("bag_fee_by_airline") or {}).items()}
    fee = by_airline.get((o.extra.get("airline") or "").upper(), bcfg.get("bag_fee_estimate"))
    if fee is not None and not o.return_date:
        fee = fee / 2  # estimates are per round trip
    return fee


def annotate_bag_fees(offers, bcfg: dict) -> None:
    for o in offers:
        fee = bag_fee_estimate(o, bcfg)
        if fee:
            o.extra["bag_fee"] = fee


def bag_note(o) -> str:
    if o.extra.get("group") == NOBAG:
        fee = o.extra.get("bag_fee")
        if fee:
            return (f"LCC: checked bag usually extra. With bag ≈ {o.price + fee:,.0f} {o.currency} "
                    f"(est. +{fee:,.0f})")
        return "LCC: checked bag usually extra, add bag fee to compare"
    if o.extra.get("lcc") and o.extra.get("domestic"):
        return "LCC, domestic Indonesia: checked bag usually included"
    return "Checked bag usually included"
