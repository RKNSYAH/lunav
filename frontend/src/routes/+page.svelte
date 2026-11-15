<script lang="ts">
	import { onMount, untrack, tick } from 'svelte';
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
		UniformType,
		BillboardCollection
	} from 'cesium';
	import 'cesium/Build/Cesium/Widgets/widgets.css';
	import TimelinePanel from '../lib/components/TimelinePanel.svelte';
	import LaunchWeather from '../lib/components/LaunchWeather.svelte';
	import LandingAnalysis from '../lib/components/LandingAnalysis.svelte';
	import { createSelectiveBloom } from '../lib/rendering/selectiveBloom';
	import {
		createLaunchSiteMarkers,
		DIAMOND_ICON,
		FRAME_ICON,
		SELECTED_COLOR,
		BRACKET_COLOR,
		type LaunchSite
	} from '../lib/rendering/launchSiteMarkers';
	import { createInertialCamera } from '../lib/rendering/inertialCamera';
	import { createFadingTrailMaterial } from '../lib/rendering/fadingTrailMaterial';
	import getMoonPose from '#lib/rendering/moonInterpolation.ts';
	import { getMoonApproachOffset, getMoonCameraFrame } from '../lib/rendering/moonCameraFrame';
	import { createCameraFlight } from '../lib/rendering/cameraFlight';
	import { createSmoothZoom } from '../lib/rendering/smoothZoom';
	import { createMoonOrbit } from '../lib/rendering/moonOrbit';
	import { createBodyMarkers } from '../lib/rendering/bodyMarkers';
	import { createCloudLayer } from '../lib/rendering/cloudLayer';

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

	type landingPoint = {
		position: Cartesian3;
		latitude: number;
		longitude: number;
	};

	let selectedMoonPoint = $state.raw<landingPoint | null>(null);

	let confirmedLaunchSiteId = $state<string | null>(null);
	let confirmedLandingPoint = $state.raw<landingPoint | null>(null);

	interface FlightOpportunity {
		liftoff_utc: string;
		arrival_utc: string;
		duration_hours: number;
		coast_seconds: number;
		tli_delta_v: number;
		trajectory: [number, number[]][];
		weather?: unknown;
	}

	let opportunities = $state.raw<FlightOpportunity[]>([]);
	let opportunitiesOpen = $state(false);
	let loadingOpportunities = $state(false);
	let flightError = $state<string | null>(null);
	let selectedOpportunity = $state.raw<FlightOpportunity | null>(null);
	let analysisOpen = $state(false);
	let analysisArrivalEt = $state<number | null>(null);
	let surfaceStayHours = $state(120);
	let alternativeLandingPoint = $state.raw<landingPoint | null>(null);
	let pickingAlternative = $state(false);
	let analysisTrigger = $state<HTMLButtonElement | undefined>();
	let flightRequest: AbortController | undefined;
	let flightEntity: Entity | undefined;
	let ensureMoonTime: ((time: JulianDate) => Promise<void>) | undefined;

	let navigating = $state<boolean>(false);
	let moonReady = $state<boolean>(false);
	let moonError = $state<string | null>(null);

	let flyToEarth: (() => void) | undefined;
	let flyToMoon: (() => void) | undefined;

	function confirmLaunchSite() {
		if (navigating || (!confirmedLandingPoint && (!moonReady || !flyToMoon))) return;
		if (selectedSite && entity) {
			confirmedLaunchSiteId = entity.id;
			closeSitePopup();

			if (!confirmedLandingPoint) {
				flyToMoon?.();
			}
		}
	}

	function confirmLandingPoint() {
		if (navigating || (!confirmedLaunchSiteId && !flyToEarth)) return;
		if (selectedMoonPoint) {
			confirmedLandingPoint = selectedMoonPoint;
			closeSitePopup();

			if (!confirmedLaunchSiteId) {
				flyToEarth?.();
			}
		}
	}

	function compareLandingPoint(point: { latitude: number; longitude: number; position?: Cartesian3 }) {
		const lat = point.latitude * Math.PI / 180;
		const lon = point.longitude * Math.PI / 180;
		alternativeLandingPoint = {
			...point,
			position: point.position ?? new Cartesian3(1_737_400 * Math.cos(lat) * Math.cos(lon),
				1_737_400 * Math.cos(lat) * Math.sin(lon), 1_737_400 * Math.sin(lat))
		};
		pickingAlternative = false;
		closeSitePopup();
		analysisOpen = true;
	}

	async function closeAnalysis() {
		analysisOpen = false;
		await tick();
		analysisTrigger?.focus();
	}

	function closeSitePopup() {
		selectedMoonPoint = null;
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

	async function getFlightOpportunities() {
		if (!confirmedLaunchSiteId || !confirmedLandingPoint) return;
		flightRequest?.abort();
		const request = (flightRequest = new AbortController());
		opportunities = [];
		selectedOpportunity = null;
		analysisOpen = false;
		analysisArrivalEt = null;
		alternativeLandingPoint = null;
		pickingAlternative = false;
		if (flightEntity) viewer?.entities.remove(flightEntity);
		flightEntity = undefined;
		flightError = null;
		opportunitiesOpen = true;
		loadingOpportunities = true;
		try {
			const response = await fetch(API_URL + '/flight_opportunities', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({
					launch_site_id: confirmedLaunchSiteId,
					landing_site: [confirmedLandingPoint.latitude, confirmedLandingPoint.longitude]
				}),
				signal: request.signal
			});
			if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
			const data = await response.json();
			if (
				!Array.isArray(data.opportunities) ||
				!data.opportunities.every((item: FlightOpportunity) =>
					item && typeof item.liftoff_utc === 'string' && typeof item.arrival_utc === 'string' &&
					Number.isFinite(item.duration_hours) && Number.isFinite(item.coast_seconds) &&
					Number.isFinite(item.tli_delta_v) && Array.isArray(item.trajectory)
				)
			) throw new Error('Invalid opportunities response');
			if (!request.signal.aborted) opportunities = data.opportunities;
		} catch {
			if (!request.signal.aborted) flightError = 'Flight opportunities could not be loaded. Try again.';
		} finally {
			if (!request.signal.aborted) loadingOpportunities = false;
		}
	}

	async function selectOpportunity(opportunity: FlightOpportunity) {
		if (!viewer || !ensureMoonTime) return;
		const activeViewer = viewer;
		selectedOpportunity = opportunity;
		flightError = null;
		try {
			const stop = JulianDate.fromIso8601(
				opportunity.arrival_utc.endsWith('Z')
					? opportunity.arrival_utc
					: `${opportunity.arrival_utc}Z`
			);
			const points = opportunity.trajectory;
			if (points.length < 2) throw new Error('Missing flight samples');
			const arrivalEt = points[points.length - 1][0];
			const position = new SampledPositionProperty(ReferenceFrame.INERTIAL);
			for (const [et, state] of points) {
				if (!Number.isFinite(et) || state.length < 3 || !state.slice(0, 3).every(Number.isFinite)) {
					throw new Error('Invalid flight sample');
				}
				// ponytail: ET offsets anchored to UTC arrival; per-sample UTC for sub-ms accuracy.
				position.addSample(
					JulianDate.addSeconds(stop, et - arrivalEt, new JulianDate()),
					new Cartesian3(state[0] * 1000, state[1] * 1000, state[2] * 1000)
				);
			}
			const trailTime = arrivalEt - points[0][0];
			const start = JulianDate.addSeconds(stop, -trailTime, new JulianDate());
			await ensureMoonTime(stop);
			if (selectedOpportunity !== opportunity || flightRequest?.signal.aborted) return;
			if (flightEntity) activeViewer.entities.remove(flightEntity);
			flightEntity = activeViewer.entities.add({
				id: 'flightTrajectory',
				position,
				availability: new TimeIntervalCollection([new TimeInterval({ start, stop })]),
				path: {
					leadTime: 0,
					trailTime,
					resolution: 600,
					width: 2,
					material: createFadingTrailMaterial(SELECTED_COLOR, 0.45)
				}
			});
			activeViewer.clock.shouldAnimate = false;
			activeViewer.clock.currentTime = JulianDate.clone(stop);
			activeViewer.clock.onTick.raiseEvent(activeViewer.clock);
			activeViewer.scene.requestRender();
			analysisArrivalEt = arrivalEt;
			analysisOpen = true;
		} catch {
			if (selectedOpportunity === opportunity && !flightRequest?.signal.aborted) {
				flightError = 'Flight path could not be displayed. Try selecting it again.';
			}
		}
	}

	async function getMoonPositions(et?: number) {
		try {
			const query = et === undefined ? '' : `?et=${encodeURIComponent(et)}`;
			const response = await fetch(API_URL + '/moon_positions' + query);
			if (!response.ok) {
				throw new Error(`HTTP error! status: ${response.status}`);
			}
			const data: {
				positions: [string, number[]][];
				orientation: [string, number[][]][];
				next_et: number;
			} = await response.json();

			return {
				nextEt: data.next_et,
				samples: data.positions.map(([time, position], i) => ({
					time: JulianDate.fromIso8601(`${time}Z`),
					position: new Cartesian3(position[0] * 1000, position[1] * 1000, position[2] * 1000),
					rotation: Quaternion.fromRotationMatrix(
						Matrix3.fromRowMajorArray(data.orientation[i][1].flat())
					)
				}))
			};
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
		// Render at native display density instead of upscaling CSS-pixel output.
		activeViewer.useBrowserRecommendedResolution = false;
		activeViewer.resolutionScale = 1;
		const scene = activeViewer.scene;
		const globe = scene.globe;
		const inertialCamera = createInertialCamera(scene);
		const moonOrbit = createMoonOrbit(scene);
		const bodyMarkers = createBodyMarkers(scene, (marker) => {
			const position = scene.cartesianToCanvasCoordinates(marker.position);
			if (position) handleSceneClick({ position }, { id: marker.id });
		});
		bodyMarkers.setOrbitedBody('earth');
		const earthDestination = Cartesian3.clone(scene.camera.positionWC);
		const earthDirection = Cartesian3.clone(scene.camera.directionWC);
		const earthUp = Cartesian3.clone(scene.camera.upWC);
		let disposed = false;
		let moonOrbitActive = false;
		let flyingToMoon = false;
		let moonRadius = 0;
		const moonSelection = scene.primitives.add(new BillboardCollection({ scene }));
		const moonPointMarker = moonSelection.add({
			show: false,
			position: Cartesian3.ZERO,
			image: DIAMOND_ICON,
			width: 14,
			height: 14,
			rotation: Math.PI / 4,
			color: SELECTED_COLOR,
			eyeOffset: new Cartesian3(0, 0, -10)
		});
		const moonPointFrame = moonSelection.add({
			show: false,
			position: Cartesian3.ZERO,
			image: FRAME_ICON,
			width: 32,
			height: 32,
			color: BRACKET_COLOR,
			eyeOffset: new Cartesian3(0, 0, -10)
		});
		const alternativeMarker = moonSelection.add({
			show: false, position: Cartesian3.ZERO, image: FRAME_ICON,
			width: 24, height: 24, color: BRACKET_COLOR, eyeOffset: new Cartesian3(0, 0, -10)
		});
		const removeMoonSelection = scene.preRender.addEventListener(() => {
			const point = selectedMoonPoint ?? confirmedLandingPoint;
			moonPointMarker.show = moonOrbitActive && point !== null;
			moonPointFrame.show = moonPointMarker.show;
			alternativeMarker.show = moonOrbitActive && alternativeLandingPoint !== null;
			if (alternativeLandingPoint) alternativeMarker.position = alternativeLandingPoint.position;
			if (!point) return;
			moonPointMarker.position = point.position;
			moonPointFrame.position = point.position;
		});
		let removeMoonUpdate: (() => void) | undefined;
		let selectPickedMoon:
			((picked: ReturnType<typeof scene.pick>, position: Cartesian2) => boolean) | undefined;
		const smoothZoom = createSmoothZoom(scene, () => {
			if (moonOrbitActive) return moonRadius;
			const surface = globe.ellipsoid.scaleToGeocentricSurface(
				scene.camera.position,
				new Cartesian3()
			);
			return surface ? Cartesian3.magnitude(surface) : globe.ellipsoid.maximumRadius;
		});
		const cameraFlight = createCameraFlight(scene, (active) => {
			navigating = active;
			smoothZoom.cancel();
			inertialCamera.setSuspended(active);
		});

		const camera = scene.camera;
		const handler = activeViewer.screenSpaceEventHandler;
		const previousClick = handler.getInputAction(ScreenSpaceEventType.LEFT_CLICK);

		function stopMoonOrbit() {
			if (!moonOrbitActive) return;
			moonOrbitActive = false;
			selectedMoonPoint = null;
			moonPointMarker.show = false;
			moonPointFrame.show = false;
			moonOrbit.stop();
			bodyMarkers.setOrbitedBody('earth');
			launchSiteMarkers?.setVisible(true);
		}

		flyToEarth = () => {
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
		};

		// Install navigation immediately so Earth works even if Moon data is unavailable.
		function handleSceneClick(
			event: { position: Cartesian2 },
			picked = scene.pick(event.position)
		) {
			const pickedBody = bodyMarkers.getPickedBody(picked);
			if (selectPickedMoon?.(picked, event.position)) return;

			const pickRay = camera.getPickRay(event.position);
			if (
				pickedBody === 'earth' ||
				((moonOrbitActive || flyingToMoon) && pickRay && scene.globe.pick(pickRay, scene))
			) {
				flyToEarth?.();
				if (pickedBody !== 'earth') previousClick?.(event as never);
				return;
			}

			if (flyingToMoon) cameraFlight.cancel();
			stopMoonOrbit();
			previousClick?.(event as never);
		}
		handler.setInputAction(handleSceneClick, ScreenSpaceEventType.LEFT_CLICK);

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
				const initial = await getMoonPositions();

				if (disposed) return;
				if (!initial) {
					moonError = 'Moon data could not be loaded. Reload the page to retry.';
					console.error('Failed to fetch initial Moon positions');
					return;
				}

				const samples = initial.samples;
				let nextEt = initial.nextEt;
				const start = samples[0].time;
				let stop = samples[samples.length - 1].time;

				const orbitPosition = new SampledPositionProperty(ReferenceFrame.INERTIAL);
				for (const sample of samples) {
					orbitPosition.addSample(sample.time, sample.position);
				}

				const orbitEntity = activeViewer.entities.add({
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

				flyToMoon = () => {
					if (disposed || !moonCameraFrame || !tileset.show || moonOrbitActive || flyingToMoon) {
						return;
					}
					cameraFlight.cancel();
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
				};

				selectPickedMoon = (picked, position) => {
					if (picked?.primitive === moonPointMarker || picked?.primitive === moonPointFrame || picked?.primitive === alternativeMarker) {
						return true;
					}
					const pickedBody = bodyMarkers.getPickedBody(picked);
					const clickedMoon =
						pickedBody === 'moon' || picked?.primitive === tileset || picked?.tileset === tileset;

					if (clickedMoon && moonCameraFrame && tileset.show) {
						if (moonOrbitActive && scene.pickPositionSupported) {
							const worldPosition = scene.pickPosition(position);
							if (worldPosition) {
								// Undo the rendered pose to keep the point in the Moon's MOON_ME frame.
								const local = Matrix4.multiplyByPoint(
									Matrix4.inverseTransformation(tileset.modelMatrix, new Matrix4()),
									worldPosition,
									new Cartesian3()
								);
								selectedMoonPoint = {
									position: local,
									latitude: (Math.atan2(local.z, Math.hypot(local.x, local.y)) * 180) / Math.PI,
									longitude: (Math.atan2(local.y, local.x) * 180) / Math.PI
								};
								activeViewer.selectedEntity = undefined;
							}
							return true;
						}
						if (!moonOrbitActive && !flyingToMoon) {
							flyToMoon?.();
						}
						return true;
					}
					return false;
				};

				let loadingNext: Promise<void> | undefined;
				let retryAt = 0;
				const prefetchLead = 7 * 24 * 3600; // 7 days in seconds

				function loadNextMoonPositions(): Promise<void> {
					if (disposed) return Promise.resolve();
					if (loadingNext) return loadingNext;
					loadingNext = (async () => {
						try {
							const batch = await getMoonPositions(nextEt);
							if (disposed) return;
							if (!batch) throw new Error('Failed to fetch next Moon positions');

							const additions = batch.samples.filter((sample) =>
								JulianDate.greaterThan(sample.time, stop)
							);

							if (!additions.length || batch.nextEt <= nextEt) {
								throw new Error('Moon batch did not extend the loaded range');
							}

							const newStop = additions[additions.length - 1].time;

							await Transforms.preloadIcrfFixed(new TimeInterval({ start: stop, stop: newStop }));
							if (disposed) return;

							for (const sample of additions) {
								samples.push(sample);
								orbitPosition.addSample(sample.time, sample.position);
							}

							orbitEntity.availability = new TimeIntervalCollection([
								new TimeInterval({ start, stop: newStop })
							]);

							activeViewer.clock.stopTime = JulianDate.clone(newStop);
							stop = newStop;
							nextEt = batch.nextEt;
						} catch (error) {
							console.error('Error loading next Moon positions:', error);
							retryAt = Date.now() + 5000; // Retry after 5 seconds
							throw error;
						} finally {
							loadingNext = undefined;
						}
					})();
					return loadingNext;
				}

				ensureMoonTime = async (time) => {
					while (!disposed && JulianDate.greaterThan(time, stop)) await loadNextMoonPositions();
				};

				removeMoonUpdate = scene.preUpdate.addEventListener((_scene, time) => {
					if (!disposed && !loadingNext && Date.now() >= retryAt) {
						const timeSeconds = JulianDate.secondsDifference(time, stop);
						if (timeSeconds > -prefetchLead) {
							void loadNextMoonPositions().catch(() => {});
						}
					}
					moonPose = getMoonPose(time, samples);
					moonCameraFrame = moonPose ? getMoonCameraFrame(time, moonPose) : undefined;
					moonReady = moonCameraFrame !== undefined;
					tileset.show = moonPose !== undefined;
					if (!moonPose) {
						bodyMarkers.setMoon(undefined, moonRadius);
						stopMoonOrbit();
						return;
					}

					tileset.modelMatrix = moonPose;
					moonSelection.modelMatrix = moonPose;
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
					moonReady = false;
					moonError = 'Moon view could not be initialized. Reload the page to retry.';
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
		const cloudLayer = createCloudLayer(scene, activeViewer.clock.currentTime);
		activeViewer.creditDisplay.addStaticCredit(cloudLayer.credit);

		scene.highDynamicRange = true;
		globe.showGroundAtmosphere = true;
		scene.postProcessStages.bloom.enabled = false;
		scene.sunBloom = true;
		const cityBloom = createSelectiveBloom(scene, {
			strength: 0.14,
			threshold: 0.55,
			radius: 1.25
		});
		const bodyFeatures = [...bodyMarkers.features, moonPointMarker, moonPointFrame, alternativeMarker];
		cityBloom.setExcludedFeatures(bodyFeatures);
		const markers = createLaunchSiteMarkers(viewer, (features) =>
			cityBloom.setExcludedFeatures([...features, ...bodyFeatures])
		);
		launchSiteMarkers = markers;

		// Update entity object on selection/deselection.
		viewer.selectedEntityChanged.addEventListener((selectedEntity) => {
			entity = selectedEntity;
			markers.setSelected(selectedEntity);
		});

		return () => {
			disposed = true;
			flightRequest?.abort();
			ensureMoonTime = undefined;
			moonReady = false;
			flyToEarth = undefined;
			flyToMoon = undefined;
			activeViewer.creditDisplay.removeStaticCredit(cloudLayer.credit);
			cloudLayer.destroy();
			cameraFlight.destroy();
			smoothZoom.destroy();
			removeMoonUpdate?.();
			removeMoonSelection();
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

	$effect(() => {
		if (confirmedLaunchSiteId && confirmedLandingPoint) {
			untrack(() => void getFlightOpportunities());
		}
	});
</script>

<div class="relative h-dvh w-full">
	<div id="cesiumContainer" class="h-full w-full"></div>
	<h1 class="absolute top-4 left-8 hover:cursor-default text-2xl font-medium tracking-wider text-foreground">LUNAV</h1>
	<div class="pointer-events-none absolute inset-x-4 bottom-4 z-10 flex flex-col items-start gap-2">
		<div
			id="credit"
			class="map-credits pointer-events-auto max-w-full border border-outline bg-surface/80 px-2 py-1 font-secondary text-[0.625rem] leading-relaxed text-foreground"
		></div>

		{#if viewer}
			<TimelinePanel {viewer} />
		{/if}
	</div>

	<div class="pointer-events-none absolute inset-x-4 top-20 z-20 flex flex-col items-end gap-4">
		{#if (confirmedLaunchSiteId || confirmedLandingPoint) && !analysisOpen}
			<div
				role="status"
				aria-atomic="true"
				class="max-w-full self-start border border-outline bg-[#080f0d]/95 p-3 text-sm text-white sm:max-w-102"
			>
				{#if confirmedLaunchSiteId && confirmedLandingPoint}
					<p>Launch: {launchSites[confirmedLaunchSiteId]?.name ?? confirmedLaunchSiteId}</p>
					<p>
						Landing: {confirmedLandingPoint.latitude.toFixed(3)}°,
						{confirmedLandingPoint.longitude.toFixed(3)}°
					</p>
				{:else if confirmedLaunchSiteId}
					<p>Choose a landing point on the Moon.</p>
				{:else if confirmedLandingPoint}
					<p>Choose a launch site on Earth.</p>
				{/if}
			</div>
		{/if}
		{#if analysisArrivalEt !== null && !analysisOpen}
			<button bind:this={analysisTrigger} type="button" onclick={() => (analysisOpen = true)} class="pointer-events-auto min-h-11 border border-white/60 bg-surface px-3 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-accent">Landing analysis</button>
		{/if}
		{#if pickingAlternative}
			<div class="pointer-events-auto border border-white/60 bg-surface p-3 text-sm text-foreground"><p>Choose site B on the Moon. Site A and its flight will stay unchanged.</p><button type="button" class="min-h-11 underline focus-visible:outline-2 focus-visible:outline-accent" onclick={() => { pickingAlternative = false; closeSitePopup(); analysisOpen = true; }}>Cancel alternative selection</button></div>
		{/if}
		{#if confirmedLaunchSiteId && confirmedLandingPoint && (!opportunitiesOpen || analysisOpen)}
			<button
				type="button"
				onclick={() => { opportunitiesOpen = true; analysisOpen = false; }}
				class="pointer-events-auto min-h-11 border border-white/40 bg-surface px-3 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-accent"
			>
				Flight opportunities
			</button>
		{/if}
		{#if selectedSite || selectedMoonPoint}
			<aside
    class="pointer-events-auto w-full bg-white/40 p-px font-sans text-white sm:w-102 chamfer"
    aria-labelledby="site-title"
>
<div class="chamfer bg-[#080f0d]/95 p-4 backdrop-blur-md">

	<header class="flex items-center justify-between gap-4">
		<span class="font-primary text-xs tracking-widest text-white/70">
						{selectedMoonPoint ? 'LUNAR SURFACE POINT' : 'LAUNCH SITE'}
					</span>
					<button
						type="button"
						aria-label="Close"
						class="cursor-pointer px-2 text-2xl text-white/70 hover:text-white focus-visible:outline-2 focus-visible:outline-emerald-300"
						onclick={closeSitePopup}
					>
						x
					</button>
				</header>
				<h2 id="site-title" class="mt-2 text-lg">
					{selectedMoonPoint ? 'Selected Moon location' : selectedSite?.name}
				</h2>
				<dl class="mt-4 space-y-4 border-t border-white/30 pt-4">
					{#if selectedMoonPoint}
						<div class="flex items-center justify-between gap-4">
							<dt class="text-xs text-white/60">LATITUDE</dt>
							<dd class="text-sm">
								{Math.abs(selectedMoonPoint.latitude).toFixed(3)}°
								{selectedMoonPoint.latitude < 0 ? 'S' : 'N'}
							</dd>
						</div>
						<div class="flex items-center justify-between gap-4">
							<dt class="text-xs text-white/60">LONGITUDE</dt>
							<dd class="text-sm">
								{Math.abs(selectedMoonPoint.longitude).toFixed(3)}°
								{selectedMoonPoint.longitude < 0 ? 'W' : 'E'}
							</dd>
						</div>
						<button
							type="button"
							onclick={() => { if (pickingAlternative && selectedMoonPoint) compareLandingPoint(selectedMoonPoint); else confirmLandingPoint(); }}
							disabled={navigating}
							class="min-h-11 w-full bg-accent p-2 text-lg font-medium text-black hover:cursor-pointer focus-visible:outline-2 focus-visible:outline-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
						>
							{pickingAlternative ? 'Compare this site' : 'Select landing site'}
						</button>
					{:else if selectedSite}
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

						<button
							type="button"
							onclick={confirmLaunchSite}
							disabled={navigating || (!confirmedLandingPoint && !moonReady)}
							class="min-h-11 w-full bg-accent p-2 text-lg font-medium text-black hover:cursor-pointer focus-visible:outline-2 focus-visible:outline-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
						>
							Select launch site
						</button>
						{#if !confirmedLandingPoint && !moonReady}
						<p role="status" class="text-sm text-white">
								{moonError ?? 'Moon view is not ready yet.'}
							</p>
						{/if}
					{/if}
				</dl>
			</div>
			</aside>
			{:else if analysisOpen && confirmedLandingPoint && analysisArrivalEt !== null}
			<LandingAnalysis site={confirmedLandingPoint} alternative={alternativeLandingPoint} arrivalEt={analysisArrivalEt} bind:duration={surfaceStayHours} apiUrl={API_URL} onclose={closeAnalysis} oncompare={compareLandingPoint} onpickalternative={() => { pickingAlternative = true; analysisOpen = false; flyToMoon?.(); }} />
		{:else if opportunitiesOpen && confirmedLaunchSiteId && confirmedLandingPoint && !pickingAlternative}
			<aside
				aria-labelledby="opportunities-title"
				class="pointer-events-auto flex max-h-[calc(100dvh-25rem)] w-full flex-col border border-white/40 bg-surface p-4 text-foreground sm:w-102 lg:max-h-[calc(100dvh-16rem)] lg:-translate-x-8 lg:-translate-y-8"
			>
				<header class="flex shrink-0 items-center justify-between gap-4">
					<h2 id="opportunities-title" class="text-lg">Flight opportunities</h2>
					<button
						type="button"
						aria-label="Close flight opportunities"
						onclick={() => (opportunitiesOpen = false)}
						class="min-h-11 min-w-11 cursor-pointer text-2xl focus-visible:outline-2 focus-visible:outline-accent"
					>
						x
					</button>
				</header>
				<div class="opportunities-scroll min-h-0 overflow-y-auto overscroll-contain p-1 text-sm">
					{#if loadingOpportunities}
						<p role="status">Searching for flight opportunities and launch weather…</p>
					{:else}
						{#if flightError}
							<p role="alert">{flightError}</p>
							{#if !opportunities.length}
								<button
									type="button"
									onclick={getFlightOpportunities}
									class="mt-2 min-h-11 border border-white/40 px-3 focus-visible:outline-2 focus-visible:outline-accent"
								>
									Retry search
								</button>
							{/if}
						{:else if !opportunities.length}
							<p role="status">No feasible flights found for these sites. Choose a different site.</p>
						{/if}
						{#if opportunities.length}
							<p class="mb-3">
								Choose a flight to view its path at arrival.
							</p>
							<ul class="space-y-2">
								{#each opportunities as opportunity, index}
									<li>
										<button
											type="button"
											aria-pressed={selectedOpportunity === opportunity}
											onclick={() => selectOpportunity(opportunity)}
											class="min-h-11 w-full cursor-pointer border border-white/40 p-3 text-left hover:border-accent focus-visible:outline-2 focus-visible:outline-accent aria-pressed:border-accent"
										>
											<span class="block font-medium">
												Flight {index + 1}
												{#if selectedOpportunity === opportunity}<span aria-hidden="true"> (selected)</span>{/if}
											</span>
											<span class="block">Departure: {opportunity.liftoff_utc.replace('T', ' ')} UTC</span>
											<span class="block">Arrival: {opportunity.arrival_utc.replace('T', ' ')} UTC</span>
											<span class="block">
												{opportunity.duration_hours} h transfer · {opportunity.coast_seconds / 60} min coast ·
												Δv {opportunity.tli_delta_v.toFixed(3)} km/s
											</span>
											<LaunchWeather weather={opportunity.weather} />
										</button>
									</li>
								{/each}
							</ul>
						{/if}
					{/if}
				</div>
			</aside>
		{/if}
	</div>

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

<style>
	.opportunities-scroll {
		--scrollbar-thumb: color-mix(in srgb, var(--color-foreground) 50%, var(--color-surface));
		--scrollbar-track: var(--color-surface);
		color-scheme: dark;
		scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
		scrollbar-width: thin;
	}

	@media (prefers-contrast: more) {
		.opportunities-scroll {
			--scrollbar-thumb: var(--color-foreground);
		}
	}
</style>
