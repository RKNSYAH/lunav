"""Explicit local/R2 configuration. No network activity at import or startup."""

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path


BASE = Path(__file__).resolve().parents[1]


class DataAccessError(RuntimeError):
    """A storage failure, distinct from valid but uncovered scientific data."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Settings:
    source: str
    bucket: str
    endpoint: str | None
    access_key: str | None
    secret_key: str | None
    terrain_url: str | None
    manifest_key: str
    cache_enabled: bool
    cache_prefix: str


@lru_cache(maxsize=1)
def settings():
    source = os.getenv("LUNAV_DATA_SOURCE", "r2" if os.getenv("R2_ENDPOINT") else "local")
    if source not in {"local", "r2"}:
        raise DataAccessError("configuration", "LUNAV_DATA_SOURCE must be local or r2.")
    return Settings(
        source, os.getenv("R2_BUCKET", "lunav-data"),
        os.getenv("R2_ENDPOINT"), os.getenv("R2_ACCESS_KEY_ID"),
        os.getenv("R2_SECRET_ACCESS_KEY"),
        os.getenv("LUNAV_TERRAIN_BASE_URL", "").rstrip("/") or None,
        os.getenv("LUNAV_DATA_MANIFEST", "catalog/active.json"),
        os.getenv("LUNAV_CACHE_ENABLED", "true").lower() == "true",
        os.getenv("LUNAV_CACHE_PREFIX", "cache/horizons/v1").strip("/"),
    )


def remote_enabled():
    return settings().source == "r2"
