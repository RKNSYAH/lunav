"""Arrival-anchored surface estimates and regional dataset lookups."""

import csv
import logging
import re
from functools import lru_cache
from math import radians
from pathlib import Path
from time import perf_counter

import numpy as np
from rasterio.features import rasterize
from rasterio.io import MemoryFile
from rasterio.transform import from_bounds
import shapefile
import spiceypy as spice

from lunar_engine import check_earth_visibility, check_sunlight
from terrain import MOON_RADIUS_M, TerrainDataError, get_terrain, validate_observer, MAX_DISTANCE_M
from data_access.config import DataAccessError, remote_enabled, settings
from data_access import geology as remote_geology, hydrogen as remote_hydrogen
from data_access.storage import catalog, read_bytes
from synchronization import spice_lock

DATA = Path(__file__).resolve().parent / "data"
GIS = DATA / "Unified_Geologic_Map_of_the_Moon_GIS" / "Lunar_GIS"
MAP_WIDTH, MAP_HEIGHT = 320, 160
log = logging.getLogger("lunav.data")


def _dataset_error_detail(exc, config):
    # GDAL exceptions may include signed URLs; never log their raw traceback.
    detail = re.sub(r"https?://\S+", "[URL REDACTED]", str(exc), flags=re.IGNORECASE)
    for credential in (config.access_key, config.secret_key):
        if credential:
            detail = detail.replace(credential, "[REDACTED]")
    return " ".join(detail.split())[:1000]


@lru_cache(maxsize=1)
def hydrogen_grid():
    rows = np.loadtxt(DATA / "hydrogen_map" / "figure6.txt")
    lons, lats = np.unique(rows[:, 0]), np.unique(rows[:, 1])
    if len(rows) != len(lons) * len(lats) or not np.all(np.isfinite(rows)):
        raise ValueError("Hydrogen coordinate grid is incomplete.")
    grid = np.full((len(lats), len(lons)), np.nan)
    grid[np.searchsorted(lats, rows[:, 1]), np.searchsorted(lons, rows[:, 0])] = rows[:, 2]
    if not np.all(np.isfinite(grid)):
        raise ValueError("Hydrogen coordinate grid contains duplicate or missing cells.")
    return lons, lats, grid


def hydrogen_at(lat, lon):
    if remote_enabled():
        return remote_hydrogen.at(lat, lon)
    lons, lats, grid = hydrogen_grid()
    col = int(np.argmin(np.abs((lons - lon + 180) % 360 - 180)))
    row = int(np.argmin(np.abs(lats - lat)))
    return {
        "value_ppm": float(grid[row, col]),
        "sample_lat": float(lats[row]), "sample_lon": float(lons[col]),
        "grid_spacing_deg": float(lons[1] - lons[0]),
        "range_ppm": [float(grid.min()), float(grid.max())],
        "source": "Lawrence et al. (2022), Figure 6 HMAP",
    }


@lru_cache(maxsize=1)
def geology_definitions():
    if remote_enabled():
        return remote_geology.definitions()
    folder = GIS / "Symbol_LayerDefinitions"
    with (folder / "Unified_Geologic_Map_of_the_Moon_DOMU_descriptions.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        descriptions = {row["Unit"]: row for row in csv.DictReader(stream)}
    with (folder / "GeologyUnit_colors.csv").open(encoding="utf-8-sig", newline="") as stream:
        colors = {row["unit"]: row["color_hex"] for row in csv.DictReader(stream)}
    return descriptions, colors


def region_bounds(lat, lon):
    return [lon - 1e-7, lat - 1e-7, lon + 1e-7, lat + 1e-7]


def geology_records(bbox=None):
    if remote_enabled():
        if bbox is None:
            raise DataAccessError("query_limit", "Global geology must use the precomputed overlay.")
        yield from remote_geology.records(bbox)
    else:
        with shapefile.Reader(str(GIS / "Shapefiles" / "GeoUnits.shp")) as reader:
            for record in reader.iterShapeRecords(bbox=bbox, fields=["FIRST_Unit"]):
                yield record.record["FIRST_Unit"], record.shape.__geo_interface__


@lru_cache(maxsize=16)
def geology_region(lat, lon):
    west, south, east, north = region_bounds(lat, lon)
    metres_per_degree = radians(1) * MOON_RADIUS_M
    descriptions, colors = geology_definitions()
    point_transform = from_bounds(west, south, east, north, 1, 1)
    site_unit = None
    for shift in (-360, 0, 360):
        bbox = [(west - shift) * metres_per_degree, south * metres_per_degree,
                (east - shift) * metres_per_degree, north * metres_per_degree]
        for code, geometry in geology_records(bbox):

            def coordinates(rings):
                return [[(x / metres_per_degree + shift, y / metres_per_degree)
                         for x, y in ring] for ring in rings]

            if geometry["type"] == "Polygon":
                geometry["coordinates"] = coordinates(geometry["coordinates"])
            else:
                geometry["coordinates"] = [coordinates(poly) for poly in geometry["coordinates"]]
            if rasterize([(geometry, 1)], out_shape=(1, 1), transform=point_transform)[0, 0]:
                site_unit = code
    detail = descriptions.get(site_unit, {})
    return {
        "code": site_unit, "name": detail.get("Name", site_unit),
        "description": detail.get("Description", ""),
        "interpretation": detail.get("Interpretation", ""),
        "color": colors.get(site_unit, "#888888"),
    } if site_unit else None


def region_context(lat, lon):
    result = {"bounds": region_bounds(lat, lon), "hydrogen": None, "geology": None,
              "geology_legend": [], "warnings": []}
    started = perf_counter()
    log.info("Landing phase=hydrogen state=started lat=%s lon=%s", lat, lon)
    try:
        result["hydrogen"] = hydrogen_at(lat, lon)
    except DataAccessError as exc:
        log.warning("Landing phase=hydrogen lat=%s lon=%s code=%s detail=%s", lat, lon, exc.code, str(exc))
        result["warnings"].append(f"Hydrogen data unavailable ({exc.code}); abundance is unknown.")
    except (OSError, ValueError) as exc:
        log.warning("Landing phase=hydrogen lat=%s lon=%s error_type=%s", lat, lon, type(exc).__name__)
        result["warnings"].append("Hydrogen dataset unavailable; abundance is unknown.")
    finally:
        log.info("Landing phase=hydrogen state=finished elapsed_ms=%.3f", (perf_counter() - started) * 1000)
    started = perf_counter()
    log.info("Landing phase=geology state=started lat=%s lon=%s", lat, lon)
    try:
        result["geology"] = geology_region(lat, lon)
        descriptions, colors = geology_definitions()
        result["geology_legend"] = [
            {"code": code, "name": descriptions.get(code, {}).get("Name", code), "color": color}
            for code, color in colors.items()
        ]
    except DataAccessError as exc:
        log.warning("Landing phase=geology lat=%s lon=%s code=%s detail=%s", lat, lon, exc.code, str(exc))
        result["warnings"].append(f"Geologic data unavailable ({exc.code}); unit classification is unknown.")
    except (OSError, ValueError, shapefile.ShapefileException) as exc:
        config = settings()
        log.warning("Landing phase=geology lat=%s lon=%s source=%s error_type=%s detail=%s",
                    lat, lon, config.source, type(exc).__name__, _dataset_error_detail(exc, config))
        result["warnings"].append("Geologic dataset unavailable; unit classification is unknown.")
    finally:
        log.info("Landing phase=geology state=finished elapsed_ms=%.3f", (perf_counter() - started) * 1000)
    return result


def region_map(lat, lon, layer):
    validate_observer(lat, lon, 0, MAX_DISTANCE_M)
    return global_overlay(layer)


@lru_cache(maxsize=2)
def global_overlay(layer):
    if remote_enabled():
        spec = catalog()["overlays"].get(layer)
        if spec is None:
            raise DataAccessError("missing_layer", "The requested map layer is unavailable.")
        return read_bytes(spec["key"], etag=spec["etag"], limit=8 * 1024 * 1024)
    return render_global_overlay(layer)


def render_global_overlay(layer):
    """Offline renderer also used by local mode. No remote full-dataset fallback."""
    width, height = 1440, 720
    if layer == "geology":
        _, colors = geology_definitions()
        units = list(colors)
        labels = np.zeros((height, width), dtype="uint16")
        extent_x, extent_y = radians(180) * MOON_RADIUS_M, radians(90) * MOON_RADIUS_M
        transform = from_bounds(-extent_x, -extent_y, extent_x, extent_y, width, height)
        shapes = []
        for code, geometry in geology_records():
            if code not in units:
                units.append(code)
            shapes.append((geometry, units.index(code) + 1))
            # Bound geometry memory while painting the full 126 MB shapefile.
            if len(shapes) == 128:
                rasterize(shapes, out=labels, transform=transform)
                shapes.clear()
        if shapes:
            rasterize(shapes, out=labels, transform=transform)
        palette = [[0, 0, 0, 0]] + [
            list(bytes.fromhex(colors.get(code, "#888888").lstrip("#"))) + [145] for code in units
        ]
        rgba = np.asarray(palette, dtype="uint8")[labels]
    elif layer == "hydrogen":
        lons, lats, grid = hydrogen_grid()
        xs = -180 + (np.arange(width) + 0.5) * 360 / width
        ys = 90 - (np.arange(height) + 0.5) * 180 / height
        # Interpolate for display only; wrap longitude and clamp latitude at the polar cells.
        wrapped_lons = np.r_[lons[-1] - 360, lons, lons[0] + 360]
        horizontal = np.array([
            np.interp(xs, wrapped_lons, np.r_[row[-1], row, row[0]]) for row in grid
        ])
        values = np.array([np.interp(ys[::-1], lats, column) for column in horizontal.T]).T[::-1]
        fraction = (values - grid.min()) / max(float(grid.max() - grid.min()), 1e-9)
        stops = np.linspace(0, 1, 5)
        colors = np.array([[30, 42, 130], [0, 114, 225], [0, 220, 239],
                           [143, 61, 243], [246, 0, 242]])
        rgba = np.empty((height, width, 4), dtype="uint8")
        rgba[..., :3] = np.stack([np.interp(fraction, stops, colors[:, i]) for i in range(3)], axis=-1)
        # Keep the low-abundance background faint so the basemap remains readable.
        rgba[..., 3] = np.rint(fraction ** 3 * 225).astype("uint8")
        bands = np.minimum((fraction * 12).astype(int), 11)
        contours = bands != np.roll(bands, 1, axis=1)
        contours[1:] |= bands[1:] != bands[:-1]
        contours &= fraction >= .6
        rgba[contours, :3] = rgba[contours, :3] * .65 + 255 * .35
        rgba[contours, 3] = np.minimum(rgba[contours, 3].astype(int) + 65, 225)
    else:
        raise ValueError("Unknown map layer.")
    with MemoryFile() as memory:
        with memory.open(driver="PNG", width=width, height=height,
                         count=4, dtype="uint8",
                         transform=from_bounds(-180, -90, 180, 90, width, height)) as image:
            image.write(np.moveaxis(rgba, -1, 0))
        return memory.read()


def summarize_windows(states):
    windows = []
    for hour, visible in enumerate(states):
        if windows and windows[-1]["visible"] is visible:
            windows[-1]["end_hour"] = hour + 1
        else:
            windows.append({"start_hour": hour, "end_hour": hour + 1, "visible": visible})
    return {
        "visible_hours": sum(value is True for value in states),
        "unknown_hours": sum(value is None for value in states),
        "windows": windows,
        "next_loss_hour": next((i for i in range(1, len(states))
                                if states[i - 1] is True and states[i] is False), None),
    }


def analyze_landing_site(lat, lon, et, duration_hours=120):
    validate_observer(lat, lon, 0, MAX_DISTANCE_M)
    context = region_context(lat, lon)
    sunlight, earth = [], []
    surface = {"elevation_m": None, "slope_deg": None, "slope_baseline_m": None}
    phase = "terrain"
    started = perf_counter()
    log.info("Landing phase=%s state=started lat=%s lon=%s", phase, lat, lon)
    try:
        surface = get_terrain().surface_properties(lat, lon)
        log.info("Landing phase=%s state=finished elapsed_ms=%.3f", phase, (perf_counter() - started) * 1000)
        if surface["elevation_m"] is None:
            context["warnings"].append(
                "No DEM elevation is available at this site. Sunlight and Earth visibility "
                "are unknown; a lunar elevation DEM covering this site is required."
            )
            sunlight = earth = [None] * duration_hours
        else:
            phase = "visibility"
            started = perf_counter()
            log.info("Landing phase=%s state=started lat=%s lon=%s et=%s hours=%d",
                     phase, lat, lon, et, duration_hours)
            for hour in range(duration_hours):
                sample_et = et + (hour + 0.5) * 3600
                sunlight.append(check_sunlight(sample_et, lat, lon)["visible"])
                earth.append(check_earth_visibility(sample_et, lat, lon)["visible"])
            log.info("Landing phase=%s state=finished elapsed_ms=%.3f", phase, (perf_counter() - started) * 1000)
            if None in sunlight or None in earth:
                context["warnings"].append(
                    "Incomplete DEM coverage along the sampled terrain horizons leaves some "
                    "sunlight or Earth-visibility hours unknown. Terrain coverage is required "
                    "up to 120 km from this site; unknown hours are not counted as visible."
                )
    except DataAccessError as exc:
        log.warning("Landing phase=%s lat=%s lon=%s code=%s detail=%s elapsed_ms=%.3f",
                    phase, lat, lon, exc.code, str(exc), (perf_counter() - started) * 1000)
        context["warnings"].append(str(exc))
        sunlight = earth = [None] * duration_hours
    both = [False if sun is False or visible is False else
             None if sun is None or visible is None else True for sun, visible in zip(sunlight, earth)]
    started = perf_counter()
    log.info("Landing phase=utc_conversion state=started lat=%s lon=%s et=%s", lat, lon, et)
    with spice_lock:
        start_utc = spice.et2utc(et, "ISOC", 0) + "Z"
    log.info("Landing phase=utc_conversion state=finished elapsed_ms=%.3f", (perf_counter() - started) * 1000)
    return {
        **context, **surface, "lat": lat, "lon": lon,
        "start_utc": start_utc, "duration_hours": duration_hours,
        "sample_hours": 1, "sunlight": summarize_windows(sunlight),
        "earth_visibility": summarize_windows(earth), "both_visible": summarize_windows(both),
    }
