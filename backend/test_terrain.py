import unittest
from unittest.mock import patch

import numpy as np
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from terrain import LunarTerrain, MOON_RADIUS_M, TerrainDataError


LUNAR_CRS = "+proj=stere +lat_0=-90 +lat_ts=-90 +lon_0=0 +R=1737400 +units=m +no_defs"
GEOGRAPHIC_CRS = "+proj=longlat +R=1737400 +no_defs"


class LunarTerrainTests(unittest.TestCase):
    def make_dem(self, data=None, *, crs=LUNAR_CRS, scale=1, offset=0, pixel_size=30, fallback=None):
        if data is None:
            data = np.zeros((400, 400), dtype=np.float32)
        memory = self.enterContext(MemoryFile())
        with memory.open(
            driver="GTiff", width=data.shape[1], height=data.shape[0],
            count=1, dtype="float32", crs=crs,
            transform=from_origin(
                -data.shape[1] * pixel_size / 2, data.shape[0] * pixel_size / 2,
                pixel_size, pixel_size,
            ), nodata=-9999,
        ) as dataset:
            dataset.write(data.astype(np.float32), 1)
            dataset.scales = [scale]
            dataset.offsets = [offset]
        return LunarTerrain(memory.name, fallback=fallback)

    def test_primary_wins_in_overlap_and_fallback_fills_missing_samples(self):
        fallback = self.make_dem(np.full((400, 400), 250), pixel_size=240, scale=2, offset=10)
        data = np.full((400, 400), 125, dtype=np.float32)
        data[165:175, :] = -9999
        dem = self.make_dem(data, fallback=fallback)
        lats = np.array([-89.99, -89.97, -89.7, -80])
        np.testing.assert_allclose(dem._sample(np.zeros(4), lats), [125, 510, 510, np.nan])
        self.assertEqual(dem.elevation_at(-89.99, 0), 125)
        self.assertEqual(dem.elevation_at(-89.97, 0), 510)
        self.assertEqual(dem.elevation_at(-89.7, 0), 510)
        self.assertIsNone(dem.elevation_at(-80, 0))

    def test_fallback_completes_horizon_beyond_primary_tile(self):
        dem = self.make_dem(fallback=self.make_dem(pixel_size=240))
        result = dem.check_visibility(-89.99, 0, 0, 80, max_distance_m=20_000)
        self.assertIs(result["visible"], True)
        self.assertTrue(result["coverage_complete"])
        self.assertEqual(result["covered_distance_m"], 20_000)
        self.assertEqual(dem.sample_step_m, 15)

    def test_fallback_uses_its_own_projection(self):
        fallback = self.make_dem(pixel_size=240, crs=LUNAR_CRS.replace("+lon_0=0", "+lon_0=90"))
        dem = self.make_dem(fallback=fallback)
        result = dem.check_visibility(-89.99, 90, 0, 80, max_distance_m=20_000)
        self.assertIs(result["visible"], True)
        self.assertTrue(result["coverage_complete"])

    def test_gap_in_both_dems_remains_unknown_but_later_ridge_still_blocks(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[165:175, :] = -9999
        coarse = np.zeros((400, 400), dtype=np.float32)
        coarse[195:198, :] = -9999
        coarse[168:171, :] = 2000
        dem = self.make_dem(data, fallback=self.make_dem(coarse, pixel_size=240))
        clear = dem.check_visibility(-89.99, 0, 0, 80, max_distance_m=10_000)
        self.assertIsNone(clear["visible"])
        self.assertFalse(clear["coverage_complete"])
        self.assertLess(clear["covered_distance_m"], 1000)
        blocked = dem.check_visibility(-89.99, 0, 0, 5, max_distance_m=10_000)
        self.assertIs(blocked["visible"], False)
        self.assertFalse(blocked["coverage_complete"])
        self.assertEqual(blocked["reason"], "terrain_blocked")

    def test_ray_beyond_both_tiles_remains_unknown(self):
        dem = self.make_dem(fallback=self.make_dem(pixel_size=240))
        result = dem.check_visibility(-89.99, 0, 0, 80)
        self.assertIsNone(result["visible"])
        self.assertFalse(result["coverage_complete"])
        self.assertLess(result["covered_distance_m"], result["max_distance_m"])

    def test_dem_uses_lunar_coordinates_and_metres(self):
        dem = self.make_dem(np.full((400, 400), 125, dtype=np.float32))
        x, y = dem._project.transform(0, -89.99)
        self.assertAlmostEqual(x, 0, places=6)
        self.assertAlmostEqual(y, np.radians(0.01) * MOON_RADIUS_M, places=5)
        self.assertEqual(dem.elevation_at(-89.99, 0), 125)
        self.assertEqual(dem.sample_step_m, 15)
        self.assertFalse(dem._heights.flags.writeable)

    def test_surface_properties_use_dem_and_preserve_missing_coverage(self):
        flat = self.make_dem(np.full((400, 400), 125, dtype=np.float32))
        self.assertEqual(flat.surface_properties(-89.99, 0), {
            "elevation_m": 125, "slope_deg": 0, "slope_baseline_m": 60,
        })
        missing = flat.surface_properties(0, 0)
        self.assertIsNone(missing["elevation_m"])
        self.assertIsNone(missing["slope_deg"])
        fallback = self.make_dem(pixel_size=240)
        self.assertEqual(self.make_dem(fallback=fallback).surface_properties(-89.7, 0)["slope_baseline_m"], 480)

    def test_observer_elevation_is_reused_across_exact_horizon_rays(self):
        dem = self.make_dem()
        with patch.object(dem, "_sample", wraps=dem._sample) as sample:
            self.assertEqual(dem.elevation_at(-89.99, 0), 0)
            dem.get_horizon_elevation(-89.99, 0, 0, max_distance_m=3000)
            dem.get_horizon_elevation(-89.99, 0, 90, max_distance_m=3000)
        self.assertEqual(sample.call_count, 3)
        self.assertEqual(dem.elevation_at.cache_info().hits, 2)

    def test_flat_sphere_includes_curvature(self):
        dem = self.make_dem()
        result = dem.get_horizon_elevation(-89.99, 0, 0, max_distance_m=3000)
        expected = np.degrees(-15 / (2 * MOON_RADIUS_M))
        self.assertAlmostEqual(result.horizon_elevation_deg, expected, places=8)
        self.assertTrue(result.coverage_complete)
        self.assertEqual(result.covered_distance_m, 3000)
        visible = dem.check_visibility(-89.99, 0, 0, 1, max_distance_m=3000)
        self.assertIs(visible["visible"], True)

    def test_ridge_blocks_target(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[150:160, :] = 200
        dem = self.make_dem(data)
        result = dem.check_visibility(-89.99, 0, 0, 5, max_distance_m=3000)
        self.assertIs(result["visible"], False)
        self.assertGreater(result["horizon_elevation_deg"], 5)
        self.assertEqual(result["reason"], "terrain_blocked")
        self.assertIs(
            dem.check_visibility(-89.99, 0, 0, 80, max_distance_m=3000)["visible"], True
        )

    def test_true_north_is_not_grid_north(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[:, 240:250] = 200
        dem = self.make_dem(data)
        north = dem.check_visibility(-89.99, 90, 0, 5, max_distance_m=3000)
        east = dem.check_visibility(-89.99, 90, 90, 5, max_distance_m=3000)
        self.assertIs(north["visible"], False)
        self.assertIs(east["visible"], True)

    def test_observer_height_lowers_horizon(self):
        dem = self.make_dem()
        surface = dem.get_horizon_elevation(-89.99, 0, 0, max_distance_m=3000)
        raised = dem.get_horizon_elevation(-89.99, 0, 0, 10, max_distance_m=3000)
        self.assertLess(raised.horizon_elevation_deg, surface.horizon_elevation_deg)

    def test_missing_coverage_is_not_reported_as_visible(self):
        dem = self.make_dem()
        result = dem.check_visibility(-89.99, 0, 0, 80)
        self.assertIsNone(result["visible"])
        self.assertFalse(result["coverage_complete"])
        self.assertLess(result["covered_distance_m"], result["max_distance_m"])
        self.assertEqual(result["reason"], "incomplete_dem_coverage")

    def test_known_blockage_with_missing_coverage(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[150:160, :] = 200
        result = self.make_dem(data).check_visibility(-89.99, 0, 0, 5)
        self.assertIs(result["visible"], False)
        self.assertFalse(result["coverage_complete"])

    def test_nodata_gap_does_not_mean_clear_terrain(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[165:175, :] = -9999
        result = self.make_dem(data).check_visibility(-89.99, 0, 0, 80, max_distance_m=3000)
        self.assertIsNone(result["visible"])
        self.assertFalse(result["coverage_complete"])
        self.assertLess(result["covered_distance_m"], 1000)

    def test_blockage_beyond_nodata_gap_is_still_known(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[165:175, :] = -9999
        data[150:160, :] = 200
        result = self.make_dem(data).check_visibility(-89.99, 0, 0, 5, max_distance_m=3000)
        self.assertIs(result["visible"], False)
        self.assertFalse(result["coverage_complete"])

    def test_nonfinite_elevations_are_missing_data(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[165:175, :] = np.inf
        result = self.make_dem(data).check_visibility(-89.99, 0, 0, 80, max_distance_m=3000)
        self.assertIsNone(result["visible"])
        self.assertFalse(result["coverage_complete"])

    def test_unmarked_float_fill_values_are_missing_data(self):
        data = np.zeros((400, 400), dtype=np.float32)
        data[165:175, :] = np.finfo(np.float32).min
        result = self.make_dem(data).check_visibility(-89.99, 0, 0, 80, max_distance_m=3000)
        self.assertIsNone(result["visible"])
        self.assertFalse(result["coverage_complete"])

    def test_observer_outside_dem_or_on_nodata(self):
        dem = self.make_dem()
        self.assertIsNone(dem.elevation_at(0, 0))
        self.assertIsNone(dem.check_visibility(0, 0, 0, 45)["visible"])
        missing = self.make_dem(np.full((400, 400), -9999, dtype=np.float32))
        self.assertIsNone(missing.elevation_at(-89.99, 0))
        self.assertIsNone(missing.get_horizon_elevation(-89.99, 0, 0).horizon_elevation_deg)

    def test_band_scale_and_offset(self):
        dem = self.make_dem(np.full((400, 400), 2, dtype=np.float32), scale=10, offset=100)
        self.assertEqual(dem.elevation_at(-89.99, 0), 120)

    def test_earth_crs_is_rejected(self):
        with self.assertRaises(TerrainDataError):
            self.make_dem(crs="EPSG:3857")

    def test_geographic_windowed_dem_reads_blocks_wraps_seam_and_stops_at_latitude_limits(self):
        data = np.zeros((120, 360), dtype=np.int16)
        data[60, 0] = 100
        memory = self.enterContext(MemoryFile())
        with memory.open(
            driver="GTiff", width=360, height=120, count=1, dtype="int16",
            crs=GEOGRAPHIC_CRS, transform=from_origin(-180, 60, 1, 1),
        ) as dataset:
            dataset.write(data, 1)
        # SLDEM JP2 values are radii; the PDS label scale of 0.5 leaves relief in metres.
        dem = LunarTerrain(memory.name, windowed=True, elevation_transform=(0.5, 0.0))
        self.assertIsNone(dem._heights)
        self.assertEqual(dem.elevation_at(0, -179.6), 50)
        self.assertEqual(dem.elevation_at(0, 180), 50)
        self.assertIsNone(dem.elevation_at(61, 0))
        self.assertGreater(dem._cached_block.cache_info().currsize, 0)

    def test_missing_dem_is_an_explicit_error(self):
        with self.assertRaises(TerrainDataError):
            LunarTerrain("/vsimem/missing-lunar-dem.tif")

    def test_horizons_are_cached_and_azimuth_is_normalized(self):
        dem = self.make_dem()
        first = dem.get_horizon_elevation(-89.99, 0, 0, max_distance_m=3000)
        second = dem.get_horizon_elevation(-89.99, 0, 360, max_distance_m=3000)
        self.assertIs(first, second)
        self.assertEqual(dem._cached_horizon.cache_info().hits, 1)

    def test_search_includes_non_multiple_endpoint(self):
        dem = self.make_dem()
        result = dem.get_horizon_elevation(-89.99, 0, 0, max_distance_m=1001)
        self.assertTrue(result.coverage_complete)
        self.assertEqual(result.covered_distance_m, 1001)

    def test_invalid_inputs(self):
        dem = self.make_dem()
        cases = [
            {"lat": 91}, {"lon": 181}, {"observer_height_m": -1},
            {"max_distance_m": 0}, {"max_distance_m": 120001},
            {"azimuth_deg": float("nan")}, {"lat": float("inf")},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    dem.get_horizon_elevation(**{
                        "lat": -89.99, "lon": 0, "azimuth_deg": 0, **changes
                    })
        with self.assertRaises(ValueError):
            dem.check_visibility(-89.99, 0, 0, 91)


if __name__ == "__main__":
    unittest.main()
