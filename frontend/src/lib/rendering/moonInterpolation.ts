import { Cartesian3, JulianDate, Matrix3, Matrix4, Quaternion, Transforms } from "cesium";

export default function getMoonPose(time: JulianDate, samples: { time: JulianDate; position: Cartesian3; rotation: Quaternion }[]): Matrix4 | undefined {
    const first = samples[0]
    const last = samples[samples.length - 1]

    if (JulianDate.lessThan(time, first.time) || JulianDate.greaterThan(time, last.time)) {
        return undefined;
    }

    const upper = samples.findIndex( sample => JulianDate.greaterThan(sample.time, time) );
    const index = upper === -1 ? samples.length - 2 : upper - 1;
    const a = samples[index];
    const b = samples[index + 1];

    const fraction = JulianDate.secondsDifference(time, a.time) / JulianDate.secondsDifference(b.time, a.time);

    const position = Cartesian3.lerp(a.position, b.position, fraction, new Cartesian3());
    const rotation = Quaternion.slerp(a.rotation, b.rotation, fraction, new Quaternion());

    const moonToJ2000 = Matrix3.fromQuaternion(rotation);

    const inertialToFixed = Transforms.computeIcrfToFixedMatrix(time)
    if (!inertialToFixed) {
        return undefined;
    }

    const positionFixed = Matrix3.multiplyByVector(inertialToFixed, position, new Cartesian3());

    const rotationFixed = Matrix3.multiply(inertialToFixed, moonToJ2000, new Matrix3());

    console.log(Cartesian3.magnitude(samples[0].position) / 1000)

    return Matrix4.fromRotationTranslation(rotationFixed, positionFixed);
}