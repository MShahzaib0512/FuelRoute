import gzip
import io
import json
from decimal import Decimal
from unittest.mock import patch

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase

from planner.locations import US_STATE_CODES, Station, get_coordinates, load_stations
from planner.routing import Route, find_nearby_stations
from planner.views import EXAMPLE_TRIP


class DataTests(SimpleTestCase):
    def test_prices(self):
        """Expect 6,626 distinct US stations and the lowest price for ID 128."""
        stations = load_stations()
        self.assertIs(stations, load_stations())
        self.assertEqual(len(stations), 6626)
        self.assertTrue(all(station.state in US_STATE_CODES for station in stations))
        self.assertEqual(len({station.id for station in stations}), 6626)
        self.assertEqual(
            next(station.price_per_gallon for station in stations if station.id == 128),
            Decimal("3.349"),
        )

    def test_locations(self):
        """Check that city, ZIP and coordinate inputs return longitude first."""
        self.assertEqual(get_coordinates("dallas tx"), get_coordinates("Dallas, TX"))
        self.assertEqual(get_coordinates("75201"), (-96.8044, 32.7904))
        self.assertEqual(
            get_coordinates({"lat": 40.71, "lon": -74.01}), (-74.01, 40.71)
        )

    def test_repeated_road_point(self):
        """A zero-length road section still has a valid mile marker."""
        route = Route(
            np.array([[-90, 39], [-89, 39], [-89, 39], [-88, 39]]),
            np.array([0, 80, 80, 200]),
        )
        station = Station(
            1, "Test", "I-55", "Test", "IL", Decimal(3), (-89, 39), "test"
        )
        stops = find_nearby_stations(route, [station])
        self.assertEqual([stop.mile for stop in stops], [80])

    def test_project_by_road_distance(self):
        """Expect only the cheaper nearby station at mile 140, 0.69 miles away."""
        route = Route(
            np.array([[-90, 39], [-89, 39], [-88, 39]]), np.array([0, 80, 200])
        )

        def make_station(station_id, price_per_gallon, latitude):
            """Return a test station at the given latitude with the given ID and price."""
            return Station(
                station_id,
                "Test",
                "I-55",
                "Test",
                "IL",
                Decimal(price_per_gallon),
                (-88.5, latitude),
                "test",
            )

        stops = find_nearby_stations(
            route,
            [
                make_station(1, 4, 39.01),
                make_station(2, 3, 39.01),
                make_station(3, 2, 40),
            ],
        )
        self.assertEqual([stop.station.id for stop in stops], [2])
        self.assertAlmostEqual(float(stops[0].mile), 140)
        self.assertAlmostEqual(stops[0].distance_from_road_miles, 0.69)


class ApiTests(SimpleTestCase):
    def setUp(self):
        """Clear saved plans before each API test so requests start fresh."""
        cache.clear()

    def post(self, data):
        """Send data as JSON to /api/route/ and return the Django test response."""
        return self.client.post("/api/route/", data, content_type="application/json")

    @patch("planner.routing.urlopen")
    def test_live_call_then_cache(self, fetch):
        """Use a mock route and expect identical POST and GET plans from one fetch."""
        with gzip.open(settings.DATA / "dallas-chicago.json.gz", "rb") as route_file:
            fetch.return_value = io.BytesIO(route_file.read())
        response = self.post(EXAMPLE_TRIP)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["geometry"]["type"], "LineString")
        self.assertIn("annotations=distance", fetch.call_args.args[0].full_url)
        self.assertContains(self.client.get(data["map_url"]), "FuelRoute")
        self.assertEqual(self.client.get("/api/route/", EXAMPLE_TRIP).json(), data)
        self.assertEqual(fetch.call_count, 1)

    @patch("planner.routing.urlopen")
    def test_two_stop_plan_shares_road(self, fetch):
        """Compare both plans for one OSRM request and verify the limited map link."""
        with gzip.open(settings.DATA / "dallas-chicago.json.gz", "rb") as saved_trip:
            fetch.return_value = io.BytesIO(saved_trip.read())
        url = "/api/route/two-stops/"
        response = self.client.post(url, EXAMPLE_TRIP, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        limited = response.json()
        self.assertEqual(
            [stop["city"] for stop in limited["stops"]], ["Hooks", "Marion"]
        )
        self.assertEqual(limited["total_cost_usd"], 133.85)
        self.assertIn("max_stops=2", limited["map_url"])
        self.assertContains(self.client.get(limited["map_url"]), "FuelRoute")
        unlimited = self.post(EXAMPLE_TRIP).json()
        self.assertEqual(len(unlimited["stops"]), 4)
        self.assertEqual(unlimited["total_cost_usd"], 133.70)
        self.assertNotIn("max_stops", unlimited["map_url"])
        self.assertEqual(self.client.get(url, EXAMPLE_TRIP).json(), limited)
        fetch.assert_called_once()

    @patch("planner.routing.urlopen")
    def test_two_stop_limit(self, fetch):
        """Reject an impossible trip even with a station at every 500 miles."""
        url = "/api/route/two-stops/"
        self.assertEqual(self.client.get(url, {"start": "Dallas, TX"}).status_code, 400)
        fetch.assert_not_called()
        meters = 1609.344 * 1600
        fetch.return_value = io.BytesIO(
            json.dumps(
                {
                    "code": "Ok",
                    "routes": [
                        {
                            "distance": meters,
                            "legs": [{"annotation": {"distance": [meters]}}],
                            "geometry": {"coordinates": [[-96, 32], [-95, 33]]},
                        }
                    ],
                }
            ).encode()
        )
        response = self.client.get(url, EXAMPLE_TRIP)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"], "stop_limit")

    @patch("planner.routing.urlopen")
    def test_recorded_example(self, fetch):
        """Expect four stops and $133.70 from the example without calling OSRM."""
        data = self.client.get("/api/example/").json()
        self.assertEqual(data["source"], "recorded_osrm")
        self.assertEqual(data["distance_miles"], 963.227)
        self.assertEqual(data["total_cost_usd"], 133.70)
        self.assertEqual(len(data["stops"]), 4)
        self.assertAlmostEqual(
            sum(stop["cost_usd"] for stop in data["stops"]), data["total_cost_usd"]
        )
        previous_mile = 0
        gallons_left = 50
        for stop in data["stops"]:
            gallons_left -= (stop["mile"] - previous_mile) / 10
            self.assertGreaterEqual(gallons_left, -0.0001)
            gallons_left += stop["gallons"]
            self.assertLessEqual(gallons_left, 50.0001)
            previous_mile = stop["mile"]
        self.assertAlmostEqual(
            gallons_left - (data["distance_miles"] - previous_mile) / 10, 0, places=3
        )
        fetch.assert_not_called()

    @patch("planner.routing.urlopen")
    def test_validation(self, fetch):
        """Expect bad inputs to return client errors before any routing call."""
        for bad in [
            None,
            [],
            True,
            {},
            {"lat": 43.65, "lon": -79.38},
            "London, UK",
            "Toronto, ON",
            "00000",
            "Dallas, TX",
        ]:
            self.assertEqual(
                self.post({"start": "Dallas, TX", "finish": bad}).status_code, 400
            )
        self.assertEqual(self.post({"start": "Dallas, TX"}).status_code, 400)
        self.assertEqual(self.post("{").status_code, 400)
        self.assertEqual(self.client.post("/api/route/", {}).status_code, 415)
        self.assertEqual(self.client.put("/api/route/").status_code, 405)
        fetch.assert_not_called()

    @patch("planner.routing.urlopen")
    def test_short_trip(self, fetch):
        """Expect 40 gallons left and no purchases on a simulated 100-mile trip."""
        mock = {
            "code": "Ok",
            "routes": [
                {
                    "distance": 160934.4,
                    "legs": [{"annotation": {"distance": [160934.4]}}],
                    "geometry": {"coordinates": [[-96, 32], [-95, 33]]},
                }
            ],
        }
        fetch.return_value = io.BytesIO(json.dumps(mock).encode())
        data = self.post(
            {"start": {"lon": -96, "lat": 32}, "finish": {"lon": -95, "lat": 33}}
        ).json()
        self.assertEqual(data["total_cost_usd"], 0)
        self.assertEqual(data["remaining_gallons"], 40)
        self.assertEqual(data["stops"], [])

    @patch("planner.routing.urlopen")
    def test_failures_are_not_cached(self, fetch):
        """Expect each simulated failure to trigger a new request and its own status."""
        fetch.side_effect = [
            TimeoutError(),
            OSError(),
            io.BytesIO(b"invalid"),
            io.BytesIO(b'{"code":"NoRoute"}'),
        ]
        for expected in (504, 503, 502, 422):
            self.assertEqual(self.post(EXAMPLE_TRIP).status_code, expected)
