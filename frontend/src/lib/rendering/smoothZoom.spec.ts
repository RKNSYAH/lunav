import { CameraEventType, Cartesian3, Event, type Scene } from 'cesium';
import { describe, expect, it, vi } from 'vitest';
import { createSmoothZoom } from './smoothZoom';

function fixture(radius: number) {
	let time = 0;
	const listeners = new Map<string, (event: WheelEvent) => void>();
	const events = [CameraEventType.RIGHT_DRAG, CameraEventType.WHEEL, CameraEventType.PINCH];
	const controls = {
		enableInputs: true,
		enableZoom: true,
		minimumZoomDistance: 1,
		maximumZoomDistance: Number.POSITIVE_INFINITY,
		zoomEventTypes: events
	};
	const camera = { position: new Cartesian3(radius + 10_000_000, 0, 0) };
	const scene = {
		camera,
		screenSpaceCameraController: controls,
		postUpdate: new Event(),
		requestRender: vi.fn(),
		canvas: {
			clientHeight: 600,
			addEventListener: (name: string, handler: (event: WheelEvent) => void) =>
				listeners.set(name, handler),
			removeEventListener: (name: string) => listeners.delete(name)
		}
	};
	const zoom = createSmoothZoom(scene as unknown as Scene, () => radius, () => time);
	const wheel = (deltaY: number) =>
		listeners.get('wheel')!({
			deltaY,
			deltaMode: 0,
			preventDefault: vi.fn()
		} as unknown as WheelEvent);
	const update = (milliseconds: number) => {
		time += milliseconds;
		scene.postUpdate.raiseEvent();
	};
	return { camera, controls, events, listeners, zoom, wheel, update };
}

describe('smooth body-centered wheel zoom', () => {
	it.each([6_378_137, 1_737_400])(
		'zooms monotonically without picking or overshooting for radius %s',
		(radius) => {
			const { camera, zoom, wheel, update } = fixture(radius);
			wheel(-120);
			const target = radius + 10_000_000 * Math.exp(-120 * 0.0015);
			let previous = Cartesian3.magnitude(camera.position);
			for (let i = 0; i < 120; i++) {
				update(16);
				const range = Cartesian3.magnitude(camera.position);
				expect(range).toBeLessThanOrEqual(previous);
				expect(range).toBeGreaterThanOrEqual(target - 1e-8);
				previous = range;
			}
			expect(previous).toBeCloseTo(target, 1);
			zoom.destroy();
		}
	);

	it('reverses immediately without a leftover zoom-in bump', () => {
		const { camera, zoom, wheel, update } = fixture(6_378_137);
		wheel(-120);
		update(16);
		const range = Cartesian3.magnitude(camera.position);
		wheel(120);
		update(16);
		expect(Cartesian3.magnitude(camera.position)).toBeGreaterThan(range);
		zoom.destroy();
	});

	it('retains drag and pinch controls and restores wheel bindings on cleanup', () => {
		const { controls, events, listeners, zoom } = fixture(6_378_137);
		expect(controls.zoomEventTypes).toEqual([CameraEventType.RIGHT_DRAG, CameraEventType.PINCH]);
		zoom.destroy();
		expect(controls.zoomEventTypes).toBe(events);
		expect(listeners.size).toBe(0);
	});

	it('stops zoom smoothing when a flight takes over camera input', () => {
		const { camera, controls, zoom, wheel, update } = fixture(6_378_137);
		wheel(-120);
		controls.enableInputs = false;
		const position = Cartesian3.clone(camera.position);
		update(16);
		controls.enableInputs = true;
		update(16);
		expect(camera.position).toEqual(position);
		zoom.destroy();
	});
});
