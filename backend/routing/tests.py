"""Unit tests for the risk rules, checkpoint sampling, ranking and the plan endpoint.

Run: python manage.py test routing
External APIs are mocked, so the tests are fast and offline.
"""
import json
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.test import SimpleTestCase

from . import geo, planner, risk, services
from .risk import HIGH, LOW, MODERATE, NO_TRAVEL, SEVERE


class WindRulesTest(SimpleTestCase):
    def test_thresholds(self):
        cases = [(0, LOW), (24.9, LOW), (25, MODERATE), (34.9, MODERATE), (35, HIGH),
                 (44.9, HIGH), (45, SEVERE), (54.9, SEVERE), (55, NO_TRAVEL), (80, NO_TRAVEL)]
        for mph, level in cases:
            self.assertEqual(risk.wind_level(mph), level, mph)


class RainSnowRulesTest(SimpleTestCase):
    def test_rain(self):
        cases = [(0, LOW), (0.09, LOW), (0.10, MODERATE), (0.25, HIGH), (0.50, SEVERE),
                 (1.00, SEVERE), (1.01, NO_TRAVEL)]
        for v, level in cases:
            self.assertEqual(risk.rain_level(v), level, v)

    def test_snow(self):
        cases = [(0, LOW), (0.49, LOW), (0.5, MODERATE), (1.0, HIGH), (2.0, SEVERE),
                 (3.0, SEVERE), (3.1, NO_TRAVEL)]
        for v, level in cases:
            self.assertEqual(risk.snow_level(v), level, v)


class LoadRulesTest(SimpleTestCase):
    def test_55_mph_no_travel_any_load(self):
        self.assertEqual(risk.load_adjusted_wind_level(55, 0), NO_TRAVEL)

    def test_45_54_heavy_is_no_travel(self):
        self.assertEqual(risk.load_adjusted_wind_level(50, 30_001), NO_TRAVEL)
        self.assertEqual(risk.load_adjusted_wind_level(50, 30_000), SEVERE)  # not > 30,000

    def test_35_44_very_heavy_is_severe(self):
        self.assertEqual(risk.load_adjusted_wind_level(40, 40_001), SEVERE)
        self.assertEqual(risk.load_adjusted_wind_level(40, 40_000), HIGH)

    def test_light_wind_unaffected_by_load(self):
        self.assertEqual(risk.load_adjusted_wind_level(20, 80_000), LOW)

    def test_overall_is_worst_condition(self):
        c = risk.classify(wind_mph=10, rain_in_hr=0.3, snow_in_hr=0.6, load_lb=10_000)
        self.assertEqual(c["level"], HIGH)
        self.assertEqual(c["drivers"], ["rain"])


class RankingTest(SimpleTestCase):
    def route(self, rid, miles_by_level, duration):
        rr = risk.RouteRisk()
        for level, miles in enumerate(miles_by_level):
            if miles:
                rr.add(level, miles)
        return {"id": rid, "duration_s": duration,
                "risk": {"miles_by_level": rr.miles_by_level, "average": rr.average}}

    def test_fewest_severe_beats_faster(self):
        a = self.route("A", [100, 0, 0, 20, 0], 3600)
        b = self.route("B", [100, 0, 50, 0, 0], 7200)
        self.assertEqual(sorted([a, b], key=risk.ranking_key)[0]["id"], "B")

    def test_then_fewest_high(self):
        a = self.route("A", [100, 0, 30, 0, 0], 3600)
        b = self.route("B", [100, 40, 10, 0, 0], 7200)
        self.assertEqual(sorted([a, b], key=risk.ranking_key)[0]["id"], "B")

    def test_then_average_then_time(self):
        a = self.route("A", [100, 50, 0, 0, 0], 3600)
        b = self.route("B", [150, 0, 0, 0, 0], 7200)
        self.assertEqual(sorted([a, b], key=risk.ranking_key)[0]["id"], "B")
        c = self.route("C", [150, 0, 0, 0, 0], 5000)
        self.assertEqual(sorted([b, c], key=risk.ranking_key)[0]["id"], "C")

    def test_no_travel_is_worst(self):
        a = self.route("A", [100, 0, 0, 0, 1], 3600)
        b = self.route("B", [100, 0, 0, 90, 0], 7200)
        self.assertEqual(sorted([a, b], key=risk.ranking_key)[0]["id"], "B")


class CheckpointTest(SimpleTestCase):
    # straight line north along a meridian: 1 degree latitude ~= 69.09 miles
    coords = [(40.0 + i * 0.1, -100.0) for i in range(11)]  # ~69 miles
    seg_s = [600.0] * 10  # 100 minutes total

    def test_interval_and_destination(self):
        cps, total, secs = geo.sample_checkpoints(self.coords, self.seg_s, 10)
        miles = [c["mile"] for c in cps]
        self.assertEqual(miles[:7], [0, 10, 20, 30, 40, 50, 60])
        self.assertAlmostEqual(miles[-1], total, places=1)
        self.assertAlmostEqual(secs, 6000)

    def test_covered_miles_sum_to_length(self):
        for interval in planner.ALLOWED_INTERVALS:
            cps, total, _ = geo.sample_checkpoints(self.coords, self.seg_s, interval)
            self.assertAlmostEqual(sum(c["covers_mi"] for c in cps), total, places=6)

    def test_eta_interpolates_and_uses_truck_factor(self):
        cps, total, _ = geo.sample_checkpoints(self.coords, self.seg_s, 10, time_factor=1.5)
        mid = cps[3]  # 30 miles along a ~69 mile, 100 min trip
        self.assertAlmostEqual(mid["elapsed_s"], 6000 * 1.5 * 30 / total, delta=5)


def fake_routes(origin, dest, wanted=3):
    def line(lon_offset, minutes):
        coords = [(40.0 + i * 0.1, -100.0 + lon_offset) for i in range(11)]
        return {"coords": coords, "seg_s": [minutes * 6.0] * 10, "distance_m": 111_000, "duration_s": minutes * 60.0}
    return [line(0, 100), line(0.5, 110), line(-0.5, 120)]


def fake_weather(points, start, end, cell_deg=0.05):
    """Storm (50 mph wind) only on the western route (lon -100.5)."""
    hours = int((end - start).total_seconds() // 3600) + 1
    def key_of(lat, lon):
        return (round(lat, 1), round(lon, 1))
    out = {}
    for lat, lon in points:
        k = key_of(lat, lon)
        wind = 50.0 if abs(lon - (-100.5)) < 0.05 else 10.0
        out[k] = {"times": [start + timedelta(hours=h) for h in range(hours)],
                  "wind": [wind] * hours, "rain": [0.0] * hours, "snow": [0.0] * hours}
    return out, key_of


class PlanEndpointTest(SimpleTestCase):
    def body(self, **over):
        b = {"origin": "40,-100", "destination": "41,-100",
             "departure": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
             "load_lb": 35_000, "interval_mi": 10}
        b.update(over)
        return b

    @mock.patch.object(services, "get_hourly_weather", side_effect=fake_weather)
    @mock.patch.object(services, "get_routes", side_effect=fake_routes)
    def test_plan_recommends_route_avoiding_storm(self, *_):
        r = self.client.post("/api/plan", data=json.dumps(self.body()), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(len(data["routes"]), 3)
        by_id = {x["id"]: x for x in data["routes"]}
        # route A (fastest, calm) wins; C (lon -100.5) is No Travel for a 35,000 lb load at 50 mph
        self.assertEqual(data["recommended_id"], "A")
        self.assertGreater(by_id["C"]["risk"]["miles_by_level"][NO_TRAVEL], 0)
        self.assertEqual(len(data["heatmap"]["values"][0]), 49)

    def test_validation_errors(self):
        for bad in ({"interval_mi": 15}, {"load_lb": -5}, {"departure": "not a date"}, {"origin": ""}):
            r = self.client.post("/api/plan", data=json.dumps(self.body(**bad)), content_type="application/json")
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn("error", r.json())

    def test_past_departure_rejected(self):
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        with mock.patch.object(services, "get_routes", side_effect=fake_routes):
            r = self.client.post("/api/plan", data=json.dumps(self.body(departure=past)), content_type="application/json")
        self.assertEqual(r.status_code, 400)
