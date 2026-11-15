import { Cartesian3, Event, Matrix3, Matrix4, type Scene } from 'cesium';
import { describe, expect, it, vi } from 'vitest';
import { createCameraFlight, sampleCameraFlight } from './cameraFlight';

const from = {
	position: new Cartesian3(10, 20, 30),
	direction: new Cartesian3(0, 0, -1),
	up: new Cartesian3(0, 1, 0)
};
const to = {
	position: new Cartesian3(110, 220, 330),
	direction: new Cartesian3(-1, 0, 0),
	up: new Cartesian3(0, 0, 1)
};

describe('straight camera flight', () => {
	it('travels in a straight line while turning toward its target', () => {
		for (const elapsed of [0, 300, 1300, 1700, 2600]) {
			const pose = sampleCameraFlight(from, to, elapsed);
			const offset = Cartesian3.subtract(pose.position, from.position, new Cartesian3());
			const path = Cartesian3.subtract(to.position, from.position, new Cartesian3());
			expect(Cartesian3.magnitude(Cartesian3.cross(offset, path, new Cartesian3()))).toBeLessThan(
				1e-8
			);
		}
		expect(sampleCameraFlight(from, to, 1300).position).toEqual(new Cartesian3(60, 120, 180));
		expect(sampleCameraFlight(from, to, 0).direction).toEqual(from.direction);
	});

	it('begins turning during travel instead of waiting until arrival', () => {
		const turning = sampleCameraFlight(from, to, 300);
		expect(turning.position).not.toEqual(to.position);
		expect(turning.direction).not.toEqual(from.direction);
		expect(Cartesian3.magnitude(turning.direction)).toBeCloseTo(1);
		expect(Cartesian3.dot(turning.direction, turning.up)).toBeCloseTo(0);

		const arrived = sampleCameraFlight(from, to, 2600);
		expect(arrived.position).toEqual(to.position);
		expect(Cartesian3.equalsEpsilon(arrived.direction, to.direction, 1e-12)).toBe(true);
		expect(Cartesian3.equalsEpsilon(arrived.up, to.up, 1e-12)).toBe(true);
	});

	it('centers the body with the destination up direction so controls are not inverted', () => {
		const destination = { ...to, position: new Cartesian3(110, 20, 30) };
		const target = new Cartesian3(0, 20, 30);
		for (const elapsed of [600, 1300, 2600]) {
			const pose = sampleCameraFlight(from, destination, elapsed, target);
			expect(Cartesian3.equalsEpsilon(pose.direction, new Cartesian3(-1, 0, 0), 1e-12)).toBe(
				true
			);
			expect(Cartesian3.dot(pose.direction, pose.up)).toBeCloseTo(0);
			if (elapsed === 2600) {
				expect(Cartesian3.equalsEpsilon(pose.up, destination.up, 1e-12)).toBe(true);
			}
		}
	});

	it('does not deflect the aim upward while leveling during a target switch', () => {
		const destination = { ...to, position: new Cartesian3(110, 20, 30) };
		const target = new Cartesian3(0, 20, 30);
		let previousAlignment = 0;
		for (let elapsed = 0; elapsed <= 2600; elapsed += 10) {
			const pose = sampleCameraFlight(from, destination, elapsed, target);
			expect(Math.abs(pose.direction.y)).toBeLessThan(1e-12);
			const alignment = Cartesian3.dot(pose.direction, new Cartesian3(-1, 0, 0));
			expect(alignment).toBeGreaterThanOrEqual(previousAlignment - 1e-12);
			expect(Cartesian3.dot(pose.direction, pose.up)).toBeCloseTo(0);
			previousAlignment = alignment;
		}
	});

	it('turns horizontally toward an exactly opposite target instead of pitching up', () => {
		const destination = {
			position: from.position,
			direction: new Cartesian3(0, 0, 1),
			up: from.up
		};
		const target = Cartesian3.add(from.position, new Cartesian3(0, 0, 100), new Cartesian3());
		const pose = sampleCameraFlight(from, destination, 300, target);
		expect(Math.abs(pose.direction.y)).toBeLessThan(1e-12);
		expect(Math.abs(pose.direction.x)).toBeCloseTo(1);
		expect(Cartesian3.equalsEpsilon(pose.up, from.up, 1e-12)).toBe(true);
	});

	it('follows a moving target frame without jitter or an off-center arrival', () => {
		let time = 0;
		let frame = Matrix4.fromTranslation(new Cartesian3(10_000_000, 0, 0));
		const localStart = new Cartesian3(0, -20_000_000, 0);
		const localEnd = new Cartesian3(0, -5_000_000, 0);
		const scene = {
			camera: {
				position: new Cartesian3(),
				direction: new Cartesian3(),
				up: new Cartesian3(),
				right: new Cartesian3(),
				positionWC: Matrix4.multiplyByPoint(frame, localStart, new Cartesian3()),
				directionWC: Cartesian3.UNIT_Y,
				upWC: Cartesian3.UNIT_Z,
				cancelFlight: vi.fn(),
				lookAtTransform: vi.fn()
			},
			postUpdate: new Event(),
			screenSpaceCameraController: { enableInputs: true, enableCollisionDetection: true },
			requestRender: vi.fn()
		};
		const flight = createCameraFlight(scene as unknown as Scene, vi.fn(), () => time);
		flight.flyTo({
			position: localEnd,
			direction: Cartesian3.UNIT_Y,
			up: Cartesian3.UNIT_Z,
			frame: () => frame,
			target: () => Cartesian3.ZERO
		});

		for (const elapsed of [1000, 2000, 2600]) {
			time = elapsed;
			frame = Matrix4.fromRotationTranslation(
				Matrix3.fromRotationZ(elapsed / 1000),
				new Cartesian3(10_000_000 + elapsed * 1000, elapsed * 500, 0)
			);
			scene.postUpdate.raiseEvent();
			const inverse = Matrix4.inverseTransformation(frame, new Matrix4());
			const localPosition = Matrix4.multiplyByPoint(inverse, scene.camera.position, new Cartesian3());
			const localDirection = Matrix4.multiplyByPointAsVector(
				inverse,
				scene.camera.direction,
				new Cartesian3()
			);
			const localUp = Matrix4.multiplyByPointAsVector(inverse, scene.camera.up, new Cartesian3());
			expect(Math.abs(localPosition.x)).toBeLessThan(1e-8);
			expect(Math.abs(localPosition.z)).toBeLessThan(1e-8);
			expect(Cartesian3.equalsEpsilon(localDirection, Cartesian3.UNIT_Y, 1e-12)).toBe(true);
			expect(Cartesian3.equalsEpsilon(localUp, Cartesian3.UNIT_Z, 1e-12)).toBe(true);
			if (elapsed === 2600) {
				expect(Cartesian3.equalsEpsilon(localPosition, localEnd, 1e-12, 1e-8)).toBe(true);
			}
		}
		flight.destroy();
	});

	it('suspends other controls during flight and restores them on arrival or cancellation', () => {
		let time = 0;
		const controls = { enableInputs: true, enableCollisionDetection: true };
		const scene = {
			camera: {
				position: new Cartesian3(),
				direction: new Cartesian3(),
				up: new Cartesian3(),
				right: new Cartesian3(),
				positionWC: from.position,
				directionWC: from.direction,
				upWC: from.up,
				cancelFlight: vi.fn(),
				lookAtTransform: vi.fn()
			},
			postUpdate: new Event(),
			screenSpaceCameraController: controls,
			requestRender: vi.fn()
		};
		const active = vi.fn();
		const complete = vi.fn();
		const cancel = vi.fn();
		const flight = createCameraFlight(scene as unknown as Scene, active, () => time);
		flight.flyTo({ ...to, complete, cancel });
		expect(controls.enableInputs).toBe(false);
		expect(active).toHaveBeenLastCalledWith(true);
		time = 2600;
		scene.postUpdate.raiseEvent();
		expect(complete).toHaveBeenCalledOnce();
		expect(controls.enableInputs).toBe(true);
		expect(controls.enableCollisionDetection).toBe(true);
		expect(active).toHaveBeenLastCalledWith(false);

		flight.flyTo({ ...to, complete, cancel });
		flight.cancel();
		expect(cancel).toHaveBeenCalledOnce();
		expect(controls.enableInputs).toBe(true);
		expect(active).toHaveBeenLastCalledWith(false);
		flight.destroy();
	});
});
