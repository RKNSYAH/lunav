"""Bounded S3 reads and range-seekable Parquet files, with transport metrics."""

from collections import Counter
from contextlib import contextmanager
import io
import json
import logging
from threading import Lock
from time import monotonic
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
import rasterio

from .config import DataAccessError, settings
from synchronization import serialized_lru

log = logging.getLogger("lunav.data")
_metrics = Counter()
_metrics_lock = Lock()


def metric(name, value=1):
    with _metrics_lock:
        _metrics[name] += value


def metrics():
    with _metrics_lock:
        return dict(_metrics)


@serialized_lru(maxsize=1)
def client():
    config = settings()
    if not all((config.endpoint, config.access_key, config.secret_key)):
        raise DataAccessError("configuration", "Scientific storage credentials are not configured.")
    return boto3.client(
        "s3", endpoint_url=config.endpoint, aws_access_key_id=config.access_key,
        aws_secret_access_key=config.secret_key, region_name="auto",
        config=Config(connect_timeout=5, read_timeout=15, max_pool_connections=4,
                      retries={"total_max_attempts": 2, "mode": "standard"},
                      s3={"addressing_style": "path"}),
    )


def storage_error(exc):
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code")
        if code in {"NoSuchKey", "404", "NotFound"}:
            return DataAccessError("missing_object", "A required scientific data object is missing.")
        if code in {"AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken", "403"}:
            return DataAccessError("authentication", "Scientific storage authentication failed.")
        if code in {"PreconditionFailed", "412"}:
            return DataAccessError("version_mismatch", "Scientific data changed; refresh the dataset catalog.")
    return DataAccessError("network", "Scientific storage is temporarily unavailable.")


def request(method, **kwargs):
    start = monotonic()
    try:
        return getattr(client(), method)(Bucket=settings().bucket, **kwargs)
    except (ClientError, BotoCoreError) as exc:
        raise storage_error(exc) from None
    finally:
        metric("r2_requests")
        metric("r2_seconds", monotonic() - start)


def read_bytes(key, *, limit=2 * 1024 * 1024, start=None, length=None, etag=None):
    args = {"Key": key}
    if etag:
        args["IfMatch"] = etag
    if start is not None:
        if not length:
            return b""
        args["Range"] = f"bytes={start}-{start + length - 1}"
    response = request("get_object", **args)
    body = response["Body"]
    with body:
        if response["ContentLength"] > limit:
            raise DataAccessError("read_limit", "Scientific data read exceeded its configured limit.")
        if start is not None and (
            response["ResponseMetadata"]["HTTPStatusCode"] != 206
            or not response.get("ContentRange", "").startswith(f"bytes {start}-")
        ):
            raise DataAccessError("range_unsupported", "Scientific storage does not support range reads.")
        started = monotonic()
        try:
            content = body.read(limit + 1)
        except (BotoCoreError, OSError) as exc:
            raise storage_error(exc) from None
        finally:
            metric("r2_seconds", monotonic() - started)
    metric("r2_bytes", len(content))
    if len(content) != response["ContentLength"] or len(content) > limit:
        raise DataAccessError("corrupt_data", "Scientific storage returned incomplete data.")
    return content


def read_json(key, **kwargs):
    try:
        return json.loads(read_bytes(key, **kwargs))
    except (UnicodeError, ValueError):
        raise DataAccessError("corrupt_data", "Scientific metadata is invalid.") from None


def put_json(key, value):
    request("put_object", Key=key, Body=json.dumps(value, allow_nan=False, separators=(",", ":")).encode(),
            ContentType="application/json")


@serialized_lru(maxsize=1)
def catalog():
    value = read_json(settings().manifest_key)
    if (not isinstance(value, dict) or value.get("schema_version") != 1
        or not isinstance(value.get("terrain"), list)
        or not all(isinstance(value.get(k), dict) for k in ("geology", "hydrogen", "overlays"))):
        raise DataAccessError("incomplete_index", "Scientific dataset catalog is incomplete or incompatible.")
    try:
        for spec in [*value["terrain"], value["geology"], value["hydrogen"], *value["overlays"].values()]:
            if not all(isinstance(spec[k], str) and spec[k] for k in ("key", "etag")):
                raise ValueError
        if set(value["overlays"]) != {"geology", "hydrogen"}:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise DataAccessError("incomplete_index", "Scientific dataset catalog has missing object references.") from None
    return value


class RangeFile(io.RawIOBase):
    """Seekable object without whole-file buffering or speculative read-ahead."""

    def __init__(self, key, size, etag=None):
        super().__init__()
        self.key, self.size, self.etag, self.position = key, size, etag, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        position = offset + (self.position if whence == 1 else self.size if whence == 2 else 0)
        if position < 0 or whence not in (0, 1, 2):
            raise ValueError("Invalid seek.")
        self.position = position
        return position

    def read(self, size=-1):
        if size < 0:
            size = self.size - self.position
        size = min(size, max(0, self.size - self.position))
        if size > 16 * 1024 * 1024:
            raise DataAccessError("read_limit", "Indexed scientific block is too large.")
        result = read_bytes(self.key, start=self.position, length=size,
                            limit=16 * 1024 * 1024, etag=self.etag) if size else b""
        self.position += len(result)
        return result

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


_urls = {}
_url_lock = Lock()


@serialized_lru(maxsize=1)
def configure_raster_cache():
    # GDAL_CACHEMAX is process-global, unlike most per-thread GDAL options.
    # Do not restore it on each read: overlapping Env contexts could restore an
    # old (unbounded for this dyno) value while another reader is active.
    rasterio.env.set_gdal_config("GDAL_CACHEMAX", 24 * 1024 * 1024)


def raster_path(key):
    config = settings()
    # Prefer authenticated URLs when credentials are available. A public base
    # URL is optional; it must name the bucket root, not end in /terrain.
    if config.terrain_url and not (config.endpoint and config.access_key and config.secret_key):
        return "/vsicurl/" + config.terrain_url + "/" + quote(key, safe="/")
    with _url_lock:
        entry = _urls.get(key)
        if entry is None or monotonic() >= entry[0]:
            url = client().generate_presigned_url(
                "get_object", Params={"Bucket": config.bucket, "Key": key}, ExpiresIn=3600,
            )
            entry = (monotonic() + 3000, url)
            _urls[key] = entry
        return "/vsicurl/" + entry[1]


@contextmanager
def open_raster(path=None, *, key=None):
    start = monotonic()
    configure_raster_cache()
    # Values are bytes. Disable per-handle VSI caches and sidecar/directory probes.
    with rasterio.Env(
        CPL_VSIL_CURL_CACHE_SIZE=8 * 1024 * 1024,
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_USE_HEAD=False,
        VSI_CACHE=False, GDAL_HTTP_CONNECTTIMEOUT=5, GDAL_HTTP_TIMEOUT=15,
        GDAL_HTTP_MAX_RETRY=1, GDAL_HTTP_RETRY_DELAY=0.5,
    ):
        try:
            with rasterio.open(raster_path(key) if key else path) as src:
                yield src
        except rasterio.errors.RasterioError as exc:
            # Never propagate GDAL messages containing signed URLs.
            message = str(exc).lower()
            if "403" in message or "401" in message:
                code, detail = "authentication", "Scientific raster authentication failed."
            elif "404" in message:
                code, detail = "missing_object", "A required scientific raster is missing."
            elif "range downloading not supported" in message:
                code, detail = "range_unsupported", "Scientific storage does not support range reads."
            elif "not recognized as" in message or "unsupported" in message:
                code, detail = "unsupported_raster", "The scientific raster format is unsupported or corrupt."
            else:
                code, detail = "raster_unavailable", "The scientific raster could not be opened or read."
            raise DataAccessError(code, detail) from None
        finally:
            metric("raster_seconds", monotonic() - start)
