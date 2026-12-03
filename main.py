"""Flight price alert bot: one run. Plain Python, no LLM calls.

Usage:
  python main.py                 # normal run (fetch, record, alert, save state)
  python main.py --dry-run       # print alerts, no Telegram, no SerpApi, no state writes
  python main.py --test-message  # also send a "bot works" Telegram message
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timezone

import yaml

import baggage
import rules
from alerts import Telegram, format_alert
from providers import ProviderError, reference, serpapi, travelpayouts
from state import Budget, load_alert_state, read_history, save_alert_state, write_history

log = logging.getLogger("flightbot")
HERE = os.path.dirname(os.path.abspath(__file__))


def load_dotenv(path: str) -> None:
    """Tiny .env loader for local runs (no extra dependency). Existing env vars win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def route_name(r: dict) -> str:
    """'JKT-DPS' for a fixed route, 'JKT-*' when the destination is 'anywhere'."""
    return f"{r['origin']}-{r.get('destination') or '*'}"


def routes_lookup(routes: list[dict]) -> dict:
    """Map fixed routes by name and 'anywhere' routes by origin, for rules.evaluate."""
    return {(route_name(r) if r.get("destination") else r["origin"]): r for r in routes}


def fetch_all(routes, months, budget: Budget, fetch_fn, provider: str = travelpayouts.NAME):
    """One call per route per month, with a hard budget stop. Returns (offers, skipped_calls, errors)."""
    offers, skipped, errors = [], 0, 0
    cache: dict[tuple, list] = {}  # within-run cache: never ask twice for the same route/month
    for r in routes:
        for m in months:
            ck = (route_name(r), m)
            if ck in cache:
                offers.extend(cache[ck])
                continue
            if not budget.can_call(provider):
                skipped += 1
                continue
            budget.record(provider)  # count before calling: a failed call still used quota
            try:
                got = fetch_fn(r, m)
            except ProviderError as e:
                log.warning("%s %s %s failed: %s", provider, ck[0], m, e)
                errors += 1
                got = []
            cache[ck] = got
            offers.extend(got)
    if skipped:
        log.warning("%s monthly cap reached (%s/%s): skipped %d calls",
                    provider, budget.used(provider), budget.caps.get(provider), skipped)
    return offers, skipped, errors


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def add_months(d: date, months: int) -> date:
    """Same day N calendar months later, clamped to month end (Oct 31 + 4 -> Feb 28)."""
    import calendar

    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def departure_window(wcfg: dict, today: date) -> tuple[date, date]:
    """Rolling window [today + min_months_ahead, today + max_months_ahead], recomputed every run.

    Optional fixed `start` / `end` dates narrow it further.
    """
    start = add_months(today, int(wcfg.get("min_months_ahead", 0)))
    end = add_months(today, int(wcfg.get("max_months_ahead", 12)))
    if wcfg.get("start"):
        start = max(start, date.fromisoformat(str(wcfg["start"])))
    if wcfg.get("end"):
        end = min(end, date.fromisoformat(str(wcfg["end"])))
    return start, end


def in_window(o, start: date, end: date) -> bool:
    return start <= date.fromisoformat(o.depart_date) <= end


def run(args) -> int:
    cfg_path = args.config or os.path.join(HERE, "config.yaml")
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    state_dir = args.state_dir or os.path.join(HERE, "state")
    hist_path = os.path.join(state_dir, "history.csv")
    usage_path = os.path.join(state_dir, "usage.json")
    alerts_path = os.path.join(state_dir, "alerts.json")

    now = utcnow()
    tg =Telegram(os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID"), dry_run=args.dry_run)

    if args.test_message:
        tg.send(f"✅ Flight alert bot test message ({now:%Y-%m-%d %H:%M} UTC). Telegram works.")

    if not cfg.get("enabled", True):
        log.info("enabled: false in config, kill switch on, no API calls made")
        return 0

    pcfg = cfg.get("providers", {})
    caps = {name: int(p.get("monthly_call_cap", 0)) for name, p in pcfg.items()}
    budget = Budget(usage_path, caps, cfg.get("budget_warning_pct", 80), now)

    routes = cfg.get("routes") or []
    start, end = departure_window(cfg.get("window") or {}, now.date())
    if start > end:
        log.warning("departure window is empty (%s > %s); check window settings in config.yaml", start, end)
        return 0
    log.info("departure window: %s to %s", start, end)
    months = travelpayouts.months_in_window(start, end)
    currency = cfg.get("currency", "usd")

    # 1. Fetch (Travelpayouts, free)
    offers = []
    tp_token = os.getenv("TRAVELPAYOUTS_TOKEN")
    if not pcfg.get("travelpayouts", {}).get("enabled", True):
        log.info("travelpayouts disabled in config")
    elif not tp_token:
        log.error("TRAVELPAYOUTS_TOKEN not set; skipping fetch")
    else:
        def tp_fetch(r, m):
            return travelpayouts.fetch_month(r, m, currency, cfg.get("market", "us"), tp_token)

        offers, _, errors = fetch_all(routes, months, budget, tp_fetch)
        offers = [o for o in offers if in_window(o, start, end)]
        log.info("fetched %d fares across %d route(s) x %d month(s); %d errors",
                 len(offers), len(routes), len(months), errors)

    # Split into "checked bag usually included" vs "LCC, no bag" groups (tracked as separate routes).
    if offers:
        bcfg = cfg.get("baggage") or {}
        countries = reference.load_city_countries(state_dir, now.strftime("%Y-%m"), write=not args.dry_run)
        baggage.classify(offers, bcfg.get("lcc_airlines", []), countries,
                         bcfg.get("home_country", "ID"), bcfg.get("domestic_lcc_includes_bag", True))

    best = rules.best_per_date(offers)

    # 2. Evaluate against history from before this run
    history = read_history(hist_path)
    alert_state = load_alert_state(alerts_path)
    found = rules.evaluate(best, history, alert_state, routes_lookup(routes), cfg["alerts"], now)
    route_best = rules.cheapest_per_route(best)

    # 3. Optional live confirmation (SerpApi), budget-guarded, never in dry-run
    sp = pcfg.get("serpapi", {})
    sp_key = os.getenv("SERPAPI_KEY")
    if found and sp.get("enabled") and not args.dry_run:
        if not sp_key:
            log.warning("serpapi enabled but SERPAPI_KEY not set; skipping live check")
        else:
            for a in found[: max(1, min(3, int(sp.get("max_calls_per_run", 2))))]:
                if not budget.can_call(serpapi.NAME):
                    log.warning("serpapi monthly cap reached; skipping live check")
                    break
                budget.record(serpapi.NAME)
                try:
                    a["live_price"] = serpapi.confirm(a["offer"], currency, sp_key, sp.get("hl", "en"), sp.get("gl", "us"))
                except ProviderError as e:
                    log.warning("serpapi check failed: %s", e)

    # 4. Send alerts
    if found:
        airlines = reference.load_airline_names(state_dir, now.strftime("%Y-%m"), write=not args.dry_run)
        if tg.send(format_alert(found, airlines)) and not args.dry_run:
            rules.record_sent(alert_state, found, now)
    else:
        log.info("no alerts this run")

    # 5. Budget warnings + monthly heartbeat
    for p in budget.pending_warnings():
        if tg.send(f"⚠️ Flight bot: {p} has used {budget.used(p)}/{caps[p]} calls this month "
                   f"({cfg.get('budget_warning_pct', 80)}% warning). It stops at the cap."):
            budget.mark_warned(p)
    if budget.data.get("last_heartbeat") != budget.month:
        tracked = len(history) + len(route_best)
        lows = sorted(route_best.values(), key=lambda o: o.price)[:5]
        low_txt = ", ".join(f"{o.route} {o.price:,.0f} {o.currency}" for o in lows) or "no fares fetched"
        if tg.send(f"💓 Flight bot is alive. {tracked} prices tracked across {len(route_best)} route(s) this run. "
                   f"Cheapest now: {low_txt}. Calls this month: {dict(budget.data['calls'])}"):
            budget.data["last_heartbeat"] = budget.month

    # 6. Persist (not in dry-run)
    if args.dry_run:
        log.info("dry-run: state not written")
        return 0
    # One history row per route per run (that run's cheapest fare), pruned to keep the repo small.
    new_rows = [
        {"timestamp": now.isoformat(), "route": o.route, "depart_date": o.depart_date,
         "return_date": o.return_date, "price": o.price, "currency": o.currency, "source": o.source}
        for o in route_best.values()
    ]
    write_history(hist_path, rules.prune_history(history, now, cfg.get("history_keep_days", 90)) + new_rows)
    alert_state["last_best"].update({r: o.price for r, o in route_best.items()})
    save_alert_state(alerts_path, alert_state)
    budget.save()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="print alerts instead of sending; no SerpApi; no state writes")
    p.add_argument("--test-message", action="store_true", help="send a Telegram test message first")
    p.add_argument("--config", help="path to config.yaml")
    p.add_argument("--state-dir", help="directory for history/usage/alerts files")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    load_dotenv(os.path.join(HERE, ".env"))
    try:
        return run(args)
    except (OSError, KeyError, ValueError, yaml.YAMLError) as e:
        # Config/state problems: report and fail visibly so you notice in Actions.
        log.error("run aborted: %s: %s", type(e).__name__, e)
        return 1
    except Exception as e:  # anything else: log, exit 0, never loop
        log.error("unexpected error, exiting cleanly: %s: %s", type(e).__name__, e)
        return 0


if __name__ == "__main__":
    sys.exit(main())
