import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import shapefile
from fastapi.testclient import TestClient
from rasterio.io import MemoryFile

import landing_analysis as analysis
import main
from terrain import TerrainDataError


class LandingAnalysisTests(unittest.TestCase):
    def test_windows_preserve_unknowns_and_only_report_known_loss_transitions(self):
        result = analysis.summarize_windows([True, True, False, None, True, False])
        self.assertEqual(result["visible_hours"], 3)
        self.assertEqual(result["unknown_hours"], 1)
        self.assertEqual(result["next_loss_hour"], 2)
        self.assertEqual(result["windows"][0], {"start_hour": 0, "end_hour": 2, "visible": True})
        self.assertIsNone(analysis.summarize_windows([True, None, False])["next_loss_hour"])

    def test_hydrogen_nearest_cell_wraps_longitude_and_clamps_poles(self):
        grid = (np.array([-179.75, -.25, .25, 179.75]), np.array([-89.75, 89.75]),
                np.array([[10., 10., 10., 10.], [80., 80., 80., 80.]]))
        with patch("landing_analysis.hydrogen_grid", return_value=grid):
            analysis.global_overlay.cache_clear()
            self.assertEqual(analysis.hydrogen_at(-90, 180)["value_ppm"], 10)
            self.assertEqual(analysis.hydrogen_at(90, 179.9)["value_ppm"], 80)
            png = analysis.region_map(90, 179.9, "hydrogen")
            self.assertEqual(png, analysis.region_map(-90, -179.9, "hydrogen"))
            with MemoryFile(png) as memory, memory.open() as image:
                self.assertEqual((image.width, image.height, image.count), (1440, 720, 4))
                rgba = image.read()
                self.assertEqual(rgba[:3, 0, 0].tolist(), [246, 0, 242])
                self.assertEqual(rgba[:3, -1, 0].tolist(), [30, 42, 130])
                self.assertEqual(rgba[3, -1, 0], 0)
                self.assertEqual(rgba[3, 0, -1], 225)
                self.assertGreater(rgba[3, 0, 0], rgba[3, -1, 0])
                self.assertGreater(len(np.unique(rgba[3])), 100)
                # Quantized iso-abundance boundaries brighten the contour pixels.
                self.assertGreater(np.max(np.diff(rgba[3, :, 0].astype(int))), 30)
        analysis.global_overlay.cache_clear()

    def test_geology_uses_polygon_not_only_bbox_and_renders_png(self):
        with tempfile.TemporaryDirectory() as folder:
            gis = Path(folder)
            (gis / "Shapefiles").mkdir()
            with shapefile.Writer(str(gis / "Shapefiles" / "GeoUnits")) as writer:
                writer.field("FIRST_Unit", "C")
                # Clockwise exterior, counterclockwise hole. Both encompass query bboxes.
                writer.poly([[(-1000, -1000), (-1000, 1000), (1000, 1000), (1000, -1000), (-1000, -1000)],
                             [(-100, -100), (100, -100), (100, 100), (-100, 100), (-100, -100)]])
                writer.record("Ec")
                for _ in range(128):
                    writer.poly([[(900000, 900000), (900000, 1100000), (1100000, 1100000),
                                  (1100000, 900000), (900000, 900000)]])
                    writer.record("Ec")
                writer.poly([[(-1100000, -1100000), (-1100000, -900000), (-900000, -900000),
                              (-900000, -1100000), (-1100000, -1100000)]])
                writer.record("Ec")
            definitions = ({"Ec": {"Name": "Crater", "Description": "Mapped crater"}}, {"Ec": "#A5CF30"})
            with patch("landing_analysis.GIS", gis), patch("landing_analysis.geology_definitions", return_value=definitions):
                analysis.geology_region.cache_clear()
                self.assertIsNone(analysis.geology_region(0, 0)[2])
                self.assertEqual(analysis.geology_region(0, .01)[2]["code"], "Ec")
                analysis.global_overlay.cache_clear()
                with MemoryFile(analysis.region_map(0, .01, "geology")) as memory, memory.open() as image:
                    rgba = image.read()
                    self.assertEqual((image.width, image.height, image.count), (1440, 720, 4))
                    self.assertEqual(rgba[3, 0, 0], 0)
                    self.assertEqual(rgba[:, 228, 852].tolist(), [165, 207, 48, 145])
                    self.assertEqual(rgba[:, 492, 588].tolist(), [165, 207, 48, 145])
        analysis.geology_region.cache_clear()
        analysis.global_overlay.cache_clear()

    def test_analysis_samples_midpoints_and_keeps_common_time(self):
        with patch("landing_analysis.region_context", return_value={"warnings": []}), \
             patch("landing_analysis.get_terrain") as terrain, \
             patch("landing_analysis.check_sunlight", side_effect=[{"visible": True}, {"visible": None}]) as sun, \
             patch("landing_analysis.check_earth_visibility", side_effect=[{"visible": False}, {"visible": True}]), \
             patch("landing_analysis.spice.et2utc", return_value="2026-11-18T00:00:00"):
            terrain.return_value.surface_properties.return_value = {"elevation_m": 10, "slope_deg": 2}
            result = analysis.analyze_landing_site(-89, 20, 100, 2)
        self.assertEqual([call.args[0] for call in sun.call_args_list], [1900, 5500])
        self.assertEqual(result["both_visible"]["visible_hours"], 0)
        self.assertEqual(result["both_visible"]["unknown_hours"], 1)
        self.assertEqual(result["start_utc"], "2026-11-18T00:00:00Z")
        self.assertIn("Incomplete DEM coverage", result["warnings"][0])

    def test_uncovered_site_explains_unknown_windows_without_sampling_bodies(self):
        with patch("landing_analysis.region_context", return_value={"warnings": []}), \
             patch("landing_analysis.get_terrain") as terrain, \
             patch("landing_analysis.check_sunlight") as sun, \
             patch("landing_analysis.check_earth_visibility") as earth, \
             patch("landing_analysis.spice.et2utc", return_value="2026-11-18T00:00:00"):
            terrain.return_value.surface_properties.return_value = {
                "elevation_m": None, "slope_deg": None, "slope_baseline_m": 480,
            }
            result = analysis.analyze_landing_site(0, 0, 100, 168)
        sun.assert_not_called()
        earth.assert_not_called()
        for target in ("sunlight", "earth_visibility", "both_visible"):
            self.assertEqual(result[target]["visible_hours"], 0)
            self.assertEqual(result[target]["unknown_hours"], 168)
            self.assertEqual(result[target]["windows"], [
                {"start_hour": 0, "end_hour": 168, "visible": None},
            ])
        self.assertIn("No DEM elevation", result["warnings"][0])

    def test_missing_dem_keeps_regional_data_and_does_not_invent_zero_elevation(self):
        with patch("landing_analysis.region_context", return_value={"warnings": [], "hydrogen": {"value_ppm": 42}}), \
             patch("landing_analysis.get_terrain", side_effect=TerrainDataError("Missing DEM")), \
             patch("landing_analysis.spice.et2utc", return_value="2026-11-18T00:00:00"):
            result = analysis.analyze_landing_site(0, 0, 100, 2)
        self.assertIsNone(result["elevation_m"])
        self.assertEqual(result["sunlight"]["unknown_hours"], 2)
        self.assertEqual(result["hydrogen"]["value_ppm"], 42)

    def test_api_contract_validation_and_map_errors(self):
        with patch("main.initialize_spice_kernels"), TestClient(main.app) as client:
            payload = {"lat": -89.9, "lon": 0, "et": 100, "duration_hours": 120}
            with patch("main.analyze_landing_site", return_value={"lat": -89.9}) as calculate:
                self.assertEqual(client.post("/landing_analysis", json=payload).json(), {"lat": -89.9})
                calculate.assert_called_once_with(**payload)
                for invalid in ({"lat": 91}, {"lon": -181}, {"et": "nan"}, {"duration_hours": 0}, {"duration_hours": 337}):
                    self.assertEqual(client.post("/landing_analysis", json={**payload, **invalid}).status_code, 422)
            with patch("main.region_map", side_effect=OSError("missing")):
                self.assertEqual(client.get("/landing_map", params={"lat": 0, "lon": 0, "layer": "geology"}).status_code, 503)
            self.assertEqual(client.get("/landing_map", params={"lat": 0, "lon": 0, "layer": "other"}).status_code, 422)
            with patch("main.region_map", return_value=b"png") as render:
                self.assertEqual(client.get("/landing_map", params={"layer": "hydrogen"}).status_code, 200)
                render.assert_called_once_with(lat=0, lon=0, layer="hydrogen")

    def test_api_caches_only_warning_free_results_at_exact_times(self):
        with patch("main.initialize_spice_kernels"), TestClient(main.app) as client, \
             patch("main.get_terrain") as terrain, \
             patch("main.analyze_landing_site", return_value={"warnings": [], "sunlight": {"visible_hours": 2}}) as calculate:
            terrain.cache_info.return_value.currsize = 0
            payload = {"lat": -89.9, "lon": 0, "et": 100, "duration_hours": 2}
            first = client.post("/landing_analysis", json=payload).json()
            first["sunlight"]["visible_hours"] = -1
            self.assertEqual(client.post("/landing_analysis", json=payload).json()["sunlight"]["visible_hours"], 2)
            self.assertEqual(calculate.call_count, 1)
            client.post("/landing_analysis", json={**payload, "et": 100.001})
            client.post("/landing_analysis", json={**payload, "duration_hours": 3})
            client.post("/landing_analysis", json={**payload, "lat": -89.8})
            self.assertEqual(calculate.call_count, 4)
            calculate.return_value = {"warnings": ["Storage unavailable"]}
            for _ in range(2):
                client.post("/landing_analysis", json={**payload, "et": 200})
            self.assertEqual(calculate.call_count, 6)


if __name__ == "__main__":
    unittest.main()
