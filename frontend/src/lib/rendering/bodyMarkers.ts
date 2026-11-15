import {
	BillboardCollection,
	BoundingSphere,
	Cartesian2,
	Cartesian3,
	Color,
	EllipsoidalOccluder,
	HorizontalOrigin,
	LabelCollection,
	LabelStyle,
	ScreenSpaceEventHandler,
	ScreenSpaceEventType,
	type Cesium3DTileset,
	type Scene
} from 'cesium';

export type BodyName = 'earth' | 'moon';

// Distances use scene metres, matching the rendered bodies and camera.
const HIDE_BELOW_SURFACE_DISTANCE = 50_000_000;
const RING_IMAGE_FRACTION = 0.75;
const NORMAL_COLOR = Color.fromCssColorString('#e3e3e3');
const HOVER_COLOR = Color.fromCssColorString('#f2f2f2');

function ringImage(hovered: boolean) {
	const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 256 256">
		<g fill="none" stroke="white">
			<circle cx="128" cy="128" r="96" stroke-width="16" opacity="${hovered ? 0.04 : 0.01}"/>
			<circle cx="128" cy="128" r="96" stroke-width="8" opacity="${hovered ? 0.08 : 0.02}"/>
			<circle cx="128" cy="128" r="96" stroke-width="4" opacity="${hovered ? 0.16 : 0.04}"/>
			<circle cx="128" cy="128" r="96" stroke-width="3" opacity="${hovered ? 1 : 0.75}"/>
		</g>
	</svg>`;
	return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

const NORMAL_RING = ringImage(false);
const HOVER_RING = ringImage(true);

export function createBodyMarkers(scene: Scene) {
	const billboards = scene.primitives.add(new BillboardCollection({ scene }));
	const labels = scene.primitives.add(new LabelCollection({ scene }));
	const occluder = new EllipsoidalOccluder(scene.ellipsoid, scene.camera.positionWC);
	const centerSphere = new BoundingSphere();
	const toBody = new Cartesian3();
	const previousCursor = scene.canvas.style.cursor;
	const handler = new ScreenSpaceEventHandler(scene.canvas);
	const primaryFont =
		getComputedStyle(scene.canvas).getPropertyValue('--font-primary').trim() || 'sans-serif';
	const labelFont = `14px ${primaryFont}`;
	let fontReady = document.fonts.check(labelFont, 'Earth Moon');
	let destroyed = false;
	let orbitedBody: BodyName | undefined;
	let moonTileset: Cesium3DTileset | undefined;

	function addMarker(body: BodyName, text: string, radius: number) {
		const id = { body };
		return {
			body,
			text,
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
			label: labels.add({
				id,
				position: Cartesian3.ZERO,
				show: false,
				// Avoid caching fallback glyphs before the primary web font has loaded.
				text: fontReady ? text : '',
				font: labelFont,
				style: LabelStyle.FILL_AND_OUTLINE,
				fillColor: NORMAL_COLOR,
				outlineColor: Color.BLACK,
				outlineWidth: 2,
				horizontalOrigin: HorizontalOrigin.LEFT,
				disableDepthTestDistance: Number.POSITIVE_INFINITY
			})
		};
	}

	const earth = addMarker('earth', 'Earth', scene.ellipsoid.maximumRadius);
	const moon = addMarker('moon', 'Moon', 0);
	const markers = [earth, moon];
	let hovered: BodyName | undefined;

	if (!fontReady) {
		const showLabels = () => {
			if (destroyed) return;
			fontReady = true;
			for (const marker of markers) marker.label.text = marker.text;
			scene.requestRender();
		};
		void document.fonts.load(labelFont, 'Earth Moon').then(showLabels, showLabels);
	}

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
			marker.label.fillColor = active ? HOVER_COLOR : NORMAL_COLOR;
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
			marker.label.show = visible && fontReady;
			if (!visible) {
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
			marker.label.position = marker.position;
			marker.label.pixelOffset = new Cartesian2(diameter / 2 + 8, 0);
		}
	}

	const removePreRender = scene.preRender.addEventListener(updateVisibility);

	return {
		features: markers.map((marker) => marker.billboard),
		getPickedBody,
		setMoonTileset(tileset: Cesium3DTileset) {
			moonTileset = tileset;
		},
		setOrbitedBody(body: BodyName | undefined) {
			orbitedBody = body;
			updateVisibility();
			scene.requestRender();
		},
		setMoon(position: Cartesian3 | undefined, radius: number) {
			moon.available = position !== undefined;
			moon.radius = radius;
			if (position) Cartesian3.clone(position, moon.position);
		},
		destroy() {
			destroyed = true;
			removePreRender();
			handler.destroy();
			scene.canvas.removeEventListener('mouseleave', clearHover);
			scene.canvas.style.cursor = previousCursor;
			if (!scene.isDestroyed()) {
				scene.primitives.remove(billboards);
				scene.primitives.remove(labels);
			}
		}
	};
}
