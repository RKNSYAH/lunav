import {
	Cartesian3,
	Credit,
	EllipsoidGeometry,
	GeometryInstance,
	JulianDate,
	Material,
	MaterialAppearance,
	Primitive,
	Resource,
	type Scene
} from 'cesium';

const CLOUD_IMAGE = 'https://clouds.matteason.co.uk/images/4096x2048/clouds-alpha.png';
// One eastward revolution relative to the surface every five simulation days.
const DRIFT_PERIOD_SECONDS = 5 * 24 * 60 * 60;

class CloudPrimitive extends Primitive {
	override update(frameState?: { passes: { render: boolean } }) {
		// allowPicking:false alone still occludes picks with a depth-only draw.
		if (frameState?.passes.render) {
			// Cesium passes frameState at runtime but omits it from Primitive's TS signature.
			Reflect.apply(Primitive.prototype.update, this, [frameState]);
		}
	}
}

export function createCloudLayer(scene: Scene, startTime: JulianDate) {
	const epoch = JulianDate.clone(startTime);
	// Never show Cesium's default white texture over Earth while an image loads.
	const emptyImage = document.createElement('canvas');
	emptyImage.width = emptyImage.height = 1;
	const material = new Material({
		fabric: {
			uniforms: { image: emptyImage, offset: 0, opacity: 0.9 },
			source: `
				czm_material czm_getMaterial(czm_materialInput materialInput) {
					czm_material material = czm_getDefaultMaterial(materialInput);
					vec2 uv = vec2(fract(materialInput.st.s - offset), materialInput.st.t);
					vec4 cloud = texture(image, uv);
					float sunlight = max(dot(normalize(materialInput.normalEC), czm_sunDirectionEC), 0.0);
					material.diffuse = cloud.rgb * (0.02 + 0.98 * sunlight);
					material.alpha = cloud.a * opacity;
					return material;
				}
			`
		},
		translucent: true
	});
	const radii = scene.ellipsoid.radii;
	const layer = scene.primitives.add(
		new CloudPrimitive({
			geometryInstances: new GeometryInstance({
				geometry: new EllipsoidGeometry({
					radii: new Cartesian3(radii.x + 12_000, radii.y + 12_000, radii.z + 12_000),
					stackPartitions: 128,
					slicePartitions: 256,
					vertexFormat: MaterialAppearance.MaterialSupport.TEXTURED.vertexFormat
				})
			}),
			appearance: new MaterialAppearance({
				material,
				flat: true, // Lighting is handled once, in the cloud shader.
				closed: true,
				translucent: true
			}),
			allowPicking: false,
			show: false,
			asynchronous: false
		})
	);
	const removeUpdate = scene.preUpdate.addEventListener((_scene, time) => {
		const turns = JulianDate.secondsDifference(time, epoch) / DRIFT_PERIOD_SECONDS;
		material.uniforms.offset = ((turns % 1) + 1) % 1;
	});
	let destroyed = false;
	let loading = false;

	async function refresh() {
		if (destroyed || loading) return;
		loading = true;
		try {
			const image = await Resource.fetchImage({
				url: CLOUD_IMAGE,
				queryParameters: { t: Date.now() }
			});
			if (destroyed || !image) return;
			// Keep the last good image and its opacity until the new image is ready.
			material.uniforms.image = image;
			layer.show = true;
			scene.requestRender();
		} catch (error) {
			if (!destroyed) console.warn('Unable to refresh clouds; keeping the last image.', error);
		} finally {
			loading = false;
		}
	}

	void refresh();
	const refreshInterval = window.setInterval(() => void refresh(), 3 * 60 * 60 * 1000);

	return {
		credit: new Credit('Contains modified EUMETSAT data', true),
		refresh,
		destroy() {
			if (destroyed) return;
			destroyed = true;
			removeUpdate();
			window.clearInterval(refreshInterval);
			if (!scene.isDestroyed()) scene.primitives.remove(layer);
			material.destroy();
		}
	};
}
