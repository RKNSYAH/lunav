import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import benchmark_api


class BenchmarkApiTests(unittest.TestCase):
    def test_timeout_stops_repeats_without_recording_success(self):
        output = io.StringIO()
        with redirect_stdout(output), patch("benchmark_api.urlopen", side_effect=TimeoutError("timed out")) as send:
            failures = benchmark_api.benchmark("http://127.0.0.1:8000", "/flight_opportunities",
                                               {"launch_site_id": "KSC_LC39A", "landing_site": [-89.5, 0]}, 10, 1)
        self.assertEqual(failures, 1)
        self.assertEqual(send.call_count, 1)
        self.assertIn("no successful samples", output.getvalue())
        self.assertIn("failures: 1/1", output.getvalue())
        self.assertIn("skipped: 10 requests", output.getvalue())

    def test_http_requests_timings_warnings_and_failures(self):
        requests = []
        landing_count = 0

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                nonlocal landing_count
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(("POST", self.path, payload))
                if self.path == "/flight_opportunities":
                    if payload["launch_site_id"] == "INVALID_RESPONSE":
                        self.reply(200, {"opportunities": {}, "diagnostics": {}})
                    else:
                        self.reply(200, {"opportunities": [], "diagnostics": {"searched": 1}})
                    return
                landing_count += 1
                if landing_count == 2:
                    self.reply(503, {"detail": "Data unavailable"})
                elif landing_count == 3:
                    self.reply(200, {"detail": "Not an analysis"})
                else:
                    self.reply(200, {**payload, "warnings": ["Incomplete DEM coverage"],
                                     "sunlight": {}, "earth_visibility": {}, "both_visible": {}})

            def reply(self, status, data):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            output = io.StringIO()
            try:
                ticks = [tick for index in range(8) for tick in (index * 10_000_000, index * 10_000_000 + 1_500_000)]
                with redirect_stdout(output), patch("benchmark_api.time.perf_counter_ns", side_effect=ticks):
                    exit_code = benchmark_api.main([
                        "--base-url", f"http://127.0.0.1:{server.server_port}/",
                        "--runs", "3", "--lat", "-89.5", "--lon", "20", "--et", "100",
                        "--duration-hours", "2",
                        "--launch-site-id", "CCAFS_LC40",
                    ])
                self.assertEqual(exit_code, 1)
                self.assertEqual([method for method, _, _ in requests], ["POST"] * 8)
                self.assertEqual([path for _, path, _ in requests], ["/flight_opportunities"] * 4 + ["/landing_analysis"] * 4)
                self.assertTrue(all(payload == {"launch_site_id": "CCAFS_LC40", "landing_site": [-89.5, 20]}
                                    for _, _, payload in requests[:4]))
                self.assertTrue(all(payload == {"lat": -89.5, "lon": 20, "et": 100, "duration_hours": 2}
                                    for _, _, payload in requests[4:]))
                text = output.getvalue()
                self.assertIn("n=3/3  min=1.500 ms  median=1.500 ms  max=1.500 ms", text)
                self.assertIn("n=1/3  min=1.500 ms", text)
                self.assertIn("FAIL HTTP 503", text)
                self.assertIn("Unexpected landing-analysis response", text)
                self.assertEqual(text.count("WARNING: Incomplete DEM coverage"), 1)
                self.assertIn("failures: 2/4", text)
                self.assertIn("opportunities=0", text)

                with redirect_stdout(io.StringIO()):
                    self.assertEqual(benchmark_api.benchmark(
                        f"http://127.0.0.1:{server.server_port}", "/flight_opportunities",
                        {"launch_site_id": "KSC_LC39A", "landing_site": [-89.5, 0]}, 1, 5,
                    ), 0)
                invalid_output = io.StringIO()
                with redirect_stdout(invalid_output):
                    self.assertEqual(benchmark_api.benchmark(
                        f"http://127.0.0.1:{server.server_port}", "/flight_opportunities",
                        {"launch_site_id": "INVALID_RESPONSE", "landing_site": [-89.5, 0]}, 1, 5,
                    ), 2)
                self.assertIn("Unexpected flight-opportunities response", invalid_output.getvalue())
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
