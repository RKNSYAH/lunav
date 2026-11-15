import {
	Cartesian2,
	Cartesian3,
	Cesium3DTileset,
	Clock,
	Ellipsoid,
	Entity,
	EntityCollection,
	Event,
	JulianDate,
	ReferenceFrame,
	Viewer
} from 'cesium';
import { flushSync } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import { cleanup, render } from 'vitest-browser-svelte';
import Page from './+page.svelte';
import './layout.css';

vi.mock('cesium', async (importOriginal) => {
	const original = await importOriginal<typeof import('cesium')>();
	return {
		...original,
		Viewer: vi.fn(class {}),
		BillboardCollection: class {
			add = (options: object) => ({ ...options });
		},
		Cesium3DTileset: {
			fromIonAssetId: vi.fn(async () => ({
				show: true,
				boundingSphere: { radius: 1_737_400 },
				modelMatrix: original.Matrix4.IDENTITY
			}))
		},
		IonImageryProvider: { fromAssetId: vi.fn() },
		ImageryLayer: { fromProviderAsync: vi.fn(() => ({})) },
		Transforms: { ...original.Transforms, preloadIcrfFixed: vi.fn(async () => {}) }
	};
});

vi.mock('/src/lib/rendering/selectiveBloom.ts', () => ({
	createSelectiveBloom: () => ({ setExcludedFeatures() {}, destroy() {} })
}));
vi.mock('/src/lib/rendering/launchSiteMarkers.ts', async (importOriginal) => ({
	...(await importOriginal<typeof import('../lib/rendering/launchSiteMarkers')>()),
	createLaunchSiteMarkers: () => ({
		setSites() {},
		setSelected() {},
		setVisible() {},
		destroy() {}
	})
}));
vi.mock('/src/lib/rendering/inertialCamera.ts', () => ({
	createInertialCamera: () => ({ setSuspended() {}, destroy() {} })
}));
vi.mock('/src/lib/rendering/smoothZoom.ts', () => ({
	createSmoothZoom: () => ({ cancel() {}, destroy() {} })
}));
vi.mock('/src/lib/rendering/moonOrbit.ts', () => ({
	createMoonOrbit: () => ({ start() {}, update() {}, stop() {} })
}));
vi.mock('/src/lib/rendering/bodyMarkers.ts', () => ({
	createBodyMarkers: () => ({
		features: [],
		getPickedBody: (picked: { id?: { body?: string } } | undefined) => picked?.id?.body,
		setOrbitedBody() {},
		setMoonTileset() {},
		setMoon() {},
		destroy() {}
	})
}));
vi.mock('/src/lib/rendering/cloudLayer.ts', () => ({
	createCloudLayer: () => ({ credit: {}, destroy() {} })
}));
vi.mock('/src/lib/rendering/moonInterpolation.ts', async () => {
	const { Matrix4 } = await import('cesium');
	return { default: () => Matrix4.IDENTITY };
});
vi.mock('/src/lib/rendering/moonCameraFrame.ts', async () => {
	const { Cartesian3, Matrix4 } = await import('cesium');
	return {
		getMoonCameraFrame: () => Matrix4.IDENTITY,
		getMoonApproachOffset: () => new Cartesian3(0, -5_212_200, 0)
	};
});

function createViewer() {
	const selectedEntityChanged = new Event();
	let selectedEntity: Entity | undefined;
	const camera = {
		position: new Cartesian3(0, -20_000_000, 0),
		direction: Cartesian3.clone(Cartesian3.UNIT_Y),
		up: Cartesian3.clone(Cartesian3.UNIT_Z),
		right: Cartesian3.clone(Cartesian3.UNIT_X),
		get positionWC() {
			return this.position;
		},
		get directionWC() {
			return this.direction;
		},
		get upWC() {
			return this.up;
		},
		cancelFlight: vi.fn(),
		lookAtTransform: vi.fn(),
		getPickRay: vi.fn()
	};
	const scene = {
		camera,
		ellipsoid: Ellipsoid.WGS84,
		globe: { ellipsoid: Ellipsoid.WGS84, imageryLayers: { add() {} }, pick: vi.fn() },
		primitives: { add: <T>(primitive: T) => primitive },
		preRender: new Event(),
		postRender: new Event(),
		preUpdate: new Event(),
		postUpdate: new Event(),
		pick: vi.fn(),
		pickPositionSupported: true,
		pickPosition: vi.fn(() => new Cartesian3(1_737_400, 0, 0)),
		cartesianToCanvasCoordinates: () => new Cartesian2(50, 50),
		screenSpaceCameraController: { enableInputs: true, enableCollisionDetection: true },
		postProcessStages: { bloom: { enabled: false } },
		moon: { show: true },
		requestRender: vi.fn()
	};
	const previousClick = vi.fn(() => {
		viewer.selectedEntity = scene.pick()?.id;
	});
	let click = previousClick as (event: { position: Cartesian2 }) => void;
	const viewer = {
		scene,
		clock: new Clock(),
		selectedEntityChanged,
		get selectedEntity() {
			return selectedEntity;
		},
		set selectedEntity(value: Entity | undefined) {
			selectedEntity = value;
			selectedEntityChanged.raiseEvent(value);
		},
		screenSpaceEventHandler: {
			getInputAction: () => previousClick,
			setInputAction: (callback: typeof click) => {
				click = callback;
			},
			removeInputAction() {}
		},
		entities: new EntityCollection(),
		creditDisplay: { addStaticCredit() {}, removeStaticCredit() {} },
		destroy: vi.fn()
	};
	return { viewer, scene, previousClick, click: () => click({ position: new Cartesian2(50, 50) }) };
}

let harness: ReturnType<typeof createViewer>;
let now = 0;
const flight = {
	liftoff_utc: '2026-11-15T00:00:00.0',
	arrival_utc: '2026-11-18T00:05:00.0',
	duration_hours: 72,
	coast_seconds: 0,
	tli_delta_v: 3.1,
	trajectory: [
		[100, [7000, 0, 0, 0, 10, 0]],
		[259300, [384400, 1700, 0, 0, 1, 0]]
	]
};
let flightResults: (typeof flight & { weather?: unknown })[];

beforeEach(() => {
	now = 0;
	flightResults = [];
	vi.spyOn(performance, 'now').mockImplementation(() => now);
	harness = createViewer();
	vi.mocked(Viewer).mockImplementation(function () {
		return harness.viewer as unknown as Viewer;
	});
	vi.stubGlobal(
		'fetch',
		vi.fn(async (url: string) => ({
			ok: true,
			json: async () =>
				url.endsWith('/flight_opportunities')
					? { opportunities: flightResults }
					: url.endsWith('/launch_sites')
					? { launch: { name: 'Test launch site', latitude: 0, longitude: 0 } }
					: {
							next_et: 1,
							positions: [
								['2026-11-14T00:00:00', [384400, 0, 0]],
								['2026-12-14T00:00:00', [384400, 0, 0]]
							],
							orientation: [0, 1].map(() => [
								'',
								[
									[1, 0, 0],
									[0, 1, 0],
									[0, 0, 1]
								]
							])
						}
		}))
	);
});

afterEach(async () => {
	await cleanup();
	await page.viewport(414, 896);
	vi.restoreAllMocks();
	vi.clearAllMocks();
	vi.unstubAllGlobals();
});

async function setup() {
	const result = await render(Page);
	await vi.waitFor(() => expect(harness.scene.preUpdate.numberOfListeners).toBe(1));
	harness.scene.preUpdate.raiseEvent(harness.scene, harness.viewer.clock.currentTime);
	flushSync();
	return { ...result, flights: harness.scene.camera.cancelFlight };
}

function pick(id: Entity | { body: string }) {
	harness.scene.pick.mockReturnValue({ id });
	harness.click();
	flushSync();
}

function arrive() {
	now += 2600;
	harness.scene.postUpdate.raiseEvent();
	flushSync();
}

function button(container: HTMLElement, label: string) {
	return [...container.querySelectorAll('button')].find(
		(item) => item.textContent?.trim() === label
	)!;
}

function confirmBoth(container: HTMLElement) {
	pick(new Entity({ id: 'launch' }));
	button(container, 'Select launch site').click();
	flushSync();
	arrive();
	pick({ body: 'moon' });
	button(container, 'Select landing site').click();
	flushSync();
}

function opportunityRequests() {
	return vi.mocked(fetch).mock.calls.filter(([url]) => String(url).endsWith('/flight_opportunities'));
}

describe('site confirmation navigation', () => {
	it.each(['launch', 'landing'])('keeps both endpoints when selecting %s first', async (first) => {
		const { container, flights } = await setup();
		const launch = new Entity({ id: 'launch' });
		expect(container.querySelector('[role="status"]')).toBeNull();

		if (first === 'launch') {
			pick(launch);
			expect(container.querySelector('[role="status"]')).toBeNull();
			button(container, 'Select launch site').click();
			flushSync();
			expect(container.querySelector('[role="status"]')?.textContent?.trim()).toBe(
				'Choose a landing point on the Moon.'
			);
			expect(flights).toHaveBeenCalledOnce();
			expect(opportunityRequests()).toHaveLength(0);
			arrive();
			expect(container.querySelector('[role="status"]')?.textContent?.trim()).toBe(
				'Choose a landing point on the Moon.'
			);
			expect(harness.scene.camera.position).toEqual(new Cartesian3(0, -5_212_200, 0));
			pick({ body: 'moon' });
			button(container, 'Select landing site').click();
		} else {
			pick({ body: 'moon' });
			expect(container.querySelector('[role="status"]')).toBeNull();
			arrive();
			pick({ body: 'moon' });
			expect(container.querySelector('[role="status"]')).toBeNull();
			button(container, 'Select landing site').click();
			flushSync();
			expect(container.querySelector('[role="status"]')?.textContent?.trim()).toBe(
				'Choose a launch site on Earth.'
			);
			expect(flights).toHaveBeenCalledTimes(2);
			expect(opportunityRequests()).toHaveLength(0);
			arrive();
			expect(container.querySelector('[role="status"]')?.textContent?.trim()).toBe(
				'Choose a launch site on Earth.'
			);
			expect(harness.scene.camera.position).toEqual(new Cartesian3(0, -20_000_000, 0));
			pick(launch);
			button(container, 'Select launch site').click();
		}
		flushSync();

		expect(flights).toHaveBeenCalledTimes(first === 'launch' ? 1 : 2);
		expect(container.querySelector('[role="status"]')?.textContent).toContain('Test launch site');
		expect(container.querySelector('[role="status"]')?.textContent).toContain('Landing: 0.000°');
		expect(container.querySelector('aside[aria-labelledby="site-title"]')).toBeNull();
		await vi.waitFor(() => expect(opportunityRequests()).toHaveLength(1));
		expect(JSON.parse(opportunityRequests()[0][1]!.body as string)).toEqual({
			launch_site_id: 'launch', landing_site: [0, 0]
		});
	});

	it('does not show a prompt when a preview is dismissed without confirming', async () => {
		const { container, flights } = await setup();
		pick(new Entity({ id: 'launch' }));
		container.querySelector<HTMLButtonElement>('button[aria-label="Close"]')!.click();
		flushSync();
		expect(container.querySelector('[role="status"]')).toBeNull();
		expect(flights).not.toHaveBeenCalled();
	});

	it.each([320, 1280])(
		'keeps the prompt above the usable selection panel at %ipx',
		async (width) => {
			await page.viewport(width, 896);
			const { container } = await setup();
			pick({ body: 'moon' });
			arrive();
			pick({ body: 'moon' });
			button(container, 'Select landing site').click();
			flushSync();
			arrive();
			pick(new Entity({ id: 'launch' }));
			const prompt = container.querySelector('[role="status"]')!.getBoundingClientRect();
			const panel = container.querySelector('aside')!.getBoundingClientRect();
			expect(prompt.bottom).toBeLessThanOrEqual(panel.top);
			expect(prompt.left).toBeGreaterThanOrEqual(0);
			expect(prompt.right).toBeLessThanOrEqual(width);
			expect(panel.right).toBeLessThanOrEqual(width);
			expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
			await page.getByRole('button', { name: 'Select launch site', exact: true }).click();
			expect(container.querySelector('[role="status"]')?.textContent).toContain('Test launch site');
		}
	);

	it('preserves ordinary launch-site picking and blocks confirmation during a flight', async () => {
		const { container, flights } = await setup();
		pick(new Entity({ id: 'launch' }));
		expect(harness.previousClick).toHaveBeenCalledOnce();
		expect(flights).not.toHaveBeenCalled();

		pick({ body: 'earth' });
		harness.viewer.selectedEntity = new Entity({ id: 'launch' });
		flushSync();
		const confirm = button(container, 'Select launch site');
		expect(confirm.disabled).toBe(true);
		confirm.click();
		expect(flights).toHaveBeenCalledOnce();
		arrive();
		expect(confirm.disabled).toBe(false);
	});

	it('retains the confirmed launch after cancelling a Moon flight and ignores duplicate confirmation', async () => {
		const { container, flights } = await setup();
		pick(new Entity({ id: 'launch' }));
		const confirm = button(container, 'Select launch site');
		confirm.click();
		confirm.click();
		flushSync();
		expect(flights).toHaveBeenCalledOnce();

		pick({ body: 'earth' });
		arrive();
		pick({ body: 'moon' });
		arrive();
		pick({ body: 'moon' });
		button(container, 'Select landing site').click();
		flushSync();

		expect(flights).toHaveBeenCalledTimes(3);
		expect(container.querySelector('[role="status"]')?.textContent).toContain('Test launch site');
	});

	it('enables launch confirmation only after the Moon view is ready', async () => {
		let resolveTileset!: (tileset: Cesium3DTileset) => void;
		vi.mocked(Cesium3DTileset.fromIonAssetId).mockReturnValueOnce(
			new Promise((resolve) => {
				resolveTileset = resolve;
			})
		);
		const { container } = await render(Page);
		await vi.waitFor(() => expect(Cesium3DTileset.fromIonAssetId).toHaveBeenCalledOnce());
		pick(new Entity({ id: 'launch' }));
		expect(button(container, 'Select launch site').disabled).toBe(true);
		expect(container.textContent).toContain('Moon view is not ready yet.');

		resolveTileset({ show: true, boundingSphere: { radius: 1_737_400 } } as Cesium3DTileset);
		await vi.waitFor(() => expect(harness.scene.preUpdate.numberOfListeners).toBe(1));
		harness.scene.preUpdate.raiseEvent(harness.scene, harness.viewer.clock.currentTime);
		flushSync();
		expect(button(container, 'Select launch site').disabled).toBe(false);
	});

	it('keeps the launch preview available when Moon loading fails', async () => {
		vi.mocked(Cesium3DTileset.fromIonAssetId).mockRejectedValueOnce(new Error('Unavailable'));
		vi.spyOn(console, 'error').mockImplementation(() => {});
		const { container } = await render(Page);
		await vi.waitFor(() => expect(container.querySelector('input')).not.toBeNull());
		pick(new Entity({ id: 'launch' }));
		await vi.waitFor(() =>
			expect(container.textContent).toContain('Moon view could not be initialized')
		);
		expect(button(container, 'Select launch site').disabled).toBe(true);
		expect(container.querySelector('aside')).not.toBeNull();
	});
});

describe('flight opportunities', () => {
	it.each(['within_limits', 'delay_risk', 'not_assessed'])(
		'shows launch readings and the %s advisory without blocking selection', async (status) => {
			const weather = {
				status,
				readings: { wind_m_s: 4, gust_m_s: 6, precip_mm_1h: 0, temperature_c: 20 },
				reasons: ['Test weather advisory reason.'],
				fetched_at: '2026-11-14T10:00:00Z'
			};
			flightResults = [{ ...flight, weather }];
			const { container } = await setup();
			confirmBoth(container);
			await vi.waitFor(() => expect(container.textContent).toContain('Wind (10 m): 4.0 m/s'));
			const labels = { within_limits: 'Within configured surface limits', delay_risk: 'Potential delay risk', not_assessed: 'Not assessed' };
			expect(container.textContent).toContain(labels[status as keyof typeof labels]);
			expect(container.textContent).toContain('Gusts (10 m, 1h): 6.0 m/s');
			expect(container.textContent).toContain('Precipitation (1h): 0.0 mm');
			expect(container.textContent).toContain('Temperature: 20.0 °C');
			expect(container.textContent).toContain(weather.reasons[0]);
			expect(container.textContent).toContain('not launch clearance');
			const first = container.querySelector<HTMLButtonElement>('button[aria-pressed]')!;
			first.focus();
			await userEvent.keyboard('{Enter}');
			await vi.waitFor(() => expect(harness.viewer.entities.getById('flightTrajectory')).toBeDefined());
		}
	);

	it.each([undefined, {}, { status: 'within_limits', readings: { wind_m_s: 'bad' } }, {
		status: 'within_limits', reasons: ['Incomplete forecast.'], fetched_at: null,
		readings: { wind_m_s: null, gust_m_s: 6, precip_mm_1h: 0, temperature_c: 20 }
	}])(
		'keeps flights selectable when weather is absent or malformed (%j)', async (weather) => {
			flightResults = [{ ...flight, weather }];
			const { container } = await setup();
			confirmBoth(container);
			await vi.waitFor(() => expect(container.textContent).toContain('Launch weather: Not assessed'));
			expect(container.textContent).toContain('Forecast unavailable. Search again to retry.');
			await page.getByRole('button', { name: /^Flight 1 / }).click();
			await vi.waitFor(() => expect(harness.viewer.entities.getById('flightTrajectory')).toBeDefined());
		}
	);

	it('explains missing forecast coverage without inventing zero readings', async () => {
		flightResults = [{ ...flight, weather: {
			status: 'not_assessed',
			readings: { wind_m_s: null, gust_m_s: null, precip_mm_1h: null, temperature_c: null },
			reasons: ['Forecast not available for this departure time.'], fetched_at: null
		} }];
		const { container } = await setup();
		confirmBoth(container);
		await vi.waitFor(() => expect(container.textContent).toContain('Forecast not available for this departure time.'));
		expect(container.textContent).not.toContain('Wind (10 m):');
		expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(1);
	});

	it('lists every flight and selecting one pauses at arrival with a fading inertial trail', async () => {
		flightResults = [flight, { ...flight, arrival_utc: '2026-11-19T00:05:00.0' }];
		const { container, unmount } = await setup();
		confirmBoth(container);
		await vi.waitFor(() => expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(2));
		const [url, options] = opportunityRequests()[0];
		expect(String(url)).toContain('/flight_opportunities');
		expect(options).toMatchObject({ method: 'POST', headers: { 'Content-Type': 'application/json' } });
		expect(harness.viewer.entities.getById('flightTrajectory')).toBeUndefined();

		const firstFlight = container.querySelector<HTMLButtonElement>('button[aria-pressed]')!;
		firstFlight.focus();
		await userEvent.keyboard('{Enter}');
		const arrival = JulianDate.fromIso8601(flight.arrival_utc + 'Z');
		await vi.waitFor(() => expect(JulianDate.equals(harness.viewer.clock.currentTime, arrival)).toBe(true));
		expect(harness.viewer.clock.shouldAnimate).toBe(false);
		const entity = harness.viewer.entities.getById('flightTrajectory')!;
		expect(entity.position?.getValueInReferenceFrame(arrival, ReferenceFrame.INERTIAL)).toEqual(new Cartesian3(384400000, 1700000, 0));
		const departure = JulianDate.addSeconds(arrival, -72 * 3600, new JulianDate());
		expect(entity.position?.getValueInReferenceFrame(departure, ReferenceFrame.INERTIAL)).toEqual(new Cartesian3(7000000, 0, 0));
		expect(entity.path?.trailTime?.getValue(arrival)).toBe(72 * 3600);
		expect(entity.path?.material?.getType(arrival)).toBe('Fade');
		expect(entity.path?.material?.getValue(arrival).fadeOutColor.alpha).toBe(0.45);
		expect(harness.viewer.entities.getById('moonOrbit')?.path?.material?.getValue(arrival).fadeOutColor.alpha).toBe(0);
		expect(container.querySelector('input[type="range"]')?.getAttribute('aria-valuetext')).toContain('18 NOV 2026');
		expect(Number(container.querySelector<HTMLInputElement>('input[type="range"]')!.value)).toBe(86400 * 0.9);

		expect(container.querySelector('#analysis-title')).not.toBeNull();
		await page.getByRole('button', { name: 'Flight opportunities', exact: true }).click();
		await page.getByRole('button', { name: /^Flight 2 / }).click();
		await vi.waitFor(() => expect(harness.viewer.entities.getById('flightTrajectory')).not.toBe(entity));
		expect(harness.viewer.entities.values.filter((item) => item.id === 'flightTrajectory')).toHaveLength(1);
		await page.getByRole('button', { name: 'Flight opportunities', exact: true }).click();
		await page.getByRole('button', { name: 'Close flight opportunities' }).click();
		expect(container.querySelector('#opportunities-title')).toBeNull();
		await page.getByRole('button', { name: 'Flight opportunities', exact: true }).click();
		expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(2);
		expect(opportunityRequests()).toHaveLength(1);
		harness.scene.pickPosition.mockReturnValue(new Cartesian3(0, 1737400, 0));
		pick({ body: 'moon' });
		button(container, 'Select landing site').click();
		flushSync();
		expect(harness.viewer.entities.getById('flightTrajectory')).toBeUndefined();
		await vi.waitFor(() => expect(opportunityRequests()).toHaveLength(2));

		await unmount();
		expect((options?.signal as AbortSignal).aborted).toBe(true);
		expect(harness.viewer.destroy).toHaveBeenCalledOnce();
	});

	it('shows search failures and retries, then shows the empty result', async () => {
		const { container } = await setup();
		vi.mocked(fetch).mockResolvedValueOnce({ ok: false, status: 503 } as Response);
		confirmBoth(container);
		await vi.waitFor(() => expect(container.querySelector('[role="alert"]')?.textContent).toContain('could not be loaded'));
		await page.getByRole('button', { name: 'Retry search' }).click();
		await vi.waitFor(() => expect(container.textContent).toContain('No feasible flights found'));
		expect(opportunityRequests()).toHaveLength(2);
	});

	it('reports malformed opportunity responses instead of breaking the infobox', async () => {
		const { container } = await setup();
		vi.mocked(fetch).mockResolvedValueOnce({
			ok: true, json: async () => ({ opportunities: [{}] })
		} as Response);
		confirmBoth(container);
		await vi.waitFor(() => expect(container.querySelector('[role="alert"]')?.textContent).toContain('could not be loaded'));
		expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(0);
	});

	it('extends Moon coverage before jumping to an arrival beyond the loaded month', async () => {
		flightResults = [{ ...flight, arrival_utc: '2026-12-16T00:05:00.0' }];
		const { container } = await setup();
		confirmBoth(container);
		await vi.waitFor(() => expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(1));
		const originalTime = JulianDate.clone(harness.viewer.clock.currentTime);
		let resolve!: (response: Response) => void;
		vi.mocked(fetch).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
		await page.getByRole('button', { name: /^Flight 1 / }).click();
		expect(JulianDate.equals(harness.viewer.clock.currentTime, originalTime)).toBe(true);
		expect(vi.mocked(fetch).mock.calls.at(-1)?.[0]).toContain('/moon_positions?et=1');
		const times = ['2026-12-14T00:00:00', '2027-01-13T00:00:00'];
		resolve({
			ok: true,
			json: async () => ({
				next_et: 2,
				positions: times.map((time) => [time, [384400, 0, 0]]),
				orientation: times.map((time) => [time, [[1, 0, 0], [0, 1, 0], [0, 0, 1]]])
			})
		} as Response);
		const arrival = JulianDate.fromIso8601(flightResults[0].arrival_utc + 'Z');
		await vi.waitFor(() => expect(JulianDate.equals(harness.viewer.clock.currentTime, arrival)).toBe(true));
		expect(JulianDate.greaterThan(harness.viewer.clock.stopTime, arrival)).toBe(true);
		expect(harness.viewer.entities.getById('flightTrajectory')).toBeDefined();
	});

	it('aborts obsolete searches and ignores their late results when a site changes', async () => {
		const { container } = await setup();
		let resolve!: (response: Response) => void;
		vi.mocked(fetch).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
		confirmBoth(container);
		expect(container.textContent).toContain('Searching for flight opportunities');
		const oldSignal = opportunityRequests()[0][1]!.signal as AbortSignal;
		harness.scene.pickPosition.mockReturnValue(new Cartesian3(0, 1737400, 0));
		pick({ body: 'moon' });
		button(container, 'Select landing site').click();
		flushSync();
		await vi.waitFor(() => expect(container.textContent).toContain('No feasible flights found'));
		expect(oldSignal.aborted).toBe(true);
		expect(JSON.parse(opportunityRequests()[1][1]!.body as string).landing_site).toEqual([0, 90]);
		resolve({ ok: true, json: async () => ({ opportunities: [flight] }) } as Response);
		await new Promise<void>((done) => queueMicrotask(done));
		flushSync();
		expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(0);
	});

	it.each([320, 1280])('keeps the infobox scrollable and above the timeline at %ipx', async (width) => {
		await page.viewport(width, 896);
		flightResults = Array.from({ length: 30 }, () => ({ ...flight, weather: {
			status: 'delay_risk',
			readings: { wind_m_s: 11, gust_m_s: 16, precip_mm_1h: 2, temperature_c: 20 },
			reasons: ['Wind exceeds configured limit.'], fetched_at: '2026-11-14T10:00:00Z'
		} }));
		const { container } = await setup();
		confirmBoth(container);
		await vi.waitFor(() => expect(container.querySelectorAll('button[aria-pressed]')).toHaveLength(30));
		const popup = container.querySelector('aside[aria-labelledby="opportunities-title"]')!;
		const bounds = popup.getBoundingClientRect();
		expect(getComputedStyle(popup).translate).toBe(width >= 1024 ? '-32px -32px' : 'none');
		const timeline = container.querySelector('[aria-label="Simulation timeline"]')!.getBoundingClientRect();
		expect(bounds.left).toBeGreaterThanOrEqual(0);
		expect(bounds.right).toBeLessThanOrEqual(width);
		expect(bounds.bottom).toBeLessThanOrEqual(timeline.top);
		const list = popup.querySelector('div')!;
		expect(list.scrollHeight).toBeGreaterThan(list.clientHeight);
		expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
		await page.getByRole('button', { name: /^Flight 30 / }).click();
		await vi.waitFor(() => expect(harness.viewer.entities.getById('flightTrajectory')).toBeDefined());
		const analysisPanel = container.querySelector('aside[aria-labelledby="analysis-title"]')!;
		const analysisBounds = analysisPanel.getBoundingClientRect();
		expect(analysisBounds.right).toBeLessThanOrEqual(width);
		expect(analysisBounds.bottom).toBeLessThanOrEqual(timeline.top);
		await page.getByRole('button', { name: 'Close site analysis' }).click();
		await page.getByRole('button', { name: 'Landing analysis', exact: true }).click();
		expect(container.querySelector('#analysis-title')).not.toBeNull();
	});

	it('compares a picked alternative without changing the confirmed flight destination', async () => {
		flightResults = [flight];
		const { container } = await setup();
		confirmBoth(container);
		await page.getByRole('button', { name: /^Flight 1 / }).click();
		await vi.waitFor(() => expect(container.querySelector('#analysis-title')).not.toBeNull());
		const trajectory = harness.viewer.entities.getById('flightTrajectory');
		const requests = () => vi.mocked(fetch).mock.calls.filter(([url]) => String(url).endsWith('/landing_analysis'));
		expect(JSON.parse(requests()[0][1]!.body as string)).toMatchObject({ lat: 0, lon: 0, et: 259300 });
		await page.getByRole('combobox', { name: 'Surface stay' }).selectOptions('24');
		await vi.waitFor(() => expect(requests()).toHaveLength(2));
		await page.getByRole('button', { name: 'Compare an alternative' }).click();
		await page.getByRole('button', { name: 'Pick alternative on Moon' }).click();
		harness.scene.pickPosition.mockReturnValue(new Cartesian3(0, 1737400, 0));
		pick({ body: 'moon' });
		await page.getByRole('button', { name: 'Compare this site' }).click();
		await vi.waitFor(() => expect(requests()).toHaveLength(4));
		expect(JSON.parse(requests()[3][1]!.body as string)).toMatchObject({ lat: 0, lon: 90, et: 259300, duration_hours: 24 });
		expect(opportunityRequests()).toHaveLength(1);
		expect(harness.viewer.entities.getById('flightTrajectory')).toBe(trajectory);
		await page.getByRole('button', { name: 'Close site analysis' }).click();
		expect(container.querySelector('[role="status"]')?.textContent).toContain('Landing: 0.000°');
		expect(document.activeElement?.textContent?.trim()).toBe('Landing analysis');
	});
});
