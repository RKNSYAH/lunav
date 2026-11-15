import {
	BillboardCollection,
	Cartesian3,
	Color,
	ConstantPositionProperty,
	DistanceDisplayCondition,
	EllipsoidalOccluder,
	HeightReference,
	SceneMode,
	type Billboard,
	type Entity,
	type Viewer
} from 'cesium';

export interface LaunchSite {
	latitude: number;
	longitude: number;
	name: string;
	altitude?: number;
}

export const DIAMOND_ICON = '/icons/square_24dp_E3E3E3_FILL1_wght400_GRAD0_opsz24.svg';
const NORMAL_DIAMOND_ICON = '/icons/square_24dp_E3E3E3_FILL0_wght400_GRAD0_opsz24.svg';
export const FRAME_ICON = '/icons/crop_free_24dp_E3E3E3_FILL0_wght400_GRAD0_opsz24.svg';

const NORMAL_COLOR = Color.WHITE;
export const SELECTED_COLOR = Color.fromCssColorString('#55efb2');
export const BRACKET_COLOR = Color.fromCssColorString('#adffe0');
const DISTANCE_DISPLAY_CONDITION = new DistanceDisplayCondition(0, 50_000_000);

export function createLaunchSiteMarkers(
	viewer: Viewer,
	onFeaturesChanged: (features: Billboard[]) => void
) {
	const collection = viewer.scene.primitives.add(new BillboardCollection({ scene: viewer.scene }));
	const markers = new Map<string, { entity: Entity; billboard: Billboard; frame: Billboard }>();
	const occluder = new EllipsoidalOccluder(viewer.scene.ellipsoid, viewer.scene.camera.positionWC);
	let selectedEntity = viewer.selectedEntity;
	let visible = true;

	function updateVisibility() {
		occluder.cameraPosition = viewer.scene.camera.positionWC;
		for (const { entity, billboard, frame } of markers.values()) {
			// Ignore local terrain depth without showing markers through Earth's far side.
			billboard.show =
				visible &&
				(viewer.scene.mode !== SceneMode.SCENE3D || occluder.isPointVisible(billboard.position));
			frame.show = billboard.show && entity === selectedEntity;
		}
	}

	const removePreRender = viewer.scene.preRender.addEventListener(updateVisibility);

	return {
		setVisible(show: boolean) {
			visible = show;
			updateVisibility();
			viewer.scene.requestRender();
		},
		setSites(sites: Record<string, LaunchSite>) {
			for (const [id, marker] of markers) {
				if (!Object.hasOwn(sites, id)) {
					collection.remove(marker.billboard);
					collection.remove(marker.frame);
					viewer.entities.remove(marker.entity);
					markers.delete(id);
				}
			}

			for (const [id, site] of Object.entries(sites)) {
				const position = Cartesian3.fromDegrees(site.longitude, site.latitude, 2);
				const existing = markers.get(id);
				if (existing) {
					existing.entity.name = site.name;
					existing.entity.position = new ConstantPositionProperty(position);
					existing.frame.position = position;
					existing.billboard.position = position;
					continue;
				}

				const entity = viewer.entities.add({ id, name: site.name, position });
				const billboard = collection.add({
					id: entity,
					position,
					image: viewer.selectedEntity === entity ? DIAMOND_ICON : NORMAL_DIAMOND_ICON,
					width: 14,
					height: 14,
					rotation: Math.PI / 4,
					color: viewer.selectedEntity === entity ? SELECTED_COLOR : NORMAL_COLOR,
					heightReference: HeightReference.RELATIVE_TO_TERRAIN,
					distanceDisplayCondition: DISTANCE_DISPLAY_CONDITION,
					disableDepthTestDistance: Number.POSITIVE_INFINITY
				});
				const frame = collection.add({
					id: entity,
					position,
					image: FRAME_ICON,
					width: 32,
					height: 32,
					color: BRACKET_COLOR,
					show: viewer.selectedEntity === entity,
					heightReference: HeightReference.RELATIVE_TO_TERRAIN,
					distanceDisplayCondition: DISTANCE_DISPLAY_CONDITION,
					disableDepthTestDistance: Number.POSITIVE_INFINITY
				});
				markers.set(id, { entity, billboard, frame });
			}

			updateVisibility();
			onFeaturesChanged(
				[...markers.values()].flatMap(({ billboard, frame }) => [billboard, frame])
			);
			viewer.scene.requestRender();
		},
		setSelected(selected: Entity | undefined) {
			selectedEntity = selected;
			for (const { entity, billboard, frame } of markers.values()) {
				const isSelected = selectedEntity === entity;
				billboard.image = isSelected ? DIAMOND_ICON : NORMAL_DIAMOND_ICON;
				billboard.color = isSelected ? SELECTED_COLOR : NORMAL_COLOR;
				frame.color = BRACKET_COLOR;
			}
			updateVisibility();
			viewer.scene.requestRender();
		},
		destroy() {
			removePreRender();
			onFeaturesChanged([]);
			if (!viewer.isDestroyed()) {
				for (const { entity } of markers.values()) {
					viewer.entities.remove(entity);
				}
				viewer.scene.primitives.remove(collection);
			}
			markers.clear();
		}
	};
}
