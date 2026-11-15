import {
	BillboardCollection,
	BoundingSphere,
	Cartesian2,
	Cartesian3,
	Color,
	EllipsoidalOccluder,
	ScreenSpaceEventHandler,
	ScreenSpaceEventType,
	type Billboard,
	type Cesium3DTileset,
	type Scene
} from 'cesium';
import './bodyMarkers.css';

export type BodyName = 'earth' | 'moon';

// Distances use scene metres, matching the rendered bodies and camera.
const HIDE_BELOW_SURFACE_DISTANCE = 50_000_000;
const RING_IMAGE_FRACTION = 0.75;
const NORMAL_COLOR = Color.fromCssColorString('#e3e3e3');
const HOVER_COLOR = Color.fromCssColorString('#f2f2f2');

function ringImage(hovered: boolean) {
	// A single stroke keeps the edge crisp; hover changes opacity, not its width.
	const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 256 256">
		<circle cx="128" cy="128" r="96" fill="none" stroke="white" stroke-width="3" opacity="${hovered ? 1 : 0.75}"/>
	</svg>`;
	return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

const NORMAL_RING = ringImage(false);
const HOVER_RING = ringImage(true);

export function createBodyMarkers(scene: Scene, onSelect?: (marker: Billboard) => void) {
	const billboards = scene.primitives.add(new BillboardCollection({ scene }));
	// Native text stays outside WebGL glyph textures and scene post-processing.
	const labels = document.createElement('div');
	labels.className = 'body-marker-labels';
	scene.canvas.parentElement!.append(labels);
	const labelEvents = new AbortController();
	const occluder = new EllipsoidalOccluder(scene.ellipsoid, scene.camera.positionWC);
	const centerSphere = new BoundingSphere();
	const toBody = new Cartesian3();
	const previousCursor = scene.canvas.style.cursor;
	const handler = new ScreenSpaceEventHandler(scene.canvas);
	const primaryFont =
		getComputedStyle(scene.canvas).getPropertyValue('--font-primary').trim() || 'sans-serif';
	labels.style.setProperty('--font-primary', primaryFont);
	let orbitedBody: BodyName | undefined;
	let moonTileset: Cesium3DTileset | undefined;

	function addMarker(body: BodyName, text: string, radius: number) {
		const id = { body };
		const label = document.createElement('button');
		label.type = 'button';
		label.className = 'body-marker-label';
		label.textContent = text;
		label.hidden = true;
		labels.append(label);
		const marker = {
			body,
			id,
			radius,
			available: body === 'earth',
			position: new Cartesian3(),
			billboard: billboards.add({
				id,
				position: Cartesian3.ZERO,
				show: false,
				image: NORMAL_RING,
				width: 48,
				height: 48,
				color: NORMAL_COLOR,
				disableDepthTestDistance: Number.POSITIVE_INFINITY
			}),
			label
		};
		const options = { signal: labelEvents.signal };
		label.addEventListener('pointerenter', () => setHovered(body), options);
		label.addEventListener('pointerleave', () => setHovered(undefined), options);
		label.addEventListener('focus', () => setHovered(body), options);
		label.addEventListener('blur', () => setHovered(undefined), options);
		label.addEventListener(
			'click',
			() => {
				if (marker.billboard.show && !label.hidden) onSelect?.(marker.billboard);
			},
			options
		);
		return marker;
	}

	const earth = addMarker('earth', 'Earth', scene.ellipsoid.maximumRadius);
	const moon = addMarker('moon', 'Moon', 0);
	const markers = [earth, moon];
	let hovered: BodyName | undefined;

	function getPickedBody(picked: unknown): BodyName | undefined {
		if (!picked || typeof picked !== 'object' || !('id' in picked)) return;
		return markers.find((marker) => marker.billboard.show && marker.id === picked.id)?.body;
	}

	function setHovered(body: BodyName | undefined) {
		if (hovered === body) return;
		hovered = body;
		scene.canvas.style.cursor = body ? 'pointer' : previousCursor;
		for (const marker of markers) {
			const active = marker.body === body;
			marker.billboard.image = active ? HOVER_RING : NORMAL_RING;
			marker.billboard.color = active ? HOVER_COLOR : NORMAL_COLOR;
			marker.label.classList.toggle('is-highlighted', active);
		}
		scene.requestRender();
	}

	handler.setInputAction((event: { endPosition: Cartesian2 }) => {
		const picked = scene.pick(event.endPosition);
		let body = getPickedBody(picked);
		if (
			!body &&
			moon.billboard.show &&
			moonTileset &&
			(picked?.primitive === moonTileset || picked?.tileset === moonTileset)
		) {
			body = 'moon';
		}
		// The globe is picked separately; don't highlight Earth through other objects.
		if (!body && earth.billboard.show && (!picked || picked.primitive === scene.globe)) {
			const ray = scene.camera.getPickRay(event.endPosition);
			if (ray && scene.globe?.show && scene.globe.pick(ray, scene)) body = 'earth';
		}
		setHovered(body);
	}, ScreenSpaceEventType.MOUSE_MOVE);

	const clearHover = () => setHovered(undefined);
	scene.canvas.addEventListener('mouseleave', clearHover);

	function updateVisibility() {
		const camera = scene.camera;
		occluder.cameraPosition = camera.positionWC;

		for (const marker of markers) {
			const distance = Cartesian3.distance(camera.positionWC, marker.position);
			Cartesian3.subtract(marker.position, camera.positionWC, toBody);
			const visible =
				marker.available &&
				marker.body !== orbitedBody &&
				distance - marker.radius >= HIDE_BELOW_SURFACE_DISTANCE &&
				Cartesian3.dot(toBody, camera.directionWC) > 0 &&
				(marker.body === 'earth' || occluder.isPointVisible(marker.position));
			marker.billboard.show = visible;
			marker.label.hidden = !visible;
			if (!visible) {
				if (document.activeElement === marker.label) scene.canvas.focus();
				if (hovered === marker.body) clearHover();
				continue;
			}

			// Use a zero-radius sphere to measure pixel size at the body's centre.
			Cartesian3.clone(marker.position, centerSphere.center);
			const metresPerPixel = camera.getPixelSize(
				centerSphere,
				scene.drawingBufferWidth,
				scene.drawingBufferHeight
			);
			const angularCorrection = distance / Math.sqrt(distance ** 2 - marker.radius ** 2);
			const diameter = Math.max(36, (2 * marker.radius * angularCorrection) / metresPerPixel + 12);
			marker.billboard.position = marker.position;
			marker.billboard.width = diameter / RING_IMAGE_FRACTION;
			marker.billboard.height = diameter / RING_IMAGE_FRACTION;
		}
	}

	function updateLabels() {
		const density = window.devicePixelRatio || 1;
		const snap = (value: number) => Math.round(value * density) / density;
		for (const marker of markers) {
			if (!marker.billboard.show) continue;
			const point = scene.cartesianToCanvasCoordinates(marker.position);
			if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.y)) {
				marker.label.hidden = true;
				continue;
			}
			const radius = (marker.billboard.width! * RING_IMAGE_FRACTION) / 2;
			// Use CSS coordinates and device-pixel-aligned positions, without transforms.
			marker.label.style.left = `${snap(point.x + radius + 8)}px`;
			marker.label.style.top = `${snap(point.y - 12)}px`;
			marker.label.hidden = false;
		}
	}

	const removePreRender = scene.preRender.addEventListener(updateVisibility);
	const removePostRender = scene.postRender.addEventListener(updateLabels);

	return {
		features: markers.map((marker) => marker.billboard),
		getPickedBody,
		setMoonTileset(tileset: Cesium3DTileset) {
			moonTileset = tileset;
		},
		setOrbitedBody(body: BodyName | undefined) {
			orbitedBody = body;
			updateVisibility();
			updateLabels();
			scene.requestRender();
		},
		setMoon(position: Cartesian3 | undefined, radius: number) {
			moon.available = position !== undefined;
			moon.radius = radius;
			if (position) Cartesian3.clone(position, moon.position);
		},
		destroy() {
			removePreRender();
			removePostRender();
			labelEvents.abort();
			labels.remove();
			handler.destroy();
			scene.canvas.removeEventListener('mouseleave', clearHover);
			scene.canvas.style.cursor = previousCursor;
			if (!scene.isDestroyed()) {
				scene.primitives.remove(billboards);
			}
		}
	};
}
