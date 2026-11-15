import {
	BillboardCollection,
	Cartesian2,
	Cartesian3,
	Color,
	Globe,
	JulianDate,
	Scene,
	type Cesium3DTileset
} from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createBodyMarkers } from './bodyMarkers';

const cleanups: (() => void)[] = [];

function fixture() {
	const container = document.createElement('div');
	container.style.position = 'relative';
	const canvas = document.createElement('canvas');
	canvas.width = 640;
	canvas.height = 480;
	canvas.style.width = '640px';
	canvas.style.height = '480px';
	canvas.style.cursor = 'grab';
	canvas.style.setProperty('--font-primary', '"Anta", sans-serif');
	container.append(canvas);
	document.body.append(container);
	const scene = new Scene({ canvas });
	scene.camera.setView({
		destination: new Cartesian3(0, 0, 100_000_000),
		orientation: { direction: new Cartesian3(0, 0, -1), up: Cartesian3.UNIT_Y }
	});
	const selectBody = vi.fn();
	const markers = createBodyMarkers(scene, selectBody);
	const billboards = scene.primitives.get(0) as BillboardCollection;
	const labels = [...container.querySelectorAll<HTMLButtonElement>('.body-marker-label')];
	const update = () => {
		scene.preRender.raiseEvent(scene, JulianDate.now());
		scene.postRender.raiseEvent(scene, JulianDate.now());
	};
	cleanups.push(() => {
		markers.destroy();
		scene.destroy();
		container.remove();
	});
	return { canvas, container, scene, markers, billboards, labels, selectBody, update };
}

afterEach(() => {
	vi.restoreAllMocks();
	for (const cleanup of cleanups.splice(0)) cleanup();
});

describe('Earth and Moon navigation markers', () => {
	it('shows named rings and navigates from either ring picks or HTML label clicks', () => {
		const { markers, billboards, labels, selectBody, update } = fixture();
		markers.setMoon(new Cartesian3(12_000_000, 0, 0), 1_737_400);
		update();

		for (const [index, body] of ['earth', 'moon'].entries()) {
			expect(billboards.get(index).show).toBe(true);
			expect(labels[index].hidden).toBe(false);
			expect(labels[index].textContent?.toLowerCase()).toBe(body);
			expect(markers.getPickedBody({ id: billboards.get(index).id })).toBe(body);
			labels[index].click();
			expect(selectBody).toHaveBeenLastCalledWith(billboards.get(index));
		}
		expect(markers.getPickedBody({ id: 'launch-site' })).toBeUndefined();
		expect(markers.getPickedBody(undefined)).toBeUndefined();
	});

	it('hides Earth below the configured 50,000 km cutoff, including its label and pick target', () => {
		const { scene, markers, billboards, labels, selectBody, update } = fixture();
		const radius = scene.ellipsoid.maximumRadius;
		scene.camera.position = new Cartesian3(0, 0, radius + 50_000_001);
		update();
		expect(billboards.get(0).show).toBe(true);

		scene.camera.position = new Cartesian3(0, 0, radius + 49_999_999);
		update();
		expect(billboards.get(0).show).toBe(false);
		expect(labels[0].hidden).toBe(true);
		labels[0].click();
		expect(selectBody).not.toHaveBeenCalled();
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
		const projected = scene.cartesianToCanvasCoordinates(position)!;
		expect(parseFloat(labels[1].style.top)).toBeCloseTo(projected.y - 12, 0);
		scene.camera.position = new Cartesian3(position.x, 0, radius + 49_999_999);
		update();
		expect(billboards.get(1).show).toBe(false);
		expect(labels[1].hidden).toBe(true);

		scene.camera.position = new Cartesian3(position.x, 0, 100_000_000);
		update();
		expect(billboards.get(1).show).toBe(true);
		markers.setMoon(undefined, radius);
		update();
		expect(billboards.get(1).show).toBe(false);
		expect(labels[1].hidden).toBe(true);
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
		const center = scene.cartesianToCanvasCoordinates(Cartesian3.ZERO)!;
		expect(parseFloat(labels[0].style.left) - center.x).toBeGreaterThan(distantWidth * 0.375);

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
		expect(labels[0].hidden).toBe(true);
		expect(markers.getPickedBody({ id: billboards.get(0).id })).toBeUndefined();
		expect(billboards.get(1).show).toBe(true);

		markers.setOrbitedBody('moon');
		expect(billboards.get(0).show).toBe(true);
		expect(billboards.get(1).show).toBe(false);
		expect(labels[1].hidden).toBe(true);
		expect(markers.getPickedBody({ id: billboards.get(1).id })).toBeUndefined();

		markers.setOrbitedBody(undefined);
		expect(billboards.get(0).show).toBe(true);
		expect(billboards.get(1).show).toBe(true);
	});

	it('uses a 1024px ring texture, neutral light gray, and the primary theme font', () => {
		const { billboards, labels } = fixture();
		const svg = decodeURIComponent(billboards.get(0).image as string);
		expect(svg).toContain('width="1024" height="1024"');
		expect(billboards.get(0).color).toEqual(Color.fromCssColorString('#e3e3e3'));
		const style = getComputedStyle(labels[0]);
		expect(style.color).toBe('rgb(227, 227, 227)');
		expect(style.fontFamily).toBe('Anta, sans-serif');
		expect(style.fontSize).toBe('20px');
		expect(style.textShadow).toBe('none');
		expect(style.transform).toBe('none');
	});

	it('draws one thin stroke without halo layers', () => {
		const { billboards } = fixture();
		const uri = billboards.get(0).image as string;
		const svg = new DOMParser().parseFromString(
			decodeURIComponent(uri.slice(uri.indexOf(',') + 1)),
			'image/svg+xml'
		);
		const circles = svg.querySelectorAll('circle');
		expect(circles).toHaveLength(1);
		expect(circles[0].getAttribute('stroke-width')).toBe('3');
		expect(circles[0].getAttribute('fill')).toBe('none');
		expect(circles[0].getAttribute('opacity')).toBe('0.75');
	});

	it('uses native text without caching fallback glyphs or waiting for WebGL font textures', () => {
		const load = vi.spyOn(document.fonts, 'load');
		const { labels, scene, update } = fixture();
		update();
		expect(labels[0]).toBeInstanceOf(HTMLButtonElement);
		expect(labels[0].textContent).toBe('Earth');
		expect(labels[0].hidden).toBe(false);
		expect(load).not.toHaveBeenCalled();
		expect(scene.primitives.length).toBe(1);
	});

	it('positions labels on device pixels without changing their CSS size on high-DPI displays', () => {
		vi.spyOn(window, 'devicePixelRatio', 'get').mockReturnValue(2);
		const { scene, labels, billboards, update } = fixture();
		vi.spyOn(scene, 'cartesianToCanvasCoordinates').mockReturnValue(new Cartesian2(320.23, 240.37));
		update();
		const radius = billboards.get(0).width! * 0.375;
		expect(parseFloat(labels[0].style.left)).toBe(Math.round((320.23 + radius + 8) * 2) / 2);
		expect(labels[0].style.top).toBe('228.5px');
		expect(getComputedStyle(labels[0]).fontSize).toBe('20px');
	});

	it('hides labels if screen projection is unavailable', () => {
		const { scene, labels, update } = fixture();
		vi.spyOn(scene, 'cartesianToCanvasCoordinates').mockReturnValue(undefined);
		update();
		expect(labels[0].hidden).toBe(true);
	});

	it('highlights the ring from label hover and keyboard focus', () => {
		const { labels, billboards, update } = fixture();
		update();
		const normalImage = billboards.get(0).image;
		labels[0].dispatchEvent(new PointerEvent('pointerenter'));
		expect(billboards.get(0).image).not.toBe(normalImage);
		expect(labels[0].classList.contains('is-highlighted')).toBe(true);
		labels[0].dispatchEvent(new PointerEvent('pointerleave'));
		expect(billboards.get(0).image).toBe(normalImage);
		labels[0].focus();
		expect(billboards.get(0).image).not.toBe(normalImage);
		labels[0].blur();
		expect(billboards.get(0).image).toBe(normalImage);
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
		const hoverSvg = decodeURIComponent(billboards.get(0).image as string);
		expect(hoverSvg.match(/<circle\b/g)).toHaveLength(1);
		expect(hoverSvg).toContain('stroke-width="3" opacity="1"');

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

	it('loads the ring texture and displays HTML labels without remote assets', async () => {
		const { scene, markers, billboards, labels } = fixture();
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
		expect(labels[0].hidden).toBe(false);
		expect(labels[1].hidden).toBe(false);
		// The marker centres are visible even though they are inside the bodies.
		expect(billboards.get(0).disableDepthTestDistance).toBe(Number.POSITIVE_INFINITY);
		const center = scene.cartesianToCanvasCoordinates(Cartesian3.ZERO)!;
		const ringEdge = new Cartesian2(center.x + billboards.get(0).width! * 0.375, center.y);
		expect(markers.getPickedBody(scene.pick(ringEdge))).toBe('earth');
	});

	it('releases its listeners and primitives and restores the cursor when destroyed', () => {
		const { canvas, container, scene, markers, billboards, labels, selectBody, update } = fixture();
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
		const postRenderCount = scene.postRender.numberOfListeners;
		markers.destroy();
		expect(preRender.numberOfListeners).toBe(listenerCount - 1);
		expect(scene.postRender.numberOfListeners).toBe(postRenderCount - 1);
		expect(scene.primitives.length).toBe(0);
		expect(container.querySelector('.body-marker-labels')).toBeNull();
		labels[0].click();
		expect(selectBody).not.toHaveBeenCalled();
		expect(canvas.style.cursor).toBe('grab');
		cleanups.pop();
		scene.destroy();
		container.remove();
	});
});
