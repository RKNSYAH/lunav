import { BillboardCollection, Cartesian3, JulianDate, Viewer } from 'cesium';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createLaunchSiteMarkers } from './launchSiteMarkers';

const cleanups: (() => void)[] = [];

function fixture() {
	const container = document.createElement('div');
	container.style.width = '640px';
	container.style.height = '480px';
	document.body.append(container);
	const viewer = new Viewer(container, {
		baseLayer: false,
		baseLayerPicker: false,
		animation: false,
		timeline: false,
		geocoder: false,
		infoBox: false,
		useDefaultRenderLoop: false
	});
	viewer.camera.setView({
		destination: new Cartesian3(20_000_000, 0, 0),
		orientation: { direction: new Cartesian3(-1, 0, 0), up: Cartesian3.UNIT_Z }
	});
	const onFeaturesChanged = vi.fn();
	const markers = createLaunchSiteMarkers(viewer, onFeaturesChanged);
	const collection = viewer.scene.primitives.get(0) as BillboardCollection;
	markers.setSites({ near: { latitude: 0, longitude: 0, name: 'Near side' } });
	const update = () => viewer.scene.preRender.raiseEvent(viewer.scene, JulianDate.now());
	cleanups.push(() => {
		markers.destroy();
		viewer.destroy();
		container.remove();
	});
	return { viewer, markers, collection, update };
}

afterEach(() => {
	for (const cleanup of cleanups.splice(0)) cleanup();
});

describe('Launch-site marker visibility during Moon orbit', () => {
	it('applies the same 50,000 km camera-distance cutoff to points and selected frames', () => {
		const { collection } = fixture();
		for (let index = 0; index < collection.length; index++) {
			const condition = collection.get(index).distanceDisplayCondition;
			expect(condition?.near).toBe(0);
			expect(condition?.far).toBe(50_000_000);
		}
	});

	it('hides points and selected frames and restores them on return to Earth', () => {
		const { viewer, markers, collection, update } = fixture();
		markers.setSelected(viewer.entities.getById('near'));
		expect(collection.get(0).show).toBe(true);
		expect(collection.get(1).show).toBe(true);

		markers.setVisible(false);
		update();
		expect(collection.get(0).show).toBe(false);
		expect(collection.get(1).show).toBe(false);

		markers.setVisible(true);
		expect(collection.get(0).show).toBe(true);
		expect(collection.get(1).show).toBe(true);
	});

	it('keeps refreshed sites and selection changes hidden until visibility is restored', () => {
		const { viewer, markers, collection, update } = fixture();
		markers.setVisible(false);
		markers.setSites({
			near: { latitude: 0, longitude: 0, name: 'Updated site' },
			new: { latitude: 1, longitude: 0, name: 'New site' }
		});
		markers.setSelected(viewer.entities.getById('new'));
		update();
		for (let index = 0; index < collection.length; index++) {
			expect(collection.get(index).show).toBe(false);
		}

		markers.setVisible(true);
		expect(collection.get(0).show).toBe(true);
		expect(collection.get(1).show).toBe(false);
		expect(collection.get(2).show).toBe(true);
		expect(collection.get(3).show).toBe(true);
	});

	it('still hides Earth’s far-side points after returning from Moon orbit', () => {
		const { markers, collection, update } = fixture();
		markers.setVisible(false);
		markers.setSites({
			near: { latitude: 0, longitude: 0, name: 'Near side' },
			far: { latitude: 0, longitude: 180, name: 'Far side' }
		});
		markers.setVisible(true);
		update();
		expect(collection.get(0).show).toBe(true);
		expect(collection.get(2).show).toBe(false);
	});
});
