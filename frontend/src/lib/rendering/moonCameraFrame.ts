import { Cartesian3, JulianDate, Matrix4, Transforms } from 'cesium';

export function getMoonCameraFrame(time: JulianDate, moonPose: Matrix4): Matrix4 | undefined {
	const inertialToFixed = Transforms.computeIcrfToFixedMatrix(time);
	if (!inertialToFixed) return undefined;

	// Follow the Moon's center without inheriting its body-fixed rotation.
	const center = Matrix4.getTranslation(moonPose, new Cartesian3());
	return Matrix4.fromRotationTranslation(inertialToFixed, center);
}

export function getMoonApproachOffset(frame: Matrix4, cameraPosition: Cartesian3, range: number) {
	const local = Matrix4.multiplyByPoint(
		Matrix4.inverseTransformation(frame, new Matrix4()),
		cameraPosition,
		new Cartesian3()
	);
	// Stay on the approach side and finish at an equatorial, level view.
	local.z = 0;
	if (Cartesian3.magnitudeSquared(local) < 1e-12) {
		return new Cartesian3(0, -range, 0);
	}
	return Cartesian3.multiplyByScalar(Cartesian3.normalize(local, local), range, local);
}
