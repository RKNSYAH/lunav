import json
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

import lunar_engine
import main


class FlightOpportunityTests(unittest.TestCase):
    def setUp(self):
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
