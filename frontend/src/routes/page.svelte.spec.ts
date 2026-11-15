import {
	Cartesian2,
	Cartesian3,
	Cesium3DTileset,
	Clock,
	Ellipsoid,
	Entity,
	Event,
	Viewer
} from 'cesium';
import { flushSync } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { page } from 'vitest/browser';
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
		entities: { add: <T>(entity: T) => entity },
		creditDisplay: { addStaticCredit() {}, removeStaticCredit() {} },
		destroy: vi.fn()
	};
	return { viewer, scene, previousClick, click: () => click({ position: new Cartesian2(50, 50) }) };
}

let harness: ReturnType<typeof createViewer>;
let now = 0;

beforeEach(() => {
	now = 0;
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
				url.endsWith('/launch_sites')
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
		expect(container.querySelector('aside')).toBeNull();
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
