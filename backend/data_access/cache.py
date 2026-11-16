"""Byte-bounded block cache and exact, date-independent persistent horizon rays."""

from collections import OrderedDict
from hashlib import sha256
import json
import logging
import math
from threading import Lock, RLock

from .config import DataAccessError, settings
from .storage import metric, put_json, read_json

log = logging.getLogger("lunav.data")


class ByteLRU:
    def __init__(self, max_bytes):
        self.max_bytes = max_bytes
        self.bytes = 0
        self.items = OrderedDict()
        self.lock = RLock()

    def get_or_create(self, key, create):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                metric("block_cache_hits")
                return self.items[key]
            metric("block_cache_misses")
        # Independent dataset handles can fetch different blocks concurrently.
        # A rare duplicate miss is allowed; only one copy enters the shared LRU.
        value = create()
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
            if value.nbytes <= self.max_bytes:
                while self.items and self.bytes + value.nbytes > self.max_bytes:
                    _, old = self.items.popitem(last=False)
                    self.bytes -= old.nbytes
                self.items[key] = value
                self.bytes += value.nbytes
            return value


blocks = ByteLRU(32 * 1024 * 1024)


class HorizonCache:
    """32 sites x 2048 scalar rays; no sampled terrain arrays in persistent JSON.

    An exact new bearing still needs a ray calculation. Do not interpolate a
    coarse angular profile into authoritative visibility. Concurrent dynos may
    replace a profile with fewer rays; this affects hits, never correctness.
    """

    def __init__(self, terrain_identity):
        self.identity = terrain_identity
        self.profiles = OrderedDict()
        self.dirty = set()
        self.write_disabled = False
        self.lock = RLock()
        self.flush_lock = Lock()

    def _profile(self, lat, lon, height, distance, step):
        identity = [1, "nearest-ray-curvature-v1", self.identity,
                    *[float(v).hex() for v in (lat, lon, height, distance, step)]]
        digest = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        key = settings().cache_prefix + "/" + digest + ".json"
        with self.lock:
            if key in self.profiles:
                self.profiles.move_to_end(key)
                return key, self.profiles[key]["rays"]
        # Persistent reads must not serialize unrelated sites behind one lock.
        profile = {}
        try:
            payload = read_json(key, limit=512 * 1024)
            if payload.get("identity") == identity:
                candidates = payload.get("rays", {})
                if isinstance(candidates, dict) and len(candidates) <= 2048:
                    for azimuth, ray in candidates.items():
                        if (isinstance(ray, list) and len(ray) == 3 and isinstance(ray[1], bool)
                            and (ray[0] is None or (math.isfinite(ray[0]) and -90 <= ray[0] <= 90))
                            and math.isfinite(ray[2]) and 0 <= ray[2] <= distance
                            and (not ray[1] or (ray[0] is not None and ray[2] == distance))):
                            profile[azimuth] = ray
        except (DataAccessError, ValueError, TypeError, KeyError):
            metric("horizon_persistent_misses")
        with self.lock:
            # Another caller may have populated this profile during the read.
            if key in self.profiles:
                self.profiles.move_to_end(key)
                return key, self.profiles[key]["rays"]
            if len(self.profiles) >= 32:
                old_key, _ = self.profiles.popitem(last=False)
                self.dirty.discard(old_key)
            self.profiles[key] = {"identity": identity, "rays": profile}
            return key, profile

    def get_or_create(self, lat, lon, azimuth, height, distance, step, create, result_type):
        if not settings().cache_enabled:
            return create()
        key, rays = self._profile(lat, lon, height, distance, step)
        angle = float(azimuth).hex()
        with self.lock:
            if angle in rays:
                metric("horizon_cache_hits")
                return result_type(*rays[angle])
        metric("horizon_cache_misses")
        value = create()
        with self.lock:
            # A profile evicted during computation can be safely discarded.
            if key in self.profiles and self.profiles[key]["rays"] is rays:
                if len(rays) >= 2048:
                    del rays[next(iter(rays))]
                rays[angle] = [value.horizon_elevation_deg, value.coverage_complete, value.covered_distance_m]
                self.dirty.add(key)
        return value

    def flush(self):
        # One writer prevents older snapshots overwriting newer ones. A second
        # request need not wait for another request's persistence.
        if not self.flush_lock.acquire(blocking=False):
            return
        try:
            with self.lock:
                if self.write_disabled:
                    self.dirty.clear()
                    return
                snapshots = {
                    key: {"identity": self.profiles[key]["identity"],
                          "rays": dict(self.profiles[key]["rays"])}
                    for key in self.dirty if key in self.profiles
                }
                self.dirty.clear()
            for key, snapshot in snapshots.items():
                try:
                    # Copy under the mutex, perform network I/O without it.
                    put_json(key, snapshot)
                except DataAccessError as exc:
                    log.warning("Horizon persistence unavailable (%s)", exc.code)
                    if exc.code == "authentication":
                        with self.lock:
                            self.write_disabled = True
                            self.dirty.clear()
                        break
        finally:
            self.flush_lock.release()
