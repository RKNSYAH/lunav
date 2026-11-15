import { Cartesian3, JulianDate, Matrix3, Matrix4, Scene, SceneMode, Transforms } from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createInertialCamera } from './inertialCamera';

const start = JulianDate.fromIso8601('2026-11-15T00:00:00Z');
const cleanups: (() => void)[] = [];

function createScene(applyToCustomFrame: () => boolean = () => false) {
	const canvas = document.createElement('canvas');
	canvas.width = 320;
	canvas.height = 240;
	document.body.append(canvas);
	const scene = new Scene({ canvas });
	scene.camera.setView({
		destination: new Cartesian3(6378137 + 100, 0, 0),
		orientation: {
			direction: new Cartesian3(-1, 0, 0),
			up: new Cartesian3(0, 0, 1)
		}
	});

	const rotation = vi
		.spyOn(Transforms, 'computeIcrfToCentralBodyFixedMatrix')
		.mockImplementation((time, result) =>
			Matrix3.fromRotationZ(JulianDate.secondsDifference(time, start) * (Math.PI / 2), result)
		);
	const inertialCamera = createInertialCamera(scene, applyToCustomFrame);
	cleanups.push(() => {
		inertialCamera.destroy();
		scene.destroy();
		canvas.remove();
	});

	function update(seconds: number) {
		scene.postUpdate.raiseEvent(scene, JulianDate.addSeconds(start, seconds, new JulianDate()));
	}

	return { scene, rotation, update, inertialCamera };
}

function expectVector(actual: Cartesian3, expected: Cartesian3) {
	expect(Cartesian3.equalsEpsilon(actual, expected, 1e-12, 1e-8)).toBe(true);
}

afterEach(() => {
	for (const cleanup of cleanups.splice(0)) cleanup();
	vi.restoreAllMocks();
});

describe('inertial camera with globe-aware controls', () => {
	it('keeps the initial view and default reference frame', () => {
		const { scene, update } = createScene();
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);

		update(1);

		expectVector(scene.camera.position, position);
		expectVector(scene.camera.direction, direction);
		expect(Matrix4.equals(scene.camera.transform, Matrix4.IDENTITY)).toBe(true);
	});

	it('applies only the time delta and keeps the camera frame at identity', () => {
		const { scene, update } = createScene();
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);
		const rotation = Matrix3.fromRotationZ(Math.PI / 2);

		update(1);
		update(2);

		expectVector(
			scene.camera.position,
			Matrix3.multiplyByVector(rotation, position, new Cartesian3())
		);
		expectVector(
			scene.camera.direction,
			Matrix3.multiplyByVector(rotation, direction, new Cartesian3())
		);
		expectVector(scene.camera.up, Cartesian3.UNIT_Z);
		expectVector(
			scene.camera.right,
			Cartesian3.cross(scene.camera.direction, scene.camera.up, new Cartesian3())
		);
		expect(Matrix4.equals(scene.camera.transform, Matrix4.IDENTITY)).toBe(true);
	});

	it('preserves a manually zoomed and tilted view instead of looking at the center', () => {
		const { scene, update } = createScene();
		update(0);
		scene.camera.lookUp(0.2);
		scene.camera.zoomIn(10);
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);
		const up = Cartesian3.clone(scene.camera.up);
		const rotation = Matrix3.fromRotationZ(Math.PI / 2);
		const lookAt = vi.spyOn(scene.camera, 'lookAtTransform');

		update(1);

		expectVector(
			scene.camera.position,
			Matrix3.multiplyByVector(rotation, position, new Cartesian3())
		);
		expectVector(
			scene.camera.direction,
			Matrix3.multiplyByVector(rotation, direction, new Cartesian3())
		);
		expectVector(scene.camera.up, Matrix3.multiplyByVector(rotation, up, new Cartesian3()));
		expect(lookAt).not.toHaveBeenCalled();
		expect(Matrix4.equals(scene.camera.transform, Matrix4.IDENTITY)).toBe(true);
	});

	it('does not change the view while simulation time is paused', () => {
		const { scene, update, rotation } = createScene();
		update(0);
		scene.camera.lookUp(0.2);
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);

		for (let i = 0; i < 100; i++) update(0);

		expect(scene.camera.position).toEqual(position);
		expect(scene.camera.direction).toEqual(direction);
		expect(rotation).toHaveBeenCalledTimes(1);
	});

	it('reverses camera rotation when scrubbing backward', () => {
		const { scene, update } = createScene();
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);

		update(0);
		update(1);
		update(0);

		expectVector(scene.camera.position, position);
		expectVector(scene.camera.direction, direction);
		expect(Matrix4.equals(scene.camera.transform, Matrix4.IDENTITY)).toBe(true);
	});

	it('re-baselines without jumping after transform data is unavailable', () => {
		const { scene, update, rotation } = createScene();
		update(0);
		const position = Cartesian3.clone(scene.camera.position);
		rotation.mockReturnValueOnce(undefined);

		update(1);
		update(2);

		expectVector(scene.camera.position, position);
		update(3);
		expectVector(
			scene.camera.position,
			Matrix3.multiplyByVector(Matrix3.fromRotationZ(Math.PI / 2), position, new Cartesian3())
		);
	});

	it('does not interfere with a custom tracking frame', () => {
		const { scene, update } = createScene();
		update(0);
		const transform = Matrix4.fromTranslation(new Cartesian3(100, 0, 0));
		scene.camera.lookAtTransform(transform);
		const position = Cartesian3.clone(scene.camera.position);

		update(1);

		expectVector(scene.camera.position, position);
		expect(Matrix4.equals(scene.camera.transform, transform)).toBe(true);

		scene.camera.lookAtTransform(Matrix4.IDENTITY);
		const worldPosition = Cartesian3.clone(scene.camera.position);
		update(2);
		expectVector(scene.camera.position, worldPosition);
	});

	it('applies inertial rotation in an opted-in custom tracking frame', () => {
		const { scene, update } = createScene(() => true);
		const transform = Matrix4.fromTranslation(new Cartesian3(100, 0, 0));
		scene.camera.lookAtTransform(transform);
		const position = Cartesian3.clone(scene.camera.position);
		const direction = Cartesian3.clone(scene.camera.direction);
		const rotation = Matrix3.fromRotationZ(Math.PI / 2);

		update(0);
		update(1);

		expectVector(
			scene.camera.position,
			Matrix3.multiplyByVector(rotation, position, new Cartesian3())
		);
		expectVector(
			scene.camera.direction,
			Matrix3.multiplyByVector(rotation, direction, new Cartesian3())
		);
		expect(Matrix4.equals(scene.camera.transform, transform)).toBe(true);
	});

	it('resets the baseline outside 3D and removes its listener on cleanup', () => {
		const { scene, update, inertialCamera } = createScene();
		update(0);
		const position = Cartesian3.clone(scene.camera.position);
		scene.mode = SceneMode.SCENE2D;
		update(1);
		scene.mode = SceneMode.SCENE3D;
		update(2);
		expectVector(scene.camera.position, position);

		inertialCamera.destroy();
		update(3);
		expectVector(scene.camera.position, position);
	});
});
