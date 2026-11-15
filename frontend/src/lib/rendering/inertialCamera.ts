import { JulianDate, Matrix3, Matrix4, SceneMode, Transforms, type Scene } from 'cesium';

export function createInertialCamera(
	scene: Scene,
	applyToCustomFrame: () => boolean = () => false
) {
	const previousRotation = new Matrix3();
	const currentRotation = new Matrix3();
	const inversePreviousRotation = new Matrix3();
	const delta = new Matrix3();
	const frameRotation = new Matrix3();
	const inverseFrameRotation = new Matrix3();
	const deltaInFrame = new Matrix3();
	const previousTime = new JulianDate();
	let hasPreviousRotation = false;
	let wasCustomFrame = false;
	let suspended = false;

	let inertialEnabled = true;
	const disableBelow = 4_000_000
	const enableAbove = 4_200_000

	const removePostUpdate = scene.postUpdate.addEventListener((scene, time) => {
		const camera = scene.camera;
		if (suspended) {
			hasPreviousRotation = false;
			return;
		}
		const customFrame = !Matrix4.equals(camera.transform, Matrix4.IDENTITY);
		if (scene.mode !== SceneMode.SCENE3D || (customFrame && !applyToCustomFrame())) {
			hasPreviousRotation = false;
			wasCustomFrame = customFrame;
			return;
		}

		if (customFrame !== wasCustomFrame) {
			hasPreviousRotation = false;
			wasCustomFrame = customFrame;
		}

		if (!customFrame) {
			const height = camera.positionCartographic.height;
			if (inertialEnabled && height < disableBelow) {
				inertialEnabled = false;
			} else if (!inertialEnabled && height > enableAbove) {
				inertialEnabled = true;
			}
		}

		if (!inertialEnabled && !customFrame) {
			hasPreviousRotation = false;
			return;
		}

		if (hasPreviousRotation && JulianDate.equals(time, previousTime)) return;

		const rotation = Transforms.computeIcrfToCentralBodyFixedMatrix(time, currentRotation);
		if (!rotation) {
			hasPreviousRotation = false;
			return;
		}

		if (hasPreviousRotation) {
			// R(now) * inverse(R(previous)) moves the existing view with inertial space.
			Matrix3.transpose(previousRotation, inversePreviousRotation);
			Matrix3.multiply(rotation, inversePreviousRotation, delta);

			let cameraDelta = delta;
			if (customFrame) {
				Matrix4.getMatrix3(camera.transform, frameRotation);
				Matrix3.transpose(frameRotation, inverseFrameRotation);
				Matrix3.multiply(delta, frameRotation, deltaInFrame);
				Matrix3.multiply(inverseFrameRotation, deltaInFrame, deltaInFrame);
				cameraDelta = deltaInFrame;
			}
			Matrix3.multiplyByVector(cameraDelta, camera.position, camera.position);
			Matrix3.multiplyByVector(cameraDelta, camera.direction, camera.direction);
			Matrix3.multiplyByVector(cameraDelta, camera.up, camera.up);
			Matrix3.multiplyByVector(cameraDelta, camera.right, camera.right);
		}

		Matrix3.clone(rotation, previousRotation);
		JulianDate.clone(time, previousTime);
		hasPreviousRotation = true;
	});

	return {
		setSuspended(value: boolean) {
			suspended = value;
			hasPreviousRotation = false;
		},
		destroy: removePostUpdate
	};
}
