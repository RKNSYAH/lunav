"""Opt-in R2 validation and transfer/memory measurement (never runs at startup).

  uv run python backend/validate_r2_data.py --env-file backend/.env --terrain-only
  uv run python backend/validate_r2_data.py --env-file backend/.env

The local range relay counts actual bytes fetched from R2 by GDAL. It serves
only the configured bucket and is bound to loopback for this process.
"""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Thread
from time import monotonic
from unittest.mock import patch
from urllib.parse import unquote

import numpy as np
import psutil
import rasterio
from rasterio.windows import Window

from data_access.config import BASE, settings
from data_access.storage import catalog, metrics, read_bytes, request
from terrain import LunarTerrain, get_terrain


@contextmanager
def measured_ranges():
    sizes = {}

    def object_size(key):
        if key not in sizes:
            sizes[key] = request("head_object", Key=key)["ContentLength"]
        return sizes[key]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            key = unquote(self.path[1:])
            try:
                match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                if not match:
                    self.send_response(200)
                    self.send_header("Content-Length", str(object_size(key)))
                    self.end_headers()
                    return
                start, end = map(int, match.groups())
                data = read_bytes(key, start=start, length=end - start + 1, limit=16 * 1024 * 1024)
                size = object_size(key)
                self.send_response(206)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Range", f"bytes {start}-{start + len(data) - 1}/{size}")
                self.end_headers()
                self.wfile.write(data)
            except Exception:
                self.send_error(503, "Data unavailable")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with patch("data_access.storage.raster_path",
                   side_effect=lambda key: f"/vsicurl/http://127.0.0.1:{server.server_port}/{key}"):
            yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def delta(before):
    return {key: round(value - before.get(key, 0), 4) for key, value in metrics().items()}


def validate(terrain_only=False, duration=1):
    report = {"terrain": [], "source_mode": "r2"}
    for name, filename in [
        ("south-pole-30m", "moon-trek-lola-south-pole-30m.tif"),
        ("ldem-240m", "LDEM_60S_240MPP_ADJ.tiff"),
    ]:
        key = f"terrain/{name}.tif"
        info = request("head_object", Key=key)
        before = metrics()
        from data_access.storage import open_raster
        with measured_ranges(), open_raster(key=key) as remote:
            result = {"dataset": name, "object_bytes": info["ContentLength"]}
            original = BASE / "data" / filename
            if original.exists():
                with rasterio.open(original) as local:
                    assert remote.crs == local.crs
                    assert remote.transform == local.transform
                    assert remote.scales == local.scales and remote.offsets == local.offsets
                    for col, row in [(0, 0), (remote.width // 2, remote.height // 2),
                                     (remote.width - 64, remote.height - 64)]:
                        window = Window(col, row, 64, 64)
                        a, b = local.read(1, window=window, masked=True), remote.read(1, window=window, masked=True)
                        np.testing.assert_array_equal(np.ma.getmaskarray(a), np.ma.getmaskarray(b))
                        np.testing.assert_array_equal(a.filled(np.nan), b.filled(np.nan))
                result["local_parity"] = "3 windows, exact"
            else:
                remote.read(1, window=Window(remote.width // 2, remote.height // 2, 1, 1))
                result["local_parity"] = "source unavailable"
        result.update(delta(before))
        assert result["r2_bytes"] < info["ContentLength"] / 4
        report["terrain"].append(result)
    if not terrain_only:
        import landing_analysis as analysis
        from lunar_engine import initialize_spice_kernels
        import spiceypy as spice
        initialize_spice_kernels()
        before = metrics()
        start = monotonic()
        with measured_ranges():
            result = analysis.analyze_landing_site(-89.5, 0, spice.str2et("2026-11-18"), duration)
            get_terrain().flush_horizons()
        report["landing"] = {
            "seconds": round(monotonic() - start, 3), "duration_hours": duration,
            "rss_mb": round(psutil.Process().memory_info().rss / 1024**2, 1),
            "peak_rss_mb": round(getattr(psutil.Process().memory_info(), "peak_wset",
                                         psutil.Process().memory_info().rss) / 1024**2, 1),
            "warnings": result["warnings"], "elevation_m": result["elevation_m"],
            "geology": result["geology"], "hydrogen": result["hydrogen"], **delta(before),
        }
        assert not result["warnings"], result["warnings"]
        assert result["geology"] is not None and result["hydrogen"] is not None
        # Repeated requests must reuse the exact horizons and regional context.
        if settings().cache_enabled:
            before = metrics()
            analysis.analyze_landing_site(-89.5, 0, spice.str2et("2026-11-18"), duration)
            report["repeat"] = delta(before)
            assert report["repeat"].get("horizon_cache_misses", 0) == 0
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file")
    parser.add_argument("--terrain-only", action="store_true")
    parser.add_argument("--duration", type=int, choices=range(1, 337), default=1)
    args = parser.parse_args()
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file)
    validate(args.terrain_only, args.duration)
