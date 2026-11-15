import { Cartesian3, Matrix3, Matrix4, Quaternion, type Scene } from 'cesium';

interface FlightPose {
	position: Cartesian3;
	direction: Cartesian3;
	up: Cartesian3;
}

interface FlightOptions extends FlightPose {
	frame?: () => Matrix4 | undefined;
	target?: () => Cartesian3 | undefined;
	complete?: () => void;
	cancel?: () => void;
}

function ease(t: number) {
	return t * t * t * (t * (t * 6 - 15) + 10);
}

export function sampleCameraFlight(
	from: FlightPose,
	to: FlightPose,
	elapsed: number,
	target?: Cartesian3
): FlightPose {
	const travel = Math.max(0, Math.min(1, elapsed / 2600));
	const turn = Math.max(0, Math.min(1, elapsed / 600));
	const position = Cartesian3.lerp(from.position, to.position, ease(travel), new Cartesian3());
	if (turn === 0) {
		return {
			position,
			direction: Cartesian3.clone(from.direction),
			up: Cartesian3.clone(from.up)
		};
	}

	const desiredDirection = Cartesian3.normalize(
		target && Cartesian3.distanceSquared(position, target) > 1e-12
			? Cartesian3.subtract(target, position, new Cartesian3())
			: to.direction,
		new Cartesian3()
	);
	const axis = Cartesian3.cross(from.direction, desiredDirection, new Cartesian3());
	const sine = Cartesian3.magnitude(axis);
	const cosine = Math.max(-1, Math.min(1, Cartesian3.dot(from.direction, desiredDirection)));
	if (sine < 1e-12) {
		// An exactly opposite target should turn horizontally, not choose an arbitrary pole.
		Cartesian3.clone(from.up, axis);
	} else {
		Cartesian3.divideByScalar(axis, sine, axis);
	}
	const aimRotation = Matrix3.fromQuaternion(
		Quaternion.fromAxisAngle(axis, Math.atan2(sine, cosine) * ease(turn))
	);
	const direction = Matrix3.multiplyByVector(aimRotation, from.direction, new Cartesian3());
	const transportedUp = Matrix3.multiplyByVector(aimRotation, from.up, new Cartesian3());

	const right = Cartesian3.cross(direction, to.up, new Cartesian3());
	if (Cartesian3.magnitudeSquared(right) < 1e-12) {
		Cartesian3.cross(direction, transportedUp, right);
	}
	Cartesian3.normalize(right, right);
	const levelUp = Cartesian3.cross(right, direction, new Cartesian3());
	const rollSine = Cartesian3.dot(
		direction,
		Cartesian3.cross(transportedUp, levelUp, new Cartesian3())
	);
	const rollCosine = Math.max(-1, Math.min(1, Cartesian3.dot(transportedUp, levelUp)));
	const roll = Math.atan2(Math.abs(rollSine) < 1e-12 ? 0 : rollSine, rollCosine);
	// Level around the sightline separately: roll must never deflect the aim.
	const levelRotation = Matrix3.fromQuaternion(
		Quaternion.fromAxisAngle(direction, roll * ease(travel))
	);
	const up = Matrix3.multiplyByVector(levelRotation, transportedUp, new Cartesian3());
	return { position, direction, up };
}

export function createCameraFlight(
	scene: Scene,
	onActiveChanged: (active: boolean) => void,
	now = () => performance.now()
) {
	let flight:
		| {
				from: FlightPose;
				to: FlightOptions;
				start: number;
				enableInputs: boolean;
				enableCollisionDetection: boolean;
		  }
		| undefined;
	const controls = scene.screenSpaceCameraController;

	function finish(cancelled: boolean) {
		if (!flight) return;
		const previous = flight;
		flight = undefined;
		controls.enableInputs = previous.enableInputs;
		controls.enableCollisionDetection = previous.enableCollisionDetection;
		onActiveChanged(false);
		if (cancelled) previous.to.cancel?.();
		else previous.to.complete?.();
	}

	const removeUpdate = scene.postUpdate.addEventListener(() => {
		if (!flight) return;
		const elapsed = now() - flight.start;
		const pose = sampleCameraFlight(flight.from, flight.to, elapsed, flight.to.target?.());
		const frame = flight.to.frame?.();
		if (flight.to.frame && !frame) {
			finish(true);
			return;
		}
		if (frame) {
			Matrix4.multiplyByPoint(frame, pose.position, pose.position);
			Matrix4.multiplyByPointAsVector(frame, pose.direction, pose.direction);
			Matrix4.multiplyByPointAsVector(frame, pose.up, pose.up);
		}
		// setView converts through Earth-local heading/pitch/roll and snaps near nadir.
		// The flight already owns an identity-frame Cartesian pose; apply it directly.
		const camera = scene.camera;
		Cartesian3.clone(pose.position, camera.position);
		Cartesian3.normalize(pose.direction, camera.direction);
		Cartesian3.cross(camera.direction, pose.up, camera.right);
		Cartesian3.normalize(camera.right, camera.right);
		Cartesian3.cross(camera.right, camera.direction, camera.up);
		scene.requestRender();
		if (elapsed >= 2600) finish(false);
	});

	return {
		flyTo(to: FlightOptions) {
			finish(true);
			scene.camera.cancelFlight();
			const camera = scene.camera;
			const from = {
				position: Cartesian3.clone(camera.positionWC),
				direction: Cartesian3.clone(camera.directionWC),
				up: Cartesian3.clone(camera.upWC)
			};
			const frame = to.frame?.();
			if (to.frame && !frame) {
				to.cancel?.();
				return;
			}
			if (frame) {
				const inverse = Matrix4.inverseTransformation(frame, new Matrix4());
				Matrix4.multiplyByPoint(inverse, from.position, from.position);
				Matrix4.multiplyByPointAsVector(inverse, from.direction, from.direction);
				Matrix4.multiplyByPointAsVector(inverse, from.up, from.up);
			}
			camera.lookAtTransform(Matrix4.IDENTITY);
			flight = {
				from,
				to: {
					...to,
					position: Cartesian3.clone(to.position),
					direction: Cartesian3.clone(to.direction),
					up: Cartesian3.clone(to.up)
				},
				start: now(),
				enableInputs: controls.enableInputs,
				enableCollisionDetection: controls.enableCollisionDetection
			};
			controls.enableInputs = false;
			controls.enableCollisionDetection = false;
			onActiveChanged(true);
			scene.requestRender();
		},
		cancel() {
			finish(true);
		},
		destroy() {
			finish(true);
			removeUpdate();
		}
	};
}
