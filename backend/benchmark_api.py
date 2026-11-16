"""Measure full HTTP responses from an already-running backend, in milliseconds."""

import argparse
from http.client import HTTPException
import json
import math
import statistics
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def benchmark(base_url, path, payload, runs, timeout):
    encoded = json.dumps(payload, allow_nan=False).encode()
    request = Request(base_url + path, data=encoded, headers={
        "Accept": "application/json", "Content-Type": "application/json",
    })
    repeated_ms = []
    failures = 0
    seen_warnings = set()
    print(f"\n{request.get_method()} {path}", flush=True)
    for index in range(runs + 1):
        label = "first" if index == 0 else f"repeat {index:02d}"
        started = time.perf_counter_ns()
        status = "no response"
        try:
            with urlopen(request, timeout=timeout) as response:
                status = f"HTTP {response.status}"
                body = response.read()
            elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
        except (HTTPError, URLError, OSError, HTTPException) as exc:
            elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
            if isinstance(exc, HTTPError):
                status = f"HTTP {exc.code}"
                exc.close()
            print(f"  {label:10} {elapsed_ms:12.3f} ms  FAIL {status}: {exc}", flush=True)
            failures += 1
            if not isinstance(exc, HTTPError):
                print("  Stopping this endpoint after a connection/read failure; the server may still be computing.")
                break
            continue

        try:
            result = json.loads(body)
            if not isinstance(result, dict) or not result:
                raise ValueError("Expected a nonempty JSON object")
            if path == "/flight_opportunities":
                if not isinstance(result.get("opportunities"), list) or not isinstance(result.get("diagnostics"), dict):
                    raise ValueError("Unexpected flight-opportunities response")
                warnings = []
                detail = f"opportunities={len(result['opportunities'])}"
            else:
                required = {"warnings", "sunlight", "earth_visibility", "both_visible"}
                if not required <= result.keys() or any(result.get(key) != payload[key]
                                                       for key in ("lat", "lon", "duration_hours")):
                    raise ValueError("Unexpected landing-analysis response")
                warnings = result["warnings"]
                if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
                    raise ValueError("Expected a list of warning strings")
                detail = f"warnings={len(warnings)}"
        except (ValueError, UnicodeError) as exc:
            print(f"  {label:10} {elapsed_ms:12.3f} ms  FAIL {status}: {exc}", flush=True)
            failures += 1
            continue

        if index:
            repeated_ms.append(elapsed_ms)
        print(f"  {label:10} {elapsed_ms:12.3f} ms  {status} {detail}", flush=True)
        for warning in warnings:
            if warning not in seen_warnings:
                print(f"    WARNING: {warning}", flush=True)
                seen_warnings.add(warning)

    if repeated_ms:
        print(f"  repeats: n={len(repeated_ms)}/{runs}  min={min(repeated_ms):.3f} ms"
              f"  median={statistics.median(repeated_ms):.3f} ms  max={max(repeated_ms):.3f} ms")
    else:
        print("  repeats: no successful samples")
    attempted = index + 1
    print(f"  failures: {failures}/{attempted}")
    if attempted < runs + 1:
        print(f"  skipped: {runs + 1 - attempted} requests")
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--lat", type=float, default=-89.5)
    parser.add_argument("--lon", type=float, default=0)
    parser.add_argument("--launch-site-id", default="KSC_LC39A", help="Earth launch-pad ID (default: KSC_LC39A)")
    parser.add_argument("--et", type=float, default=0, help="Seconds past J2000 (default: 0)")
    parser.add_argument("--duration-hours", type=int, default=120)
    parser.add_argument("--runs", type=int, default=10, help="Repeats after the first request (default: 10)")
    parser.add_argument("--timeout", type=float, default=120, help="Socket timeout in seconds (default: 120)")
    args = parser.parse_args(argv)
    url = urlsplit(args.base_url)
    if url.scheme not in ("http", "https") or not url.netloc or url.query or url.fragment:
        parser.error("--base-url must be an HTTP(S) URL without a query or fragment")
    if not -90 <= args.lat <= 90 or not -180 <= args.lon <= 180 or not math.isfinite(args.et):
        parser.error("Coordinates must be finite and in range; --et must be finite")
    if not 1 <= args.duration_hours <= 336 or args.runs < 1:
        parser.error("--duration-hours must be 1..336 and --runs must be at least 1")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive and finite")
    payload = {"lat": args.lat, "lon": args.lon, "et": args.et, "duration_hours": args.duration_hours}
    flight_payload = {"launch_site_id": args.launch_site_id, "landing_site": [args.lat, args.lon]}
    print(f"Backend: {args.base_url}\nLanding request: {json.dumps(payload)}")
    print(f"Flight request: {json.dumps(flight_payload)}")
    print("Sequential HTTP timings include connection and full body transfer, not client JSON parsing.")
    print("First is not necessarily cold; repeats may use 5-minute landing / 30-minute flight-search caches.")
    print("Flights search from the current half-hour bucket, not --et; weather is fetched on repeats.")
    print("Terrain caches can persist across restarts. Compare the same data source and cache state.")
    print("Successful warning-bearing responses are included in summaries, but may have incomplete data.")
    failures = 0
    for path, data in (("/flight_opportunities", flight_payload), ("/landing_analysis", payload)):
        failures += benchmark(args.base_url.rstrip("/"), path, data, args.runs, args.timeout)
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
