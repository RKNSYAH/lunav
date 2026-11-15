# Repository guidance

## Boundaries and current state
- This is a monorepo. Root `pyproject.toml` / `uv.lock` own Python dependencies; root `package.json` builds the frontend for Heroku. The Procfile serves both through FastAPI.
- `backend/terrain.py` implements lunar elevation, slope, and terrain horizons. `landing_analysis.py` integrates regional data and visibility timelines.
- The API imports `backend/lunar_engine.py`, not `prep/spice_practice.py`. `prep/` contains standalone experiments and duplicate modules with a separate environment and kernel directory; do not mistake them for the running backend.

## Frontend
Run these in `frontend/`:

| Task | Command |
| --- | --- |
| Install / develop | `npm ci` / `npm run dev` |
| Typecheck | `npm run check` |
| Formatting + ESLint | `npm run lint` |
| Production build | `npm run build` |
| All tests, once | `npm test` |
| Focused Node test | `npm run test:unit -- --run --project server src/lib/components/timeline.spec.ts` |
| Focused browser test | `npm run test:unit -- --run --project client src/lib/components/TimelinePanel.svelte.spec.ts` |

- Use Node 22.17+ on the 22.x line, or Node 24+: locked dependencies require these versions, and `.npmrc` enforces engines.
- `npm run test:unit` watches by default. Vitest routes `*.svelte.spec.ts` / `*.svelte.test.ts` to headless Chromium (`client`); other test files use Node (`server`). Install the browser with `npx playwright install chromium` before running client tests. Every test must make an assertion (`requireAssertions: true`).
- SvelteKit/compiler/adapter configuration lives inside `vite.config.ts`, not `svelte.config.js`. Runes mode is forced for application components. `#lib/*` imports are configured in `package.json`; TypeScript extends `$app/tsconfig`.
- Cesium runtime assets are copied from `node_modules/cesium/Build/Cesium` by Vite and served at `/cesium/`; keep the copy destination and `CESIUM_BASE_URL` aligned.
- The page reads `VITE_API_URL` (backend base URL, without a trailing slash) and `VITE_CESIUM_ACCESS_TOKEN` from the frontend environment. There is no Vite API proxy; the browser calls the backend directly.
- `src/routes/+page.svelte` owns the Cesium viewer lifecycle; rendering helpers return cleanup methods called on unmount. Cesium objects use `$state.raw`. Keep new viewer listeners/resources in that cleanup path.

## Backend
- Use root Python 3.12 and `uv sync --locked`. Start from the root with `uv run python -m uvicorn main:app --app-dir backend --reload --env-file backend/.env`. Startup loads six local SPICE kernels using module-relative paths.
- Heroku uses root `uv.lock`; conversion-only dependencies live in the `preprocessing` group. Do not recreate backend dependency manifests or lockfiles.
- `LUNAV_DATA_SOURCE=r2` uses a published dataset catalog, windowed COGs, indexed GeoParquet, and persistent exact horizon rays. `local` uses `backend/data/`. Neither source is downloaded at startup.
- `prepare_r2_data.py` performs offline preprocessing and optional publication; never run it at web startup. `.slugignore` excludes source/processed datasets but retains SPICE kernels.
- `lunav_geometry.py` writes `kernel/lunav_geometry.tm` at import/execution time. It is not a required startup step; avoid casually running it over the existing kernel file.
- From the root: `uv run python -m unittest discover -s backend -v`. Focused data tests: `uv run python -m unittest discover -s backend -p test_data_access.py -v`. Opt-in R2 validation is documented in `backend/README.md`.
- `/moon_positions` returns aligned hourly position/orientation arrays for 30 days: positions are Earth-centred J2000 kilometres; matrices transform `MOON_ME` to J2000; timestamps are UTC. Preserve units, frames, and index alignment across the API boundary.
- `/flight_opportunities` is the current flight-search route; several legacy assertions in `test_main.py` target removed routes and already fail on the original implementation.
