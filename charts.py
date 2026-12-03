"""Price history chart (PNG) for the weekly digest. Uses matplotlib, rendered offline."""
from __future__ import annotations

import io
import logging
from datetime import datetime, timedelta

log = logging.getLogger("flightbot")


def daily_lows(history: list[dict], route: str, since: datetime) -> list[tuple[datetime, float]]:
    """Cheapest recorded fare per UTC day for one route."""
    per_day: dict = {}
    for r in history:
        if r["route"] != route:
            continue
        t = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
        if t < since:
            continue
        d = t.date()
        per_day[d] = min(per_day.get(d, r["price"]), r["price"])
    return [(datetime(d.year, d.month, d.day), p) for d, p in sorted(per_day.items())]


def price_chart(history: list[dict], routes: list[str], labels: dict[str, str], now: datetime,
                days: int = 60, currency: str = "IDR") -> bytes | None:
    """Line chart of daily lows for up to ~6 routes. Returns PNG bytes, or None if nothing to plot."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
    except ImportError:
        log.warning("matplotlib not installed; skipping chart")
        return None

    since = now - timedelta(days=days)
    series = [(r, daily_lows(history, r, since)) for r in routes]
    series = [(r, pts) for r, pts in series if len(pts) >= 2]
    if not series:
        return None

    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=120)
    for r, pts in series:
        xs, ys = zip(*pts)
        ax.plot(xs, [y / 1e6 if currency.upper() == "IDR" else y for y in ys], marker="o", markersize=3,
                linewidth=1.6, label=labels.get(r, r))
    unit = "million IDR" if currency.upper() == "IDR" else currency.upper()
    ax.set_title(f"Cheapest round trip per day, last {days} days")
    ax.set_ylabel(unit)
    ax.grid(alpha=0.3)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    fig.autofmt_xdate()
    ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.01, 1), borderaxespad=0)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()
