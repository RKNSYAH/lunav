import {
	Cartesian2,
	Cartesian3,
	Color,
	EllipsoidGeometry,
	GeometryInstance,
	JulianDate,
	Material,
	MaterialAppearance,
	Matrix3,
	Matrix4,
	Primitive,
	Resource,
	Scene,
	Simon1994PlanetaryPositions,
	Transforms
} from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createCloudLayer } from './cloudLayer';

const time = JulianDate.fromIso8601('2026-11-15T00:00:00Z');
const cleanups: (() => void)[] = [];

function fixture() {
	const canvas = document.createElement('canvas');
	canvas.width = 320;
	canvas.height = 240;
	canvas.style.width = '320px';
	canvas.style.height = '240px';
	document.body.append(canvas);
	const scene = new Scene({
		canvas,
		contextOptions: { webgl: { preserveDrawingBuffer: true } }
	});
	scene.backgroundColor = Color.BLACK;
	scene.rethrowRenderErrors = true;
	scene.camera.setView({
		destination: new Cartesian3(0, 0, scene.ellipsoid.maximumRadius * 3),
		orientation: { direction: new Cartesian3(0, 0, -1), up: Cartesian3.UNIT_Y }
	});
	cleanups.push(() => {
		scene.destroy();
		canvas.remove();
	});
	return {
		scene,
		start() {
			const clouds = createCloudLayer(scene, time);
			cleanups.push(() => clouds.destroy());
			const primitive = scene.primitives.get(scene.primitives.length - 1) as Primitive;
			const material = (primitive.appearance as MaterialAppearance).material;
			return { clouds, primitive, material };
		}
	};
}

async function cloudImage() {
	const canvas = document.createElement('canvas');
	canvas.width = 4;
	canvas.height = 2;
	const context = canvas.getContext('2d')!;
	context.fillStyle = 'white';
	context.fillRect(0, 0, 4, 2);
	const image = new Image();
	image.src = canvas.toDataURL();
	await image.decode();
	return image;
}

async function render(scene: Scene) {
	for (let i = 0; i < 4; i++) {
		(scene as Scene & { initializeFrame(): void }).initializeFrame();
		scene.render(time);
		await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
	}
}

function centerBrightness(scene: Scene) {
	const canvas = document.createElement('canvas');
	canvas.width = scene.canvas.width;
	canvas.height = scene.canvas.height;
	const context = canvas.getContext('2d')!;
	context.drawImage(scene.canvas, 0, 0);
	return context.getImageData(canvas.width / 2, canvas.height / 2, 1, 1).data[0];
}

afterEach(() => {
	for (const cleanup of cleanups.splice(0).reverse()) cleanup();
	vi.restoreAllMocks();
});

describe('Earth cloud layer', () => {
	it('stays hidden until the alpha texture has loaded, without a white-shell flash', async () => {
		let resolve!: (image: HTMLImageElement) => void;
		vi.spyOn(Resource, 'fetchImage').mockReturnValue(
			new Promise<HTMLImageElement>((done) => (resolve = done))
		);
		const { scene, start } = fixture();
		const { primitive, clouds } = start();
		expect(primitive.show).toBe(false);
		await render(scene);
		expect(centerBrightness(scene)).toBe(0);
		resolve(await cloudImage());
		await expect.poll(() => primitive.show).toBe(true);
		expect(primitive.allowPicking).toBe(false);
		expect(primitive.modelMatrix).toEqual(Matrix4.IDENTITY);
		expect(clouds.credit.html).toContain('Contains modified EUMETSAT data');
	});

	it('refreshes every three hours without changing opacity or blanking the previous image', async () => {
		const first = await cloudImage();
		const fetch = vi.spyOn(Resource, 'fetchImage').mockResolvedValue(first);
		const interval = vi.spyOn(window, 'setInterval');
		const { start } = fixture();
		const { clouds, primitive, material } = start();
		await expect.poll(() => primitive.show).toBe(true);
		expect(interval).toHaveBeenCalledWith(expect.any(Function), 3 * 60 * 60 * 1000);
		let resolve!: (image: HTMLImageElement) => void;
		fetch.mockReturnValueOnce(new Promise<HTMLImageElement>((done) => (resolve = done)));
		const pending = clouds.refresh();
		expect(material.uniforms.image).toBe(first);
		expect(primitive.show).toBe(true);
		const next = await cloudImage();
		resolve(next);
		await pending;
		expect(material.uniforms.image).toBe(next);
		expect(material.uniforms.opacity).toBe(0.9);
		expect(fetch).toHaveBeenLastCalledWith({
			url: 'https://clouds.matteason.co.uk/images/4096x2048/clouds-alpha.png',
			queryParameters: { t: expect.any(Number) }
		});
	});

	it('keeps the last good image when a refresh fails', async () => {
		const image = await cloudImage();
		const fetch = vi.spyOn(Resource, 'fetchImage').mockResolvedValue(image);
		const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
		const { start } = fixture();
		const { clouds, primitive, material } = start();
		await expect.poll(() => primitive.show).toBe(true);
		fetch.mockRejectedValueOnce(new Error('offline'));
		await clouds.refresh();
		expect(material.uniforms.image).toBe(image);
		expect(material.uniforms.opacity).toBe(0.9);
		expect(primitive.show).toBe(true);
		expect(warn).toHaveBeenCalledOnce();
	});

	it('preserves simulation-time drift, including pause and reverse scrubbing', () => {
		vi.spyOn(Resource, 'fetchImage').mockReturnValue(new Promise(() => {}));
		const { scene, start } = fixture();
		const { material } = start();
		const update = (seconds: number) =>
			scene.preUpdate.raiseEvent(scene, JulianDate.addSeconds(time, seconds, new JulianDate()));
		update(24 * 60 * 60);
		expect(material.uniforms.offset).toBeCloseTo(0.2);
		update(24 * 60 * 60);
		expect(material.uniforms.offset).toBeCloseTo(0.2);
		update(-24 * 60 * 60);
		expect(material.uniforms.offset).toBeCloseTo(0.8);
	});

	it('ignores late image loads and releases its timer, material, primitive, and listener', async () => {
		let resolve!: (image: HTMLImageElement) => void;
		vi.spyOn(Resource, 'fetchImage').mockReturnValue(
			new Promise<HTMLImageElement>((done) => (resolve = done))
		);
		const clearInterval = vi.spyOn(window, 'clearInterval');
		const { scene, start } = fixture();
		const listenersBefore = scene.preUpdate.numberOfListeners;
		const { clouds, primitive, material } = start();
		clouds.destroy();
		resolve(await cloudImage());
		await Promise.resolve();
		expect(scene.preUpdate.numberOfListeners).toBe(listenersBefore);
		expect(scene.primitives.length).toBe(0);
		expect(primitive.isDestroyed()).toBe(true);
		expect(material.isDestroyed()).toBe(true);
		expect(clearInterval).toHaveBeenCalledOnce();
		clouds.destroy();
		expect(clearInterval).toHaveBeenCalledOnce();
	});

	it('uses sunlight rather than camera-facing light and lets navigation pick through the clouds', async () => {
		vi.spyOn(Resource, 'fetchImage').mockResolvedValue(await cloudImage());
		const { scene, start } = fixture();
		const radius = scene.ellipsoid.maximumRadius;
		const earthMaterial = Material.fromType('Color', { color: Color.BLACK });
		cleanups.push(() => earthMaterial.destroy());
		scene.primitives.add(
			new Primitive({
				geometryInstances: new GeometryInstance({
					id: 'earth',
					geometry: new EllipsoidGeometry({
						radii: scene.ellipsoid.radii,
						vertexFormat: MaterialAppearance.MaterialSupport.TEXTURED.vertexFormat
					})
				}),
				appearance: new MaterialAppearance({
					material: earthMaterial,
					flat: true,
					closed: true,
					translucent: false
				}),
				asynchronous: false
			})
		);
		const { primitive } = start();
		await expect.poll(() => primitive.show).toBe(true);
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
		const brightness: number[] = [];
		for (const side of [1, -1]) {
			scene.camera.setView({
				destination: Cartesian3.multiplyByScalar(sunDirection, side * radius * 3, new Cartesian3()),
				orientation: {
					direction: Cartesian3.multiplyByScalar(sunDirection, -side, new Cartesian3()),
					up: Cartesian3.UNIT_Z
				}
			});
			await render(scene);
			brightness.push(centerBrightness(scene));
			expect(scene.pick(new Cartesian2(160, 120))?.id).toBe('earth');
		}
		expect(brightness[0]).toBeGreaterThan(brightness[1] + 100);
		expect(brightness[1]).toBeLessThan(20);
	});
});
