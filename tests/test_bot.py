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


EXPLORE_JP = {"destinations": [
    {"name": "Tokyo", "country": "Japan", "destination_airport": {"code": "NRT"}, "start_date": "2027-05-10",
     "end_date": "2027-05-17", "flight_price": 5_400_000, "airline": "Garuda Indonesia", "airline_code": "GA",
     "number_of_stops": 0},
    {"name": "Osaka", "destination_airport": {"code": "KIX"}, "start_date": "2027-05-12",
     "flight_price": 4_900_000, "airline": "Scoot", "airline_code": "TR", "number_of_stops": 1},   # no end_date
    {"name": "Sapporo", "destination_airport": {"code": "CTS"}, "start_date": "2027-05-01",
     "end_date": "2027-05-15", "flight_price": 6_000_000, "airline_code": "JL"},                   # 14 nights
    {"name": "Broken", "destination_airport": {"code": "XXX"}, "start_date": "2027-05-01"},          # no price
]}
AIRPORT_CITY = {"NRT": "TYO", "HND": "TYO", "KIX": "OSA", "CTS": "SPK"}


class ExploreTests(unittest.TestCase):
    def test_parse_maps_airports_to_cities_and_filters_nights(self):
        got = serpapi.parse_explore(EXPLORE_JP, "JKT", AIRPORT_CITY, "idr", [5, 8])
        self.assertEqual([(o.route, o.return_date, o.price) for o in got],
                         [("JKT-TYO", "2027-05-17", 5_400_000), ("JKT-OSA", "2027-05-19", 4_900_000)])
        self.assertEqual(got[0].extra["airline"], "GA")
        self.assertEqual(got[0].extra["airline_name"], "Garuda Indonesia")
        self.assertEqual(got[0].source, "google_explore")

    def test_targets_skip_months_with_few_window_days(self):
        from datetime import date
        t = serpapi.explore_targets({"JP": "/m/03_3d", "KR": "/m/06qd3"}, date(2027, 4, 3), date(2027, 6, 3))
        self.assertEqual([(c, y, m) for c, _, y, m in t],
                         [("JP", 2027, 4), ("KR", 2027, 4), ("JP", 2027, 5), ("KR", 2027, 5)])

    def test_round_robin_batches_cover_everything(self):
        targets = list(range(12))
        seen, cursor = [], 0
        for _ in range(4):
            batch, cursor = serpapi.pick_batch(targets, cursor, 3)
            seen += batch
        self.assertEqual(sorted(seen), targets)
        batch, cursor = serpapi.pick_batch(targets, 11, 3)   # wraps around
        self.assertEqual(batch, [11, 0, 1])

    def test_airline_label_falls_back_to_name(self):
        from providers import reference
        self.assertEqual(reference.airline_label("", {}, "Scoot"), "Scoot")
        self.assertEqual(reference.airline_label("TR", {}, "Scoot"), "Scoot (TR)")

    def test_shipped_serpapi_budget_fits_free_plan(self):
        cfg = main.yaml.safe_load(open(os.path.join(main.HERE, "config.yaml"), encoding="utf-8"))
        sp = cfg["providers"]["serpapi"]
        per_run = sp["explore"]["searches_per_run"] + sp["flight_checks"]["searches_per_run"]
        self.assertLessEqual(per_run * 2 * 30, sp["monthly_call_cap"])
        self.assertLessEqual(sp["monthly_call_cap"], 250 * 0.8)

    def test_date_pairs(self):
        from datetime import date
        pairs = serpapi.date_pairs(date(2027, 4, 4), date(2027, 4, 14), nights=7, step_days=4)
        self.assertEqual(pairs, [("2027-04-04", "2027-04-11"), ("2027-04-08", "2027-04-15"),
                                 ("2027-04-12", "2027-04-19")])

    def test_parse_flights_cheapest_with_typical_range(self):
        data = {"best_flights": [{"price": 7_200_000, "flights": [
                    {"airline": "Korean Air", "flight_number": "KE 628", "arrival_airport": {"id": "ICN"}}]}],
                "other_flights": [{"price": 6_100_000, "flights": [
                    {"airline": "Garuda Indonesia", "flight_number": "GA 878", "arrival_airport": {"id": "ICN"}}]},
                    {"price": 5_500_000, "flights": [
                        {"airline": "Scoot", "flight_number": "TR 277", "arrival_airport": {"id": "SIN"}},
                        {"airline": "Scoot", "flight_number": "TR 898", "arrival_airport": {"id": "ICN"}}]}],
                "price_insights": {"typical_price_range": [6_000_000, 8_000_000], "price_level": "low"}}
        o, = serpapi.parse_flights(data, "JKT", "SEL", "2027-04-04", "2027-04-11", "idr")
        self.assertEqual((o.route, o.price, o.extra["airline"], o.extra["transfers"]), ("JKT-SEL", 5_500_000, "TR", 1))
        self.assertEqual(o.extra["google_typical"], [6_000_000, 8_000_000])
        from alerts import format_alert
        msg = format_alert([{"offer": o, "reasons": ["x"], "vs_usual_pct": None, "usual": None}])
        self.assertIn("Google: typical 6,000,000–8,000,000 (now: low)", msg)

    def test_empty_results_are_free(self):
        self.assertTrue(serpapi.is_free_error(ProviderError('serpapi: Empty results for departure_id: "CGK"')))
        self.assertFalse(serpapi.is_free_error(ProviderError("timeout")))


class RouteListTests(unittest.TestCase):
    def test_destination_list_expands(self):
        routes = main.expand_routes([ANY, {**ANY, "destination": ["sel", "TYO"], "max_price": 5}])
        self.assertEqual([main.route_name(r) for r in routes], ["JKT-*", "JKT-SEL", "JKT-TYO"])
        self.assertEqual(routes[2]["max_price"], 5)

    def test_shipped_config_is_within_call_cap(self):
        cfg = main.yaml.safe_load(open(os.path.join(main.HERE, "config.yaml"), encoding="utf-8"))
        per_month = len(main.expand_routes(cfg["routes"])) * 3 * 2 * 31   # 3 months, 2 runs/day
        self.assertLessEqual(per_month, cfg["providers"]["travelpayouts"]["monthly_call_cap"])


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
CITY_NAMES = {"JKT": "Jakarta", "DPS": "Denpasar", "SIN": "Singapore", "KUL": "Kuala Lumpur", "NRT": "Tokyo"}
CITIES = {c: {"country": k, "name": CITY_NAMES[c]} for c, k in COUNTRIES.items()}
LCC = ["QZ", "AK", "TR", "JT", "QG"]


def grouped(*offers, bcfg=None):
    import baggage
    import destinations
    offers = list(offers)
    destinations.annotate(offers, CITIES)
    baggage.classify(offers, LCC, COUNTRIES, "ID", True)
    baggage.annotate_bag_fees(offers, bcfg or {"bag_fee_estimate": 600_000})
    return offers


class CityNameTests(unittest.TestCase):
    def test_place_label(self):
        from providers import reference
        self.assertEqual(reference.place_label("DPS", CITIES), "Denpasar (DPS)")
        self.assertEqual(reference.place_label("XYZ", CITIES), "XYZ")

    def test_parse_cities(self):
        from providers import reference
        rows = [{"code": "DPS", "country_code": "ID", "name": "Denpasar"},
                {"code": "NRT", "country_code": "JP", "name": None, "name_translations": {"en": "Tokyo"}},
                {"code": "BAD"}]
        self.assertEqual(reference.parse_cities(rows), {"DPS": {"country": "ID", "name": "Denpasar"},
                                                        "NRT": {"country": "JP", "name": "Tokyo"}})

    def test_alert_uses_city_names_and_google_link_uses_names(self):
        from alerts import format_alert
        o, = grouped(offer(1_000_000, dest="DPS"))
        msg = format_alert([{"offer": o, "reasons": ["x"], "vs_usual_pct": None, "usual": None}], {}, CITIES)
        self.assertIn("Jakarta (JKT) → Denpasar (DPS)", msg)
        self.assertIn("Flights%20from%20Jakarta%20to%20Denpasar", msg)


class HealthTests(unittest.TestCase):
    def test_warns_once_after_threshold_then_recovers(self):
        import health
        h = {}
        self.assertIsNone(health.update(h, calls=3, fares=0, errors=3, threshold=3))
        self.assertIsNone(health.update(h, calls=3, fares=0, errors=0, threshold=3))
        self.assertIn("no fares for 3 runs", health.update(h, calls=3, fares=0, errors=3, threshold=3))
        self.assertIsNone(health.update(h, calls=3, fares=0, errors=3, threshold=3))   # no repeat
        self.assertIn("back", health.update(h, calls=3, fares=50, errors=0, threshold=3))
        self.assertIsNone(health.update(h, calls=3, fares=50, errors=0, threshold=3))

    def test_capped_or_tokenless_runs_do_not_count(self):
        import health
        h = {}
        for _ in range(5):
            self.assertIsNone(health.update(h, calls=0, fares=0, errors=0, threshold=3))
        self.assertEqual(h.get("bad_runs", 0), 0)


class AlternativeDatesTests(unittest.TestCase):
    def test_lists_other_dates_within_pct(self):
        best = offer(1_000_000)
        others = [offer(1_050_000, dep="2027-05-12", ret="2027-05-18"),
                  offer(1_090_000, dep="2027-05-20", ret="2027-05-26"),
                  offer(1_200_000, dep="2027-05-22", ret="2027-05-28"),   # > 10% dearer: excluded
                  offer(900_000, dest="SIN")]                              # other route: excluded
        alts = rules.alternatives([best] + others, best, n=3, within_pct=10)
        self.assertEqual([a.price for a in alts], [1_050_000, 1_090_000])


class DestinationFilterTests(unittest.TestCase):
    def offers(self):
        return grouped(offer(1, dest="DPS"), offer(2, dest="SIN"), offer(3, dest="NRT"), offer(4, dest="XYZ"))

    def test_no_filters_keeps_all(self):
        import destinations
        self.assertEqual(len(destinations.filter_offers(self.offers(), {})), 4)

    def test_include_region(self):
        import destinations
        kept = destinations.filter_offers(self.offers(), {"include_regions": ["southeast_asia"]})
        self.assertEqual(sorted(o.destination for o in kept), ["DPS", "SIN"])

    def test_include_region_plus_country_and_excludes(self):
        import destinations
        kept = destinations.filter_offers(self.offers(), {"include_regions": ["southeast_asia"],
                                                          "include_countries": ["JP"], "exclude_cities": ["SIN"]})
        self.assertEqual(sorted(o.destination for o in kept), ["DPS", "NRT"])
        kept = destinations.filter_offers(self.offers(), {"exclude_countries": ["JP"]})
        self.assertNotIn("NRT", [o.destination for o in kept])

    def test_region_cap_triggers_alert(self):
        fares = grouped(offer(1_800_000, dest="SIN", airline="SQ"), offer(1_800_000, dest="NRT", airline="GA"))
        got = rules.evaluate(fares, [], empty_state(), NO_MAX, acfg(), NOW, region_caps={"southeast_asia": 2_000_000})
        self.assertEqual([a["offer"].destination for a in got], ["SIN"])
        self.assertIn("southeast asia cap", got[0]["reasons"][0])


class BagFeeTests(unittest.TestCase):
    def test_fee_added_only_to_nobag_fares(self):
        lcc_intl, fsc = grouped(offer(900_000, dest="SIN", airline="TR"), offer(2_000_000, dest="SIN", airline="SQ"),
                                bcfg={"bag_fee_estimate": 600_000, "bag_fee_by_airline": {"TR": 700_000}})
        self.assertEqual(lcc_intl.extra["bag_fee"], 700_000)
        self.assertNotIn("bag_fee", fsc.extra)
        import baggage
        self.assertIn("With bag ≈ 1,600,000", baggage.bag_note(lcc_intl))

    def test_domestic_lcc_gets_no_fee(self):
        o, = grouped(offer(900_000, dest="DPS", airline="QZ"))
        self.assertNotIn("bag_fee", o.extra)


class DigestTests(unittest.TestCase):
    def test_due_on_weekday_once_per_week(self):
        import digest
        sunday = datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc)
        st = {}
        self.assertFalse(digest.is_due({"weekday": "sunday"}, st, NOW))        # Thursday
        self.assertTrue(digest.is_due({"weekday": "sunday"}, st, sunday))
        digest.mark_sent(st, sunday)
        self.assertFalse(digest.is_due({"weekday": "sunday"}, st, sunday + timedelta(hours=12)))
        self.assertTrue(digest.is_due({"weekday": "sunday"}, st, sunday + timedelta(days=7)))
        self.assertFalse(digest.is_due({"enabled": False}, {}, sunday))

    def test_build_lists_both_groups_and_discounts(self):
        import digest
        fares = grouped(offer(1_000_000, dest="DPS", airline="GA"), offer(900_000, dest="SIN", airline="TR"))
        route_best = rules.cheapest_per_route(fares)
        h = history(30, days=20, price=2_000_000, route="JKT-DPS")
        text, chart_routes = digest.build(route_best, h, NOW, CITIES, {"GA": "Garuda Indonesia"}, acfg())
        self.assertIn("Denpasar (DPS)", text)
        self.assertIn("Garuda Indonesia (GA)", text)
        self.assertIn("NOT included", text)
        self.assertIn("≈1,500,000 with bag", text)
        self.assertIn("Furthest below usual", text)
        self.assertEqual(sorted(chart_routes), ["JKT-DPS", "JKT-SIN (LCC)"])

    def test_chart_png(self):
        import charts
        h = history(30, days=20, price=2_000_000, route="JKT-DPS")
        png = charts.price_chart(h, ["JKT-DPS"], {"JKT-DPS": "Denpasar (DPS)"}, NOW)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIsNone(charts.price_chart([], ["JKT-DPS"], {}, NOW))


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
                              (main.reference, ("load_cities", CITIES))):
            p = mock.patch.object(target, value[0], return_value=value[1])
            p.start()
            self.addCleanup(p.stop)

    def test_watch_3_months_but_alert_only_4_plus(self):
        tmp = tempfile.mkdtemp()
        cfg = main.yaml.safe_load(open(os.path.join(main.HERE, "config.yaml"), encoding="utf-8"))
        cfg["routes"][0]["max_price"] = 2_000_000          # make every fare alert-worthy
        cfg["providers"]["serpapi"]["enabled"] = False
        cfg_path = os.path.join(tmp, "config.yaml")
        main.yaml.safe_dump(cfg, open(cfg_path, "w", encoding="utf-8"))
        state_dir = os.path.join(tmp, "state")
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1"}
        fares = [offer(400_000, dest="NRT", dep="2027-02-20", ret="2027-02-26"),   # < 3 months: not watched
                 offer(500_000, dest="DPS", dep="2027-03-20", ret="2027-03-26"),   # 3-4 months: recorded only
                 offer(1_000_000, dest="SIN", dep="2027-04-03", ret="2027-04-09")]  # 4 months: can alert
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=fares) as fm, \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            main.main(["--state-dir", state_dir, "--config", cfg_path])
        # NOW = Dec 3 2026 -> watch Mar 3 .. Jun 3 2027, one call per route per month
        self.assertEqual(sorted({c[0][1] for c in fm.call_args_list}), ["2027-03", "2027-04", "2027-05", "2027-06"])
        self.assertEqual(len(fm.call_args_list), len(main.expand_routes(cfg["routes"])) * 4)
        rows = read_history(os.path.join(state_dir, "history.csv"))
        self.assertEqual(sorted(r["route"] for r in rows), ["JKT-DPS", "JKT-SIN"])
        alert_texts = [c.kwargs["json"]["text"] for c in post.call_args_list if "Low fare alert" in c.kwargs["json"]["text"]]
        self.assertEqual(len(alert_texts), 1)
        self.assertIn("SIN", alert_texts[0])
        self.assertNotIn("DPS", alert_texts[0])

    def test_explore_and_flight_checks_rotate_and_record(self):
        tmp = tempfile.mkdtemp()
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1", "SERPAPI_KEY": "k"}
        seoul = {"best_flights": [{"price": 6_000_000, "flights": [{"airline": "Korean Air", "flight_number": "KE 628"}]}]}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=[]), \
             mock.patch.object(main.reference, "load_airport_cities", return_value=AIRPORT_CITY), \
             mock.patch.object(serpapi, "explore", return_value=EXPLORE_JP) as ex, \
             mock.patch.object(serpapi, "flights_search", return_value=seoul) as fs, \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            self.assertEqual(main.main(["--state-dir", tmp]), 0)
            first_areas = [c[0][1] for c in ex.call_args_list]
            first_dates = [(c[0][1], c[0][2]) for c in fs.call_args_list]
            ex.reset_mock()
            fs.reset_mock()
            main.main(["--state-dir", tmp])
            second_areas = [c[0][1] for c in ex.call_args_list]
            second_dates = [(c[0][1], c[0][2]) for c in fs.call_args_list]
        self.assertEqual((len(first_areas), len(second_areas)), (2, 2))
        self.assertNotEqual(first_areas, second_areas)            # explore rotation moved on
        self.assertEqual((first_dates, second_dates),              # cities alternate, CGK departure
                         ([("ICN", "2027-03-03")], [("TAS", "2027-03-03")]))
        self.assertEqual(fs.call_args_list[0][0][0], "CGK")
        import json
        usage = json.load(open(os.path.join(tmp, "usage.json")))
        self.assertEqual(usage["calls"]["serpapi"], 6)
        routes = {r["route"] for r in read_history(os.path.join(tmp, "history.csv"))}
        self.assertIn("JKT-TYO", routes)
        self.assertIn("JKT-OSA (LCC)", routes)                      # Scoot to Japan = no-bag group
        self.assertIn("JKT-SEL", routes)

    def test_empty_explore_search_not_counted(self):
        tmp = tempfile.mkdtemp()
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1", "SERPAPI_KEY": "k"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=[]), \
             mock.patch.object(main.reference, "load_airport_cities", return_value=AIRPORT_CITY), \
             mock.patch.object(serpapi, "explore", side_effect=ProviderError("serpapi: Empty results for x")), \
             mock.patch.object(serpapi, "flights_search", return_value={}), \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            main.main(["--state-dir", tmp])
        import json
        self.assertEqual(json.load(open(os.path.join(tmp, "usage.json")))["calls"]["serpapi"], 1)  # flight check only

    def test_explore_stops_at_cap(self):
        tmp = tempfile.mkdtemp()
        import json
        os.makedirs(tmp, exist_ok=True)
        json.dump({"month": NOW.strftime("%Y-%m"), "calls": {"serpapi": 199}, "warned": ["serpapi"],
                   "last_heartbeat": NOW.strftime("%Y-%m")}, open(os.path.join(tmp, "usage.json"), "w"))
        env = {"TRAVELPAYOUTS_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1", "SERPAPI_KEY": "k"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(travelpayouts, "fetch_month", return_value=[]), \
             mock.patch.object(main.reference, "load_airport_cities", return_value=AIRPORT_CITY), \
             mock.patch.object(serpapi, "explore", return_value=EXPLORE_JP) as ex, \
             mock.patch.object(serpapi, "flights_search", return_value={}) as fs, \
             mock.patch("alerts.requests.post") as post:
            post.return_value.ok = True
            main.main(["--state-dir", tmp])
        self.assertEqual(ex.call_count, 1)                          # 199 -> 200, then hard stop
        self.assertEqual(fs.call_count, 0)
        self.assertEqual(json.load(open(os.path.join(tmp, "usage.json")))["calls"]["serpapi"], 200)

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
