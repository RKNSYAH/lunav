"""Sample lunar terrain horizons; no SPICE or target ephemeris dependencies.

The supplied LOLA elevations are meters relative to a 1,737,400 m sphere.
Visibility is a sampled, target-centre estimate within a configurable search
range, not a guarantee about terrain beyond that range or below DEM resolution.
"""

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from pathlib import Path

import numpy as np
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
import rasterio
from rasterio.errors import RasterioError


DEFAULT_DEM_PATH = Path(__file__).resolve().parent / "data" / "moon-trek-lola-south-pole-30m.tif"
MOON_RADIUS_M = 1_737_400.0
MAX_DISTANCE_M = 120_000.0


LROC = {
  "lunar_imagery": {
    "global_lroc_wac_wmts": "https://trek.nasa.gov/tiles/Moon/EQ/LRO_WAC_Mosaic_Global_303ppd_v02/1.0.0/WMTSCapabilities.xml",
    "south_pole_lroc_nac_wmts": "https://trek.nasa.gov/tiles/Moon/EQ/LRO_NAC_AvgMosaic_SPole855_1mp_EQ/1.0.0/WMTSCapabilities.xml"
  },
  "illumination_heatmap_wmts": "https://trek.nasa.gov/tiles/Moon/SP/WAC_POLE_ILL_PCT_SOUTH_100M/1.0.0/WMTSCapabilities.xml",
  "earth_visibility_heatmap_wmts": "https://trek.nasa.gov/tiles/Moon/SP/ClrAVGVISIB_85S_060M_201608_EARTH_SP/1.0.0/WMTSCapabilities.xml",
  "lola_elevation_dem_geotiff": "https://trek.nasa.gov/moon/trekarcgis/rest/services/LRO_LOLA_DEM_SPole75_30mp_v04/ImageServer/exportImage?bbox=-61440%2C-61440%2C61440%2C61440&size=4096%2C4096&format=tiff&interpolation=RSP_NearestNeighbor&compression=LZ77&f=image"
}

class TerrainDataError(RuntimeError):
    """The configured DEM cannot be used for lunar terrain calculations."""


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
    """Load the DEM and cache the terrain horizon at each site and azimuth.

    Coordinates are east-positive lunar longitude and planetocentric latitude.
    Azimuth is clockwise from local north, matching site_angle(). Raster values
    use nearest-cell sampling at half a pixel's nominal spacing along a lunar
    geodesic. Grid north is deliberately not used as the target bearing.
    """

    def __init__(self, dem_path=DEFAULT_DEM_PATH):
        try:
            with rasterio.open(dem_path) as src:
                if src.count != 1 or src.crs is None:
                    raise TerrainDataError("A single-band georeferenced lunar elevation DEM is required.")
                crs = CRS.from_wkt(src.crs.to_wkt())
                axes = crs.axis_info
                if not crs.is_projected or not axes or any(
                    not np.isclose(axis.unit_conversion_factor, 1.0) for axis in axes
                ):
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
                band = src.read(1, masked=True).astype(np.float32)
                self._heights = band.filled(np.nan) * src.scales[0] + src.offsets[0]
                self._inverse = ~src.transform
                pixel_size = min(
                    np.hypot(src.transform.a, src.transform.d),
                    np.hypot(src.transform.b, src.transform.e),
                )
                if not np.isfinite(pixel_size) or pixel_size <= 0:
                    raise TerrainDataError("The DEM has an invalid pixel size.")
                self.sample_step_m = float(pixel_size / 2.0)
        except (RasterioError, ProjError, OSError) as exc:
            raise TerrainDataError("The lunar elevation DEM could not be loaded.") from exc

        self._heights.setflags(write=False)
        self.radius_m = MOON_RADIUS_M
        self._project = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True)
        self._geod = crs.get_geod()
        self._cached_horizon = lru_cache(maxsize=256)(self._compute_horizon)

    def _sample(self, lons, lats):
        """Return NaN for nodata, non-finite values, or coordinates outside the tile."""
        xs, ys = self._project.transform(lons, lats)
        cols = self._inverse.a * np.asarray(xs) + self._inverse.b * np.asarray(ys) + self._inverse.c
        rows = self._inverse.d * np.asarray(xs) + self._inverse.e * np.asarray(ys) + self._inverse.f
        height, width = self._heights.shape
        inside = (
            np.isfinite(rows) & np.isfinite(cols)
            & (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
        )
        values = np.full(np.shape(rows), np.nan, dtype=np.float64)
        values[inside] = self._heights[
            np.floor(rows[inside]).astype(int), np.floor(cols[inside]).astype(int)
        ]
        # Ignore non-physical fill values if the file does not mark them as nodata
        values[~np.isfinite(values) | (np.abs(values) >= self.radius_m)] = np.nan
        return values

    def elevation_at(self, lat, lon):
        validate_observer(lat, lon, 0.0, MAX_DISTANCE_M)
        value = float(self._sample(np.array([lon]), np.array([lat]))[0])
        return value if isfinite(value) else None

    def get_horizon_elevation(
        self, lat, lon, azimuth_deg, observer_height_m=0.0, *, max_distance_m=MAX_DISTANCE_M
    ):
        validate_observer(lat, lon, observer_height_m, max_distance_m)
        if not isfinite(azimuth_deg):
            raise ValueError("Azimuth must be finite.")
        return self._cached_horizon(
            float(lat), float(lon), float(azimuth_deg % 360),
            float(observer_height_m), float(max_distance_m),
        )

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


@lru_cache(maxsize=1)
def get_terrain():
    """Load once, closing the raster handle immediately; cached arrays are read-only."""
    return LunarTerrain()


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
