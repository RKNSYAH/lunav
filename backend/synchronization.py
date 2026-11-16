"""Small process-local locks; never hold the SPICE lock during data access."""

from functools import lru_cache, wraps
from threading import RLock


spice_lock = RLock()


def serialized_lru(maxsize=1):
    """Share one initialized resource even when two cold requests arrive together."""
    def decorate(function):
        cached = lru_cache(maxsize=maxsize)(function)
        lock = RLock()

        @wraps(function)
        def call(*args, **kwargs):
            with lock:
                return cached(*args, **kwargs)

        def clear():
            with lock:
                cached.cache_clear()

        call.cache_clear = clear
        call.cache_info = cached.cache_info
        return call
    return decorate
