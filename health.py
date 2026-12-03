"""Data-source health check: warn when the price source keeps coming back empty.

A quiet bot can mean "no deals" or "broken". After N runs in a row where every
call failed or returned zero fares, send one warning, then one "back to normal"
message when fares come back. Runs skipped because of the call cap or a
missing token don't count either way (those have their own messages/logs).
"""
from __future__ import annotations


def update(health: dict, calls: int, fares: int, errors: int, threshold: int) -> str | None:
    """Update `health` in place; return a message to send, or None."""
    if calls == 0:
        return None
    bad = fares == 0
    if bad:
        health["bad_runs"] = health.get("bad_runs", 0) + 1
        health["last_error"] = f"{errors}/{calls} calls failed" if errors else "0 fares returned"
        if health["bad_runs"] >= threshold and not health.get("warned"):
            health["warned"] = True
            return (f"🚨 Flight bot: no fares for {health['bad_runs']} runs in a row ({health['last_error']}). "
                    "The price source may be down, or the token may be invalid. Check the Actions log. "
                    "You'll get a message when it recovers.")
        return None
    was_warned = health.get("warned")
    health.update({"bad_runs": 0, "warned": False, "last_error": ""})
    if was_warned:
        return f"✅ Flight bot: price data is back ({fares} fares this run)."
    return None
