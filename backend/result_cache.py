"""Small, process-local JSON snapshots with expiry and a byte budget."""

from collections import OrderedDict
from io import StringIO
import json
from threading import Lock
from time import monotonic


class ResultCache:
    def __init__(self, *, max_entries, max_bytes, ttl_seconds):
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl_seconds = ttl_seconds
        self._items = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires, payload = entry
            if monotonic() >= expires:
                self._items.pop(key)
                self._bytes -= len(payload)
                return None
            self._items.move_to_end(key)
        return json.loads(payload)

    def put(self, key, result):
        buffer = StringIO()
        size = 0
        for chunk in json.JSONEncoder(allow_nan=False, separators=(",", ":")).iterencode(result):
            size += len(chunk)
            if size > self.max_bytes:
                return
            buffer.write(chunk)
        payload = buffer.getvalue().encode("ascii")
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= len(old[1])
            while self._items and (
                len(self._items) >= self.max_entries or self._bytes + len(payload) > self.max_bytes
            ):
                _, (_, evicted) = self._items.popitem(last=False)
                self._bytes -= len(evicted)
            self._items[key] = (monotonic() + self.ttl_seconds, payload)
            self._bytes += len(payload)

    def clear(self):
        with self._lock:
            self._items.clear()
            self._bytes = 0
