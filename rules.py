"""Alert rules and dedupe. Pure functions so they are easy to unit test."""
from __future__ import annotations

from datetime import datetime, timedelta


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


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def route_stats(history: list[dict], route: str, now: datetime) -> dict:
    rows = [r for r in history if r["route"] == route]
    prices = [r["price"] for r in rows]
    if not rows:
        return {"points": 0, "span_days": 0, "prices": [], "avg30": None}
    stamps = [_parse_ts(r["timestamp"]) for r in rows]
    recent = [r["price"] for r, t in zip(rows, stamps) if now - t <= timedelta(days=30)]
    return {
        "points": len(prices),
        "span_days": (max(stamps) - min(stamps)).total_seconds() / 86400,
        "prices": prices,
        "avg30": sum(recent) / len(recent) if recent else None,
    }


def is_duplicate(sent: dict, key: str, price: float, now: datetime, dedupe_days: float, redrop_pct: float) -> bool:
    """True if we alerted this exact route/dates recently and the price hasn't dropped enough further."""
    prev = sent.get(key)
    if not prev:
        return False
    if now - _parse_ts(prev["ts"]) > timedelta(days=dedupe_days):
        return False
    return price > prev["price"] * (1 - redrop_pct / 100)


def evaluate(offers, history, alert_state, routes_cfg: dict, acfg: dict, now: datetime) -> list[dict]:
    """Return alert dicts (offer, reasons, vs_avg_pct), cheapest first, deduped and capped.

    `history` must be the history from BEFORE this run so the current prices
    don't dilute their own percentile.
    """
    sent, last_best = alert_state["sent"], alert_state["last_best"]
    by_route: dict[str, list] = {}
    for o in best_per_date(offers):
        by_route.setdefault(o.route, []).append(o)

    alerts = []
    for route, ros in by_route.items():
        stats = route_stats(history, route, now)
        max_price = routes_cfg.get(route, {}).get("max_price")
        p_thresh = None
        if stats["points"] >= acfg["min_history_points"] and stats["span_days"] >= acfg["min_history_days"]:
            p_thresh = percentile(stats["prices"], acfg["percentile"])
        cheapest = min(ros, key=lambda o: o.price)
        prev_best = last_best.get(route)
        dropped = prev_best is not None and cheapest.price <= prev_best * (1 - acfg["drop_pct"] / 100)

        for o in ros:
            reasons = []
            if max_price is not None and o.price <= max_price:
                reasons.append(f"≤ your max {max_price:,.0f}")
            if p_thresh is not None and o.price <= p_thresh:
                reasons.append(f"≤ {acfg['percentile']}th percentile ({p_thresh:,.0f})")
            if dropped and o is cheapest:
                reasons.append(f"route best dropped {100 * (1 - o.price / prev_best):.0f}% vs last run ({prev_best:,.0f})")
            if not reasons:
                continue
            if is_duplicate(sent, o.key, o.price, now, acfg["dedupe_days"], acfg["redrop_pct"]):
                continue
            vs = 100 * (o.price / stats["avg30"] - 1) if stats["avg30"] else None
            alerts.append({"offer": o, "reasons": reasons, "vs_avg_pct": vs})

    alerts.sort(key=lambda a: a["offer"].price)
    return alerts[: acfg.get("max_alerts_per_run", 5)]


def record_sent(alert_state: dict, alerts: list[dict], now: datetime) -> None:
    for a in alerts:
        o = a["offer"]
        alert_state["sent"][o.key] = {"price": o.price, "ts": now.isoformat()}
    # Prune entries older than 30 days so the file stays small.
    cutoff = now - timedelta(days=30)
    alert_state["sent"] = {k: v for k, v in alert_state["sent"].items() if _parse_ts(v["ts"]) >= cutoff}
