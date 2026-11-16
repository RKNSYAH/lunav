"""Sample lunar terrain horizons; no SPICE or target ephemeris dependencies.

The supplied LOLA elevations are meters relative to a 1,737,400 m sphere.
Visibility is a sampled, target-centre estimate within a configurable search
range, not a guarantee about terrain beyond that range or below DEM resolution.
"""

from dataclasses import dataclass
from functools import lru_cache
from math import cos, isfinite, radians
from pathlib import Path

import numpy as np
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
import rasterio
from rasterio.errors import RasterioError
from rasterio.windows import Window
from data_access.config import DataAccessError, remote_enabled
from data_access.storage import catalog, open_raster, request
from data_access.cache import HorizonCache, blocks
from synchronization import serialized_lru


DEFAULT_DEM_PATH = Path(__file__).resolve().parent / "data" / "moon-trek-lola-south-pole-30m.tif"
FALLBACK_DEM_PATH = DEFAULT_DEM_PATH.with_name("LDEM_60S_240MPP_ADJ.tiff")
SLDEM_PATH = DEFAULT_DEM_PATH.with_name("SLDEM2015_128_60S_60N_000_360.JP2")
MOON_RADIUS_M = 1_737_400.0
MAX_DISTANCE_M = 120_000.0

class TerrainDataError(DataAccessError):
    """The configured DEM cannot be used for lunar terrain calculations."""

    def __init__(self, message, code="terrain_unavailable"):
        super().__init__(code, message)


@dataclass(frozen=True)
class HorizonResult:
    horizon_elevation_deg: float | None
    coverage_complete: bool
    covered_distance_m: float


def validate_observer(lat, lon, observer_height_m, max_distance_m):
    """Validate direct Python calls as well as HTTP requests."""
    if not isfinite(lat) or not -90 <= lat <= 90:
        raise ValueError("Latitude must be between -90 and 90 degrees.")
    if not isfinite(lon) or not -180 <= lon <= 180:
        raise ValueError("Longitude must be between -180 and 180 degrees.")
    if not isfinite(observer_height_m) or observer_height_m < 0:
        raise ValueError("Observer height above terrain must be finite and non-negative.")
    if not isfinite(max_distance_m) or not 0 < max_distance_m <= MAX_DISTANCE_M:
        raise ValueError(f"Search distance must be greater than zero and at most {MAX_DISTANCE_M} m.")


class LunarTerrain:
    """Prefer this DEM's valid samples, filling gaps from an optional fallback.

    Coordinates are east-positive lunar longitude and planetocentric latitude.
    Azimuth is clockwise from local north, matching site_angle(). Raster values
    use nearest-cell sampling at half a pixel's nominal spacing along a lunar
    geodesic. Grid north is deliberately not used as the target bearing.
    """

    def __init__(self, dem_path=DEFAULT_DEM_PATH, *, fallback=None,
                  windowed=False, elevation_transform=None, source=None):
        self._source = source
        try:
            with open_raster(dem_path, key=source["key"] if source else None) as src:
                if src.count != 1 or src.crs is None:
                    raise TerrainDataError("A single-band georeferenced lunar elevation DEM is required.")
                crs = CRS.from_wkt(src.crs.to_wkt())
                axes = crs.axis_info
                geographic = crs.is_geographic and windowed
                if not geographic and (not crs.is_projected or not axes or any(
                    not np.isclose(axis.unit_conversion_factor, 1.0) for axis in axes
                )):
                    raise TerrainDataError("The lunar DEM must use projected meter coordinates.")
                ellipsoid = crs.ellipsoid
                if not (
                    abs(ellipsoid.semi_major_metre - MOON_RADIUS_M) < 0.001
                    and abs(ellipsoid.semi_minor_metre - MOON_RADIUS_M) < 0.001
                ):
                    raise TerrainDataError("The DEM must use the LOLA 1,737,400 m lunar reference sphere.")
                unit = src.units[0]
                if unit and unit.lower() not in {"m", "meter", "meters", "metre", "metres"}:
                    raise TerrainDataError("DEM elevation values must be in meters.")
                self._path = str(dem_path)
                self.metadata = {
                    "dataset": source["id"] if source else Path(dem_path).name,
                    "version": source["etag"] if source else None,
                    "crs": src.crs.to_wkt(), "bounds": list(src.bounds),
                    "resolution": list(src.res), "elevation_unit": "m",
                    "reference_radius_m": MOON_RADIUS_M,
                }
                self._shape = src.shape
                self._block_shape = src.block_shapes[0]
                self._scale, self._offset = elevation_transform or (src.scales[0], src.offsets[0])
                self._heights = None if windowed else self._read_heights(src)
                self._inverse = ~src.transform
                self._wrap_longitude = geographic and np.isclose(src.bounds.right - src.bounds.left, 360)
                self._west = src.bounds.left
                pixel_size = min(
                    np.hypot(src.transform.a, src.transform.d),
                    np.hypot(src.transform.b, src.transform.e),
                )
                if geographic:
                    # Half the narrowest ground pixel within the latitude band avoids skipping cells.
                    pixel_size *= radians(1) * MOON_RADIUS_M * cos(radians(
                        max(abs(src.bounds.bottom), abs(src.bounds.top))
                    ))
                if not np.isfinite(pixel_size) or pixel_size <= 0:
                    raise TerrainDataError("The DEM has an invalid pixel size.")
                self.sample_step_m = float(pixel_size / 2.0)
        except DataAccessError as exc:
            raise TerrainDataError(str(exc), code=exc.code) from None
        except (RasterioError, ProjError, OSError) as exc:
            raise TerrainDataError("The lunar elevation DEM could not be loaded.") from exc

        if self._heights is not None:
            self._heights.setflags(write=False)
        self.radius_m = MOON_RADIUS_M
        self._project = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True)
        self._geod = crs.get_geod()
        self._fallback = fallback
        if fallback is not None:
            # ponytail: oversample coarse terrain; split ray spacing only if profiling warrants it.
            self.sample_step_m = min(self.sample_step_m, fallback.sample_step_m)
        self._cached_horizon = lru_cache(maxsize=256)(self._compute_horizon)
        self._cached_block = lru_cache(maxsize=32)(self._read_block)
        if source:
            self._cached_block = lambda row, col: blocks.get_or_create(
                (source["key"], source["etag"], row, col), lambda: self._read_block(row, col)
            )
        self._persistent_horizon = None
        self.elevation_at = lru_cache(maxsize=256)(self.elevation_at)

    def _read_heights(self, src, window=None):
        band = src.read(1, window=window, masked=True).astype(np.float32)
        values = band.filled(np.nan) * self._scale + self._offset
        values[~np.isfinite(values) | (np.abs(values) >= MOON_RADIUS_M)] = np.nan
        return values

    def _read_block(self, block_row, block_col):
        height, width = self._block_shape
        try:
            with open_raster(self._path, key=self._source["key"] if self._source else None) as src:
                values = self._read_heights(src, Window(block_col * width, block_row * height,
                                                       width, height))
        except DataAccessError as exc:
            raise TerrainDataError(str(exc), code=exc.code) from None
        except (RasterioError, OSError) as exc:
            raise TerrainDataError("The lunar elevation DEM could not be read.") from exc
        values.setflags(write=False)
        return values

    def _sample_local(self, lons, lats):
        if self._wrap_longitude:
            lons = (np.asarray(lons) - self._west) % 360 + self._west
        xs, ys = self._project.transform(lons, lats)
        cols = self._inverse.a * np.asarray(xs) + self._inverse.b * np.asarray(ys) + self._inverse.c
        rows = self._inverse.d * np.asarray(xs) + self._inverse.e * np.asarray(ys) + self._inverse.f
        height, width = self._shape
        inside = (
            np.isfinite(rows) & np.isfinite(cols)
            & (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
        )
        values = np.full(np.shape(rows), np.nan, dtype=np.float64)
        row, col = np.floor(rows[inside]).astype(int), np.floor(cols[inside]).astype(int)
        if self._heights is not None:
            values[inside] = self._heights[row, col]
        else:
            block_height, block_width = self._block_shape
            block_columns = (width + block_width - 1) // block_width
            block_ids = (row // block_height) * block_columns + col // block_width
            sampled = np.full(row.shape, np.nan)
            for block_id in np.unique(block_ids):
                block_row, block_col = divmod(int(block_id), block_columns)
                selected = block_ids == block_id
                sampled[selected] = self._cached_block(int(block_row), int(block_col))[
                    row[selected] % block_height, col[selected] % block_width
                ]
            values[inside] = sampled
        return values

    def _sample(self, lons, lats):
        """Fill missing samples from the fallback; leave unresolved gaps as NaN."""
        values = self._sample_local(lons, lats)
        missing = ~np.isfinite(values)
        if self._fallback is not None and missing.any():
            values[missing] = self._fallback._sample(
                np.asarray(lons)[missing], np.asarray(lats)[missing]
            )
        return values

    def elevation_at(self, lat, lon):
        validate_observer(lat, lon, 0.0, MAX_DISTANCE_M)
        value = float(self._sample(np.array([lon]), np.array([lat]))[0])
        return value if isfinite(value) else None

    def surface_properties(self, lat, lon):
        validate_observer(lat, lon, 0.0, MAX_DISTANCE_M)
        if self._fallback is not None:
            if not np.isfinite(self._sample_local(np.array([lon]), np.array([lat]))[0]):
                return self._fallback.surface_properties(lat, lon)
        elevation = self.elevation_at(lat, lon)
        spacing = self.sample_step_m * 2
        lons, lats, _ = self._geod.fwd(
            np.full(4, lon), np.full(4, lat), np.array([0, 90, 180, 270]), np.full(4, spacing)
        )
        heights = self._sample(lons, lats)
        slope = None
        if elevation is not None and np.isfinite(heights).all():
            gradient = np.hypot(heights[0] - heights[2], heights[1] - heights[3]) / (2 * spacing)
            slope = float(np.degrees(np.arctan(gradient)))
        return {"elevation_m": elevation, "slope_deg": slope, "slope_baseline_m": 2 * spacing}

    def get_horizon_elevation(
        self, lat, lon, azimuth_deg, observer_height_m=0.0, *, max_distance_m=MAX_DISTANCE_M
    ):
        validate_observer(lat, lon, observer_height_m, max_distance_m)
        if not isfinite(azimuth_deg):
            raise ValueError("Azimuth must be finite.")
        args = (float(lat), float(lon), float(azimuth_deg % 360),
                float(observer_height_m), float(max_distance_m))
        if self._persistent_horizon:
            return self._persistent_horizon.get_or_create(
                *args, self.sample_step_m, lambda: self._cached_horizon(*args), HorizonResult
            )
        return self._cached_horizon(*args)

    def flush_horizons(self):
        if self._persistent_horizon:
            self._persistent_horizon.flush()

    def _compute_horizon(self, lat, lon, azimuth_deg, observer_height_m, max_distance_m):
        ground = self.elevation_at(lat, lon)
        if ground is None:
            return HorizonResult(None, False, 0.0)

        # Include the last sample at the requested search distance
        count = int(np.ceil(max_distance_m / self.sample_step_m))
        distances = np.linspace(0, max_distance_m, count + 1)[1:]
        lons, lats, _ = self._geod.fwd(
            np.full(count, lon), np.full(count, lat),
            np.full(count, azimuth_deg), distances,
        )
        heights = self._sample(lons, lats)
        valid = np.isfinite(heights)
        missing = np.flatnonzero(~valid)
        prefix_count = int(missing[0]) if missing.size else count
        covered = float(distances[prefix_count - 1]) if prefix_count else 0.0
        if not valid.any():
            return HorizonResult(None, False, covered)

        theta = distances[valid] / self.radius_m
        terrain_radius = self.radius_m + heights[valid]
        horizontal = terrain_radius * np.sin(theta)
        # Calculate the terrain height relative to the observer, including Moon curvature
        vertical = (
            heights[valid] - ground - observer_height_m
            - 2.0 * terrain_radius * np.sin(theta / 2.0) ** 2
        )
        angles = np.degrees(np.arctan2(vertical, horizontal))
        return HorizonResult(float(np.max(angles)), bool(valid.all()), covered)

    def check_visibility(
        self, lat, lon, azimuth_deg, elevation_deg, observer_height_m=0.0,
        *, max_distance_m=MAX_DISTANCE_M,
    ):
        if not isfinite(elevation_deg) or not -90 <= elevation_deg <= 90:
            raise ValueError("Elevation must be between -90 and 90 degrees.")
        horizon = self.get_horizon_elevation(
            lat, lon, azimuth_deg, observer_height_m, max_distance_m=max_distance_m
        )
        if horizon.horizon_elevation_deg is not None and elevation_deg <= horizon.horizon_elevation_deg:
            # Terrain can block the target even if other samples are missing
            visible, reason = False, "terrain_blocked"
        elif horizon.coverage_complete:
            visible, reason = True, "clear_within_search_range"
        else:
            visible, reason = None, "incomplete_dem_coverage"
        return {
            "visible": visible,
            "horizon_elevation_deg": horizon.horizon_elevation_deg,
            "coverage_complete": horizon.coverage_complete,
            "covered_distance_m": horizon.covered_distance_m,
            "max_distance_m": max_distance_m,
            "reason": reason,
        }


@serialized_lru(maxsize=1)
def get_terrain():
    """Prefer polar terrain, then SLDEM's mid-latitudes; no persistent raster handles."""
    if remote_enabled():
        sources = catalog()["terrain"]
        if not sources:
            raise TerrainDataError("No terrain datasets are configured.")
        fallback = None
        # Manifest order is authoritative (fine polar -> coarse polar -> midlatitude).
        for source in reversed(sources):
            info = request("head_object", Key=source["key"])
            if info["ETag"] != source["etag"]:
                raise TerrainDataError("Terrain version differs from the dataset catalog.", "version_mismatch")
            fallback = LunarTerrain(
                windowed=True, fallback=fallback, source=source,
                elevation_transform=source.get("elevation_transform"),
            )
        fallback._persistent_horizon = HorizonCache(
            [[s["id"], s["key"], s["etag"], s.get("elevation_transform")] for s in sources]
        )
        return fallback
    # PDS JP2 label: radius = DN * 0.5 + 1737400; our elevations are DN * 0.5.
    # https://imbrium.mit.edu/DATA/SLDEM2015/GLOBAL/JP2/SLDEM2015_128_60S_60N_000_360_JP2.LBL
    fallback = LunarTerrain(SLDEM_PATH, windowed=True, elevation_transform=(0.5, 0.0)) if SLDEM_PATH.exists() else None
    if FALLBACK_DEM_PATH.exists():
        fallback = LunarTerrain(FALLBACK_DEM_PATH, fallback=fallback, windowed=True)
    return LunarTerrain(fallback=fallback, windowed=True)


def get_horizon_elevation(
    lat, lon, azimuth_deg, observer_height_m=0.0, *, max_distance_m=MAX_DISTANCE_M
):
    return get_terrain().get_horizon_elevation(
        lat, lon, azimuth_deg, observer_height_m, max_distance_m=max_distance_m
    )


def check_visibility(
    lat, lon, azimuth_deg, elevation_deg, observer_height_m=0.0, *, max_distance_m=MAX_DISTANCE_M
):
    return get_terrain().check_visibility(
        lat, lon, azimuth_deg, elevation_deg, observer_height_m, max_distance_m=max_distance_m
    )
