import { describe, expect, it } from 'vitest';
import { DEM_RADIUS_M, demReliefUrl, polarStereo } from './demRelief';

describe('LOLA south-polar relief', () => {
	it('places the pole at the origin and matches the DEM projection', () => {
		expect(polarStereo(-89.9, 0)).toMatchObject({ x: 0 });
		expect(polarStereo(-89.9, 0).y).toBeCloseTo(3032.3, 0);
		expect(polarStereo(-89.9, 90).x).toBeCloseTo(3032.3, 0);
		expect(polarStereo(-89.9, 180).y).toBeCloseTo(-3032.3, 0);
		const site = polarStereo(-88.133, 86.35);
		expect(site.x).toBeCloseTo(56503.9, 0);
		expect(site.y).toBeCloseTo(3604.4, 0);
		expect(polarStereo(-75, 0).radius).toBeCloseTo(DEM_RADIUS_M, -2);
	});

	it('centres a hillshade window on the site and refuses sites outside the DEM', () => {
		const url = demReliefUrl(-89.9, 0)!;
		expect(url).toContain('bbox=-42667,-12968,21333,19032');
		expect(url).toContain('bboxSR=0&imageSR=0&size=1024,512');
		expect(decodeURIComponent(url)).toContain('"rasterFunction":"Hillshade"');
		expect(demReliefUrl(-70, 120)).toBeNull();
		expect(demReliefUrl(12, 0)).toBeNull();
	});
});
