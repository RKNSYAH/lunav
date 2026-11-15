# Backend

Python 3.12 and the repository-root `pyproject.toml` / `uv.lock` are authoritative.
From the repository root:

```powershell
uv sync --locked
uv run python -m uvicorn main:app --app-dir backend --reload --env-file backend/.env
```

SPICE kernels must be available under `kernel/`. Interactive API documentation is
available at `/docs`.

## R2 data and Heroku deployment

Set the backend's Heroku Config Vars using `backend/.env.example`:

```dotenv
LUNAV_DATA_SOURCE=r2
R2_BUCKET=lunav-data
R2_ENDPOINT=https://ACCOUNT_ID.r2.cloudflarestorage.com
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
LUNAV_DATA_MANIFEST=catalog/active.json
LUNAV_CACHE_ENABLED=true
```

Credentials stay server-side. Authenticated, renewable presigned URLs take
precedence over the optional public bucket-root `LUNAV_TERRAIN_BASE_URL`.
The runtime reads object metadata and explicit COG blocks; startup loads only
the local SPICE kernels. It does not download datasets.

### Prepare existing R2 data once

Run on a development machine with an R2 read/write token, not on Heroku:

```powershell
uv sync --locked --group preprocessing
uv run --group preprocessing python backend/prepare_r2_data.py --env-file backend/.env --publish
```

Omit `--publish` to build and validate local derived outputs only. This command:

- Reads the existing GeoUnits GeoParquet chunks and preserves their CRS,
  classifications, geometries, and original feature order.
- Builds spatially clustered shards (128 features) with small row groups
  (8 features), and a complete bounding-box index. Queries open only candidate
  shards/row groups and decode only relevant features.
- Converts the verified Figure 6 longitude/latitude/HMAP grid into a lossless
  float64 lunar COG. Other hydrogen files retain their original interpretation;
  they are not treated as interchangeable coordinate grids.
- Generates the same global PNG overlays offline.
- Uploads derived objects beneath a content-versioned `derived/` prefix, then
  publishes `catalog/active.json` last. Original R2 objects remain intact.

The web app requires the published catalog and its derived objects. An
incomplete index is an explicit error, not an empty geological result. The
catalog is cached for the process lifetime; restart dynos after publishing a new
version. For rollback, set `LUNAV_DATA_MANIFEST` to a previous version's
`derived/<version>/manifest.json`.

Use a read-only dataset token where practical and grant cache writes only to
the intended cache storage. The current client uses the configured R2 token for
both reads and `cache/horizons/v1/` writes. If writes are denied, calculations
still work with memory caching and log the persistence failure.

### Horizons, memory, and errors

The original nearest-cell ray geometry and native-resolution slope calculation
are retained. Average overviews are not used for authoritative horizons.
Exact horizon rays are cached by site, observer height, dataset versions,
sampling spacing, search radius, algorithm version, and azimuth, without date.
Persistent profiles survive dyno restarts. New dates may introduce new
azimuths, which require new rays; cached profiles are never interpolated into
scientific visibility results. Multiple dynos can overwrite a profile with a
subset of rays; this reduces cache hits but cannot change a calculated result.

Decoded terrain blocks share a 32 MiB LRU. GDAL raster and HTTP caches are
limited to 24 MiB and 8 MiB. Persistent profiles are capped at 32 sites and
2048 scalar rays/site; regional data and overlay caches are also bounded.
Only one terrain-analysis request runs per process; excess requests receive
503 with `Retry-After`. Run one Uvicorn worker on a 512 MiB dyno. The existing
SPICE lock remains in force.

Storage errors have sanitized categories (missing objects, authentication,
network/raster access, corrupt data, incomplete indexes, oversized queries).
Landing analysis can return unaffected results with warnings and unknown
visibility. A storage failure never becomes clear terrain or zero hydrogen.
The runtime logs duration, RSS, cache counters, and S3 requests/bytes.
GDAL traffic has separate timing; exact GDAL byte counts are measured by the
validation relay rather than inferred from uncompressed array sizes.

### Verify and deploy

```powershell
uv run python -m unittest discover -s backend -v
uv run python backend/validate_r2_data.py --env-file backend/.env --terrain-only
uv run python backend/validate_r2_data.py --env-file backend/.env --duration 120
```

The validation command uses actual R2 ranges through a loopback measurement
relay. It checks local/remote samples where originals exist, reports transferred
bytes, and checks repeated-request horizon reuse. Run the full validation
only after publishing the catalog. Validate maximum 336-hour stays and
cold/restarted dynos against the actual Heroku memory and router timeout budget.

Heroku installs the root lock with `uv sync --locked --no-default-groups`.
Preprocessing-only dependencies and unused FastAPI CLI/cloud dependencies are
excluded from production. The existing Procfile serves the built Svelte frontend
and backend together. `.gitignore` and `.slugignore` exclude `backend/data/` and
`backend/r2_processed/`; the six required SPICE kernels remain in the application.
No Git history rewriting is required.

The inspected bucket contains both polar DEMs but no `terrain/sldem2015.tif`.
Mid-latitude terrain remains unknown until that source is provided and validated.
The optimized GeoUnits chunks exist; the raw archive currently lacks
`GeoUnits.shp`, so raw-shapefile equivalence requires recovering that source.

### Recorded migration validation

Catalog `efa3e66e7a85a54f42d7` was published with 98 indexed geological shards,
the Figure 6 COG, and both global PNG overlays.

- All 12,247 GeoUnits retain byte-identical WKB and classifications compared
  with the seven original R2 GeoParquet chunks.
- All 259,200 hydrogen cells round-trip exactly as float64.
- Three lunar sites matched the original terrain implementation exactly for
  elevation, slope, and 24 native-resolution, 120 km horizon rays (two observer
  heights and four bearings per site).
- API startup, both overlays, and regional analysis passed with an audit hook
  rejecting every access to `backend/data/`.

Measured on local Windows/Python 3.12 against live R2 through the range-counting
relay, at latitude -89.5°, longitude 0°, starting 2026-11-18:

| Scenario | Time | R2 bytes | Peak process RAM |
| --- | ---: | ---: | ---: |
| Cold 336-hour stay, persistent cache disabled | 18.8 s | 16.5 MB | 247 MB |
| Restarted process, persisted 120-hour horizons | 8.5 s | 1.8 MB | 208 MB |
| Same-process repeat of cached 120-hour stay | — | 0 | — |

All 240 rays were reused after the process restart. These are representative
measurements, not worst-case bounds or Heroku measurements. Actual deployed
slug size, router latency, and dyno memory still require deployment verification.
The focused backend suite passes 61 tests. Eight assertions in the legacy
`test_main.py` fail identically against the pre-migration `main.py` (removed
routes, a changed Moon-response field, and frontend-fallback HTTP status).

## Earth visibility and sunlight

- `GET /earth_visibility`
- `GET /sunlight`

Both routes accept:

| Query parameter | Meaning |
| --- | --- |
| `et` | Required ephemeris time, seconds past J2000 |
| `lat`, `lon` | Required lunar latitude and east-positive longitude, degrees |
| `observer_height_m` | Height above local terrain, meters; default `0` |
| `max_distance_m` | Terrain search distance, meters; default and maximum `120000` |

Example:

```text
/earth_visibility?et=0&lat=-89.5&lon=0&observer_height_m=2
/sunlight?et=0&lat=-89.5&lon=0&observer_height_m=2
```

### Local-mode terrain files (`LUNAV_DATA_SOURCE=local`)

- Required: `data/moon-trek-lola-south-pole-30m.tif`
- Optional fallback: `data/LDEM_60S_240MPP_ADJ.tiff`
- Optional mid-latitude fallback: `data/SLDEM2015_128_60S_60N_000_360.JP2`

Priority is 30 m polar terrain, 240 m polar terrain, then SLDEM2015. The SLDEM
file covers 60°S–60°N at 128 pixels/degree (about 237 m/pixel at the equator),
not the north pole. It is sampled on demand with a bounded 32-block cache,
including longitude wrapping at ±180°. Its JP2 values are converted to
elevation in metres with the PDS scale of 0.5. Gaps outside all supplied DEMs
remain unknown; sites near coverage edges may lack a full 120 km horizon.

Restart the backend after changing terrain files.

### Reading the result

- `visible: false`: sampled terrain blocks the target's centre.
- `visible: true`: the target's centre clears all sampled terrain **within the
  requested search distance**.
- `visible: null`: missing observer elevation or incomplete terrain coverage
  prevents a decision.
- `coverage_complete`: all terrain samples within that search distance were
  available. It does not describe terrain beyond the search distance.
- `covered_distance_m`: uninterrupted valid terrain coverage starting at the site.
- `horizon_elevation_deg`: highest angle of the available terrain samples.

Results are geometric, target-centre estimates. They do not model partial-disc
visibility, irradiance, eclipses or sub-pixel shadows.

## Launch weather

`POST /flight_opportunities` attaches `weather` to each feasible candidate, using
the Earth launch site's coordinates and `liftoff_utc`. Weather never filters out
an orbital opportunity. Forecasts come from Meteomatics' `ecmwf-ifs` model;
the account must have access to that model and the four requested parameters.
The API's available time range is checked rather than assuming the whole
30-day search has forecast coverage. Duplicate liftoffs share a lookup, in
batches of up to 48 timestamps. No new dependencies are needed.

Copy `.env.example` to `.env` in this directory and fill in:

- `METEOMATICS_USERNAME`
- `METEOMATICS_PASSWORD`

Load that file explicitly when starting the backend:

```powershell
uv run python -m uvicorn main:app --reload --env-file .env
```

Alternatively, set these variables in the backend process environment. Never
use frontend `VITE_` variables for credentials.

Optional vehicle/site-specific limits (all three must be finite and nonnegative):

- `LAUNCH_WEATHER_MAX_WIND_M_S`: instantaneous wind at 10 m, m/s.
- `LAUNCH_WEATHER_MAX_GUST_M_S`: gusts at 10 m over the preceding hour, m/s.
- `LAUNCH_WEATHER_MAX_PRECIP_MM_1H`: preceding-hour precipitation, mm.

Temperature at 2 m (°C) is informational. A value strictly above a configured
maximum gives `delay_risk`, with reasons. Complete readings within all three
limits give `within_limits`. Missing/invalid limits, incomplete data, missing
credentials, provider errors, and departures outside forecast coverage give
`not_assessed` (known limit exceedances still give `delay_risk` with partial
data). Unavailable readings are `null`, never zero. Each successful lookup
includes `fetched_at` in UTC; run a new search to refresh it.

This is a surface-weather advisory, **not launch clearance or a delay
probability**. It does not assess lightning, cloud electrification, upper-level
winds, or a surrounding launch window. Thresholds are deployment settings,
not a substitute for a vehicle/site's operational launch-weather rules.

## Landing analysis and regional maps

`POST /landing_analysis` accepts `lat`, `lon`, `et` (assumed surface landing in
seconds past J2000) and `duration_hours` (integer 1–336, default 120). It returns
hourly midpoint visibility bins, visible/unknown hours, known loss transitions,
DEM elevation and an approximate central-difference slope with its baseline.
Surface windows are piecewise hourly estimates, not resolved event times.
Missing DEM coverage stays unknown. Calculations reuse the existing 120 km
terrain search and SPICE lock.

The frontend opens this panel after selecting a flight. That flight ends 100 km
above the chosen site, so arrival is only an **assumed landing time**; no descent
or touchdown is simulated. Site B uses the same time and stay as A, without
changing A's flight or implying a feasible transfer to B.

Local mode uses these sources under `backend/data/`. R2 mode uses the indexed
equivalents and precomputed overlays described above:

- `hydrogen_map/figure6.txt`: Lawrence et al. (2022) longitude/latitude/HMAP
  grid. Report the nearest 0.5-degree cell in ppm, not a local ice measurement.
- `Unified_Geologic_Map_of_the_Moon_GIS/Lunar_GIS/Shapefiles/GeoUnits.*`, with
  the description/color CSVs under `Symbol_LayerDefinitions/`: USGS regional
  geology at 1:5,000,000. Point membership excludes polygon holes. The lunar
  equidistant cylindrical coordinates use the 1,737,400 m sphere.

`GET /landing_map?layer=hydrogen|geology` returns a cached 1440×720 transparent
global PNG, aligned from 180° W to 180° E and 90° N to 90° S. Optional `lat` and
`lon` remain accepted for compatibility but do not crop the map. The frontend
keeps `frontend/static/textures/lroc_color_2k.jpg` as the full-Moon base and labels
both landing sites at their global coordinates. Hydrogen stays visible over both
base choices: **LROC** and **LROC + geology**. It uses a blue/cyan/magenta ramp
on the fixed global abundance range, with cubic opacity keeping lower values
faint. Bilinear interpolation is display-only (longitude wraps and polar samples
clamp); contour levels are spaced at 1/12 of the global range and drawn only
above 60% of that range to emphasize enhancements. This is a display rule, not
a physical abundance threshold. Neither interpolation
nor contours add measured spatial resolution or represent extractable ice mass.
The legend reports the actual abundance scale in ppm. Geology uses translucent supplied unit colors, with unmapped
areas transparent. Geology is rasterized in batches to bound geometry memory.
In local mode, the first geology overlay request builds the cached image and may
take several seconds. R2 mode retrieves the precomputed PNG. These
equirectangular context maps distort polar areas and must not be
used for landing-hazard assessment.

Restart the backend after replacing datasets to clear cached metadata and maps.

## Tests

```powershell
uv run python -m unittest discover -s backend -v
```
