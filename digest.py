"""Weekly digest: cheapest destinations per baggage group, biggest discounts, and a chart."""
from __future__ import annotations

import html
from datetime import datetime

import rules
from baggage import BAG, GROUP_TITLES, NOBAG
from providers.reference import airline_label, place_label

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def is_due(dcfg: dict, alert_state: dict, now: datetime) -> bool:
    """True on the first run on the configured weekday each ISO week."""
    if not dcfg.get("enabled", True):
        return False
    weekday = WEEKDAYS.index(str(dcfg.get("weekday", "sunday")).lower())
    week = now.strftime("%G-W%V")
    return now.weekday() == weekday and alert_state.get("last_digest") != week


def mark_sent(alert_state: dict, now: datetime) -> None:
    alert_state["last_digest"] = now.strftime("%G-W%V")


def _usual(history, route, now, acfg):
    s = rules.route_stats(history, route, now, acfg.get("usual_window_days", 60))
    enough = s["points"] >= acfg["min_history_points"] and s["span_days"] >= acfg["min_history_days"]
    return s["usual"] if enough else None


def build(route_best: dict, history: list[dict], now: datetime, cities: dict, airlines: dict,
          acfg: dict, top_n: int = 10) -> tuple[str, list[str]]:
    """Return (message HTML, routes to chart)."""
    rows = []
    for route, o in route_best.items():
        usual = _usual(history, route, now, acfg)
        vs = 100 * (o.price / usual - 1) if usual else None
        rows.append((o, usual, vs))

    lines = [f"📬 <b>Weekly flight digest</b> ({now:%d %b %Y})"]
    if not rows:
        lines.append("\nNo fares fetched this run.")
        return "\n".join(lines), []

    chart_routes = []
    for group in (BAG, NOBAG):
        items = sorted((r for r in rows if r[0].extra.get("group", BAG) == group), key=lambda r: r[0].price)
        if not items:
            continue
        lines += ["", f"<b>{GROUP_TITLES[group]}</b> (cheapest {min(top_n, len(items))} of {len(items)})"]
        for o, usual, vs in items[:top_n]:
            vs_txt = f"{vs:+.0f}% vs usual" if vs is not None else "learning"
            bag = f" (≈{o.price + o.extra['bag_fee']:,.0f} with bag)" if o.extra.get("bag_fee") else ""
            lines.append(
                f"• {html.escape(place_label(o.destination, cities))}: <b>{o.price:,.0f}</b>{bag} · "
                f"{o.depart_date[5:]}→{o.return_date[5:]} · "
                f"{html.escape(airline_label(o.extra.get('airline', ''), airlines, o.extra.get('airline_name', '')))}"
                f" · {vs_txt}"
            )
        chart_routes += [o.route for o, _, _ in items[:3]]

    discounts = sorted((r for r in rows if r[2] is not None and r[2] < 0), key=lambda r: r[2])[:5]
    if discounts:
        lines += ["", "<b>📉 Furthest below usual</b>"]
        for o, usual, vs in discounts:
            tag = " (LCC)" if o.extra.get("group") == NOBAG else ""
            lines.append(f"• {html.escape(place_label(o.destination, cities))}{tag}: {o.price:,.0f} "
                         f"vs usual {usual:,.0f} ({vs:+.0f}%)")
    else:
        lines += ["", "<i>Still learning usual prices: needs ~2 weeks of history per destination.</i>"]
    return "\n".join(lines), chart_routes


def chart_labels(routes: list[str], route_best: dict, cities: dict) -> dict[str, str]:
    out = {}
    for r in routes:
        o = route_best.get(r)
        if o:
            out[r] = place_label(o.destination, cities) + (" · LCC" if o.extra.get("group") == NOBAG else "")
    return out
