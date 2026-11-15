import { Cartesian3, Matrix3, Matrix4, Scene } from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createCameraFlight, sampleCameraFlight } from './cameraFlight';
import { getMoonApproachOffset } from './moonCameraFrame';

const cleanups: (() => void)[] = [];

function fixture() {
	const canvas = document.createElement('canvas');
	canvas.width = 800;
	canvas.height = 600;
	document.body.append(canvas);
	const scene = new Scene({ canvas });
	scene.camera.setView({
		destination: new Cartesian3(35_000_000, 0, 0),
		orientation: { direction: new Cartesian3(-1, 0, 0), up: Cartesian3.UNIT_Z }
	});
	cleanups.push(() => {
		scene.destroy();
		canvas.remove();
	});
	return scene;
}

afterEach(() => {
	for (const cleanup of cleanups.splice(0).reverse()) cleanup();
});

describe('early target-switch flight', () => {
	it('reproduces setView deflecting the requested direction near Earth nadir', () => {
		const scene = fixture();
		const direction = Cartesian3.normalize(new Cartesian3(-1, 0.02, -0.01), new Cartesian3());
		const right = Cartesian3.normalize(
			Cartesian3.cross(direction, Cartesian3.UNIT_Z, new Cartesian3()),
			new Cartesian3()
		);
		const up = Cartesian3.cross(right, direction, new Cartesian3());
		scene.camera.setView({
			destination: Cartesian3.clone(scene.camera.positionWC),
			orientation: { direction, up }
		});
		expect(Cartesian3.distance(scene.camera.directionWC, direction)).toBeGreaterThan(0.001);
	});

	it('preserves the sampled pose in the first flight frames without a nadir snap', () => {
		const scene = fixture();
		let time = 0;
		const frame = Matrix4.fromRotationTranslation(
			Matrix3.fromRotationZ(0.8),
			new Cartesian3(3_000_000, 10_000_000, -4_000_000)
		);
		const inverse = Matrix4.inverseTransformation(frame, new Matrix4());
		const from = {
			position: Matrix4.multiplyByPoint(inverse, scene.camera.positionWC, new Cartesian3()),
			direction: Matrix4.multiplyByPointAsVector(inverse, scene.camera.directionWC, new Cartesian3()),
			up: Matrix4.multiplyByPointAsVector(inverse, scene.camera.upWC, new Cartesian3())
		};
		const position = getMoonApproachOffset(frame, scene.camera.positionWC, 5_300_000);
		const to = {
			position,
			direction: Cartesian3.normalize(Cartesian3.negate(position, new Cartesian3()), new Cartesian3()),
			up: Cartesian3.UNIT_Z
		};
		const flight = createCameraFlight(scene, vi.fn(), () => time);
		cleanups.push(() => flight.destroy());
		flight.flyTo({ ...to, frame: () => frame, target: () => Cartesian3.ZERO });

		for (const elapsed of [0, 16, 32, 64, 96, 128, 160, 224, 300, 450, 600]) {
			time = elapsed;
			scene.postUpdate.raiseEvent(scene);
			const expected = sampleCameraFlight(from, to, elapsed, Cartesian3.ZERO);
			const expectedDirection = Matrix4.multiplyByPointAsVector(
				frame,
				expected.direction,
				new Cartesian3()
			);
			const expectedUp = Matrix4.multiplyByPointAsVector(frame, expected.up, new Cartesian3());
			expect(
				Cartesian3.equalsEpsilon(scene.camera.directionWC, expectedDirection, 1e-12, 1e-12),
				`direction at ${elapsed}ms`
			).toBe(true);
			expect(
				Cartesian3.equalsEpsilon(scene.camera.upWC, expectedUp, 1e-12, 1e-12),
				`up at ${elapsed}ms`
			).toBe(true);
		}
	});
});
