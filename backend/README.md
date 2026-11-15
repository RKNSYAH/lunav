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

The calculations share the DEM at `data/moon-trek-lola-south-pole-30m.tif`.
It is loaded once, and terrain horizons are cached by site, observer height,
azimuth and search distance. Restart the backend after replacing the DEM.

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

The current tile is 122.88 km wide, so a 120 km ray will often leave the tile.
Missing samples never count as clear terrain. Known blocking terrain can still
produce `false` when coverage is incomplete. Do not shorten the search just to
obtain `true`: more distant terrain may still block the target.

These are geometric, target-centre estimates using Moon curvature and a 30 m DEM,
not partial-disc visibility, irradiance, eclipse prediction or sub-pixel shadow
modelling. The Moon2000 DEM coordinates are treated as compatible with `MOON_ME`.

## Tests

```powershell
uv run python -m unittest discover -v
```
