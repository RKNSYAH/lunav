/**
 * Shaded relief of the LOLA south-polar DEM around a landing site.
 *
 * The DEM ImageServer (`Moon2000_spole`: moon polar stereographic, sphere 1,737,400 m, standard
 * parallel at the south pole) covers 75°S to 90°S; it is the same raster the backend samples for
 * slope, elevation and horizon hours. A site-centred window keeps the site in the middle without
 * needing an equirectangular frame, which collapses into streaks that close to the pole.
 */

const MOON_RADIUS_M = 1_737_400;
/** DEM extent, 457,440 m from the pole, about 75.0°S. */
export const DEM_RADIUS_M = 457_440;
/** 64 km wide and 32 km tall, taking the DEM's 30 m/px to about 62 m/px at 1024 px. */
const HALF_WIDTH_M = 32_000;
const HALF_HEIGHT_M = 16_000;
/** The site sits two thirds across, so the terrain being approached from the left stays visible. */
const SITE_FRACTION_X = 2 / 3;
export const SITE_LEFT_PERCENT = SITE_FRACTION_X * 100;
const EXPORT_IMAGE =
	'https://trek.nasa.gov/moon/trekarcgis/rest/services/LRO_LOLA_DEM_SPole75_30mp_v04/ImageServer/exportImage';
const HILLSHADE = JSON.stringify({
	rasterFunction: 'Hillshade',
	rasterFunctionArguments: { Azimuth: 315, Altitude: 45, ZFactor: 3 }
});

/** Polar stereographic metres: +x toward 90°E, +y toward 0°, origin at the south pole. */
export function polarStereo(lat: number, lon: number) {
	const radius = 2 * MOON_RADIUS_M * Math.tan((((90 + lat) / 2) * Math.PI) / 180);
	return {
		radius,
		x: radius * Math.sin((lon * Math.PI) / 180),
		y: radius * Math.cos((lon * Math.PI) / 180)
	};
}

/** Shaded-relief image centred on the site, or null outside the DEM. */
export function demReliefUrl(lat: number, lon: number) {
	const { radius, x, y } = polarStereo(lat, lon);
	if (!Number.isFinite(radius) || radius > DEM_RADIUS_M) return null;
	const west = Math.round(x - 2 * HALF_WIDTH_M * SITE_FRACTION_X);
	const south = Math.round(y - HALF_HEIGHT_M);
	const bbox = `${west},${south},${Math.round(x + 2 * HALF_WIDTH_M * (1 - SITE_FRACTION_X))},${Math.round(y + HALF_HEIGHT_M)}`;
	return `${EXPORT_IMAGE}?bbox=${bbox}&bboxSR=0&imageSR=0&size=1024,512&format=png&f=image&renderingRule=${encodeURIComponent(HILLSHADE)}`;
}
