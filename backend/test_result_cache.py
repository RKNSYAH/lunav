import unittest
from unittest.mock import patch

from result_cache import ResultCache


class ResultCacheTests(unittest.TestCase):
    def test_snapshots_are_isolated_and_expire(self):
        cache = ResultCache(max_entries=2, max_bytes=100, ttl_seconds=5)
        result = {"items": [1]}
        with patch("result_cache.monotonic", return_value=10) as clock:
            cache.put("key", result)
            result["items"].append(2)
            hit = cache.get("key")
            self.assertEqual(hit, {"items": [1]})
            hit["items"].clear()
            self.assertEqual(cache.get("key"), {"items": [1]})
            clock.return_value = 15
            self.assertIsNone(cache.get("key"))
            self.assertEqual(cache._bytes, 0)

    def test_entry_and_byte_budgets_evict_least_recently_used(self):
        cache = ResultCache(max_entries=2, max_bytes=8, ttl_seconds=5)
        cache.put("a", [1])
        cache.put("b", [2])
        self.assertEqual(cache.get("a"), [1])
        cache.put("c", [3])
        self.assertIsNone(cache.get("b"))
        cache.put("a", [1, 2])
        self.assertEqual(cache._bytes, 8)
        cache.put("large", list(range(20)))
        self.assertIsNone(cache.get("large"))
        cache.put("d", [4, 5])
        self.assertIsNone(cache.get("a"))
        self.assertIsNone(cache.get("c"))
        self.assertEqual(cache.get("d"), [4, 5])
        cache.clear()
        self.assertIsNone(cache.get("d"))
        self.assertEqual(cache._bytes, 0)


if __name__ == "__main__":
    unittest.main()
