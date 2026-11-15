# Backend

From this directory:

```powershell
uv sync
uv run python -m uvicorn main:app --reload
```

SPICE kernels must be available under `kernel/`. Interactive API documentation is
available at `/docs`.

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

### Terrain files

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

Datasets remain under `backend/data/`:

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
The first geology overlay request builds the cached image and may take several
seconds. These equirectangular context maps distort polar areas and must not be
used for landing-hazard assessment.

PyShp is the only added dependency; rasterization reuses Rasterio. Restart the
backend after replacing datasets to clear cached grids and regional maps.

## Tests

```powershell
uv run python -m unittest discover -v
```
