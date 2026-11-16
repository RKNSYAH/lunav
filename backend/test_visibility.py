import unittest
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import numpy as np

import lunar_engine
from terrain import MOON_RADIUS_M, TerrainDataError


class BodyVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.dem = Mock(radius_m=MOON_RADIUS_M)
        self.dem.elevation_at.return_value = -2000.0
        self.dem.check_visibility.return_value = {
            "visible": None, "horizon_elevation_deg": 2.0,
            "coverage_complete": False, "covered_distance_m": 60_000,
            "max_distance_m": 120_000, "reason": "incomplete_dem_coverage",
        }
        self.get_dem = self.enterContext(patch("lunar_engine.terrain.get_terrain", return_value=self.dem))
        self.radii = self.enterContext(patch(
            "lunar_engine.spice.bodvrd",
            return_value=(3, np.full(3, MOON_RADIUS_M / 1000.0)),
        ))
        self.angles = self.enterContext(patch("lunar_engine.site_angle", return_value=(90, 5)))

    def test_earth_visibility_uses_height_above_local_terrain(self):
        result = lunar_engine.check_earth_visibility(123, -89.5, 20, 10)
        self.angles.assert_called_once_with("EARTH", 123, -89.5, 20, height=-1990.0)
        self.dem.check_visibility.assert_called_once_with(
            -89.5, 20, 90, 5, 10, max_distance_m=120_000
        )
        self.assertEqual(result["target"], "EARTH")
        self.assertEqual(result["ground_elevation_m"], -2000)
        self.assertEqual(result["azimuth_deg"], 90)
        self.assertIsNone(result["visible"])

    def test_sunlight_uses_the_same_terrain_calculation(self):
        result = lunar_engine.check_sunlight(123, -89.5, 20, max_distance_m=3000)
        self.angles.assert_called_once_with("SUN", 123, -89.5, 20, height=-2000.0)
        self.dem.check_visibility.assert_called_once_with(
            -89.5, 20, 90, 5, 0.0, max_distance_m=3000
        )
        self.assertEqual(result["target"], "SUN")
        self.assertEqual(result["elevation_deg"], 5)

    def test_missing_observer_elevation_does_not_use_zero_height(self):
        self.dem.elevation_at.return_value = None
        result = lunar_engine.check_earth_visibility(123, -80, 20)
        self.assertIsNone(result["visible"])
        self.assertIsNone(result["azimuth_deg"])
        self.assertIsNone(result["ground_elevation_m"])
        self.assertEqual(result["reason"], "observer_elevation_unavailable")
        self.angles.assert_not_called()
        self.radii.assert_not_called()
        self.dem.check_visibility.assert_not_called()

    def test_mismatched_reference_sphere_is_rejected(self):
        self.radii.return_value = (3, np.full(3, 1738.0))
        with self.assertRaises(TerrainDataError):
            lunar_engine.check_sunlight(123, -89.5, 20)
        self.angles.assert_not_called()

    def test_invalid_inputs_do_not_load_dem(self):
        cases = [
            {"et": float("nan")}, {"lat": -91}, {"lon": -181},
            {"observer_height_m": -1}, {"max_distance_m": 0},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    lunar_engine.check_earth_visibility(**{
                        "et": 123, "lat": -89.5, "lon": 20, **changes
                    })
        self.get_dem.assert_not_called()

    def test_terrain_work_overlaps_while_spice_calls_are_serialized(self):
        ground = Barrier(2)
        horizons = Barrier(2)
        observations = []
        from synchronization import spice_lock

        def elevation(*args):
            ground.wait(timeout=5)
            return -2000

        def angles(*args, **kwargs):
            self.assertTrue(spice_lock._is_owned())
            observations.append(args[0])
            return 90, 5

        def visibility(*args, **kwargs):
            self.assertFalse(spice_lock._is_owned())
            horizons.wait(timeout=5)
            return {"visible": True}

        self.dem.elevation_at.side_effect = elevation
        self.dem.check_visibility.side_effect = visibility
        self.angles.side_effect = angles
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(lunar_engine.check_sunlight, 123, -89, 0)
            b = pool.submit(lunar_engine.check_earth_visibility, 123, -88, 45)
            self.assertTrue(a.result(timeout=5)["visible"])
            self.assertTrue(b.result(timeout=5)["visible"])
        self.assertCountEqual(observations, ["SUN", "EARTH"])


if __name__ == "__main__":
    unittest.main()
