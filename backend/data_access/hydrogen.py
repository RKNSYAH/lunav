"""Lossless, nearest-cell lookup of the published Figure 6 grid."""

from functools import lru_cache

import numpy as np
from rasterio.windows import Window
from pyproj import CRS

from .config import DataAccessError
from .storage import catalog, open_raster, request


def at(lat, lon):
    spec = catalog()["hydrogen"]
    if (spec.get("width") != 720 or spec.get("height") != 360 or spec.get("spacing") != .5
        or spec.get("lon_start") != -179.75 or spec.get("lat_start") != -89.75):
        raise DataAccessError("incompatible_data", "Hydrogen grid metadata is incompatible with Figure 6.")
    # Match np.argmin on the original ascending axes, including exact ties and
    # +/-180 longitude. Axis vectors are tiny; the abundance grid stays remote.
    lons = spec["lon_start"] + np.arange(spec["width"]) * spec["spacing"]
    lats = spec["lat_start"] + np.arange(spec["height"]) * spec["spacing"]
    col = int(np.argmin(np.abs((lons - lon + 180) % 360 - 180)))
    row = int(np.argmin(np.abs(lats - lat)))
    value = cell(spec["key"], spec["etag"], row, col)
    if value is None:
        raise DataAccessError("missing_measurement", "No hydrogen measurement is available at this location.")
    return {
        "value_ppm": value, "sample_lat": float(lats[row]), "sample_lon": float(lons[col]),
        "grid_spacing_deg": spec["spacing"], "range_ppm": spec["range_ppm"],
        "source": spec["source"],
    }


@lru_cache(maxsize=512)
def cell(key, version, row, col):
    verify_version(key, version)
    with open_raster(key=key) as src:
        crs = CRS.from_wkt(src.crs.to_wkt()) if src.crs else None
        if (crs is None or not crs.is_geographic or abs(crs.ellipsoid.semi_major_metre - 1737400) > .001
            or abs(crs.ellipsoid.semi_minor_metre - 1737400) > .001):
            raise DataAccessError("incompatible_crs", "Hydrogen data must use lunar coordinates.")
        if (src.shape != (360, 720) or src.count != 1
            or tuple(src.transform)[:6] != (.5, 0, -180, 0, -.5, 90)):
            raise DataAccessError("incompatible_data", "Hydrogen raster geometry is incompatible with Figure 6.")
        # Converted TIFF is north-up; source text latitude is ascending.
        value = src.read(1, window=Window(col, src.height - 1 - row, 1, 1), masked=True)[0, 0]
        return None if np.ma.is_masked(value) or not np.isfinite(value) else float(value)


@lru_cache(maxsize=4)
def verify_version(key, version):
    if request("head_object", Key=key)["ETag"] != version:
        raise DataAccessError("version_mismatch", "Hydrogen data differs from the dataset catalog.")
