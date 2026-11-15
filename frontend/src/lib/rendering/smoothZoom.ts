import { CameraEventType, Cartesian3, type Scene } from 'cesium';

export function createSmoothZoom(
	scene: Scene,
	getBodyRadius: () => number,
	now = () => performance.now()
) {
	const controls = scene.screenSpaceCameraController;
	const previousEvents = controls.zoomEventTypes;
	const events = Array.isArray(previousEvents) ? previousEvents : [previousEvents];
	controls.zoomEventTypes = events.filter(
		(event) => (typeof event === 'object' ? event.eventType : event) !== CameraEventType.WHEEL
	);
	let targetAltitude: number | undefined;
	let wheelDirection = 0;
	let lastUpdate = now();

	function cancel() {
		targetAltitude = undefined;
		wheelDirection = 0;
	}

	function onWheel(event: WheelEvent) {
		if (!controls.enableInputs || !controls.enableZoom) return;
		event.preventDefault();
		const radius = getBodyRadius();
		const range = Cartesian3.magnitude(scene.camera.position);
		const minimum = Math.max(1, controls.minimumZoomDistance);
		const direction = Math.sign(event.deltaY);
		if (direction === 0) return;
		if (direction !== wheelDirection) targetAltitude = undefined;
		wheelDirection = direction;
		if (targetAltitude === undefined) lastUpdate = now();
		const altitude = Math.max(minimum, targetAltitude ?? range - radius);
		const pixels =
			event.deltaY *
			(event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? scene.canvas.clientHeight : 1);
		targetAltitude = Math.max(
			minimum,
			Math.min(
				controls.maximumZoomDistance - radius,
				altitude * Math.exp(Math.max(-1000, Math.min(1000, pixels)) * 0.0015)
			)
		);
		scene.requestRender();
	}

	const removeUpdate = scene.postUpdate.addEventListener(() => {
		const time = now();
		const seconds = Math.max(0, (time - lastUpdate) / 1000);
		lastUpdate = time;
		if (targetAltitude === undefined) return;
		if (!controls.enableInputs || !controls.enableZoom) {
			cancel();
			return;
		}

		const camera = scene.camera;
		const radius = getBodyRadius();
		const range = Cartesian3.magnitude(camera.position);
		if (range === 0) {
			cancel();
			return;
		}
		const targetRange = radius + targetAltitude;
		const nextRange = range + (targetRange - range) * (1 - Math.exp(-seconds / 0.1));
		Cartesian3.multiplyByScalar(camera.position, nextRange / range, camera.position);
		if (Math.abs(nextRange - targetRange) < 0.001) cancel();
		scene.requestRender();
	});

	scene.canvas.addEventListener('wheel', onWheel, { passive: false });
	scene.canvas.addEventListener('pointerdown', cancel);

	return {
		cancel,
		destroy() {
			removeUpdate();
			scene.canvas.removeEventListener('wheel', onWheel);
			scene.canvas.removeEventListener('pointerdown', cancel);
			controls.zoomEventTypes = previousEvents;
		}
	};
}
