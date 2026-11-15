import { Cartesian3, JulianDate, Matrix3, Matrix4, Transforms } from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getMoonApproachOffset, getMoonCameraFrame } from './moonCameraFrame';

const time = JulianDate.fromIso8601('2026-11-15T00:00:00Z');

afterEach(() => {
	vi.restoreAllMocks();
});

describe('Moon inertial camera frame', () => {
	it('follows the Moon center without inheriting lunar surface rotation', () => {
		const inertialToFixed = Matrix3.fromRotationZ(0.4);
		vi.spyOn(Transforms, 'computeIcrfToFixedMatrix').mockReturnValue(inertialToFixed);
		const center = new Cartesian3(10_000_000, 2_000_000, 0);
		const initialPose = Matrix4.fromRotationTranslation(Matrix3.IDENTITY, center);
		const rotatedPose = Matrix4.fromRotationTranslation(Matrix3.fromRotationX(1), center);

		const initialFrame = getMoonCameraFrame(time, initialPose)!;
		const rotatedFrame = getMoonCameraFrame(time, rotatedPose)!;

		expect(Matrix4.equals(initialFrame, rotatedFrame)).toBe(true);
		expect(Matrix4.getTranslation(rotatedFrame, new Cartesian3())).toEqual(center);
		expect(Matrix4.getMatrix3(rotatedFrame, new Matrix3())).toEqual(inertialToFixed);
	});

	it('keeps the camera inertially aligned while the Moon moves and Earth rotates', () => {
		const initialRotation = Matrix3.fromRotationZ(0.2);
		const laterRotation = Matrix3.fromRotationZ(0.8);
		vi.spyOn(Transforms, 'computeIcrfToFixedMatrix')
			.mockReturnValueOnce(initialRotation)
			.mockReturnValueOnce(laterRotation);
		const initialPose = Matrix4.fromTranslation(new Cartesian3(10_000_000, 0, 0));
		const laterCenter = new Cartesian3(11_000_000, 1_000_000, 0);
		const laterPose = Matrix4.fromRotationTranslation(Matrix3.fromRotationX(1), laterCenter);
		const offset = new Cartesian3(0, -5_000_000, 2_000_000);
		const first = getMoonCameraFrame(time, initialPose)!;
		const later = getMoonCameraFrame(time, laterPose)!;

		function inertialOffset(frame: Matrix4, rotation: Matrix3) {
			const fixedOffset = Matrix4.multiplyByPointAsVector(frame, offset, new Cartesian3());
			return Matrix3.multiplyByVector(
				Matrix3.transpose(rotation, new Matrix3()),
				fixedOffset,
				new Cartesian3()
			);
		}

		expect(
			Cartesian3.equalsEpsilon(
				inertialOffset(first, initialRotation),
				inertialOffset(later, laterRotation),
				1e-12,
				1e-8
			)
		).toBe(true);
		expect(Matrix4.getTranslation(later, new Cartesian3())).toEqual(laterCenter);
	});

	it('waits for inertial transform data instead of using a rotating fallback', () => {
		vi.spyOn(Transforms, 'computeIcrfToFixedMatrix').mockReturnValue(undefined);
		expect(getMoonCameraFrame(time, Matrix4.IDENTITY)).toBeUndefined();
	});

	it('arrives on the approach side at a level view instead of crossing the Moon', () => {
		const frame = Matrix4.fromRotationTranslation(
			Matrix3.fromRotationZ(0.7),
			new Cartesian3(10_000_000, 2_000_000, 0)
		);
		const start = new Cartesian3(15_000_000, 10_000_000, 4_000_000);
		const worldStart = Matrix4.multiplyByPoint(frame, start, new Cartesian3());
		const offset = getMoonApproachOffset(frame, worldStart, 5_000_000);

		expect(offset.z).toBe(0);
		expect(Cartesian3.magnitude(offset)).toBeCloseTo(5_000_000);
		expect(Cartesian3.dot(offset, start)).toBeGreaterThan(0);
		for (let step = 0; step <= 100; step++) {
			const position = Cartesian3.lerp(start, offset, step / 100, new Cartesian3());
			expect(Cartesian3.magnitude(position)).toBeGreaterThanOrEqual(5_000_000 - 1e-8);
		}
	});

	it('provides a stable level approach when the starting camera is directly above a pole', () => {
		const offset = getMoonApproachOffset(
			Matrix4.IDENTITY,
			new Cartesian3(0, 0, 20_000_000),
			5_000_000
		);
		expect(offset).toEqual(new Cartesian3(0, -5_000_000, 0));
	});
});
