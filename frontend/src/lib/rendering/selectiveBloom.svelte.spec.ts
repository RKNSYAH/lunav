import {
	BillboardCollection,
	Cartesian2,
	Cartesian3,
	Color,
	EllipsoidGeometry,
	EntityCollection,
	GeometryInstance,
	HeightReference,
	JulianDate,
	Material,
	MaterialAppearance,
	Matrix3,
	Primitive,
	Scene,
	SceneTransforms,
	Simon1994PlanetaryPositions,
	Transforms,
	type Billboard,
	type Viewer
} from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createLaunchSiteMarkers } from './launchSiteMarkers';
import { createSelectiveBloom } from './selectiveBloom';

const cleanups: (() => void)[] = [];
const time = JulianDate.fromIso8601('2026-11-14T00:00:00Z');

function createScene() {
	const canvas = document.createElement('canvas');
	canvas.width = 384;
	canvas.height = 192;
	canvas.style.width = '384px';
	canvas.style.height = '192px';
	document.body.append(canvas);
	const scene = new Scene({
		canvas,
		contextOptions: { webgl: { preserveDrawingBuffer: true } }
	});
	scene.backgroundColor = Color.BLACK;
	scene.sunBloom = false;
	scene.postProcessStages.fxaa.enabled = false;
	scene.camera.setView({
		destination: new Cartesian3(0, 0, 1000),
		orientation: { direction: new Cartesian3(0, 0, -1), up: new Cartesian3(0, 1, 0) }
	});
	scene.rethrowRenderErrors = true;
	cleanups.push(() => {
		scene.destroy();
		canvas.remove();
	});
	return scene;
}

async function renderFrames(scene: Scene, count = 8) {
	for (let i = 0; i < count; i++) {
		// Mirror CesiumWidget's per-frame initialization in this isolated Scene test.
		(scene as Scene & { initializeFrame(): void }).initializeFrame();
		scene.render(time);
		await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
	}
}

function readPixels(scene: Scene) {
	const canvas = document.createElement('canvas');
	canvas.width = scene.canvas.width;
	canvas.height = scene.canvas.height;
	const context = canvas.getContext('2d')!;
	context.drawImage(scene.canvas, 0, 0);
	return context.getImageData(0, 0, canvas.width, canvas.height);
}

function maxDifferenceNear(
	before: ImageData,
	after: ImageData,
	center: Cartesian2,
	innerRadius: number,
	outerRadius: number
) {
	let max = 0;
	for (let y = Math.floor(center.y - outerRadius); y <= center.y + outerRadius; y++) {
		for (let x = Math.floor(center.x - outerRadius); x <= center.x + outerRadius; x++) {
			const distance = Math.hypot(x + 0.5 - center.x, y + 0.5 - center.y);
			if (distance < innerRadius || distance > outerRadius) continue;
			const offset = (y * before.width + x) * 4;
			for (let channel = 0; channel < 3; channel++) {
				max = Math.max(max, Math.abs(after.data[offset + channel] - before.data[offset + channel]));
			}
		}
	}
	return max;
}

afterEach(() => {
	for (const cleanup of cleanups.splice(0).reverse()) cleanup();
});

describe('selective bloom GPU pipeline', () => {
	it('blooms city lights slightly while keeping excluded markers and their surroundings unchanged', async () => {
		const scene = createScene();
		const collection = scene.primitives.add(new BillboardCollection({ scene }));
		const image = document.createElement('canvas');
		image.width = image.height = 16;
		const context = image.getContext('2d')!;
		context.fillStyle = '#fff';
		context.beginPath();
		context.arc(8, 8, 8, 0, Math.PI * 2);
		context.fill();
		const points = [
			{ x: -180, color: Color.RED },
			{ x: 0, color: Color.WHITE },
			{ x: 180, color: new Color(1, 0.8, 0.3) }
		].map(({ x, color }) => {
			const billboard = collection.add({
				position: new Cartesian3(x, 0, 0),
				width: 10,
				height: 10,
				color
			});
			billboard.setImage('test-dot', image);
			return billboard;
		});
		const bloom = createSelectiveBloom(scene, {
			onlyNightSide: false,
			threshold: 0.05,
			softKnee: 0.01
		});
		bloom.setExcludedFeatures(points.slice(0, 2));
		await renderFrames(scene);
		expect(bloom.stage.ready).toBe(true);

		bloom.stage.get(1).uniforms.strength = 0;
		await renderFrames(scene, 2);
		const before = readPixels(scene);
		bloom.stage.get(1).uniforms.strength = 0.14;
		await renderFrames(scene, 3);
		const after = readPixels(scene);
		const centers = points.map((point) =>
			SceneTransforms.worldToWindowCoordinates(scene, point.position)!
		);
		// Include white in the exclusions: selection must use geometry IDs, not a red-color heuristic.
		expect(maxDifferenceNear(before, after, centers[0], 0, 12)).toBeLessThanOrEqual(1);
		expect(maxDifferenceNear(before, after, centers[1], 0, 12)).toBeLessThanOrEqual(1);
		const cityGlow = maxDifferenceNear(before, after, centers[2], 6, 12);
		expect(cityGlow).toBeGreaterThan(1);
		expect(cityGlow).toBeLessThan(25);

		const listeners = scene.postRender.numberOfListeners;
		bloom.destroy();
		expect(scene.postProcessStages.contains(bloom.stage)).toBe(false);
		expect(scene.postRender.numberOfListeners).toBe(listeners - 1);
	});

	it('does not double-bloom sky pixels with night-side filtering enabled', async () => {
		const scene = createScene();
		scene.backgroundColor = new Color(0.7, 0.7, 0.7);
		const bloom = createSelectiveBloom(scene);
		await renderFrames(scene);
		expect(bloom.stage.ready).toBe(true);
		bloom.stage.enabled = false;
		await renderFrames(scene, 2);
		const before = readPixels(scene);
		bloom.stage.enabled = true;
		await renderFrames(scene, 2);

		expect(readPixels(scene).data).toEqual(before.data);
		bloom.destroy();
	});

	it('adds glow to bright night-side surfaces but not to the same surface in daylight', async () => {
		const scene = createScene();
		const radius = 6378137;
		scene.primitives.add(
			new Primitive({
				geometryInstances: new GeometryInstance({
					geometry: new EllipsoidGeometry({
						radii: new Cartesian3(radius, radius, radius),
						vertexFormat: MaterialAppearance.MaterialSupport.TEXTURED.vertexFormat
					})
				}),
				appearance: new MaterialAppearance({
					material: Material.fromType('Color', { color: new Color(0.8, 0.7, 0.5) }),
					flat: true,
					closed: true,
					translucent: false
				}),
				asynchronous: false
			})
		);
		const rotation =
			Transforms.computeIcrfToFixedMatrix(time, new Matrix3()) ??
			Transforms.computeTemeToPseudoFixedMatrix(time, new Matrix3());
		const sunDirection = Cartesian3.normalize(
			Matrix3.multiplyByVector(
				rotation,
				Simon1994PlanetaryPositions.computeSunPositionInEarthInertialFrame(time),
				new Cartesian3()
			),
			new Cartesian3()
		);
		const bloom = createSelectiveBloom(scene);
		const center = new Cartesian2(scene.canvas.width / 2, scene.canvas.height / 2);

		for (const side of [-1, 1]) {
			scene.camera.setView({
				destination: Cartesian3.multiplyByScalar(sunDirection, side * radius * 3, new Cartesian3()),
				orientation: {
					direction: Cartesian3.multiplyByScalar(sunDirection, -side, new Cartesian3()),
					up: Cartesian3.UNIT_Z
				}
			});
			bloom.stage.get(1).uniforms.strength = 0;
			await renderFrames(scene);
			const before = readPixels(scene);
			bloom.stage.get(1).uniforms.strength = 0.14;
			await renderFrames(scene, 2);
			const difference = maxDifferenceNear(before, readPixels(scene), center, 0, 12);

			if (side === -1) {
				expect(difference).toBeGreaterThan(1);
				expect(difference).toBeLessThan(40);
			} else {
				expect(difference).toBeLessThanOrEqual(1);
			}
		}
		bloom.destroy();
	});
});

describe('launch-site marker ownership', () => {
	it('preserves entity picking, updates sites without duplicates, and removes owned resources', () => {
		const scene = createScene();
		const entities = new EntityCollection();
		const unrelated = entities.add({ id: 'unrelated' });
		const viewer = { scene, entities, isDestroyed: () => false } as unknown as Viewer;
		let features: Billboard[] = [];
		const onFeaturesChanged = vi.fn((value: Billboard[]) => (features = value));
		const markers = createLaunchSiteMarkers(viewer, onFeaturesChanged);

		markers.setSites({ site: { name: 'Launch pad', latitude: 28, longitude: -80 } });
		const entity = entities.getById('site')!;
		expect(features).toHaveLength(2);
		expect(features[0].id).toBe(entity);
		expect(features[1].id).toBe(entity);
		expect(entity.name).toBe('Launch pad');
		expect(features[0].width).toBe(14);
		for (const feature of features) {
			expect(feature.heightReference).toBe(HeightReference.RELATIVE_TO_TERRAIN);
			expect(feature.disableDepthTestDistance).toBe(Number.POSITIVE_INFINITY);
		}

		markers.setSites({ site: { name: 'Renamed pad', latitude: 29, longitude: -81 } });
		expect(entities.values).toHaveLength(2);
		expect(entities.getById('site')).toBe(entity);
		expect(entity.name).toBe('Renamed pad');
		expect(features[0].position).toEqual(Cartesian3.fromDegrees(-81, 29, 2));

		markers.setSites({});
		expect(features).toEqual([]);
		expect(entities.getById('site')).toBeUndefined();
		expect(entities.contains(unrelated)).toBe(true);
		markers.destroy();
		expect(scene.primitives.length).toBe(0);
	});

	it('keeps surface markers visible but hides far-side diamonds and selection brackets', () => {
		const scene = createScene();
		scene.camera.setView({
			destination: Cartesian3.fromDegrees(0, 0, 10000000),
			orientation: { direction: new Cartesian3(-1, 0, 0), up: Cartesian3.UNIT_Z }
		});
		const entities = new EntityCollection();
		const viewer = { scene, entities, isDestroyed: () => false } as unknown as Viewer;
		const listenerCount = scene.preRender.numberOfListeners;
		let features: Billboard[] = [];
		const markers = createLaunchSiteMarkers(viewer, (value) => (features = value));
		cleanups.push(() => markers.destroy());

		markers.setSites({
			near: { name: 'Near pad', latitude: 0, longitude: 0 },
			far: { name: 'Far pad', latitude: 0, longitude: 180 }
		});
		const [nearDiamond, nearFrame, farDiamond, farFrame] = features;

		expect(nearDiamond.show).toBe(true);
		expect(nearFrame.show).toBe(false);
		expect(farDiamond.show).toBe(false);
		expect(farFrame.show).toBe(false);

		markers.setSelected(entities.getById('far'));
		expect(farFrame.show).toBe(false);

		scene.camera.setView({
			destination: Cartesian3.fromDegrees(180, 0, 10000000),
			orientation: { direction: new Cartesian3(1, 0, 0), up: Cartesian3.UNIT_Z }
		});
		scene.preRender.raiseEvent(scene, time);

		expect(nearDiamond.show).toBe(false);
		expect(nearFrame.show).toBe(false);
		expect(farDiamond.show).toBe(true);
		expect(farFrame.show).toBe(true);

		markers.setSelected(undefined);
		expect(farDiamond.show).toBe(true);
		expect(farFrame.show).toBe(false);

		markers.destroy();
		expect(scene.preRender.numberOfListeners).toBe(listenerCount);
	});
});
