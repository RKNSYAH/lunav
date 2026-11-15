import { Cartesian2, Color } from 'cesium';
import { describe, expect, it } from 'vitest';
import { createFadingTrailMaterial } from './fadingTrailMaterial';

describe('fading trail material', () => {
	it('overwrites the supplied uniforms instead of leaving the default red Fade material', () => {
		const material = createFadingTrailMaterial();
		const uniforms = {
			fadeInColor: Color.RED.clone(),
			fadeOutColor: Color.TRANSPARENT.clone(),
			maximumDistance: 0.5,
			repeat: true,
			fadeDirection: { x: true, y: true },
			time: new Cartesian2(0.5, 0.5)
		};

		const result = material.getValue(undefined, uniforms);

		expect(result).toBe(uniforms);
		expect(uniforms.fadeInColor).toEqual(Color.WHITE.withAlpha(0.7));
		expect(uniforms.fadeOutColor).toEqual(Color.WHITE.withAlpha(0));
		expect(uniforms.maximumDistance).toBe(0.85);
		expect(uniforms.repeat).toBe(false);
		expect(uniforms.fadeDirection).toEqual({ x: true, y: false });
		expect(uniforms.time).toEqual(new Cartesian2(1, 0));
	});

	it('also supplies uniforms when Cesium does not provide a result object', () => {
		const material = createFadingTrailMaterial();

		expect(material.getType()).toBe('Fade');
		expect(material.getValue().fadeInColor).toEqual(Color.WHITE.withAlpha(0.7));
		expect(material.isConstant).toBe(true);
	});

	it('compares material instances by identity', () => {
		const material = createFadingTrailMaterial();

		expect(material.equals(material)).toBe(true);
		expect(material.equals(createFadingTrailMaterial())).toBe(false);
	});

	it('keeps the entire flight trail visible in its own color without changing the shared color', () => {
		const color = Color.fromCssColorString('#55efb2');
		const uniforms = createFadingTrailMaterial(color, 0.45).getValue();

		expect(uniforms.fadeInColor).toEqual(color.withAlpha(0.7));
		expect(uniforms.fadeOutColor).toEqual(color.withAlpha(0.45));
		expect(color.alpha).toBe(1);
	});
});
