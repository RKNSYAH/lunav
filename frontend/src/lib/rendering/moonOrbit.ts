import { Cartesian3, Matrix4, type Scene } from 'cesium';

export function createMoonOrbit(scene: Scene) {
	const camera = scene.camera;
	const controls = scene.screenSpaceCameraController;
	const position = new Cartesian3();
	const direction = new Cartesian3();
	const up = new Cartesian3();
	const right = new Cartesian3();
	let active = false;
	let previousCollisionDetection = controls.enableCollisionDetection;
	let previousConstrainedAxis = camera.constrainedAxis;

	return {
		start(frame: Matrix4) {
			if (!active) {
				previousCollisionDetection = controls.enableCollisionDetection;
				previousConstrainedAxis = camera.constrainedAxis;
				active = true;
			}
			// Earth's terrain correction otherwise displaces and re-aims the lunar camera.
			controls.enableCollisionDetection = false;
			camera.lookAtTransform(frame);
			camera.constrainedAxis = Cartesian3.UNIT_Z;
		},
		update(frame: Matrix4) {
			if (!active) return;
			Cartesian3.clone(camera.position, position);
			Cartesian3.clone(camera.direction, direction);
			Cartesian3.clone(camera.up, up);
			Cartesian3.clone(camera.right, right);
			camera.lookAtTransform(frame);
			Cartesian3.clone(position, camera.position);
			Cartesian3.clone(direction, camera.direction);
			Cartesian3.clone(up, camera.up);
			Cartesian3.clone(right, camera.right);
		},
		stop() {
			if (!active) return;
			active = false;
			camera.lookAtTransform(Matrix4.IDENTITY);
			camera.constrainedAxis = previousConstrainedAxis;
			controls.enableCollisionDetection = previousCollisionDetection;
		}
	};
}
