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
BASE_ACFG = {"below_usual_pct": 30, "usual_window_days": 60, "min_history_days": 14, "min_history_points": 20,
             "percentile": None, "drop_pct": None, "dedupe_days": 7, "redrop_pct": 5, "max_alerts_per_run": 5}
ANY = {"origin": "JKT", "destination": "", "trip": "round_trip", "trip_length_days": [5, 8], "max_price": None}
WITH_MAX = {"JKT": {**ANY, "max_price": 1_500_000}}   # max-price rule on, for dedupe tests
NO_MAX = {"JKT": ANY}


def acfg(**kw):
    return {**BASE_ACFG, **kw}


def offer(price, dest="DPS", dep="2027-05-10", ret="2027-05-16", airline="GA", transfers=0):
    return Offer(f"JKT-{dest}", "JKT", dest, dep, ret, float(price), "IDR", "travelpayouts",
                 extra={"airline": airline, "transfers": transfers})


def empty_state():
    return {"sent": {}, "last_best": {}}


def history(n, days, price=2_000_000, route="JKT-DPS"):
    """n runs spread evenly over the last `days` days, prices around `price`."""
    return [{"timestamp": (NOW - timedelta(days=days) + timedelta(days=days * i / n)).isoformat(),
             "route": route, "price": float(price + 1000 * (i % 5))} for i in range(n)]


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "usage.json")

    def test_cap_skips_provider(self):
        budget = Budget(self.path, {"travelpayouts": 3}, now=NOW)
        calls = []

        def fake_fetch(r, m):
            calls.append(m)
            return [offer(1_000_000, dep=f"{m}-20", ret=f"{m}-26")]

        routes = [ANY, {**ANY, "origin": "SUB"}]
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

        offers, skipped, errors = main.fetch_all([ANY], ["2027-02"], budget, boom)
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
        first = rules.evaluate([offer(1_400_000)], [], st, WITH_MAX, acfg(), NOW)
        self.assertEqual(len(first), 1)
        rules.record_sent(st, first, NOW)
        for hours in (12, 24, 72, 160):
            again = rules.evaluate([offer(1_400_000)], [], st, WITH_MAX, acfg(), NOW + timedelta(hours=hours))
            self.assertEqual(again, [], f"re-alerted after {hours}h")

    def test_same_price_on_other_dates_is_still_duplicate(self):
        st = empty_state()
        rules.record_sent(st, rules.evaluate([offer(1_400_000)], [], st, WITH_MAX, acfg(), NOW), NOW)
        moved = offer(1_400_000, dep="2027-03-02", ret="2027-03-08")
        self.assertEqual(rules.evaluate([moved], [], st, WITH_MAX, acfg(), NOW + timedelta(days=1)), [])

    def test_small_drop_suppressed_big_drop_alerts(self):
        st = empty_state()
        rules.record_sent(st, rules.evaluate([offer(1_400_000)], [], st, WITH_MAX, acfg(), NOW), NOW)
        later = NOW + timedelta(days=1)
        self.assertEqual(rules.evaluate([offer(1_350_000)], [], st, WITH_MAX, acfg(), later), [])     # -3.6%
        self.assertEqual(len(rules.evaluate([offer(1_320_000)], [], st, WITH_MAX, acfg(), later)), 1)  # -5.7%

    def test_realerts_after_window(self):
        st = empty_state()
        rules.record_sent(st, rules.evaluate([offer(1_400_000)], [], st, WITH_MAX, acfg(), NOW), NOW)
        self.assertEqual(len(rules.evaluate([offer(1_400_000)], [], st, WITH_MAX, acfg(), NOW + timedelta(days=8))), 1)


class BelowUsualTests(unittest.TestCase):
    def test_no_alert_without_enough_history(self):
        short = history(30, days=5)
        self.assertEqual(rules.evaluate([offer(1_000_000)], short, empty_state(), NO_MAX, acfg(), NOW), [])

    def test_alerts_at_30_pct_below_usual(self):
        h = history(30, days=20)   # usual ~2,002,000
        self.assertEqual(rules.evaluate([offer(1_500_000)], h, empty_state(), NO_MAX, acfg(), NOW), [])  # -25%
        got = rules.evaluate([offer(1_350_000)], h, empty_state(), NO_MAX, acfg(), NOW)                   # -33%
        self.assertEqual(len(got), 1)
        self.assertIn("below usual", got[0]["reasons"][0])
        self.assertLess(got[0]["vs_usual_pct"], -30)

    def test_each_destination_has_its_own_usual(self):
        h = history(30, days=20, price=2_000_000, route="JKT-DPS") + \
            history(30, days=20, price=6_000_000, route="JKT-NRT")
        # 3.9M is far below NRT's usual but far above DPS's usual
        got = rules.evaluate([offer(3_900_000, dest="NRT"), offer(1_900_000, dest="DPS")], h,
                             empty_state(), NO_MAX, acfg(), NOW)
        self.assertEqual([a["offer"].route for a in got], ["JKT-NRT"])

    def test_only_cheapest_fare_per_route_is_considered(self):
        h = history(30, days=20)
        offers = [offer(1_200_000), offer(1_300_000, dep="2027-03-01", ret="2027-03-07")]
        got = rules.evaluate(offers, h, empty_state(), NO_MAX, acfg(), NOW)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["offer"].price, 1_200_000)

    def test_old_history_outside_window_ignored(self):
        old = [{**r, "timestamp": (NOW - timedelta(days=100)).isoformat()} for r in history(30, days=20)]
        self.assertEqual(rules.evaluate([offer(1_000_000)], old, empty_state(), NO_MAX, acfg(), NOW), [])


class OptionalRuleTests(unittest.TestCase):
    def test_drop_vs_previous_run(self):
        st = empty_state()
        st["last_best"]["JKT-DPS"] = 2_000_000.0
        cfg = acfg(drop_pct=15)
        self.assertEqual(rules.evaluate([offer(1_900_000)], [], st, NO_MAX, cfg, NOW), [])  # -5%
        got = rules.evaluate([offer(1_650_000)], [], st, NO_MAX, cfg, NOW)                  # -17.5%
        self.assertEqual(len(got), 1)
        self.assertIn("dropped", got[0]["reasons"][0])

    def test_disabled_rules_do_nothing(self):
        st = empty_state()
        st["last_best"]["JKT-DPS"] = 2_000_000.0
        self.assertEqual(rules.evaluate([offer(500_000)], [], st, NO_MAX, acfg(), NOW), [])

    def test_percentile_math(self):
        self.assertAlmostEqual(rules.percentile(list(range(1, 11)), 10), 1.9)


class ParseTests(unittest.TestCase):
    def test_anywhere_parse_uses_row_destination_and_filters_trip_length(self):
        data = {"success": True, "currency": "idr", "data": [
            {"destination": "DPS", "departure_at": "2027-02-20T10:00:00+07:00",
             "return_at": "2027-02-26T10:00:00+08:00", "price": 1200000, "link": "/search/JKT2002DPS26021?t=x",
             "origin_airport": "CGK", "destination_airport": "DPS"},
            {"destination": "SIN", "departure_at": "2027-02-20T10:00:00+07:00",
             "return_at": "2027-02-22T10:00:00+08:00", "price": 900000},          # 2 nights: filtered
            {"destination": "KUL", "departure_at": "2027-02-20T10:00:00+07:00",
             "return_at": "2027-03-05T10:00:00+08:00", "price": 900000},          # 13 nights: filtered
        ]}
        got = travelpayouts.parse(data, ANY, "idr")
        self.assertEqual([o.route for o in got], ["JKT-DPS"])
        self.assertEqual(got[0].currency, "IDR")
        self.assertEqual(got[0].extra["origin_airport"], "CGK")
        self.assertTrue(got[0].link.startswith("https://www.aviasales.com/search/"))

    def test_fetch_omits_destination_for_anywhere(self):
        with mock.patch.object(travelpayouts, "get_json", return_value={"success": True, "data": []}) as gj:
            travelpayouts.fetch_month(ANY, "2027-02", "idr", "id", "tok")
        params = gj.call_args[0][1]
        self.assertNotIn("destination", params)
        self.assertEqual(params["origin"], "JKT")

    def test_months_in_window(self):
        from datetime import date
        self.assertEqual(travelpayouts.months_in_window(date(2027, 2, 1), date(2027, 3, 29)), ["2027-02", "2027-03"])
        self.assertEqual(travelpayouts.months_in_window(date(2026, 12, 5), date(2027, 1, 2)), ["2026-12", "2027-01"])

    def test_serpapi_lowest(self):
        data = {"best_flights": [{"price": 520}], "other_flights": [{"price": 480}, {}],
                "price_insights": {"lowest_price": 495}}
        self.assertEqual(serpapi.lowest_price(data), 480)


class WindowTests(unittest.TestCase):
    def test_add_months_clamps(self):
        from datetime import date
        self.assertEqual(main.add_months(date(2026, 12, 3), 4), date(2027, 4, 3))
        self.assertEqual(main.add_months(date(2026, 10, 31), 4), date(2027, 2, 28))

    def test_rolling_window_at_least_4_months_ahead(self):
        from datetime import date
        start, end = main.departure_window({"min_months_ahead": 4, "max_months_ahead": 6}, date(2026, 12, 3))
        self.assertEqual((start, end), (date(2027, 4, 3), date(2027, 6, 3)))
        self.assertEqual(travelpayouts.months_in_window(start, end), ["2027-04", "2027-05", "2027-06"])

    def test_fixed_bounds_narrow_window(self):
        from datetime import date
        start, end = main.departure_window({"min_months_ahead": 4, "max_months_ahead": 6, "start": "2027-01-01",
                                            "end": "2027-05-15"}, date(2026, 12, 3))
        self.assertEqual((start, end), (date(2027, 4, 3), date(2027, 5, 15)))


class AirlineTests(unittest.TestCase):
    def test_parse_airlines(self):
        rows = [{"code": "GA", "name": "Garuda Indonesia"},
                {"code": "QZ", "name": None, "name_translations": {"en": "AirAsia Indonesia"}},
                {"code": None, "name": "Broken"}]
        from providers import reference
        self.assertEqual(reference.parse_airlines(rows), {"GA": "Garuda Indonesia", "QZ": "AirAsia Indonesia"})

    def test_alert_message_shows_airline_and_stops(self):
        from alerts import format_alert
        a = {"offer": offer(1_200_000, airline="QZ", transfers=1), "reasons": ["33% below usual (1,800,000)"],
             "vs_usual_pct": -33.0, "usual": 1_800_000}
        msg = format_alert([a], {"QZ": "AirAsia Indonesia"})
        self.assertIn("AirAsia Indonesia (QZ)", msg)
        self.assertIn("1 stop", msg)
        # Unknown code falls back to the bare code
        self.assertIn("XX", format_alert([{**a, "offer": offer(1, airline="XX")}], {}))

    def test_cached_airlines_used_without_refetch(self):
        from providers import reference
        tmp = tempfile.mkdtemp()
        with mock.patch.object(reference, "get_json", return_value=[{"code": "GA", "name": "Garuda Indonesia"}]) as gj:
            reference.load_airline_names(tmp, "2026-12")
            names = reference.load_airline_names(tmp, "2026-12")
        self.assertEqual(gj.call_count, 1)
        self.assertEqual(names["GA"], "Garuda Indonesia")


COUNTRIES = {"JKT": "ID", "DPS": "ID", "SIN": "SG", "KUL": "MY", "NRT": "JP"}
LCC = ["QZ", "AK", "TR", "JT", "QG"]


class BaggageTests(unittest.TestCase):
    def classify(self, *offers):
        import baggage
        return baggage.classify(list(offers), LCC, COUNTRIES, "ID", True)

    def test_international_lcc_is_nobag_group(self):
        o, = self.classify(offer(900_000, dest="SIN", airline="TR"))
        self.assertEqual(o.extra["group"], "nobag")
        self.assertEqual(o.route, "JKT-SIN (LCC)")

    def test_domestic_lcc_counts_as_bag_included(self):
        o, = self.classify(offer(900_000, dest="DPS", airline="QZ"))
        self.assertEqual(o.extra["group"], "bag")
        self.assertTrue(o.extra["lcc"] and o.extra["domestic"])
        self.assertEqual(o.route, "JKT-DPS")
        import baggage
        self.assertIn("domestic", baggage.bag_note(o))

    def test_full_service_is_bag_group(self):
        o, = self.classify(offer(3_000_000, dest="SIN", airline="SQ"))
        self.assertEqual((o.extra["group"], o.route), ("bag", "JKT-SIN"))

    def test_domestic_rule_can_be_turned_off(self):
        import baggage
        o, = baggage.classify([offer(900_000, dest="DPS", airline="QZ")], LCC, COUNTRIES, "ID", False)
        self.assertEqual(o.extra["group"], "nobag")

    def test_groups_have_separate_usual_prices(self):
        # SQ to SIN usually ~3M, Scoot to SIN usually ~1M. A 1.5M SQ fare is a deal;
        # a 1.5M Scoot fare is not, and it must not drag down SQ's usual price.
        h = history(30, days=20, price=3_000_000, route="JKT-SIN") + \
            history(30, days=20, price=1_000_000, route="JKT-SIN (LCC)")
        fares = self.classify(offer(1_500_000, dest="SIN", airline="SQ"), offer(1_500_000, dest="SIN", airline="TR"))
        got = rules.evaluate(fares, h, empty_state(), NO_MAX, acfg(), NOW)
        self.assertEqual([(a["offer"].route, a["offer"].extra["airline"]) for a in got], [("JKT-SIN", "SQ")])

    def test_cap_is_per_group(self):
        fares = self.classify(*[offer(100_000 + i, dest=d, airline=al)
                                for i, (d, al) in enumerate([("SIN", "SQ"), ("KUL", "MH"), ("NRT", "GA"),
                                                             ("SIN", "TR"), ("KUL", "AK")])])
        got = rules.evaluate(fares, [], empty_state(), {"JKT": {**ANY, "max_price": 1_000_000}},
                             acfg(max_alerts_per_run=2), NOW)
        groups = [a["offer"].extra["group"] for a in got]
        self.assertEqual((groups.count("bag"), groups.count("nobag")), (2, 2))

    def test_message_has_both_sections(self):
        from alerts import format_alert
        bag, nobag = self.classify(offer(2_000_000, dest="SIN", airline="SQ"), offer(900_000, dest="KUL", airline="AK"))
        msg = format_alert([{"offer": o, "reasons": ["x"], "vs_usual_pct": None, "usual": None} for o in (bag, nobag)],
                           {"SQ": "Singapore Airlines", "AK": "AirAsia"})
        self.assertLess(msg.index("Checked bag usually included"), msg.index("NOT included"))
        self.assertIn("Singapore Airlines (SQ)", msg)
        self.assertIn("checked bag usually extra", msg)


class RunTests(unittest.TestCase):
    def setUp(self):
        for target, value in ((main, ("utcnow", NOW)),                       # window = Apr 3 .. Jun 3 2027
                              (main.reference, ("load_city_countries", COUNTRIES))):
            p = mock.patch.object(target, value[0], return_value=value[1])
            p.start()
            self.addCleanup(p.stop)

    def test_fares_under_4_months_out_are_dropped(self):
        tmp = tempfile.mkdtemp()
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1"}
        fares = [offer(500_000, dep="2027-03-20", ret="2027-03-26"),    # < 4 months ahead: excluded
                 offer(1_000_000, dep="2027-04-03", ret="2027-04-09")]  # exactly 4 months: kept
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=fares) as fm, \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            main.main(["--state-dir", tmp])
        self.assertEqual([c[0][1] for c in fm.call_args_list], ["2027-04", "2027-05", "2027-06"])
        rows = read_history(os.path.join(tmp, "history.csv"))
        self.assertEqual([(r["depart_date"], r["price"]) for r in rows], [("2027-04-03", 1_000_000.0)])

    def test_dry_run_sends_nothing_and_writes_nothing(self):
        tmp = tempfile.mkdtemp()
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1", "SERPAPI_KEY": "k"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=[offer(1_000_000)]), \
             mock.patch.object(serpapi, "confirm") as sp, \
             mock.patch("alerts.requests.post") as post:
            rc = main.main(["--dry-run", "--state-dir", tmp])
        self.assertEqual(rc, 0)
        post.assert_not_called()
        sp.assert_not_called()
        self.assertEqual(os.listdir(tmp), [])

    def test_normal_run_writes_one_row_per_route(self):
        tmp = tempfile.mkdtemp()
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1"}
        fares = [offer(1_000_000), offer(1_100_000, dep="2027-05-11", ret="2027-05-17"), offer(3_000_000, dest="NRT")]
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=fares), \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            rc = main.main(["--state-dir", tmp, "--test-message"])
        self.assertEqual(rc, 0)
        self.assertTrue(post.called)
        rows = read_history(os.path.join(tmp, "history.csv"))
        self.assertEqual(sorted((r["route"], r["price"]) for r in rows),
                         [("JKT-DPS", 1_000_000.0), ("JKT-NRT", 3_000_000.0)])
        self.assertTrue(os.path.exists(os.path.join(tmp, "usage.json")))

    def test_history_pruned(self):
        h = [{"timestamp": (NOW - timedelta(days=d)).isoformat(), "route": "JKT-DPS", "price": 1.0} for d in (1, 50, 120)]
        self.assertEqual(len(rules.prune_history(h, NOW, 90)), 2)


if __name__ == "__main__":
    unittest.main()
