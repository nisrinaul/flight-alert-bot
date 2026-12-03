"""Alert rules and dedupe. Pure functions so they are easy to unit test.

History holds one row per route per run: that run's cheapest fare. The
"usual" price for a route is the median of those rows over a recent window.
Each run, only the cheapest fare per route is considered for an alert.
Set any rule's threshold to null in config.yaml to switch it off.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median


def percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (same as numpy's default)."""
    s = sorted(values)
    if not s:
        raise ValueError("empty")
    k = (len(s) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def best_per_date(offers):
    """Cheapest offer per (route, depart_date, return_date)."""
    best = {}
    for o in offers:
        if o.key not in best or o.price < best[o.key].price:
            best[o.key] = o
    return list(best.values())


def cheapest_per_route(offers) -> dict:
    best = {}
    for o in offers:
        if o.route not in best or o.price < best[o.route].price:
            best[o.route] = o
    return best


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def route_stats(history: list[dict], route: str, now: datetime, window_days: float = 60) -> dict:
    """Stats over this route's history rows within the last `window_days`."""
    rows = []
    for r in history:
        if r["route"] != route:
            continue
        t = _parse_ts(r["timestamp"])
        if now - t <= timedelta(days=window_days):
            rows.append((t, r["price"]))
    if not rows:
        return {"points": 0, "span_days": 0, "prices": [], "usual": None}
    stamps = [t for t, _ in rows]
    prices = [p for _, p in rows]
    return {
        "points": len(prices),
        "span_days": (max(stamps) - min(stamps)).total_seconds() / 86400,
        "prices": prices,
        "usual": median(prices),
    }


def is_duplicate(sent: dict, key: str, price: float, now: datetime, dedupe_days: float, redrop_pct: float) -> bool:
    """True if we alerted this route recently and the price hasn't dropped enough further."""
    prev = sent.get(key)
    if not prev:
        return False
    if now - _parse_ts(prev["ts"]) > timedelta(days=dedupe_days):
        return False
    return price > prev["price"] * (1 - redrop_pct / 100)


def alternatives(offers, chosen, n: int = 3, within_pct: float = 10) -> list:
    """Other date pairs on the same route priced within `within_pct` of the chosen fare."""
    limit = chosen.price * (1 + within_pct / 100)
    alts = [o for o in offers if o.route == chosen.route and o.key != chosen.key and o.price <= limit]
    return sorted(alts, key=lambda o: (o.price, o.depart_date))[:n]


def evaluate(offers, history, alert_state, routes_cfg: dict, acfg: dict, now: datetime,
             region_caps: dict | None = None) -> list[dict]:
    """Return alert dicts (offer, reasons, vs_usual_pct, usual), cheapest-vs-usual first, deduped and capped.

    `history` must be the history from BEFORE this run so the current prices
    don't dilute their own baseline. `routes_cfg` maps a route name or an
    origin code (for "any destination" routes) to its config.
    """
    sent, last_best = alert_state["sent"], alert_state["last_best"]
    below_pct = acfg.get("below_usual_pct")
    pctl = acfg.get("percentile")
    drop_pct = acfg.get("drop_pct")

    alerts = []
    for route, o in cheapest_per_route(offers).items():
        rcfg = routes_cfg.get(route) or routes_cfg.get(o.origin) or {}
        stats = route_stats(history, route, now, acfg.get("usual_window_days", 60))
        enough = stats["points"] >= acfg["min_history_points"] and stats["span_days"] >= acfg["min_history_days"]
        usual = stats["usual"] if enough else None

        reasons = []
        max_price = rcfg.get("max_price")
        if max_price is not None and o.price <= max_price:
            reasons.append(f"≤ your max {max_price:,.0f}")
        region = o.extra.get("region", "")
        region_cap = (region_caps or {}).get(region)
        if region_cap is not None and o.price <= region_cap:
            reasons.append(f"≤ your {region.replace('_', ' ')} cap {region_cap:,.0f}")
        if below_pct is not None and usual and o.price <= usual * (1 - below_pct / 100):
            reasons.append(f"{100 * (1 - o.price / usual):.0f}% below usual ({usual:,.0f})")
        if pctl is not None and enough and o.price <= percentile(stats["prices"], pctl):
            reasons.append(f"≤ {pctl}th percentile ({percentile(stats['prices'], pctl):,.0f})")
        prev_best = last_best.get(route)
        if drop_pct is not None and prev_best and o.price <= prev_best * (1 - drop_pct / 100):
            reasons.append(f"dropped {100 * (1 - o.price / prev_best):.0f}% vs last run ({prev_best:,.0f})")
        if not reasons:
            continue
        if is_duplicate(sent, route, o.price, now, acfg["dedupe_days"], acfg["redrop_pct"]):
            continue
        vs = 100 * (o.price / stats["usual"] - 1) if stats["usual"] else None
        alerts.append({"offer": o, "reasons": reasons, "vs_usual_pct": vs, "usual": stats["usual"]})

    alerts.sort(key=lambda a: (a["vs_usual_pct"] if a["vs_usual_pct"] is not None else 0, a["offer"].price))
    # Cap applies per baggage group, so one group can't crowd out the other.
    cap, kept, per_group = acfg.get("max_alerts_per_run", 5), [], {}
    for a in alerts:
        g = a["offer"].extra.get("group", "")
        if per_group.get(g, 0) < cap:
            per_group[g] = per_group.get(g, 0) + 1
            kept.append(a)
    return kept


def record_sent(alert_state: dict, alerts: list[dict], now: datetime) -> None:
    for a in alerts:
        o = a["offer"]
        alert_state["sent"][o.route] = {"price": o.price, "ts": now.isoformat(), "dates": o.key}
    # Prune entries older than 30 days so the file stays small.
    cutoff = now - timedelta(days=30)
    alert_state["sent"] = {k: v for k, v in alert_state["sent"].items() if _parse_ts(v["ts"]) >= cutoff}


def prune_history(history: list[dict], now: datetime, keep_days: float) -> list[dict]:
    cutoff = now - timedelta(days=keep_days)
    return [r for r in history if _parse_ts(r["timestamp"]) >= cutoff]
