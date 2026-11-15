import {
	BillboardCollection,
	Cartesian2,
	Cartesian3,
	Color,
	Globe,
	JulianDate,
	LabelCollection,
	Scene,
	type Cesium3DTileset
} from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createBodyMarkers } from './bodyMarkers';

const cleanups: (() => void)[] = [];

function fixture() {
	const canvas = document.createElement('canvas');
	canvas.width = 640;
	canvas.height = 480;
	canvas.style.width = '640px';
	canvas.style.height = '480px';
	canvas.style.cursor = 'grab';
	canvas.style.setProperty('--font-primary', '"Anta", sans-serif');
	document.body.append(canvas);
	const scene = new Scene({ canvas });
	scene.camera.setView({
		destination: new Cartesian3(0, 0, 100_000_000),
		orientation: { direction: new Cartesian3(0, 0, -1), up: Cartesian3.UNIT_Y }
	});
	const markers = createBodyMarkers(scene);
	const billboards = scene.primitives.get(0) as BillboardCollection;
	const labels = scene.primitives.get(1) as LabelCollection;
	const update = () => scene.preRender.raiseEvent(scene, JulianDate.now());
	cleanups.push(() => {
		markers.destroy();
		scene.destroy();
		canvas.remove();
	});
	return { canvas, scene, markers, billboards, labels, update };
}

afterEach(() => {
	vi.restoreAllMocks();
	for (const cleanup of cleanups.splice(0)) cleanup();
});

describe('Earth and Moon navigation markers', () => {
	it('shows both named rings at a distance and recognizes either ring or label when picked', () => {
		const { markers, billboards, labels, update } = fixture();
		markers.setMoon(new Cartesian3(12_000_000, 0, 0), 1_737_400);
		update();

		for (const [index, body] of ['earth', 'moon'].entries()) {
			expect(billboards.get(index).show).toBe(true);
			expect(labels.get(index).show).toBe(true);
			expect(labels.get(index).text.toLowerCase()).toBe(body);
			expect(markers.getPickedBody({ id: billboards.get(index).id })).toBe(body);
			expect(markers.getPickedBody({ id: labels.get(index).id })).toBe(body);
		}
		expect(markers.getPickedBody({ id: 'launch-site' })).toBeUndefined();
		expect(markers.getPickedBody(undefined)).toBeUndefined();
	});

	it('hides Earth below the configured 50,000 km cutoff, including its label and pick target', () => {
		const { scene, markers, billboards, labels, update } = fixture();
		const radius = scene.ellipsoid.maximumRadius;
		scene.camera.position = new Cartesian3(0, 0, radius + 50_000_001);
		update();
		expect(billboards.get(0).show).toBe(true);

		scene.camera.position = new Cartesian3(0, 0, radius + 49_999_999);
		update();
		expect(billboards.get(0).show).toBe(false);
		expect(labels.get(0).show).toBe(false);
		expect(markers.getPickedBody({ id: billboards.get(0).id })).toBeUndefined();
	});

	it('follows the Moon and hides its ring and label when close or outside the sample range', () => {
		const { scene, markers, billboards, labels, update } = fixture();
		const position = new Cartesian3(12_000_000, 0, 0);
		const radius = 1_737_400;
		markers.setMoon(position, radius);
		update();
		expect(billboards.get(1).position).toEqual(position);

		position.x += 100_000;
		markers.setMoon(position, radius);
		update();
		expect(labels.get(1).position).toEqual(position);
		scene.camera.position = new Cartesian3(position.x, 0, radius + 49_999_999);
		update();
		expect(billboards.get(1).show).toBe(false);
		expect(labels.get(1).show).toBe(false);

		scene.camera.position = new Cartesian3(position.x, 0, 100_000_000);
		update();
		expect(billboards.get(1).show).toBe(true);
		markers.setMoon(undefined, radius);
		update();
		expect(billboards.get(1).show).toBe(false);
		expect(labels.get(1).show).toBe(false);
	});

	it('does not reveal the Moon through Earth or behind the camera', () => {
		const { markers, billboards, update } = fixture();
		markers.setMoon(new Cartesian3(0, 0, -12_000_000), 1_737_400);
		update();
		expect(billboards.get(1).show).toBe(false);

		markers.setMoon(new Cartesian3(0, 0, 200_000_000), 1_737_400);
		update();
		expect(billboards.get(1).show).toBe(false);
	});

	it('sizes the ring around the body and increases its screen size when approaching', () => {
		const { scene, billboards, labels, update } = fixture();
		update();
		const distantWidth = billboards.get(0).width!;
		expect(distantWidth).toBeGreaterThanOrEqual(48);
		expect(labels.get(0).pixelOffset.x).toBeGreaterThan(distantWidth * 0.375);

		scene.camera.position = new Cartesian3(0, 0, 80_000_000);
		update();
		expect(billboards.get(0).width).toBeGreaterThan(distantWidth);
	});

	it('hides the currently orbited body at any distance and restores the other body', () => {
		const { markers, billboards, labels, update } = fixture();
		markers.setMoon(new Cartesian3(12_000_000, 0, 0), 1_737_400);
		update();
		markers.setOrbitedBody('earth');
		expect(billboards.get(0).show).toBe(false);
		expect(labels.get(0).show).toBe(false);
		expect(markers.getPickedBody({ id: billboards.get(0).id })).toBeUndefined();
		expect(billboards.get(1).show).toBe(true);

		markers.setOrbitedBody('moon');
		expect(billboards.get(0).show).toBe(true);
		expect(billboards.get(1).show).toBe(false);
		expect(labels.get(1).show).toBe(false);
		expect(markers.getPickedBody({ id: labels.get(1).id })).toBeUndefined();

		markers.setOrbitedBody(undefined);
		expect(billboards.get(0).show).toBe(true);
		expect(billboards.get(1).show).toBe(true);
	});

	it('uses a 1024px ring texture, neutral light gray, and the primary theme font', () => {
		const { billboards, labels } = fixture();
		const svg = decodeURIComponent(billboards.get(0).image as string);
		expect(svg).toContain('width="1024" height="1024"');
		expect(billboards.get(0).color).toEqual(Color.fromCssColorString('#e3e3e3'));
		expect(labels.get(0).fillColor).toEqual(Color.fromCssColorString('#e3e3e3'));
		expect(labels.get(0).font).toBe('14px "Anta", sans-serif');
	});

	it('waits for the primary web font before creating label glyphs', async () => {
		vi.spyOn(document.fonts, 'check').mockReturnValue(false);
		let finishLoading!: (faces: FontFace[]) => void;
		const loading = new Promise<FontFace[]>((resolve) => {
			finishLoading = resolve;
		});
		const load = vi.spyOn(document.fonts, 'load').mockReturnValue(loading);
		const { labels, billboards, update } = fixture();
		update();
		expect(load).toHaveBeenCalledWith('14px "Anta", sans-serif', 'Earth Moon');
		expect(billboards.get(0).show).toBe(true);
		expect(labels.get(0).text).toBe('');
		expect(labels.get(0).show).toBe(false);

		finishLoading([]);
		await loading;
		update();
		expect(labels.get(0).text).toBe('Earth');
		expect(labels.get(0).show).toBe(true);
	});

	it('does not touch destroyed labels if the web font finishes loading after unmount', async () => {
		vi.spyOn(document.fonts, 'check').mockReturnValue(false);
		let finishLoading!: (faces: FontFace[]) => void;
		const loading = new Promise<FontFace[]>((resolve) => {
			finishLoading = resolve;
		});
		vi.spyOn(document.fonts, 'load').mockReturnValue(loading);
		const { scene } = fixture();
		cleanups.pop()?.();
		finishLoading([]);
		await loading;
		expect(scene.isDestroyed()).toBe(true);
	});

	it('uses a pointer and a brighter ring on hover, restoring them on leave or when hidden', () => {
		const { canvas, scene, billboards, update } = fixture();
		update();
		const normalImage = billboards.get(0).image;
		vi.spyOn(scene, 'pick').mockReturnValue({ id: billboards.get(0).id });
		const rect = canvas.getBoundingClientRect();
		const move = () =>
			canvas.dispatchEvent(
				new PointerEvent('pointermove', {
					pointerType: 'mouse',
					clientX: rect.left + 40,
					clientY: rect.top + 40
				})
			);
		move();
		expect(canvas.style.cursor).toBe('pointer');
		expect(billboards.get(0).image).not.toBe(normalImage);

		canvas.dispatchEvent(new MouseEvent('mouseleave'));
		expect(canvas.style.cursor).toBe('grab');
		expect(billboards.get(0).image).toBe(normalImage);

		move();
		scene.camera.position = new Cartesian3(0, 0, 8_000_000);
		update();
		expect(canvas.style.cursor).toBe('grab');
		expect(billboards.get(0).image).toBe(normalImage);
	});

	it('activates the Moon ring when hovering its tileset or a tile feature', () => {
		const { canvas, scene, markers, billboards, update } = fixture();
		const tileset = {} as Cesium3DTileset;
		markers.setMoonTileset(tileset);
		markers.setMoon(new Cartesian3(12_000_000, 0, 0), 1_737_400);
		update();
		const normalImage = billboards.get(1).image;
		const pick = vi.spyOn(scene, 'pick');
		const rect = canvas.getBoundingClientRect();
		const move = () =>
			canvas.dispatchEvent(
				new PointerEvent('pointermove', {
					pointerType: 'mouse',
					clientX: rect.left + 40,
					clientY: rect.top + 40
				})
			);

		for (const picked of [{ primitive: tileset }, { tileset }]) {
			pick.mockReturnValue(picked);
			move();
			expect(canvas.style.cursor).toBe('pointer');
			expect(billboards.get(1).image).not.toBe(normalImage);
			canvas.dispatchEvent(new MouseEvent('mouseleave'));
		}

		markers.setOrbitedBody('moon');
		move();
		expect(canvas.style.cursor).toBe('grab');
		expect(billboards.get(1).show).toBe(false);
		expect(billboards.get(1).image).toBe(normalImage);
	});

	it('activates the Earth ring over the globe but not through other objects or when hidden', () => {
		const { canvas, scene, markers, billboards, update } = fixture();
		scene.globe = new Globe();
		update();
		const normalImage = billboards.get(0).image;
		const pick = vi.spyOn(scene, 'pick').mockReturnValue(undefined);
		const globePick = vi
			.spyOn(scene.globe, 'pick')
			.mockReturnValue(new Cartesian3(0, 0, 6_378_137));
		const rect = canvas.getBoundingClientRect();
		const move = () =>
			canvas.dispatchEvent(
				new PointerEvent('pointermove', {
					pointerType: 'mouse',
					clientX: rect.left + 320,
					clientY: rect.top + 240
				})
			);
		move();
		expect(canvas.style.cursor).toBe('pointer');
		expect(billboards.get(0).image).not.toBe(normalImage);

		pick.mockReturnValue({ primitive: {} });
		move();
		expect(canvas.style.cursor).toBe('grab');
		expect(billboards.get(0).image).toBe(normalImage);
		expect(globePick).toHaveBeenCalledTimes(1);

		pick.mockReturnValue(undefined);
		globePick.mockReturnValue(undefined);
		move();
		expect(canvas.style.cursor).toBe('grab');
		expect(billboards.get(0).image).toBe(normalImage);

		globePick.mockReturnValue(new Cartesian3(0, 0, 6_378_137));
		markers.setOrbitedBody('earth');
		move();
		expect(canvas.style.cursor).toBe('grab');
		expect(billboards.get(0).show).toBe(false);
		expect(billboards.get(0).image).toBe(normalImage);
	});

	it('loads the ring texture and renders the labels without remote assets', async () => {
		const { scene, markers, billboards } = fixture();
		markers.setMoon(new Cartesian3(12_000_000, 0, 0), 1_737_400);
		await expect
			.poll(() => {
				(scene as Scene & { initializeFrame(): void }).initializeFrame();
				scene.render(JulianDate.now());
				return markers.features.every((feature) => feature.ready);
			})
			.toBe(true);
		expect(billboards.get(0).show).toBe(true);
		expect(billboards.get(1).show).toBe(true);
		// The marker centres are visible even though they are inside the bodies.
		expect(billboards.get(0).disableDepthTestDistance).toBe(Number.POSITIVE_INFINITY);
		const center = scene.cartesianToCanvasCoordinates(Cartesian3.ZERO)!;
		const ringEdge = new Cartesian2(center.x + billboards.get(0).width! * 0.375, center.y);
		expect(markers.getPickedBody(scene.pick(ringEdge))).toBe('earth');
	});

	it('releases its listeners and primitives and restores the cursor when destroyed', () => {
		const { canvas, scene, markers, billboards, update } = fixture();
		update();
		vi.spyOn(scene, 'pick').mockReturnValue({ id: billboards.get(0).id });
		const rect = canvas.getBoundingClientRect();
		canvas.dispatchEvent(
			new PointerEvent('pointermove', {
				pointerType: 'mouse',
				clientX: rect.left + 30,
				clientY: rect.top + 30
			})
		);
		expect(canvas.style.cursor).toBe('pointer');
		const preRender = scene.preRender;
		const listenerCount = preRender.numberOfListeners;
		markers.destroy();
		expect(preRender.numberOfListeners).toBe(listenerCount - 1);
		expect(scene.primitives.length).toBe(0);
		expect(canvas.style.cursor).toBe('grab');
		cleanups.pop();
		scene.destroy();
		canvas.remove();
	});
});
