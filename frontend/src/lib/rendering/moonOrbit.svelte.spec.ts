import { Cartesian3, Globe, Matrix3, Matrix4, Scene } from 'cesium';
import { afterEach, describe, expect, it } from 'vitest';
import { createMoonOrbit } from './moonOrbit';

const cleanups: (() => void)[] = [];

function fixture() {
	const canvas = document.createElement('canvas');
	canvas.width = 320;
	canvas.height = 240;
	document.body.append(canvas);
	const scene = new Scene({ canvas });
	scene.globe = new Globe();
	Object.defineProperty(scene, 'globeHeight', { get: () => 100 });
	const frame = Matrix4.fromTranslation(new Cartesian3(11_500_000, 0, 0));
	const offset = new Cartesian3(-5_300_000, 0, 100_000);
	scene.camera.lookAtTransform(frame, offset);
	const orbit = createMoonOrbit(scene);
	cleanups.push(() => {
		orbit.stop();
		scene.destroy();
		canvas.remove();
	});
	const updateControls = () => {
		// Exercise the engine's actual control/terrain pass without rendering remote tiles.
		const controller = scene.screenSpaceCameraController as typeof scene.screenSpaceCameraController & {
			update(): void;
		};
		for (let i = 0; i < 60; i++) controller.update();
	};
	return { scene, frame, orbit, updateControls };
}

afterEach(() => {
	for (const cleanup of cleanups.splice(0)) cleanup();
});

describe('Moon orbit controller handoff', () => {
	it('reproduces Earth terrain correction displacing an unguarded lunar camera', () => {
		const { scene, updateControls } = fixture();
		const before = Cartesian3.clone(scene.camera.position);
		updateControls();
		expect(Cartesian3.distance(before, scene.camera.position)).toBeGreaterThan(1000);
	});

	it('keeps the settled camera unchanged when native controls resume', () => {
		const { scene, frame, orbit, updateControls } = fixture();
		orbit.start(frame);
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);
		const up = Cartesian3.clone(scene.camera.up);
		updateControls();
		expect(scene.camera.position).toEqual(position);
		expect(scene.camera.direction).toEqual(direction);
		expect(scene.camera.up).toEqual(up);
		expect(scene.screenSpaceCameraController.enableCollisionDetection).toBe(false);
		orbit.stop();
		expect(scene.screenSpaceCameraController.enableCollisionDetection).toBe(true);
		expect(Matrix4.equals(scene.camera.transform, Matrix4.IDENTITY)).toBe(true);
	});

	it('preserves the user orbit after the Moon frame changes without terrain snapping', () => {
		const { scene, frame, orbit, updateControls } = fixture();
		orbit.start(frame);
		scene.camera.rotateRight(0.1);
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);
		const movedFrame = Matrix4.fromRotationTranslation(
			Matrix3.fromRotationZ(0.5),
			new Cartesian3(11_000_000, 1_000_000, 0)
		);
		orbit.update(movedFrame);
		updateControls();
		expect(scene.camera.position).toEqual(position);
		expect(Cartesian3.equalsEpsilon(scene.camera.direction, direction, 1e-12)).toBe(true);
	});
});
