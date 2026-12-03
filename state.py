"""Persistent state: price history CSV, monthly API usage counters, alert memory."""
from __future__ import annotations

import csv
import json
import logging
import os
from datetime import datetime, timezone

log = logging.getLogger("flightbot")

HISTORY_FIELDS = ["timestamp", "route", "depart_date", "return_date", "price", "currency", "source"]


def _load_json(path: str, default: dict) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _save_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")


class Budget:
    """Per-provider monthly call counter with a hard stop and a one-time 80% warning."""

    def __init__(self, path: str, caps: dict[str, int], warn_pct: float = 80, now: datetime | None = None):
        self.path, self.caps, self.warn_pct = path, caps, warn_pct
        month = (now or datetime.now(timezone.utc)).strftime("%Y-%m")
        data = _load_json(path, {})
        if data.get("month") != month:  # new month: reset counters, keep heartbeat marker
            data = {"month": month, "calls": {}, "warned": [], "last_heartbeat": data.get("last_heartbeat", "")}
        data.setdefault("calls", {})
        data.setdefault("warned", [])
        self.data = data

    def used(self, provider: str) -> int:
        return int(self.data["calls"].get(provider, 0))

    def can_call(self, provider: str, n: int = 1) -> bool:
        cap = self.caps.get(provider, 0)
        return self.used(provider) + n <= cap

    def record(self, provider: str, n: int = 1) -> None:
        self.data["calls"][provider] = self.used(provider) + n

    def pending_warnings(self) -> list[str]:
        """Providers that crossed the warning threshold and haven't been warned about this month."""
        out = []
        for p, cap in self.caps.items():
            if cap and p not in self.data["warned"] and self.used(p) >= cap * self.warn_pct / 100:
                out.append(p)
        return out

    def mark_warned(self, provider: str) -> None:
        self.data["warned"].append(provider)

    @property
    def month(self) -> str:
        return self.data["month"]

    def save(self) -> None:
        _save_json(self.path, self.data)


def read_history(path: str) -> list[dict]:
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        return []
    for r in rows:
        try:
            r["price"] = float(r["price"])
        except (KeyError, ValueError):
            r["price"] = None
    return [r for r in rows if r["price"] is not None]


def write_history(path: str, rows: list[dict]) -> None:
    """Rewrite the whole history file (atomically) with `rows`."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({**r, "price": f"{float(r['price']):.0f}"})
    os.replace(tmp, path)


def load_alert_state(path: str) -> dict:
    data = _load_json(path, {})
    data.setdefault("sent", {})       # key -> {"price": float, "ts": iso}
    data.setdefault("last_best", {})  # route -> best price on the previous run
    return data


def save_alert_state(path: str, data: dict) -> None:
    _save_json(path, data)
