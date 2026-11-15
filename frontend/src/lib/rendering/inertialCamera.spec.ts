import { Cartesian3, Event, JulianDate, Matrix3, Matrix4, SceneMode, Transforms } from 'cesium';
import type { Scene } from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createInertialCamera } from './inertialCamera';

const start = JulianDate.fromIso8601('2026-11-15T00:00:00Z');

afterEach(() => vi.restoreAllMocks());

function createCameraFixture() {
	const camera = {
		transform: Matrix4.clone(Matrix4.IDENTITY),
		positionCartographic: { height: 10_000_000 },
		position: new Cartesian3(16_378_137, 0, 0),
		direction: new Cartesian3(-1, 0, 0),
		up: new Cartesian3(0, 0, 1),
		right: new Cartesian3(0, 1, 0)
	};
	const scene = { camera, mode: SceneMode.SCENE3D, postUpdate: new Event() };
	vi.spyOn(Transforms, 'computeIcrfToCentralBodyFixedMatrix').mockImplementation(
		(time, result) =>
			Matrix3.fromRotationZ(JulianDate.secondsDifference(time, start) * 0.1, result)
	);
	const controller = createInertialCamera(scene as unknown as Scene);
	const update = (seconds: number) =>
		scene.postUpdate.raiseEvent(scene, JulianDate.addSeconds(start, seconds, new JulianDate()));

	return { camera, controller, update };
}

describe('inertial camera flight suspension', () => {
	it('does not change the flight pose while suspended', () => {
		const { camera, controller, update } = createCameraFixture();
		update(0);
		controller.setSuspended(true);
		const position = Cartesian3.clone(camera.position);
		const direction = Cartesian3.clone(camera.direction);
		const up = Cartesian3.clone(camera.up);

		update(100);
		update(200);

		expect(camera.position).toEqual(position);
		expect(camera.direction).toEqual(direction);
		expect(camera.up).toEqual(up);
		controller.destroy();
	});

	it('resumes from the arrival time without accumulating rotation from the flight', () => {
		const { camera, controller, update } = createCameraFixture();
		update(0);
		controller.setSuspended(true);
		update(100);
		controller.setSuspended(false);
		const arrival = Cartesian3.clone(camera.position);

		update(200);
		expect(camera.position).toEqual(arrival);

		update(201);
		const expected = Matrix3.multiplyByVector(
			Matrix3.fromRotationZ(0.1),
			arrival,
			new Cartesian3()
		);
		expect(Cartesian3.equalsEpsilon(camera.position, expected, 1e-12, 1e-8)).toBe(true);
		controller.destroy();
	});
});
