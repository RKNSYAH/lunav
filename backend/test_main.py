import unittest
from unittest.mock import ANY, patch

import requests
from fastapi.testclient import TestClient
from spiceypy.utils.exceptions import SpiceyError

import main
from terrain import TerrainDataError


class LunarEndpointTests(unittest.TestCase):
    def setUp(self):
        self.initialize = self.enterContext(patch("main.initialize_spice_kernels"))
        self.client = self.enterContext(TestClient(main.app))
        self.launch_site_id = next(iter(main.ls.launch_sites))
        self.flight_request = {
            "launch_site_id": self.launch_site_id,
            "landing_site": [10, 20],
        }

    def test_existing_routes_and_startup(self):
        self.initialize.assert_called_once_with()
        self.assertEqual(self.client.get("/health").json(), {"status": "healthy"})
        self.assertEqual(self.client.get("/launch_sites").json(), main.ls.launch_sites)

    def test_launch_site_coordinates(self):
        response = self.client.get(f"/launch_site_coordinates/{self.launch_site_id}")
        site = main.ls.launch_sites[self.launch_site_id]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "latitude": site["latitude"], "longitude": site["longitude"]
        })
        self.assertEqual(self.client.get("/launch_site_coordinates/missing").status_code, 404)

    def test_moon_samples_remain_aligned(self):
        with patch("main.get_moon_positions", return_value=[["utc", [1, 2, 3]]]) as positions:
            with patch("main.get_moon_orientation", return_value=[["utc", [[1]]]]) as orientation:
                response = self.client.get("/moon_positions", params={"et": 123})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "positions": [["utc", [1, 2, 3]]], "orientation": [["utc", [[1]]]]
        })
        positions.assert_called_once_with(123.0)
        orientation.assert_called_once_with(123.0)

    def test_moon_orientation_defaults_to_now(self):
        with patch("main.spice.str2et", return_value=123) as convert:
            with patch("main.get_moon_orientation", return_value=[]) as orientation:
                response = self.client.get("/moon_orientation")
        self.assertEqual(response.json(), {"orientation": []})
        convert.assert_called_once()
        orientation.assert_called_once_with(123)

    def test_feasible_flight_opportunities(self):
        candidates = [{"feasibility": "infeasible"}, {
            "feasibility": "feasible", "liftoff_utc": "2026-11-15T12:00:00.0"
        }]
        weather = {candidates[1]["liftoff_utc"]: {"status": "not_assessed"}}
        with patch("main.find_flight_opportunities", return_value=candidates) as search:
            with patch("main.get_launch_weather", return_value=weather) as forecast:
                response = self.client.post("/flight_opportunities", json=self.flight_request)
        self.assertEqual(response.json(), {
            "opportunities": [{**candidates[1], "weather": {"status": "not_assessed"}}],
            "diagnostics": {},
        })
        site = main.ls.launch_sites[self.launch_site_id]
        forecast.assert_called_once_with(
            [candidates[1]["liftoff_utc"]], site["latitude"], site["longitude"]
        )
        search.assert_called_once_with(
            self.launch_site_id, (10.0, 20.0), main.mission_profile, diagnostics={},
            start_utc=ANY, feasible_only=True,
        )

    def test_closest_opportunity_is_earliest_feasible(self):
        candidates = [
            {"liftoff_utc": "2026-11-15T00:00:00", "feasibility": "infeasible"},
            {"liftoff_utc": "2026-11-17T00:00:00", "feasibility": "feasible"},
            {"liftoff_utc": "2026-11-16T00:00:00", "feasibility": "feasible"},
        ]
        with patch("main.find_flight_opportunities", return_value=candidates):
            response = self.client.post("/closest_flight_opportunity", json=self.flight_request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), candidates[2])

    def test_no_feasible_opportunities(self):
        for candidates in ([], [{"feasibility": "infeasible"}]):
            with self.subTest(candidates=candidates):
                with patch("main.find_flight_opportunities", return_value=candidates):
                    response = self.client.post(
                        "/closest_flight_opportunity", json=self.flight_request
                    )
                self.assertEqual(response.status_code, 404)

    def test_unknown_launch_site(self):
        with patch("main.find_flight_opportunities") as search:
            for route in ("/flight_opportunities", "/closest_flight_opportunity"):
                response = self.client.post(route, json={
                    **self.flight_request, "launch_site_id": "missing"
                })
                self.assertEqual(response.status_code, 404)
        search.assert_not_called()

    def test_flight_trajectory(self):
        trajectory = [[123, [1, 2, 3, 4, 5, 6]]]
        with patch("main.get_flight_trajectory", return_value=trajectory) as calculate:
            response = self.client.post("/flight_trajectory", json={
                "spacecraft_id": -100, "et": [123]
            })
        self.assertEqual(response.json(), {"trajectory": trajectory})
        calculate.assert_called_once_with(-100, [123.0])

    def test_site_angle_preserves_azimuth_elevation_order_and_height(self):
        with patch("main.site_angle", return_value=(270, -15)) as calculate:
            with patch("main.validate_site_angles") as validate:
                response = self.client.get("/site_angle", params={
                    "target": "EARTH", "et": 123, "lat": 10, "lon": 20, "height": 1500
                })
        self.assertEqual(response.json(), {
            "azimuth": 270, "elevation": -15, "validated": None
        })
        calculate.assert_called_once_with("EARTH", 123.0, 10.0, 20.0, 1500.0)
        validate.assert_not_called()

    def test_site_angle_checks_earth_observations_internally(self):
        for target in ("EARTH", "earth", "399"):
            for valid in (True, False):
                with self.subTest(target=target, valid=valid):
                    with patch("main.site_angle", return_value=(270, -15)):
                        with patch("main.validate_site_angles", return_value=valid) as validate:
                            response = self.client.get("/site_angle", params={
                                "target": target, "et": 123, "lat": 10, "lon": 20
                            })
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {
                        "azimuth": 270, "elevation": -15, "validated": valid
                    })
                    validate.assert_called_once_with(270, -15, 123.0, 10.0, 20.0)

    def test_site_angle_does_not_validate_other_targets_against_earth(self):
        with patch("main.site_angle", return_value=(180, 45)):
            with patch("main.validate_site_angles") as validate:
                response = self.client.get("/site_angle", params={
                    "target": "SUN", "et": 123, "lat": 10, "lon": 20
                })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "azimuth": 180, "elevation": 45, "validated": None
        })
        validate.assert_not_called()

    def test_site_angle_horizons_failure_returns_bad_gateway(self):
        errors = (
            requests.Timeout(), ValueError("invalid data"), KeyError("result"),
            IndexError("missing columns"), UnboundLocalError("no samples"),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                with patch("main.site_angle", return_value=(270, -15)):
                    with patch("main.validate_site_angles", side_effect=error):
                        response = self.client.get("/site_angle", params={
                            "target": "EARTH", "et": 123, "lat": 10, "lon": 20
                        })
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json(), {"detail": "JPL Horizons validation failed."})

    def test_site_angle_validation_is_not_exposed(self):
        self.assertEqual(self.client.post("/validate_site_angles", json={}).status_code, 404)
        self.assertNotIn("/validate_site_angles", self.client.get("/openapi.json").json()["paths"])

    def test_spice_failure_returns_bad_request(self):
        with patch("main.get_flight_trajectory", side_effect=SpiceyError(short="SPKINSUFFDATA")):
            response = self.client.post("/flight_trajectory", json={
                "spacecraft_id": -100, "et": [123]
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("SPKINSUFFDATA", response.json()["detail"])

    def test_visibility_routes_share_validated_query_parameters(self):
        for route, function in (
            ("/earth_visibility", "check_earth_visibility"),
            ("/sunlight", "check_sunlight"),
        ):
            with self.subTest(route=route):
                result = {"visible": None, "coverage_complete": False}
                with patch(f"main.{function}", return_value=result) as check:
                    response = self.client.get(route, params={
                        "et": 123, "lat": -89.5, "lon": 20, "observer_height_m": 10,
                    })
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), result)
                check.assert_called_once_with(
                    et=123.0, lat=-89.5, lon=20.0, observer_height_m=10.0,
                    max_distance_m=120_000.0,
                )

    def test_visibility_search_distance_can_be_configured(self):
        with patch("main.check_sunlight", return_value={}) as check:
            response = self.client.get("/sunlight", params={
                "et": 123, "lat": -89.5, "lon": 20, "max_distance_m": 3000,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(check.call_args.kwargs["max_distance_m"], 3000)
        self.assertEqual(check.call_args.kwargs["observer_height_m"], 0)

    def test_visibility_terrain_failure_returns_service_unavailable(self):
        for route, function in (
            ("/earth_visibility", "check_earth_visibility"),
            ("/sunlight", "check_sunlight"),
        ):
            with self.subTest(route=route):
                with patch(f"main.{function}", side_effect=TerrainDataError("DEM unavailable")):
                    response = self.client.get(route, params={
                        "et": 123, "lat": -89.5, "lon": 20,
                    })
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "DEM unavailable"})

    def test_visibility_query_schema(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        for route in ("/earth_visibility", "/sunlight"):
            operation = paths[route]["get"]
            self.assertNotIn("requestBody", operation)
            self.assertEqual(
                {param["name"] for param in operation["parameters"]},
                {"et", "lat", "lon", "observer_height_m", "max_distance_m"},
            )

    def test_invalid_visibility_queries_are_rejected(self):
        cases = [
            {"lat": -91}, {"lon": 181}, {"et": "nan"},
            {"observer_height_m": -1}, {"observer_height_m": "inf"},
            {"max_distance_m": 0}, {"max_distance_m": 120001},
            {"max_distance_m": "nan"},
        ]
        for route, function in (
            ("/earth_visibility", "check_earth_visibility"),
            ("/sunlight", "check_sunlight"),
        ):
            with patch(f"main.{function}") as check:
                for changes in cases:
                    with self.subTest(route=route, changes=changes):
                        response = self.client.get(route, params={
                            "et": 123, "lat": -89.5, "lon": 20, **changes
                        })
                        self.assertEqual(response.status_code, 422)
                self.assertEqual(self.client.get(route).status_code, 422)
            check.assert_not_called()

    def test_invalid_inputs_are_rejected(self):
        requests_to_check = [
            ("post", "/flight_opportunities", {"json": {
                **self.flight_request, "landing_site": [91, 20]
            }}),
            ("post", "/flight_opportunities", {"json": {
                **self.flight_request, "landing_site": [10, -181]
            }}),
            ("post", "/flight_trajectory", {"json": {"spacecraft_id": -100, "et": []}}),
            ("post", "/flight_trajectory", {"json": {"spacecraft_id": -100, "et": ["nan"]}}),
            ("get", "/site_angle", {"params": {
                "target": "EARTH", "et": 123, "lat": -91, "lon": 20
            }}),
            ("get", "/moon_orientation", {"params": {"et": "nan"}}),
        ]
        for method, route, kwargs in requests_to_check:
            with self.subTest(route=route, kwargs=kwargs):
                response = getattr(self.client, method)(route, **kwargs)
                self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
