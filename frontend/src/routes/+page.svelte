<script lang="ts">
	import { onMount } from 'svelte';
	import {
		Ion,
		Viewer,
		Cartesian3,
		SunLight,
		Entity,
		Sun,
		Cesium3DTileset,
		IonImageryProvider,
		ImageryLayer,
		JulianDate,
		ClockRange,
		EllipsoidalOccluder,
		Quaternion,
		Matrix3,
		Transforms,
		TimeInterval,
		SampledPositionProperty,
		ReferenceFrame,
		TimeIntervalCollection,
		Matrix4,
		ScreenSpaceEventType,
		Cartesian2,
		CustomShader,
		LightingModel,
		UniformType
	} from 'cesium';
	import 'cesium/Build/Cesium/Widgets/widgets.css';
	import TimelinePanel from '../lib/components/TimelinePanel.svelte';
	import { createSelectiveBloom } from '../lib/rendering/selectiveBloom';
	import { createLaunchSiteMarkers, type LaunchSite } from '../lib/rendering/launchSiteMarkers';
	import { createInertialCamera } from '../lib/rendering/inertialCamera';
	import { createFadingTrailMaterial } from '../lib/rendering/fadingTrailMaterial';
	import getMoonPose from '#lib/rendering/moonInterpolation.ts';
	import { getMoonApproachOffset, getMoonCameraFrame } from '../lib/rendering/moonCameraFrame';
	import { createCameraFlight } from '../lib/rendering/cameraFlight';
	import { createSmoothZoom } from '../lib/rendering/smoothZoom';
	import { createMoonOrbit } from '../lib/rendering/moonOrbit';
	import { createBodyMarkers } from '../lib/rendering/bodyMarkers';

	interface MoonStates {
		time: string;
		position: number[];
		orientation: number[][];
	}

	let viewer = $state.raw<Viewer | undefined>(undefined);
	let entity = $state.raw<Entity | undefined>(undefined);
	let launchSiteMarkers = $state.raw<ReturnType<typeof createLaunchSiteMarkers> | undefined>(
		undefined
	);
	const API_URL = import.meta.env.VITE_API_URL;
	let launchSites = $state.raw<Record<string, LaunchSite>>({});
	let selectedSite = $derived(entity ? launchSites[entity.id] : undefined);
	let siteLabel = $state<{ x: number; y: number } | null>(null);
	let moonPositions = $state.raw<MoonStates[]>([]);

	function closeSitePopup() {
		if (viewer) viewer.selectedEntity = undefined;
	}

	async function getLaunchSites() {
		try {
			const response = await fetch(API_URL + '/launch_sites');
			if (!response.ok) {
				throw new Error(`HTTP error! status: ${response.status}`);
			}
			launchSites = await response.json();
		} catch (error) {
			console.error('Error fetching launch sites:', error);
		}
	}

	async function getMoonPositions() {
		try {
			const response = await fetch(API_URL + '/moon_positions');
			if (!response.ok) {
				throw new Error(`HTTP error! status: ${response.status}`);
			}
			const data: {
				positions: [string, number[]][];
				orientation: [string, number[][]][];
			} = await response.json();

			moonPositions = data.positions.map(([time, position], index) => ({
				time,
				position,
				orientation: data.orientation[index][1]
			}));
			console.log('Moon positions fetched:', moonPositions);
		} catch (error) {
			console.error('Error fetching moon positions:', error);
		}
	}

	onMount(() => {
		getLaunchSites();

		Ion.defaultAccessToken = import.meta.env.VITE_CESIUM_ACCESS_TOKEN;
		viewer = new Viewer('cesiumContainer', {
			baseLayer: ImageryLayer.fromProviderAsync(IonImageryProvider.fromAssetId(3830182)),
			baseLayerPicker: false,
			infoBox: false,
			geocoder: false,
			homeButton: false,
			navigationHelpButton: false,
			sceneModePicker: false,
			timeline: false,
			navigationInstructionsInitiallyVisible: false,
			selectionIndicator: false,
			animation: false,
			fullscreenButton: false,
			creditContainer: 'credit'
		});
		if (!viewer) {
			console.error('Failed to initialize Cesium Viewer');
			return;
		}

		const activeViewer = viewer;
		const scene = activeViewer.scene;
		const globe = scene.globe;
		const inertialCamera = createInertialCamera(scene);
		const moonOrbit = createMoonOrbit(scene);
		const bodyMarkers = createBodyMarkers(scene);
		bodyMarkers.setOrbitedBody('earth');
		const earthDestination = Cartesian3.clone(scene.camera.positionWC);
		const earthDirection = Cartesian3.clone(scene.camera.directionWC);
		const earthUp = Cartesian3.clone(scene.camera.upWC);
		let disposed = false;
		let moonOrbitActive = false;
		let flyingToMoon = false;
		let moonRadius = 0;
		let removeMoonUpdate: (() => void) | undefined;
		let selectPickedMoon: ((picked: ReturnType<typeof scene.pick>) => boolean) | undefined;
		const smoothZoom = createSmoothZoom(scene, () => {
			if (moonOrbitActive) return moonRadius;
			const surface = globe.ellipsoid.scaleToGeocentricSurface(
				scene.camera.position,
				new Cartesian3()
			);
			return surface ? Cartesian3.magnitude(surface) : globe.ellipsoid.maximumRadius;
		});
		const cameraFlight = createCameraFlight(scene, (active) => {
			smoothZoom.cancel();
			inertialCamera.setSuspended(active);
		});

		const camera = scene.camera;
		const handler = activeViewer.screenSpaceEventHandler;
		const previousClick = handler.getInputAction(ScreenSpaceEventType.LEFT_CLICK);

		function stopMoonOrbit() {
			if (!moonOrbitActive) return;
			moonOrbitActive = false;
			moonOrbit.stop();
			bodyMarkers.setOrbitedBody('earth');
			launchSiteMarkers?.setVisible(true);
		}

		// Install navigation immediately so Earth works even if Moon data is unavailable.
		handler.setInputAction((event: { position: Cartesian2 }) => {
			const picked = scene.pick(event.position);
			const pickedBody = bodyMarkers.getPickedBody(picked);
			if (selectPickedMoon?.(picked)) return;

			const pickRay = camera.getPickRay(event.position);
			if (
				pickedBody === 'earth' ||
				((moonOrbitActive || flyingToMoon) && pickRay && scene.globe.pick(pickRay, scene))
			) {
				cameraFlight.cancel();
				stopMoonOrbit();
				activeViewer.trackedEntity = undefined;
				activeViewer.selectedEntity = undefined;
				cameraFlight.flyTo({
					position: earthDestination,
					direction: earthDirection,
					up: earthUp,
					target: () => Cartesian3.ZERO
				});
				if (pickedBody !== 'earth') previousClick?.(event as never);
				return;
			}

			if (flyingToMoon) cameraFlight.cancel();
			stopMoonOrbit();
			previousClick?.(event as never);
		}, ScreenSpaceEventType.LEFT_CLICK);

		const removeBodyClick = () => {
			if (previousClick) {
				handler.setInputAction(previousClick, ScreenSpaceEventType.LEFT_CLICK);
			} else {
				handler.removeInputAction(ScreenSpaceEventType.LEFT_CLICK);
			}
			stopMoonOrbit();
		};

		const occluder = new EllipsoidalOccluder(scene.ellipsoid, scene.camera.positionWC);

		const removeSiteLabel = scene.postRender.addEventListener(() => {
			if (!viewer || !entity || !launchSites[entity.id]) {
				siteLabel = null;
				return;
			}
			const position = entity.position?.getValue(viewer.clock.currentTime);
			occluder.cameraPosition = scene.camera.positionWC;

			if (!position || !occluder.isPointVisible(position)) {
				siteLabel = null;
				return;
			}

			const point = scene.cartesianToCanvasCoordinates(position);
			siteLabel = point ? { x: point.x, y: point.y } : null;
		});

		async function initializeMoon() {
			try {
				await getMoonPositions();

				if (disposed) return;
				if (moonPositions.length < 2) {
					throw new Error('At least two Moon samples are required');
				}

				const samples = moonPositions.map((sample) => ({
					// SPICE ISOC timestamps dont have timezone suffix.
					time: JulianDate.fromIso8601(`${sample.time}Z`),
					position: new Cartesian3(
						sample.position[0] * 1000,
						sample.position[1] * 1000,
						sample.position[2] * 1000
					),
					rotation: Quaternion.fromRotationMatrix(
						Matrix3.fromRowMajorArray(sample.orientation.flat())
					)
				}));
				const start = samples[0].time;
				const stop = samples[samples.length - 1].time;

				const orbitPosition = new SampledPositionProperty(ReferenceFrame.INERTIAL);
				for (const sample of samples) {
					orbitPosition.addSample(sample.time, sample.position);
				}

				activeViewer.entities.add({
					id: 'moonOrbit',
					position: orbitPosition,
					availability: new TimeIntervalCollection([new TimeInterval({ start, stop })]),
					path: {
						leadTime: 0,
						trailTime: 24 * 24 * 60 * 60, // 24 days in seconds
						resolution: 3600,
						width: 1,
						material: createFadingTrailMaterial()
					}
				});

				await Transforms.preloadIcrfFixed(new TimeInterval({ start, stop }));
				if (disposed) return;

				const tileset = await Cesium3DTileset.fromIonAssetId(2684829);
				if (disposed) {
					tileset.destroy();
					return;
				}

				const moonCenter = new Cartesian3();
				const moonLighting = new CustomShader({
					lightingModel: LightingModel.UNLIT,
					uniforms: {
						u_moonCenterWC: {
							type: UniformType.VEC3,
							value: moonCenter
						}
					},
					fragmentShaderText: `
                        void fragmentMain(FragmentInput fsInput, inout czm_modelMaterial material) {
                            vec3 position = fsInput.attributes.positionWC;
                            vec3 normal = normalize(position - u_moonCenterWC);
                            vec3 toSun = normalize(czm_sunDirectionWC);
                            vec3 toCamera = normalize(czm_viewerPositionWC - position);

                            float incidence = max(dot(normal, toSun), 0.0);
                            float emission = max(dot(normal, toCamera), 0.0);

                            float lommelSeeliger = 2.0 * incidence / max(incidence + emission, 0.001);
                            float lunarLambert = mix(incidence, lommelSeeliger, 0.75);

                            float phaseCos = max(dot(toSun, toCamera), 0.0);
                            float opposition = 1.0 + 0.15 * pow(phaseCos, 256.0);

                            float shade = 0.14 + 0.98 * lunarLambert * opposition;
                            material.diffuse *= shade;
                            material.emissive *= shade;
                        }
                    `
				});

				tileset.customShader = moonLighting;

				scene.primitives.add(tileset);
				bodyMarkers.setMoonTileset(tileset);
				moonRadius = tileset.boundingSphere.radius;
				if (scene.moon) scene.moon.show = false;

				const clock = activeViewer.clock;
				clock.startTime = JulianDate.clone(start);
				clock.stopTime = JulianDate.clone(stop);
				clock.currentTime = JulianDate.clone(start);
				clock.clockRange = ClockRange.UNBOUNDED;
				clock.multiplier = 1;
				clock.shouldAnimate = true;

				let moonPose: ReturnType<typeof getMoonPose>;
				let moonCameraFrame: ReturnType<typeof getMoonCameraFrame>;

				selectPickedMoon = (picked) => {
					const pickedBody = bodyMarkers.getPickedBody(picked);
					const clickedMoon =
						pickedBody === 'moon' || picked?.primitive === tileset || picked?.tileset === tileset;

					if (clickedMoon && moonCameraFrame && tileset.show) {
						if (!moonOrbitActive && !flyingToMoon) {
							camera.cancelFlight();
							activeViewer.trackedEntity = undefined;
							activeViewer.selectedEntity = undefined;
							const localOffset = getMoonApproachOffset(
								moonCameraFrame,
								camera.positionWC,
								tileset.boundingSphere.radius * 3
							);
							flyingToMoon = true;
							cameraFlight.flyTo({
								position: localOffset,
								direction: Cartesian3.normalize(
									Cartesian3.negate(localOffset, new Cartesian3()),
									new Cartesian3()
								),
								up: Cartesian3.UNIT_Z,
								frame: () => moonCameraFrame,
								target: () => Cartesian3.ZERO,
								complete: () => {
									flyingToMoon = false;
									if (disposed || !moonCameraFrame || !tileset.show) return;
									// Attach tracking without changing the flight's final view.
									moonOrbit.start(moonCameraFrame);
									moonOrbitActive = true;
									bodyMarkers.setOrbitedBody('moon');
									launchSiteMarkers?.setVisible(false);
								},
								cancel: () => {
									flyingToMoon = false;
								}
							});
						}
						return true;
					}
					return false;
				};

				removeMoonUpdate = scene.preUpdate.addEventListener((_scene, time) => {
					moonPose = getMoonPose(time, samples);
					moonCameraFrame = moonPose ? getMoonCameraFrame(time, moonPose) : undefined;
					tileset.show = moonPose !== undefined;
					if (!moonPose) {
						bodyMarkers.setMoon(undefined, moonRadius);
						stopMoonOrbit();
						return;
					}

					tileset.modelMatrix = moonPose;
					Matrix4.getTranslation(moonPose, moonCenter);
					bodyMarkers.setMoon(moonCenter, moonRadius);
					moonLighting.setUniform('u_moonCenterWC', moonCenter);
					if (!moonOrbitActive) return;
					if (!moonCameraFrame) {
						stopMoonOrbit();
						return;
					}

					moonOrbit.update(moonCameraFrame);
				});
			} catch (error) {
				if (!disposed) {
					console.error('Error initializing Moon:', error);
				}
			}
		}
		void initializeMoon();

		scene.sun = new Sun();
		globe.enableLighting = true;
		scene.light = new SunLight();

		const cityLightsLayer = ImageryLayer.fromProviderAsync(IonImageryProvider.fromAssetId(3812), {
			dayAlpha: 0.0,
			nightAlpha: 1.0,
			brightness: 1.5
		});

		globe.imageryLayers.add(cityLightsLayer);

		scene.highDynamicRange = true;
		globe.showGroundAtmosphere = true;
		scene.postProcessStages.bloom.enabled = false;
		scene.sunBloom = true;
		const cityBloom = createSelectiveBloom(scene, {
			strength: 0.14,
			threshold: 0.55,
			radius: 1.25
		});
		cityBloom.setExcludedFeatures(bodyMarkers.features);
		const markers = createLaunchSiteMarkers(viewer, (features) =>
			cityBloom.setExcludedFeatures([...features, ...bodyMarkers.features])
		);
		launchSiteMarkers = markers;

		// Update entity object on selection/deselection.
		viewer.selectedEntityChanged.addEventListener((selectedEntity) => {
			entity = selectedEntity;
			markers.setSelected(selectedEntity);
		});

		return () => {
			disposed = true;
			cameraFlight.destroy();
			smoothZoom.destroy();
			removeMoonUpdate?.();
			removeBodyClick();
			removeSiteLabel();
			inertialCamera.destroy();
			markers.destroy();
			bodyMarkers.destroy();
			cityBloom.destroy();
			activeViewer.destroy();
		};
	});

	$effect(() => {
		launchSiteMarkers?.setSites(launchSites);
	});
</script>

<div class="relative h-dvh w-full">
	<div id="cesiumContainer" class="h-full w-full"></div>
	<div class="pointer-events-none absolute inset-x-4 bottom-4 z-10 flex flex-col items-start gap-2">
		<div
			id="credit"
			class="map-credits pointer-events-auto max-w-full border border-outline bg-surface/80 px-2 py-1 font-secondary text-[0.625rem] leading-relaxed text-foreground"
		></div>

		{#if viewer}
			<TimelinePanel {viewer} />
		{/if}
	</div>

	{#if selectedSite}
		<aside
			class="absolute inset-x-4 top-20 z-20 border border-white/40 bg-[#080f0d]/95 p-4 font-sans text-white sm:left-auto sm:w-102"
			aria-labelledby="site-title"
		>
			<header class="flex items-center justify-between gap-4">
				<span class="font-primary text-xs tracking-widest text-white/70">LAUNCH SITE</span>
				<button
					type="button"
					aria-label="Close"
					class="cursor-pointer px-2 text-2xl text-white/70 hover:text-white focus-visible:outline-2 focus-visible:outline-emerald-300"
					onclick={closeSitePopup}
				>
					x
				</button>
			</header>
			<h2 id="site-title" class="mt-2 text-lg">{selectedSite.name}</h2>
			<dl class="mt-4 space-y-4 border-t border-white/30 pt-4">
				<div class="flex items-center justify-between gap-4">
					<dt class="text-xs text-white/60">SITE</dt>
					<dd class="text-sm">{entity?.id}</dd>
				</div>

				<div class="flex items-center justify-between gap-4">
					<dt class="text-xs text-white/60">COORDINATES</dt>
					<dd class="text-sm">
						{selectedSite.latitude.toFixed(3)}°,
						{selectedSite.longitude.toFixed(3)}°
					</dd>
				</div>

				<button class="w-full bg-accent p-2 text-lg font-medium text-black hover:cursor-pointer">
					Select launch site
				</button>
			</dl>
		</aside>
	{/if}

	{#if selectedSite && siteLabel}
		<svg aria-hidden="true" class="pointer-events-none absolute inset-0 z-10 h-full w-full">
			<polyline
				points={`
                    ${siteLabel.x},${siteLabel.y}
                    ${siteLabel.x - 18},${siteLabel.y - 18}
                `}
				fill="none"
				stroke-width="1"
				class="stroke-sky-200/60"
			/>
		</svg>
		<div
			style:left={`${siteLabel?.x}px`}
			style:top={`${siteLabel?.y}px`}
			class="pointer-events-none absolute z-20 -mt-4 -ml-4 -translate-x-full -translate-y-full border border-sky-200/60 bg-surface/80 px-2 py-1 font-sans text-xs leading-tight text-white"
		>
			<p class="font-primary">{entity?.id}</p>
			<p class="mt-0.5">{selectedSite.name}</p>
		</div>
	{/if}
</div>
