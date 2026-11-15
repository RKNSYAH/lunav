# Repository guidance

## Boundaries and current state
- This directory is not a Git repository; `backend/` has its own `.git`. There is no root package manifest or task runner. Run commands in the relevant project directory.
- `frontend/AGENTS.md` points to `frontend/README.md`. That README describes the product goal, not fully implemented behavior: the current page is an Earth launch-site viewer with a timeline; `backend/terrain.py` is a stub.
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
- Use the backend Python environment; `.python-version` selects 3.11. From `backend/`, launch with `python -m uvicorn main:app --reload` using that environment's Python. Startup loads SPICE kernels through the FastAPI lifespan.
- Setup is incomplete: `pyproject.toml` declares only `fastapi[standard]`, while source imports `spiceypy`, `numpy`, `lamberthub`, and `requests`. The lockfile lacks the first three; a clean dependency install is not sufficient to run the app.
- Keep the working directory at `backend/`: all SPICE paths are relative to it. `lunar_engine.KERNELS_TO_LOAD` loads `kernel/lunav_geometry.tm`, the leap-second kernel, and the gravitational-parameter kernel; the meta-kernel loads ephemeris, orientation, and frame data.
- `lunav_geometry.py` writes `kernel/lunav_geometry.tm` at import/execution time. It is not a required startup step; avoid casually running it over the existing kernel file.
- Focused kernel smoke check: `python -c "from lunar_engine import initialize_spice_kernels; initialize_spice_kernels()"`. No backend test suite or lint/typecheck task is configured.
- `/moon_positions` returns aligned hourly position/orientation arrays for 30 days: positions are Earth-centred J2000 kilometres; matrices transform `MOON_ME` to J2000; timestamps are UTC. Preserve units, frames, and index alignment across the API boundary.
- `/closest_flight_opportunity` currently computes a result but does not return it. Do not treat this route as a completed response contract.
