from lunar_engine import (
    initialize_spice_kernels,
    get_moon_positions,
    get_moon_orientation,
    find_flight_opportunities,
    flight_search_start,
    get_flight_trajectory,
    retrieve_launch_site_coordinates,
    site_angle,
    validate_site_angles,
    check_earth_visibility,
    check_sunlight,
)
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, Response
from pydantic import BaseModel, Field
import newrelic.agent
import launch_sites as ls
import requests
import spiceypy as spice
from spiceypy.utils.exceptions import SpiceyError
from datetime import datetime, timezone
from contextlib import asynccontextmanager, contextmanager
from concurrent.futures import Future
from threading import BoundedSemaphore, Lock
import os
from time import perf_counter
import logging
import json
import psutil
from typing import Annotated, Literal
from terrain import MAX_DISTANCE_M, TerrainDataError
from terrain import get_terrain
from data_access.config import DataAccessError
from data_access.storage import metrics
from synchronization import spice_lock
from weather import get_launch_weather
from landing_analysis import analyze_landing_site, region_map
import shapefile
from result_cache import ResultCache

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend" / "build"
mission_profile = {
        "launch": {
            "headings_deg": [35, 50 ,70, 90, 110, 125, 145],
        },
        "search": {
            "days": 30,
            "step_minutes": 30,
        },
        "transfer": {
            "duration_hours": [72, 84, 96],
            "approach_altitude_km": 100,
        },
    }

ANALYSIS_CONCURRENCY = int(os.getenv("LUNAV_ANALYSIS_CONCURRENCY", "2"))
if ANALYSIS_CONCURRENCY not in (1, 2):
    raise ValueError("LUNAV_ANALYSIS_CONCURRENCY must be 1 or 2.")
analysis_slots = BoundedSemaphore(ANALYSIS_CONCURRENCY)
data_log = logging.getLogger("lunav.data")
data_log.setLevel(logging.INFO)
if not data_log.hasHandlers():
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s thread=%(thread)d %(message)s"
    ))
    data_log.addHandler(handler)
    data_log.propagate = False

flight_results = ResultCache(max_entries=2, max_bytes=8 * 1024**2, ttl_seconds=1800)
landing_results = ResultCache(max_entries=16, max_bytes=1024**2, ttl_seconds=300)
landing_pending = {}
landing_pending_lock = Lock()


@contextmanager
def scientific_request(operation="scientific", *, background_tasks=None):
    if not analysis_slots.acquire(blocking=False):
        data_log.warning("Scientific request rejected operation=%s cause=busy limit=%d retry_after_s=5",
                         operation, ANALYSIS_CONCURRENCY)
        raise HTTPException(status_code=503, detail="Scientific analysis is busy. Please retry.",
                            headers={"Retry-After": "5"})
    try:
        started = perf_counter()
        before = metrics()
        data_log.info("Scientific request started operation=%s", operation)
        try:
            yield
        finally:
            try:
                if get_terrain.cache_info().currsize:
                    if background_tasks is None:
                        flush_horizons(operation)
                    else:
                        background_tasks.add_task(flush_horizons, operation)
            finally:
                after = metrics()
                data_log.info("Scientific request finished operation=%s elapsed_ms=%.3f rss_mb=%.1f storage=%s",
                              operation, (perf_counter() - started) * 1000,
                              psutil.Process().memory_info().rss / 1024**2,
                              {k: round(v - before.get(k, 0), 4) for k, v in after.items()})
    finally:
        analysis_slots.release()

Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
EphemerisTime = Annotated[float, Field(allow_inf_nan=False)]


class FlightOpportunityRequest(BaseModel):
    launch_site_id: str
    landing_site: tuple[Latitude, Longitude]  # (latitude, longitude), degrees


class FlightTrajectoryRequest(BaseModel):
    spacecraft_id: int
    et: list[EphemerisTime] = Field(
        min_length=1, description="Sample times in seconds past J2000 (ET)."
    )


class VisibilityQuery(BaseModel):
    et: EphemerisTime
    lat: Latitude
    lon: Longitude
    observer_height_m: float = Field(
        default=0.0, ge=0, allow_inf_nan=False,
        description="Observer height above local terrain in metres.",
    )
    max_distance_m: float = Field(
        default=MAX_DISTANCE_M, gt=0, le=MAX_DISTANCE_M, allow_inf_nan=False,
        description="Terrain search range in metres; clear results apply only within this range.",
    )


class LandingAnalysisRequest(BaseModel):
    lat: Latitude
    lon: Longitude
    et: EphemerisTime
    duration_hours: int = Field(default=120, ge=1, le=336)


class LandingMapQuery(BaseModel):
    lat: Latitude = 0
    lon: Longitude = 0
    layer: Literal["hydrogen", "geology"]


def flush_horizons(operation):
    data_log.info("Horizons cache flush requested", operation)
    started = perf_counter()
    get_terrain().flush_horizons()
    data_log.info("Horizons cache flush completed operation=%s elapsed_ms=%.3f", operation, (perf_counter() - started) * 1000)

def starting_et(et: float | None) -> float:
    if et is not None:
        return et
    return spice.str2et(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f UTC"))


def search_flight_opportunities(req: FlightOpportunityRequest, diagnostics=None):
    if req.launch_site_id not in ls.launch_sites:
        raise HTTPException(status_code=404, detail="Launch site not found.")
    start = flight_search_start()
    profile_key = json.dumps(mission_profile, sort_keys=True)
    key = (req.launch_site_id, req.landing_site, start, profile_key)
    cached = flight_results.get(key)
    if cached is None:
        with spice_lock:
            cached = flight_results.get(key)
            if cached is None:
                counts = {}
                opportunities = find_flight_opportunities(
                    req.launch_site_id, req.landing_site, json.loads(profile_key),
                    diagnostics=counts, start_utc=start, feasible_only=True,
                )
                cached = (opportunities, counts)
                flight_results.put(key, cached)
    opportunities, counts = cached
    if diagnostics is not None:
        diagnostics.update(counts)
    return opportunities


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_spice_kernels()
    flight_results.clear()
    landing_results.clear()
    print("LUNAV kernels initialized.")
    yield

app = FastAPI(lifespan=lifespan)


@app.exception_handler(SpiceyError)
async def spice_error_handler(request: Request, exc: SpiceyError):
    data_log.warning("Scientific request failed method=%s path=%s status=400 cause=spice code=%s",
                     request.method, request.url.path, exc.short)
    return JSONResponse(
        status_code=400,
        content={"detail": f"SPICE could not evaluate the requested body or time: {exc.short}"},
    )


@app.exception_handler(DataAccessError)
async def terrain_error_handler(request: Request, exc: DataAccessError):
    data_log.warning("Scientific request failed method=%s path=%s status=503 cause=storage code=%s detail=%s",
                     request.method, request.url.path, exc.code, str(exc))
    return JSONResponse(status_code=503, content={"detail": str(exc)})


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Retry-After"],
)


@app.get("/health")
async def health_check():
    newrelic.agent.ignore_transaction()
    return {"status": "healthy"}

@app.get("/launch_sites")
async def get_launch_sites():
    return ls.launch_sites

@app.get("/launch_site_coordinates/{launch_site_id}")
def launch_site_coordinates(launch_site_id: str):
    try:
        latitude, longitude = retrieve_launch_site_coordinates(launch_site_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"latitude": latitude, "longitude": longitude}


@app.get("/moon_positions")
def get_moon_position(
    et: Annotated[float | None, Query(
        allow_inf_nan=False, description="Start time in seconds past J2000 (ET); defaults to now."
    )] = None,
):
    with spice_lock:
        start = starting_et(et)
        positions = get_moon_positions(start)
        orientation = get_moon_orientation(start)

    return {
        "positions": positions,
        "orientation": orientation,
        "next_et": start + 30 * 24 * 3600,
    }

@app.post("/flight_opportunities")
def flight_opportunities(req: FlightOpportunityRequest):
    """Return feasible simulation candidates and counts by first rejection reason."""

    diagnostics = {}
    opportunities = search_flight_opportunities(req, diagnostics)

    feasible = [item for item in opportunities if item["feasibility"] == "feasible"]
    latitude, longitude = retrieve_launch_site_coordinates(req.launch_site_id)
    weather = get_launch_weather([item["liftoff_utc"] for item in feasible], latitude, longitude)
    feasible = [{**item, "weather": weather[item["liftoff_utc"]]} for item in feasible]

    return {"opportunities": feasible, "diagnostics": diagnostics}

@app.post("/flight_trajectory")
def flight_trajectory(req: FlightTrajectoryRequest):
    """Return Earth-centred J2000 states (km, km/s) from a loaded spacecraft SPK."""
    with spice_lock:
        return {"trajectory": get_flight_trajectory(req.spacecraft_id, req.et)}


@app.get("/site_angle")
def lunar_site_angle(
    target: Annotated[str, Query(min_length=1)],
    et: Annotated[float, Query(allow_inf_nan=False)],
    lat: Annotated[float, Query(ge=-90, le=90, allow_inf_nan=False)],
    lon: Annotated[float, Query(ge=-180, le=180, allow_inf_nan=False)],
    height: Annotated[float, Query(
        allow_inf_nan=False, description="Height above the lunar surface in metres."
    )] = 0.0,
):
    """Return angles in degrees, checking zero-height Earth observations against Horizons.

    `validated` is true/false when checked, or null for other targets or heights.
    Horizons failures return 502 rather than being reported as a mismatch.
    """
    with spice_lock:
        azimuth, elevation = site_angle(target, et, lat, lon, height)
        validated = None
        # The existing validator fixes its target to Earth and its site height to zero.
        if target.strip().upper() in {"EARTH", "399"} and height == 0.0:
            try:
                validated = validate_site_angles(azimuth, elevation, et, lat, lon)
            except (
                requests.RequestException, ValueError, KeyError, IndexError, UnboundLocalError
            ) as exc:
                raise HTTPException(
                    status_code=502, detail="JPL Horizons validation failed."
                ) from exc
    return {"azimuth": azimuth, "elevation": elevation, "validated": validated}


@app.get("/earth_visibility")
def earth_visibility(params: Annotated[VisibilityQuery, Query()], background_tasks=None):
    """Check Earth's centre against sampled terrain; null means insufficient DEM coverage."""
    with scientific_request("earth_visibility", background_tasks=background_tasks):
        return check_earth_visibility(**params.model_dump())


@app.get("/sunlight")
def sunlight(params: Annotated[VisibilityQuery, Query()], background_tasks=None):
    """Check direct Sun-centre visibility, not partial sunlight, eclipses or irradiance."""
    with scientific_request("sunlight", background_tasks=background_tasks):
        return check_sunlight(**params.model_dump())

@app.post("/landing_analysis")
def landing_analysis(params: LandingAnalysisRequest, background_tasks=None):
    """Estimate a surface stay from an assumed landing ET, independently of descent."""
    key = (params.lat, params.lon, params.et, params.duration_hours)
    with landing_pending_lock:
        cached = landing_results.get(key)
        if cached is not None:
            data_log.info("Landing analysis key=%s cache=hit", key)
            return cached
        pending = landing_pending.get(key)
        owner = pending is None
        if owner:
            pending = landing_pending[key] = Future()
    # Retries share the active calculation without consuming another analysis slot.
    if not owner:
        data_log.info("Landing analysis key=%s cache=in_flight action=wait", key)
        return pending.result()
    try:
        data_log.info("Landing analysis key=%s cache=miss state=started", key)
        with scientific_request("landing_analysis", background_tasks=background_tasks):
            result = analyze_landing_site(**params.model_dump())
        if result.get("warnings") == []:
            landing_results.put(key, result)
        if result.get("warnings"):
            data_log.warning("Landing analysis key=%s state=partial warnings=%s", key, result["warnings"])
        pending.set_result(result)
        return result
    except BaseException as exc:
        pending.set_exception(exc)
        if isinstance(exc, HTTPException):
            data_log.warning("Landing analysis key=%s status=%d detail=%s", key, exc.status_code, exc.detail)
        elif isinstance(exc, DataAccessError):
            data_log.warning("Landing analysis key=%s cause=storage code=%s detail=%s", key, exc.code, str(exc))
        elif isinstance(exc, SpiceyError):
            data_log.warning("Landing analysis key=%s cause=spice code=%s", key, exc.short)
        elif isinstance(exc, Exception):
            data_log.exception("Landing analysis key=%s cause=unexpected", key)
        raise
    finally:
        with landing_pending_lock:
            del landing_pending[key]


@app.get("/landing_map")
def landing_map(params: Annotated[LandingMapQuery, Query()]):
    try:
        content = region_map(**params.model_dump())
    except (OSError, ValueError, shapefile.ShapefileException) as exc:
        raise HTTPException(status_code=503, detail="Regional map dataset unavailable.") from exc
    return Response(content, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/", include_in_schema=False)
async def serve_index():
    index = FRONTEND_DIR / "index.html"

    if index.is_file():
        return FileResponse(index)

    return FileResponse(FRONTEND_DIR / "200.html")


@app.get("/{path:path}", include_in_schema=False)
async def serve_frontend(path: str):
    requested = (FRONTEND_DIR / path).resolve()

    if (
        requested.is_relative_to(FRONTEND_DIR.resolve())
        and requested.is_file()
    ):
        return FileResponse(requested)

    if path.startswith("api/"):
        raise HTTPException(status_code=404)

    fallback = FRONTEND_DIR / "200.html"

    if fallback.is_file():
        return FileResponse(fallback)

    raise HTTPException(
        status_code=404,
        detail="Frontend build not found"
    )
