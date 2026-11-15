import { Cartesian2, Color, Event as CesiumEvent, type JulianDate } from 'cesium';

export function createFadingTrailMaterial(color = Color.WHITE, minimumAlpha = 0) {
	const uniforms = {
		fadeInColor: color.withAlpha(0.7),
		fadeOutColor: color.withAlpha(minimumAlpha),
		maximumDistance: 0.85,
		repeat: false,
		fadeDirection: { x: true, y: false },
		// Path coordinates run from the oldest position (0) to the newest (1).
		time: new Cartesian2(1, 0)
	};

	return {
		isConstant: true,
		definitionChanged: new CesiumEvent(),

		getType() {
			return 'Fade';
		},

		getValue(_time?: JulianDate, result: Record<string, unknown> = {}) {
			// Cesium renders from this object, ignoring the return value.
			return Object.assign(result, uniforms);
		},

		equals(other: unknown) {
			return this === other;
		}
	};
}
