import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
import rules  # noqa: E402
from providers import Offer, ProviderError, serpapi, travelpayouts  # noqa: E402
from state import Budget, read_history  # noqa: E402

NOW = datetime(2026, 12, 3, 7, 0, tzinfo=timezone.utc)
ACFG = {"percentile": 10, "min_history_days": 14, "min_history_points": 20, "drop_pct": 15,
        "dedupe_days": 7, "redrop_pct": 5, "max_alerts_per_run": 5}
ROUTE = {"origin": "CGK", "destination": "NRT", "trip": "round_trip", "trip_length_days": [7, 14], "max_price": 450}
ROUTES_CFG = {"CGK-NRT": ROUTE}


def offer(price, dep="2027-02-20", ret="2027-03-01"):
    return Offer("CGK-NRT", "CGK", "NRT", dep, ret, float(price), "USD", "travelpayouts")


def empty_state():
    return {"sent": {}, "last_best": {}}


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "usage.json")

    def test_cap_skips_provider(self):
        budget = Budget(self.path, {"travelpayouts": 3}, now=NOW)
        calls = []

        def fake_fetch(r, m):
            calls.append(m)
            return [offer(500, dep=f"{m}-20", ret=f"{m}-28")]

        routes = [ROUTE, {**ROUTE, "destination": "HND"}]
        months = ["2027-02", "2027-03"]
        offers, skipped, errors = main.fetch_all(routes, months, budget, fake_fetch)
        self.assertEqual(len(calls), 3)          # 4 wanted, cap 3
        self.assertEqual(skipped, 1)
        self.assertEqual(budget.used("travelpayouts"), 3)
        self.assertFalse(budget.can_call("travelpayouts"))

        # Next run in the same month: provider fully skipped, zero calls made
        budget.save()
        budget2 = Budget(self.path, {"travelpayouts": 3}, now=NOW + timedelta(hours=12))
        calls.clear()
        offers, skipped, _ = main.fetch_all(routes, months, budget2, fake_fetch)
        self.assertEqual(calls, [])
        self.assertEqual(skipped, 4)
        self.assertEqual(offers, [])

    def test_counter_resets_next_month(self):
        b = Budget(self.path, {"travelpayouts": 3}, now=NOW)
        b.record("travelpayouts", 3)
        b.save()
        b2 = Budget(self.path, {"travelpayouts": 3}, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
        self.assertTrue(b2.can_call("travelpayouts"))

    def test_failed_call_counts_and_does_not_loop(self):
        budget = Budget(self.path, {"travelpayouts": 10}, now=NOW)
        n = {"calls": 0}

        def boom(r, m):
            n["calls"] += 1
            raise ProviderError("HTTP 500")

        offers, skipped, errors = main.fetch_all([ROUTE], ["2027-02"], budget, boom)
        self.assertEqual((n["calls"], errors, offers), (1, 1, []))
        self.assertEqual(budget.used("travelpayouts"), 1)

    def test_warning_at_80_pct_once(self):
        b = Budget(self.path, {"serpapi": 10}, warn_pct=80, now=NOW)
        b.record("serpapi", 7)
        self.assertEqual(b.pending_warnings(), [])
        b.record("serpapi", 1)
        self.assertEqual(b.pending_warnings(), ["serpapi"])
        b.mark_warned("serpapi")
        self.assertEqual(b.pending_warnings(), [])


class DedupeTests(unittest.TestCase):
    def test_repeated_identical_price_alerts_once(self):
        st = empty_state()
        first = rules.evaluate([offer(400)], [], st, ROUTES_CFG, ACFG, NOW)
        self.assertEqual(len(first), 1)
        rules.record_sent(st, first, NOW)
        for hours in (12, 24, 72, 160):
            again = rules.evaluate([offer(400)], [], st, ROUTES_CFG, ACFG, NOW + timedelta(hours=hours))
            self.assertEqual(again, [], f"re-alerted after {hours}h")

    def test_small_drop_suppressed_big_drop_alerts(self):
        st = empty_state()
        rules.record_sent(st, rules.evaluate([offer(400)], [], st, ROUTES_CFG, ACFG, NOW), NOW)
        later = NOW + timedelta(days=1)
        self.assertEqual(rules.evaluate([offer(385)], [], st, ROUTES_CFG, ACFG, later), [])   # -3.75%
        self.assertEqual(len(rules.evaluate([offer(379)], [], st, ROUTES_CFG, ACFG, later)), 1)  # -5.25%

    def test_realerts_after_window(self):
        st = empty_state()
        rules.record_sent(st, rules.evaluate([offer(400)], [], st, ROUTES_CFG, ACFG, NOW), NOW)
        self.assertEqual(len(rules.evaluate([offer(400)], [], st, ROUTES_CFG, ACFG, NOW + timedelta(days=8))), 1)


class RuleTests(unittest.TestCase):
    def history(self, n, days, price=600):
        return [{"timestamp": (NOW - timedelta(days=days) + timedelta(days=days * i / n)).isoformat(),
                 "route": "CGK-NRT", "price": float(price + i)} for i in range(n)]

    def test_above_max_no_history_no_alert(self):
        self.assertEqual(rules.evaluate([offer(600)], [], empty_state(), ROUTES_CFG, ACFG, NOW), [])

    def test_percentile_needs_enough_history(self):
        short = self.history(30, days=5)
        self.assertEqual(rules.evaluate([offer(590)], short, empty_state(), ROUTES_CFG, ACFG, NOW), [])
        long = self.history(30, days=20)
        got = rules.evaluate([offer(590)], long, empty_state(), ROUTES_CFG, ACFG, NOW)
        self.assertEqual(len(got), 1)
        self.assertIn("percentile", got[0]["reasons"][0])
        self.assertLess(got[0]["vs_avg_pct"], 0)

    def test_drop_vs_previous_run(self):
        st = empty_state()
        st["last_best"]["CGK-NRT"] = 700.0
        self.assertEqual(rules.evaluate([offer(650)], [], st, ROUTES_CFG, ACFG, NOW), [])  # -7%
        got = rules.evaluate([offer(590)], [], st, ROUTES_CFG, ACFG, NOW)                   # -16%
        self.assertEqual(len(got), 1)
        self.assertIn("dropped", got[0]["reasons"][0])

    def test_percentile_math(self):
        self.assertAlmostEqual(rules.percentile(list(range(1, 11)), 10), 1.9)


class ParseTests(unittest.TestCase):
    def test_travelpayouts_parse_filters_trip_length(self):
        data = {"success": True, "currency": "usd", "data": [
            {"departure_at": "2027-02-20T10:00:00+07:00", "return_at": "2027-03-01T10:00:00+09:00",
             "price": 410, "link": "/search/CGK2002NRT01031?t=x"},
            {"departure_at": "2027-02-20T10:00:00+07:00", "return_at": "2027-02-22T10:00:00+09:00", "price": 300},
        ]}
        got = travelpayouts.parse(data, ROUTE, "usd")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].price, 410)
        self.assertTrue(got[0].link.startswith("https://www.aviasales.com/search/"))

    def test_months_in_window(self):
        from datetime import date
        self.assertEqual(travelpayouts.months_in_window(date(2027, 2, 1), date(2027, 3, 29)), ["2027-02", "2027-03"])
        self.assertEqual(travelpayouts.months_in_window(date(2026, 12, 5), date(2027, 1, 2)), ["2026-12", "2027-01"])

    def test_serpapi_lowest(self):
        data = {"best_flights": [{"price": 520}], "other_flights": [{"price": 480}, {}],
                "price_insights": {"lowest_price": 495}}
        self.assertEqual(serpapi.lowest_price(data), 480)


class DryRunTests(unittest.TestCase):
    def test_dry_run_sends_nothing_and_writes_nothing(self):
        tmp = tempfile.mkdtemp()
        fake = [offer(400)]
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1", "SERPAPI_KEY": "k"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=fake), \
             mock.patch.object(serpapi, "confirm") as sp, \
             mock.patch("alerts.requests.post") as post:
            rc = main.main(["--dry-run", "--state-dir", tmp])
        self.assertEqual(rc, 0)
        post.assert_not_called()
        sp.assert_not_called()
        self.assertEqual(os.listdir(tmp), [])

    def test_normal_run_writes_history(self):
        tmp = tempfile.mkdtemp()
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=[offer(400)]), \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            rc = main.main(["--state-dir", tmp, "--test-message"])
        self.assertEqual(rc, 0)
        self.assertTrue(post.called)
        self.assertEqual(len(read_history(os.path.join(tmp, "history.csv"))), 1)
        self.assertTrue(os.path.exists(os.path.join(tmp, "usage.json")))


if __name__ == "__main__":
    unittest.main()
