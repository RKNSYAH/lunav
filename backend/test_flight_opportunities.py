import json
from datetime import datetime, timezone, timedelta
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

import lunar_engine
import main


class FlightOpportunityTests(unittest.TestCase):
    def setUp(self):
        lunar_engine._moon_position_at.cache_clear()
        self.addCleanup(lunar_engine._moon_position_at.cache_clear)
        self.profile = {
            "launch": {"headings_deg": [70, 90, 110]},
            "search": {"days": 0, "step_minutes": 30},
            "transfer": {"duration_hours": [1], "approach_altitude_km": 100},
        }
        constants = {
            ("EARTH", "RADII"): np.array([6378.0, 6378.0, 6357.0]),
            ("MOON", "RADII"): np.full(3, 1737.0),
            ("EARTH", "GM"): np.array([398600.0]),
            ("MOON", "GM"): np.array([4902.8]),
        }
        self.enterContext(patch(
            "lunar_engine.spice.bodvrd",
            side_effect=lambda body, item, size: (size, constants[body, item]),
        ))
        self.enterContext(patch("lunar_engine.spice.str2et", return_value=0.0))
        self.enterContext(patch("lunar_engine.spice.et2utc", return_value="2026-11-15T00:00:00.0"))
        self.enterContext(patch("lunar_engine.spice.georec", return_value=np.array([6378.0, 0, 0])))
        self.enterContext(patch("lunar_engine.spice.pxform", return_value=np.eye(3)))
        self.enterContext(patch("lunar_engine.spice.sxform", return_value=np.eye(6)))
        self.enterContext(patch(
            "lunar_engine.spice.spkezr", return_value=(np.array([384400.0, 0, 0, 0, 0, 0]), 0),
        ))
        self.moon_position = self.enterContext(patch(
            "lunar_engine.spice.spkpos", return_value=(np.array([384400.0, 0, 0]), 0),
        ))
        insertion_state = np.array([6578.0, 0, 0, 0, 7.8, 0])
        self.insertion = self.enterContext(patch(
            "lunar_engine.estimate_parking_insertion", return_value=(300.0, insertion_state),
        ))
        self.enterContext(patch(
            "lunar_engine.spice.prop2b", side_effect=lambda mu, state, elapsed: state,
        ))
        self.departure = np.array([0, 10.9, 0])
        self.inbound = np.array([-1.0, 0.1, 0])
        self.solver = self.enterContext(patch(
            "lunar_engine.solve_lambert", return_value=(self.departure, self.inbound),
        ))

    def test_searches_configured_headings_and_serializes_real_engine_results(self):
        self.enterContext(patch("main.initialize_spice_kernels"))
        self.enterContext(patch("main.mission_profile", self.profile))
        with TestClient(main.app) as client:
            response = client.post("/flight_opportunities", json={
                "launch_site_id": "KSC_LC39A", "landing_site": [0, 0],
            })
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload["opportunities"]), 12)
        self.assertEqual({item["heading_deg"] for item in payload["opportunities"]}, {70, 90, 110})
        self.assertTrue(all(item["moon_collision"] is False for item in payload["opportunities"]))
        self.assertEqual([call.kwargs["heading_deg"] for call in self.insertion.call_args_list], [70, 90, 110])
        self.assertEqual(payload["diagnostics"], {
            "attempted": 12, "lambert_failed": 0, "delta_v_exceeded": 0,
            "outbound_arrival": 0, "moon_collision": 0, "feasible": 12,
        })

    def test_counts_each_candidates_first_rejection_and_keeps_bool_json_safe(self):
        self.profile["launch"]["headings_deg"] = [90]
        self.solver.side_effect = [
            ValueError("No solution"),
            (np.array([0, 20.0, 0]), self.inbound),
            (self.departure, -self.inbound),
            (self.departure, self.inbound),
        ]
        self.moon_position.return_value = (np.array([6578.0, 0, 0]), 0)
        diagnostics = {}
        results = lunar_engine.find_flight_opportunities(
            "KSC_LC39A", (0, 0), self.profile, diagnostics=diagnostics,
        )
        self.assertEqual(diagnostics, {
            "attempted": 4, "lambert_failed": 1, "delta_v_exceeded": 1,
            "outbound_arrival": 1, "moon_collision": 1, "feasible": 0,
        })
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item["moon_collision"] is True for item in results))
        self.assertIs(json.loads(json.dumps(results, allow_nan=False))[0]["moon_collision"], True)

    def test_legacy_profile_defaults_to_east(self):
        del self.profile["launch"]
        results = lunar_engine.find_flight_opportunities("KSC_LC39A", (0, 0), self.profile)
        self.assertEqual(len(results), 4)
        self.insertion.assert_called_once()
        self.assertEqual(self.insertion.call_args.kwargs["heading_deg"], 90)

    def test_trajectory_starts_at_pad_and_keeps_the_transfer_unchanged(self):
        results = lunar_engine.find_flight_opportunities("KSC_LC39A", (0, 0), self.profile)
        for item in results:
            with self.subTest(heading=item["heading_deg"], coast=item["coast_seconds"]):
                points = item["trajectory"]
                times = [et for et, _ in points]
                tli = 300 + item["coast_seconds"]
                self.assertEqual(times[0], 0)
                self.assertEqual(points[0][1], [6378.0, 0, 0, 0, 0, 0])
                self.assertTrue(all(left < right for left, right in zip(times, times[1:])))
                self.assertEqual(times.count(300), 1)
                self.assertEqual(times.count(tli), 1)
                insertion = next(state for et, state in points if et == 300)
                self.assertEqual(insertion[:3], [6578.0, 0, 0])
                transfer = [(et, state) for et, state in points if et >= tli]
                self.assertEqual([et for et, _ in transfer], [tli + elapsed for elapsed in range(0, 3601, 600)])
                self.assertTrue(all(state == [6578.0, 0, 0, 0, 10.9, 0] for _, state in transfer))
                self.assertEqual(item["ascent_model"], "schematic_radial")
                self.assertEqual(item["ascent_seconds"], 300)
                self.assertIn("parking_insertion_utc", item)
                self.assertIn("tli_utc", item)

    def test_rejects_empty_or_invalid_heading_lists(self):
        for headings in ([], [-1], [360], [float("nan")], [float("inf")]):
            with self.subTest(headings=headings):
                self.profile["launch"]["headings_deg"] = headings
                with self.assertRaisesRegex(ValueError, "Launch headings"):
                    lunar_engine.find_flight_opportunities("KSC_LC39A", (0, 0), self.profile)
        self.insertion.assert_not_called()

    def test_exact_moon_epochs_and_launch_samples_are_reused(self):
        self.profile["transfer"]["duration_hours"] = [1, 2]
        with patch("lunar_engine.sample_launch_sequence", wraps=lunar_engine.sample_launch_sequence) as launch:
            results = lunar_engine.find_flight_opportunities("KSC_LC39A", (0, 0), self.profile)
        self.assertEqual(len(results), 24)
        self.assertEqual(launch.call_count, 12)
        epochs = [call.args[1] for call in self.moon_position.call_args_list]
        self.assertEqual(len(epochs), len(set(epochs)))
        self.assertLess(len(epochs), 3 * 4 * (7 + 13))
        rotations = [call for call in lunar_engine.spice.pxform.call_args_list
                     if call.args[:2] == ("IAU_EARTH", "J2000")]
        self.assertEqual(len(rotations), 1)
        lunar_engine.find_flight_opportunities("KSC_LC39A", (1, 0), self.profile)
        self.assertEqual(self.moon_position.call_count, len(epochs))
        results[0]["trajectory"][0][1][0] = -1
        self.assertEqual(results[1]["trajectory"][0][1][0], 6378.0)

    def test_zero_coast_cache_restores_departure_velocity(self):
        zero_coast_departure = np.array([0, 10.8, 0])
        self.solver.side_effect = [
            (zero_coast_departure, self.inbound),
            *[(self.departure, self.inbound)] * 9,
        ]
        results = lunar_engine.find_flight_opportunities(
            "KSC_LC39A", (0, 0), self.profile, feasible_only=True,
        )
        zero_coast = [item for item in results if item["coast_seconds"] == 0]
        self.assertEqual(len(zero_coast), 3)
        self.assertEqual(self.solver.call_count, 10)
        for item in zero_coast:
            self.assertAlmostEqual(item["tli_delta_v"], 3.0)
            tli_state = next(state for et, state in item["trajectory"] if et == 300)
            self.assertEqual(tli_state[3:], zero_coast_departure.tolist())

    def test_delta_v_bound_rejects_impossible_transfers_without_lambert(self):
        self.insertion.return_value = (300.0, np.array([6578.0, 0, 0, 0, 0, 7.8]))
        self.enterContext(patch(
            "lunar_engine.spice.spkezr",
            return_value=(np.array([0, 384400.0, 0, 0, 0, 0]), 0),
        ))
        counts = {}
        results = lunar_engine.find_flight_opportunities(
            "KSC_LC39A", (0, 0), self.profile, diagnostics=counts, feasible_only=True,
        )
        self.assertEqual(results, [])
        self.assertEqual(counts["attempted"], 12)
        self.assertEqual(counts["delta_v_exceeded"], 12)
        self.assertEqual(counts["lambert_failed"], 0)
        self.solver.assert_not_called()

    def test_feasible_only_preserves_results_and_counts_without_discarded_trajectories(self):
        self.profile["launch"]["headings_deg"] = [90]
        solutions = [
            (self.departure, -self.inbound),
            (self.departure, self.inbound),
            (self.departure, self.inbound),
            (np.array([0, 20.0, 0]), self.inbound),
        ]
        self.moon_position.side_effect = lambda target, et, *args: (
            np.array([6578.0 if et == 1200 else 384400.0, 0, 0]), 0,
        )
        self.solver.side_effect = solutions
        baseline_counts = {}
        baseline = lunar_engine.find_flight_opportunities(
            "KSC_LC39A", (0, 0), self.profile, diagnostics=baseline_counts,
        )
        baseline_calls = self.moon_position.call_count
        self.moon_position.reset_mock()
        lunar_engine._moon_position_at.cache_clear()
        self.solver.side_effect = solutions
        counts = {}
        with patch("lunar_engine.sample_launch_sequence", wraps=lunar_engine.sample_launch_sequence) as launch:
            results = lunar_engine.find_flight_opportunities(
                "KSC_LC39A", (0, 0), self.profile, diagnostics=counts, feasible_only=True,
            )
        self.assertEqual(results, [item for item in baseline if item["feasibility"] == "feasible"])
        self.assertEqual(counts, baseline_counts)
        self.assertEqual(counts, {"attempted": 4, "lambert_failed": 0, "delta_v_exceeded": 1,
                                  "outbound_arrival": 1, "moon_collision": 1, "feasible": 1})
        launch.assert_called_once()
        self.assertLess(self.moon_position.call_count, baseline_calls)

    def test_api_caches_orbits_but_fetches_weather_again(self):
        start = datetime(2026, 11, 16, tzinfo=timezone.utc)
        self.enterContext(patch("main.mission_profile", self.profile))
        self.enterContext(patch("main.initialize_spice_kernels"))
        self.enterContext(patch("main.flight_search_start", return_value=start))
        time = "2026-11-15T00:00:00.0"
        with patch("main.get_launch_weather", side_effect=[
            {time: {"status": "first"}}, {time: {"status": "fresh"}},
        ]) as weather, TestClient(main.app) as client:
            request = {"launch_site_id": "KSC_LC39A", "landing_site": [0, 0]}
            first = client.post("/flight_opportunities", json=request).json()
            second = client.post("/flight_opportunities", json=request).json()
        self.assertEqual(self.solver.call_count, 10)
        self.assertEqual(weather.call_count, 2)
        self.assertEqual(first["diagnostics"], second["diagnostics"])
        self.assertEqual(second["opportunities"][0]["weather"], {"status": "fresh"})
        self.assertEqual(first["opportunities"][0]["weather"], {"status": "first"})

    def test_flight_cache_keys_include_grid_site_and_profile(self):
        main.flight_results.clear()
        self.addCleanup(main.flight_results.clear)
        start = datetime(2026, 11, 16, tzinfo=timezone.utc)
        request = main.FlightOpportunityRequest(launch_site_id="KSC_LC39A", landing_site=(0, 0))
        with patch("main.flight_search_start", return_value=start) as grid, \
             patch("main.find_flight_opportunities", return_value=[]) as search, \
             patch("main.mission_profile", self.profile):
            main.search_flight_opportunities(request)
            with patch("main.spice_lock") as lock:
                lock.__enter__.side_effect = AssertionError("Cache hits must not wait for SPICE")
                main.search_flight_opportunities(request)
            self.assertEqual(search.call_count, 1)
            grid.return_value = start + timedelta(minutes=30)
            main.search_flight_opportunities(request)
            self.profile["transfer"]["approach_altitude_km"] = 200
            main.search_flight_opportunities(request)
            main.search_flight_opportunities(request.model_copy(update={"landing_site": (0, 1)}))
            other_pad = next(site for site in main.ls.launch_sites if site != request.launch_site_id)
            main.search_flight_opportunities(request.model_copy(update={"launch_site_id": other_pad}))
            self.assertEqual(search.call_count, 5)

    def test_search_start_rounds_up_without_advancing_an_exact_boundary(self):
        boundary = datetime(2026, 11, 16, 12, 30, tzinfo=timezone.utc)
        with patch("lunar_engine.datetime") as clock:
            clock.now.return_value = boundary
            self.assertEqual(lunar_engine.flight_search_start(), boundary)
            clock.now.return_value = boundary + timedelta(microseconds=1)
            self.assertEqual(lunar_engine.flight_search_start(), boundary + timedelta(minutes=30))


class DeltaVLowerBoundTests(unittest.TestCase):
    def test_bound_never_exceeds_burn_for_propagated_two_body_transfers(self):
        rng = np.random.default_rng(42)
        mu = 398600.0
        for _ in range(64):
            up = rng.normal(size=3)
            up /= np.linalg.norm(up)
            departure = 6578.0 * up
            tangent = np.cross(up, rng.normal(size=3))
            tangent /= np.linalg.norm(tangent)
            transfer_velocity = rng.uniform(6, 12) * tangent + rng.uniform(-1, 1) * up
            state = np.concatenate((departure, transfer_velocity))
            arrival = lunar_engine.spice.prop2b(mu, state, float(rng.uniform(3600, 345600)))[:3]
            parking_velocity = rng.normal(size=3)
            parking_velocity *= 7.8 / np.linalg.norm(parking_velocity)
            lower_bound = lunar_engine._minimum_tli_delta_v(mu, departure, parking_velocity, arrival)
            actual_burn = float(np.linalg.norm(transfer_velocity - parking_velocity))
            self.assertGreaterEqual(lower_bound, 0.0)
            self.assertLessEqual(lower_bound, actual_burn + 1e-9)

    def test_collinear_endpoints_fall_back_to_solver(self):
        for arrival in ([384400.0, 0, 0], [-384400.0, 0, 0], [0, 0, 0]):
            self.assertEqual(lunar_engine._minimum_tli_delta_v(
                398600.0, [6578.0, 0, 0], [0, 7.8, 0], arrival,
            ), 0.0)


class LaunchSequenceTests(unittest.TestCase):
    def test_samples_the_parking_orbit_instead_of_drawing_a_straight_line(self):
        mu = 398600.0
        radius = 6578.0
        insertion = np.array([radius, 0, 0, 0, np.sqrt(mu / radius), 0])
        with patch("lunar_engine.spice.pxform", return_value=np.eye(3)), patch(
            "lunar_engine.spice.sxform", return_value=np.eye(6)
        ):
            points = lunar_engine.sample_launch_sequence(
                1000.0, np.array([6378.0, 0, 0]), 1300.0, insertion, 900, mu,
            )
        self.assertEqual(points[0], (1000.0, [6378.0, 0, 0, 0, 0, 0]))
        self.assertEqual(points[-1][0], 2170)
        coast = [(et, np.array(state)) for et, state in points if et >= 1300]
        self.assertTrue(np.allclose(coast[0][1], insertion))
        self.assertGreater(coast[-1][1][1], 0)
        self.assertTrue(all(abs(np.linalg.norm(state[:3]) - radius) < 1e-6 for _, state in coast))


if __name__ == "__main__":
    unittest.main()
