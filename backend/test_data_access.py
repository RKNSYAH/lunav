import io
import json
import os
from pathlib import Path
import re
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from threading import Barrier, BoundedSemaphore, Event
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import rasterio
from rasterio.shutil import copy as raster_copy
from rasterio.transform import from_origin

from data_access.cache import ByteLRU, HorizonCache
from data_access.config import DataAccessError
from data_access import geology, hydrogen, storage
from terrain import HorizonResult, LunarTerrain

LUNAR_CRS = "+proj=stere +lat_0=-90 +lat_ts=-90 +lon_0=0 +R=1737400 +units=m +no_defs"


class DataAccessTests(unittest.TestCase):
    def test_byte_cache_evicts_by_memory_not_count(self):
        cache = ByteLRU(12)
        a = np.arange(2, dtype=np.float32)
        self.assertIs(cache.get_or_create("a", lambda: a), a)
        cache.get_or_create("b", lambda: a.copy())
        self.assertNotIn("a", cache.items)
        self.assertEqual(cache.bytes, 8)
        cache.get_or_create("large", lambda: np.ones(10, dtype=np.float32))
        self.assertNotIn("large", cache.items)

    def test_persistent_horizon_survives_restart_and_keys_height_version(self):
        objects = {}
        config = SimpleNamespace(cache_enabled=True, cache_prefix="cache/test")

        def read(key, **kwargs):
            if key not in objects:
                raise DataAccessError("missing_object", "missing")
            return json.loads(objects[key])

        def put(key, value):
            objects[key] = json.dumps(value)

        expected = HorizonResult(4.5, False, 300)
        calls = []

        def compute():
            calls.append(1)
            return expected

        with patch("data_access.cache.settings", return_value=config), \
             patch("data_access.cache.read_json", side_effect=read), \
             patch("data_access.cache.put_json", side_effect=put):
            cache = HorizonCache(["dataset", "version1"])
            cache.get_or_create(-89, 0, 45, 2, 120000, 15, compute, HorizonResult)
            cache.flush()
            restarted = HorizonCache(["dataset", "version1"])
            actual = restarted.get_or_create(-89, 0, 45, 2, 120000, 15, compute, HorizonResult)
            self.assertEqual(actual, expected)
            self.assertEqual(len(calls), 1)
            restarted.get_or_create(-89, 0, 45, 3, 120000, 15, compute, HorizonResult)
            HorizonCache(["dataset", "version2"]).get_or_create(
                -89, 0, 45, 2, 120000, 15, compute, HorizonResult,
            )
            self.assertEqual(len(calls), 3)

    def test_network_failure_is_not_cached_as_a_clear_horizon(self):
        config = SimpleNamespace(cache_enabled=True, cache_prefix="cache/test")
        with patch("data_access.cache.settings", return_value=config), \
             patch("data_access.cache.read_json", side_effect=DataAccessError("network", "offline")):
            cache = HorizonCache("v1")

            def fail():
                raise DataAccessError("network", "offline")

            with self.assertRaises(DataAccessError):
                cache.get_or_create(-89, 0, 1, 0, 120000, 15, fail, HorizonResult)
            self.assertFalse(cache.dirty)

    def test_range_transport_rejects_full_object_response(self):
        response = {"Body": io.BytesIO(b"data"), "ContentLength": 4,
                    "ResponseMetadata": {"HTTPStatusCode": 200}}
        with patch("data_access.storage.request", return_value=response):
            with self.assertRaisesRegex(DataAccessError, "range reads"):
                storage.read_bytes("object", start=0, length=4)

    def test_incomplete_catalog_is_not_treated_as_empty_coverage(self):
        storage.catalog.cache_clear()
        self.addCleanup(storage.catalog.cache_clear)
        with patch("data_access.storage.read_json", return_value={"schema_version": 1}), \
             patch("data_access.storage.settings", return_value=SimpleNamespace(manifest_key="catalog")):
            with self.assertRaises(DataAccessError) as error:
                storage.catalog()
            self.assertEqual(error.exception.code, "incomplete_index")

    def test_busy_analysis_returns_retry_instead_of_queueing(self):
        from fastapi.testclient import TestClient
        import main
        with patch("main.initialize_spice_kernels"), TestClient(main.app) as client:
            for _ in range(main.ANALYSIS_CONCURRENCY):
                main.analysis_slots.acquire()
            try:
                with self.assertLogs("lunav.data", level="WARNING") as logs:
                    response = client.post("/landing_analysis", json={
                        "lat": -89, "lon": 0, "et": 0, "duration_hours": 1,
                    })
            finally:
                for _ in range(main.ANALYSIS_CONCURRENCY):
                    main.analysis_slots.release()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "5")
        self.assertIn("operation=landing_analysis cause=busy", "\n".join(logs.output))

    def test_landing_errors_log_storage_codes_or_unexpected_tracebacks(self):
        from fastapi.testclient import TestClient
        import main
        for error, status, message in (
            (DataAccessError("network", "Storage unavailable"), 503, "cause=storage code=network"),
            (ValueError("Unexpected calculation failure"), 500, "cause=unexpected"),
        ):
            with self.subTest(error=error), patch("main.initialize_spice_kernels"), \
                 patch("main.analyze_landing_site", side_effect=error), \
                 patch("main.get_terrain") as get_terrain, \
                 TestClient(main.app, raise_server_exceptions=False) as client:
                get_terrain.cache_info.return_value.currsize = 0
                with self.assertLogs("lunav.data", level="WARNING") as logs:
                    response = client.post("/landing_analysis", json={
                        "lat": -89, "lon": 0, "et": 0, "duration_hours": 1,
                    })
                self.assertEqual(response.status_code, status)
                self.assertNotIn("Retry-After", response.headers)
                self.assertIn(message, "\n".join(logs.output))
                self.assertEqual(any(record.exc_info is not None for record in logs.records), status == 500)
                self.assertFalse(main.landing_pending)

    def test_partial_landing_results_log_failed_dataset_and_phase_timings(self):
        import landing_analysis
        with patch("landing_analysis.hydrogen_at", side_effect=DataAccessError("network", "Storage unavailable")), \
             patch("landing_analysis.geology_region", side_effect=DataAccessError("missing_object", "Missing geology")), \
             self.assertLogs("lunav.data", level="INFO") as logs:
            result = landing_analysis.region_context(-89, 0)
        text = "\n".join(logs.output)
        self.assertEqual(len(result["warnings"]), 2)
        self.assertIn("phase=hydrogen lat=-89 lon=0 code=network", text)
        self.assertIn("phase=geology lat=-89 lon=0 code=missing_object", text)
        self.assertIn("phase=hydrogen state=finished elapsed_ms=", text)
        self.assertIn("phase=geology state=finished elapsed_ms=", text)

    def test_geology_errors_log_source_and_detail_without_credentials(self):
        import landing_analysis
        config = SimpleNamespace(source="r2", access_key="test-access-key", secret_key="test-secret-key")
        message = ("Invalid geometry\naccess=test-access-key secret=test-secret-key "
                   "HTTPS://storage.example/geology?X-Amz-Signature=test-signature "
                   + "x" * 1200)
        for source, error_type in (("r2", ValueError), ("local", FileNotFoundError),
                                   ("r2", landing_analysis.shapefile.ShapefileException)):
            config.source = source
            with self.subTest(source=source, error_type=error_type), \
                 patch("landing_analysis.settings", return_value=config), \
                 patch("landing_analysis.hydrogen_at", return_value=None), \
                 patch("landing_analysis.geology_region", side_effect=error_type(message)), \
                 self.assertLogs("lunav.data", level="WARNING") as logs:
                result = landing_analysis.region_context(-89.5, 0)
            text = "\n".join(logs.output)
            self.assertIn(f"source={source} error_type={error_type.__name__} detail=Invalid geometry", text)
            self.assertIn("access=[REDACTED] secret=[REDACTED] [URL REDACTED]", text)
            for sensitive in (config.access_key, config.secret_key, "storage.example", "test-signature"):
                self.assertNotIn(sensitive, text)
            self.assertTrue(all(record.exc_info is None for record in logs.records))
            detail = logs.records[0].getMessage().split(" detail=", 1)[1]
            self.assertLessEqual(len(detail), 1000)
            self.assertNotIn("\n", detail)
            self.assertIsNone(result["geology"])
            self.assertEqual(result["warnings"], ["Geologic dataset unavailable; unit classification is unknown."])

    def test_two_site_requests_overlap_but_a_third_is_rejected(self):
        import main
        entered = Barrier(3)
        release = Event()

        def analyze(**params):
            entered.wait(timeout=5)
            self.assertTrue(release.wait(timeout=5))
            return params

        with patch("main.analyze_landing_site", side_effect=analyze), \
             patch("main.get_terrain") as get_terrain, ThreadPoolExecutor(max_workers=2) as pool:
            get_terrain.cache_info.return_value.currsize = 0
            a = pool.submit(main.landing_analysis, main.LandingAnalysisRequest(lat=-89, lon=0, et=0))
            b = pool.submit(main.landing_analysis, main.LandingAnalysisRequest(lat=-88, lon=45, et=0))
            try:
                entered.wait(timeout=5)
                with self.assertRaises(main.HTTPException) as error:
                    main.landing_analysis(main.LandingAnalysisRequest(lat=-87, lon=90, et=0))
                self.assertEqual(error.exception.status_code, 503)
            finally:
                release.set()
            self.assertEqual(a.result(timeout=5)["lat"], -89)
            self.assertEqual(b.result(timeout=5)["lat"], -88)

    def test_identical_landing_requests_share_work_and_allow_retry_after_failure(self):
        import main
        params = main.LandingAnalysisRequest(lat=-89, lon=0, et=0, duration_hours=1)
        for outcome in ({"warnings": []}, {"warnings": ["Incomplete DEM coverage"]},
                        DataAccessError("network", "Storage unavailable")):
            with self.subTest(outcome=outcome):
                main.landing_results.clear()
                self.addCleanup(main.landing_results.clear)
                started, waiting, release = Event(), Event(), Event()
                pending = Future()
                original_result = pending.result

                def analyze(**kwargs):
                    started.set()
                    if not release.wait(timeout=5):
                        raise TimeoutError("Test did not release analysis")
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                def wait_for_result():
                    waiting.set()
                    return original_result(timeout=5)

                with patch("main.analysis_slots", BoundedSemaphore(1)), \
                     patch("main.analyze_landing_site", side_effect=analyze) as calculate, \
                     patch("main.get_terrain") as get_terrain:
                    get_terrain.cache_info.return_value.currsize = 0
                    with patch("main.Future", return_value=pending), \
                         patch.object(pending, "result", side_effect=wait_for_result), \
                         ThreadPoolExecutor(max_workers=2) as pool:
                        first = pool.submit(main.landing_analysis, params)
                        try:
                            self.assertTrue(started.wait(timeout=5))
                            second = pool.submit(main.landing_analysis, params)
                            self.assertTrue(waiting.wait(timeout=5))
                            self.assertEqual(calculate.call_count, 1)
                        finally:
                            release.set()
                        for request in (first, second):
                            if isinstance(outcome, Exception):
                                with self.assertRaisesRegex(DataAccessError, "Storage unavailable"):
                                    request.result(timeout=5)
                            else:
                                self.assertEqual(request.result(timeout=5), outcome)
                    self.assertEqual(main.landing_pending, {})
                    calculate.side_effect = None
                    calculate.return_value = {"warnings": []}
                    self.assertIsInstance(main.landing_analysis(params), dict)
                    self.assertEqual(calculate.call_count, 1 if outcome == {"warnings": []} else 2)

    def test_scientific_request_releases_slots_when_setup_or_cleanup_fails(self):
        import main
        failures = [
            ("main.perf_counter", RuntimeError("injected failure")),
            ("main.metrics", RuntimeError("injected failure")),
            ("main.metrics", [{}, RuntimeError("injected failure")]),
            ("main.get_terrain", RuntimeError("injected failure")),
            ("main.psutil.Process", RuntimeError("injected failure")),
            ("main.data_log.info", RuntimeError("injected failure")),
        ]
        for target, failure in failures:
            with self.subTest(target=target, failure=failure), \
                 patch("main.analysis_slots", BoundedSemaphore(2)) as slots, \
                 patch("main.get_terrain") as get_terrain, \
                 patch("main.metrics", return_value={}), \
                 patch("main.data_log.info"), \
                 patch(target, side_effect=failure):
                get_terrain.cache_info.return_value.currsize = 1
                with self.assertRaisesRegex(RuntimeError, "injected failure"):
                    with main.scientific_request():
                        pass
                self.assertTrue(slots.acquire(blocking=False))
                self.assertTrue(slots.acquire(blocking=False))
                self.assertFalse(slots.acquire(blocking=False))

    def test_independent_block_misses_do_not_share_a_network_lock(self):
        cache = ByteLRU(16)
        entered = Barrier(2)

        def create():
            entered.wait(timeout=5)
            return np.ones(2, dtype=np.float32)

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(cache.get_or_create, "a", create)
            b = pool.submit(cache.get_or_create, "b", create)
            self.assertEqual(a.result(timeout=5).size, 2)
            self.assertEqual(b.result(timeout=5).size, 2)
        self.assertEqual(cache.bytes, 16)

    def test_flush_snapshot_does_not_lose_rays_added_during_remote_write(self):
        cache = HorizonCache("v1")
        config = SimpleNamespace(cache_enabled=True, cache_prefix="cache/test")
        writing, release = Event(), Event()
        saved = []

        def put(key, value):
            saved.append(value)
            writing.set()
            self.assertTrue(release.wait(timeout=5))

        with patch("data_access.cache.settings", return_value=config), \
             patch("data_access.cache.read_json", return_value={}), \
             patch("data_access.cache.put_json", side_effect=put), ThreadPoolExecutor(max_workers=1) as pool:
            def ray(angle):
                return cache.get_or_create(-89, 0, angle, 0, 1000, 15,
                                           lambda: HorizonResult(1, True, 1000), HorizonResult)
            ray(0)
            flush = pool.submit(cache.flush)
            try:
                self.assertTrue(writing.wait(timeout=5))
                ray(90)
                self.assertTrue(cache.dirty)
                self.assertEqual(len(saved[0]["rays"]), 1)
            finally:
                release.set()
            flush.result(timeout=5)
            cache.flush()
            self.assertEqual(len(saved[-1]["rays"]), 2)

    def test_hydrogen_preserves_exact_nearest_cell_ties(self):
        spec = {"width": 720, "height": 360, "lon_start": -179.75,
                "lat_start": -89.75, "spacing": .5, "key": "hydrogen.tif",
                "etag": "v1", "range_ppm": [0, 117], "source": "Figure 6"}
        with patch("data_access.hydrogen.catalog", return_value={"hydrogen": spec}), \
             patch("data_access.hydrogen.cell", return_value=42) as cell:
            result = hydrogen.at(0, 180)
            self.assertEqual((result["sample_lat"], result["sample_lon"]), (-.25, -179.75))
            cell.assert_called_with("hydrogen.tif", "v1", 179, 0)
            self.assertEqual(result["value_ppm"], 42)

    def test_geology_uses_index_before_opening_objects_and_preserves_order(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from shapely.geometry import Polygon

        triangle = Polygon([(0, 0), (0, 10), (10, 0)])
        rows = [
            {"source_id": i, "FIRST_Unit": str(i), "geometry": triangle.wkb,
             "bbox": {"xmin": 0., "ymin": 0., "xmax": 10., "ymax": 10.}}
            for i in [2, 1]
        ]
        buf = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows), buf, row_group_size=1)
        content = buf.getvalue()
        manifest = {"files": [
            {"key": "relevant", "size": len(content), "etag": "v1", "row_groups": 2,
             "groups": [{"bbox": [0, 0, 10, 10], "count": 1}, {"bbox": [0, 0, 10, 10], "count": 1}]},
            {"key": "irrelevant", "size": 10000, "etag": "v1", "row_groups": 1,
             "groups": [{"bbox": [1000, 1000, 2000, 2000]}]},
        ]}
        with patch("data_access.geology.index", return_value=manifest), \
             patch("data_access.geology.RangeFile", side_effect=lambda *a: io.BytesIO(content)) as opened:
            actual = list(geology.records([1, 1, 2, 2]))
        self.assertEqual([row[0] for row in actual], ["1", "2"])
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(opened.call_args.args[0], "relevant")

    def test_remote_cog_matches_local_elevation_slope_horizon_with_partial_reads(self):
        # A real HTTP server records transferred ranges; this catches accidental
        # full-raster reads that mocked rasterio.open tests cannot detect.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.tif"
            cog = Path(directory) / "terrain.tif"
            data = np.random.default_rng(1).normal(100, 10, (1024, 1024)).astype("float32")
            data[500:510, 500:510] = -9999
            with rasterio.open(path, "w", driver="GTiff", count=1, width=1024, height=1024,
                               dtype="float32", crs=LUNAR_CRS, nodata=-9999,
                               transform=from_origin(-15360, 15360, 30, 30)) as out:
                out.write(data, 1)
            raster_copy(path, cog, driver="COG", blocksize=128, compress="DEFLATE")
            payload = cog.read_bytes()
            transfers = []

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_HEAD(self):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()

                def do_GET(self):
                    match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                    if not match:
                        # Size probe: advertise size, close without streaming the file.
                        self.do_HEAD()
                        return
                    start, end = map(int, match.groups())
                    end = min(end, len(payload) - 1)
                    transfers.append((start, end))
                    self.send_response(206)
                    self.send_header("Content-Length", str(end - start + 1))
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                    self.end_headers()
                    self.wfile.write(payload[start:end + 1])

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"/vsicurl/http://127.0.0.1:{server.server_port}/terrain.tif"
                with patch("data_access.storage.raster_path", return_value=url):
                    remote = LunarTerrain(windowed=True, source={"id": "test", "key": "test", "etag": "v1"})
                    local = LunarTerrain(path, windowed=True)
                    self.assertEqual(remote.surface_properties(-89.9, 20), local.surface_properties(-89.9, 20))
                    self.assertEqual(
                        remote.get_horizon_elevation(-89.9, 20, 90, max_distance_m=3000),
                        local.get_horizon_elevation(-89.9, 20, 90, max_distance_m=3000),
                    )
                self.assertTrue(transfers)
                self.assertLess(sum(b - a + 1 for a, b in transfers), len(payload) // 2)
                self.assertIsNone(remote._heights)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
