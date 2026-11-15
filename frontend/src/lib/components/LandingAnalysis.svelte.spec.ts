import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import { cleanup, render } from 'vitest-browser-svelte';
import LandingAnalysis from './LandingAnalysis.svelte';
import '../../routes/layout.css';

const site = { latitude: -89.9, longitude: 0 };
const alternative = { latitude: -88, longitude: 45 };
function analysis(point = site, duration = 120) {
	return {
		lat: point.latitude,
		lon: point.longitude,
		duration_hours: duration,
		start_utc: '2026-11-18T00:00:00Z',
		sample_hours: 1,
		elevation_m: 630,
		slope_deg: 27.4,
		slope_baseline_m: 60,
		sunlight: {
			visible_hours: 96,
			unknown_hours: 0,
			next_loss_hour: 28,
			windows: [
				{ start_hour: 0, end_hour: 28, visible: true },
				{ start_hour: 28, end_hour: 52, visible: false },
				{ start_hour: 52, end_hour: 120, visible: true }
			]
		},
		earth_visibility: {
			visible_hours: 72,
			unknown_hours: 12,
			next_loss_hour: 72,
			windows: [
				{ start_hour: 0, end_hour: 72, visible: true },
				{ start_hour: 72, end_hour: 108, visible: false },
				{ start_hour: 108, end_hour: 120, visible: null }
			]
		},
		both_visible: { visible_hours: 48, unknown_hours: 12, windows: [], next_loss_hour: 28 },
		bounds: [point.longitude - 8, -90, point.longitude + 8, -82],
		warnings: [],
		hydrogen: {
			value_ppm: 96.6,
			sample_lat: -89.75,
			sample_lon: -0.25,
			grid_spacing_deg: 0.5,
			range_ppm: [0.3, 116.5],
			source: 'Lawrence et al. (2022), Figure 6 HMAP'
		},
		geology: {
			code: 'Ec',
			name: 'Eratosthenian Crater',
			description: 'Mapped crater deposits.',
			interpretation: 'Impact crater',
			color: '#A5CF30',
			source: 'USGS (2020), 1:5,000,000'
		},
		geology_legend: [{ code: 'Ec', name: 'Eratosthenian Crater', color: '#A5CF30' }]
	};
}
function props() {
	return {
		site,
		arrivalEt: 100,
		apiUrl: 'http://localhost:8000',
		onclose: vi.fn(),
		oncompare: vi.fn(),
		onpickalternative: vi.fn()
	};
}

beforeEach(() => {
	vi.stubGlobal(
		'fetch',
		vi.fn(async (_url: string, options: RequestInit) => {
			const { lat, lon, duration_hours } = JSON.parse(options.body as string);
			const result = analysis({ latitude: lat, longitude: lon }, duration_hours);
			if (duration_hours !== 120) {
				const visible = {
					visible_hours: duration_hours,
					unknown_hours: 0,
					next_loss_hour: 0,
					windows: [{ start_hour: 0, end_hour: duration_hours, visible: true }]
				};
				result.sunlight = visible;
				result.earth_visibility = visible;
				result.both_visible.visible_hours = duration_hours;
				result.both_visible.unknown_hours = 0;
			}
			return {
				ok: true,
				json: async () => result
			};
		})
	);
});
afterEach(async () => {
	await cleanup();
	vi.unstubAllGlobals();
	await page.viewport(414, 896);
});

describe('landing region analysis', () => {
	it('requests the chosen coordinates and arrival ET, shows sourced data and loss windows', async () => {
		const { container } = await render(LandingAnalysis, props());
		await vi.waitFor(() => expect(container.textContent).toContain('96.6 ppm'));
		expect(JSON.parse(vi.mocked(fetch).mock.calls[0][1]!.body as string)).toEqual({
			lat: -89.9,
			lon: 0,
			et: 100,
			duration_hours: 120
		});
		expect(container.textContent).toContain('12 h unknown');
		expect(container.textContent).not.toContain('Lawrence et al. (2022), Figure 6 HMAP');
		expect(container.textContent?.replace(/\s+/g, ' ')).not.toContain(
			'grid cell, not a local ice measurement'
		);
		expect(getComputedStyle(container.querySelector('h3')!).fontFamily).toBe(
			getComputedStyle(container.querySelector('aside')!).fontFamily
		);
		const meters = container.querySelectorAll('.meter > span');
		expect(getComputedStyle(meters[0]).backgroundColor).toBe('rgb(237, 242, 245)');
		expect(getComputedStyle(meters[1]).backgroundImage).toContain(
			'repeating-linear-gradient(90deg'
		);
		const windows = container.querySelectorAll('.window-track > span');
		expect(parseFloat((windows[0] as HTMLElement).style.left)).toBe(0);
		expect(parseFloat((windows[1] as HTMLElement).style.left)).toBeCloseTo((28 / 120) * 100, 4);
		expect(parseFloat((windows[1] as HTMLElement).style.width)).toBeCloseTo((24 / 120) * 100, 4);
		expect(getComputedStyle(windows[windows.length - 1]).backgroundImage).toContain(
			'repeating-linear-gradient(135deg'
		);
		expect(container.textContent).toContain('Eratosthenian Crater');
		expect(container.textContent).toContain('ASSUMED LANDING / UTC');
		expect(container.querySelector('.map-base')?.getAttribute('src')).toBe(
			'/textures/lroc_color_2k.jpg'
		);
		await page.getByText('Next loss events', { exact: true }).click();
		expect(container.textContent).toContain('loss near +28 h');
		expect(container.querySelector('details table')).not.toBeNull();
	});

	it('compares at a common epoch, changes sites and supports keyboard tabs', async () => {
		const options = props();
		const screen = await render(LandingAnalysis, { ...options, alternative });
		await vi.waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2));
		await page.getByRole('tab', { name: 'Compare', exact: true }).click();
		await vi.waitFor(() => expect(screen.container.querySelector('.comparison')).not.toBeNull());
		expect(
			vi.mocked(fetch).mock.calls.map(([, request]) => JSON.parse(request!.body as string).et)
		).toEqual([100, 100]);
		await page.getByRole('radio', { name: 'Site B', exact: true }).click();
		expect(screen.container.querySelector('.coordinates')?.textContent).toContain('45.000° E');
		await page.getByRole('tab', { name: 'Compare', exact: true }).click();
		await userEvent.keyboard('{ArrowLeft}');
		expect(getComputedStyle(screen.container.querySelector('#analysis-detail')!).outlineWidth).toBe(
			'2px'
		);
		expect(screen.container.querySelector('#analysis-detail')?.getAttribute('aria-selected')).toBe(
			'true'
		);
		await userEvent.keyboard('{End}');
		expect(screen.container.querySelector('#analysis-compare')?.getAttribute('aria-selected')).toBe(
			'true'
		);
		await page.getByRole('spinbutton', { name: 'Latitude (° N)', exact: true }).fill('-87');
		await page.getByRole('spinbutton', { name: 'Longitude (° E)', exact: true }).fill('30');
		await page.getByRole('button', { name: 'Analyze site B', exact: true }).click();
		expect(options.oncompare).toHaveBeenCalledWith({ latitude: -87, longitude: 30 });
		await page.getByRole('button', { name: 'Pick alternative on Moon' }).click();
		expect(options.onpickalternative).toHaveBeenCalledOnce();
		await userEvent.keyboard('{Escape}');
		expect(options.onclose).toHaveBeenCalledOnce();
	});

	it('changes stay duration and aborts superseded requests', async () => {
		const { container } = await render(LandingAnalysis, props());
		await vi.waitFor(() => expect(container.textContent).toContain('96.6 ppm'));
		const oldSignal = vi.mocked(fetch).mock.calls[0][1]!.signal as AbortSignal;
		await page.getByRole('combobox', { name: 'Surface stay' }).selectOptions('24');
		await vi.waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2));
		expect(oldSignal.aborted).toBe(true);
		expect(JSON.parse(vi.mocked(fetch).mock.calls[1][1]!.body as string).duration_hours).toBe(24);
	});

	it('reports API failures, retries, and leaves absent values unavailable', async () => {
		vi.mocked(fetch).mockResolvedValueOnce({ ok: false } as Response);
		const { container } = await render(LandingAnalysis, props());
		await vi.waitFor(() => expect(container.textContent).toContain('could not be loaded'));
		const result = analysis();
		vi.mocked(fetch).mockResolvedValueOnce({
			ok: true,
			json: async () => ({
				...result,
				elevation_m: null,
				slope_deg: null,
				hydrogen: null,
				geology: null
			})
		} as Response);
		await page.getByRole('button', { name: 'Retry analysis', exact: true }).click();
		await vi.waitFor(() => expect(container.textContent).toContain('Unavailable'));
		expect(container.textContent).not.toContain('96.6 ppm');
		expect(container.textContent).toContain('No mapped geologic unit');
	});

	it('switches only the base beneath persistent hydrogen and handles layer failures', async () => {
		const { container } = await render(LandingAnalysis, props());
		await vi.waitFor(() => expect(container.textContent).toContain('96.6 ppm'));
		const base = container.querySelector('.map-base');
		const marker = container.querySelector('.map-site');
		expect((marker as HTMLElement).style.left).toBe('50%');
		expect(parseFloat((marker as HTMLElement).style.top)).toBeCloseTo(99.944, 2);
		expect(
			[...container.querySelectorAll('button')].some(
				(button) => button.textContent?.trim() === 'Hydrogen'
			)
		).toBe(false);
		const hydrogen = container.querySelector('.hydrogen-overlay')!;
		expect(hydrogen.getAttribute('src')).toContain('layer=hydrogen');
		expect(getComputedStyle(container.querySelector('.map-overlay')!).position).toBe('absolute');
		expect(getComputedStyle(marker!).position).toBe('absolute');
		expect(getComputedStyle(marker!.querySelector('b')!).textDecorationLine).toBe('underline');
		expect(container.querySelector('.map-base')).toBe(base);
		expect(container.querySelector('.map-site')).toBe(marker);
		expect(container.textContent).toContain('Hydrogen abundance (ppm)');
		expect(container.textContent).toContain('116.5');
		expect(container.textContent).toContain('Magenta: higher');
		hydrogen.dispatchEvent(new Event('error'));
		await vi.waitFor(() => expect(container.textContent).toContain('Hydrogen overlay unavailable'));
		expect(container.querySelector('.map-base')).toBe(base);
		await page.getByRole('button', { name: 'Retry hydrogen overlay' }).click();
		await vi.waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2));
		const reloadedHydrogen = container.querySelector('.hydrogen-overlay')!;
		reloadedHydrogen.dispatchEvent(new Event('load'));
		await page.getByRole('button', { name: 'LROC + geology', exact: true }).click();
		expect(container.querySelector('.hydrogen-overlay')).toBe(reloadedHydrogen);
		expect(container.querySelector('.geology-overlay')?.getAttribute('src')).toContain(
			'layer=geology'
		);
		expect(
			container.querySelector('.geology-overlay')!.compareDocumentPosition(reloadedHydrogen) &
				Node.DOCUMENT_POSITION_FOLLOWING
		).toBeTruthy();
		container.querySelector('.geology-overlay')!.dispatchEvent(new Event('load'));
		await vi.waitFor(() =>
			expect(getComputedStyle(container.querySelector('.geology-overlay')!).visibility).toBe(
				'visible'
			)
		);
		await page.getByText('Map unit legend', { exact: true }).click();
		expect(container.querySelector('.legend')?.textContent).toContain('Ec');
		await page.getByRole('button', { name: 'LROC', exact: true }).click();
		expect(container.querySelector('.geology-overlay')).toBeNull();
		expect(container.querySelector('.hydrogen-overlay')).toBe(reloadedHydrogen);
		expect(getComputedStyle(reloadedHydrogen).visibility).toBe('visible');
		expect(container.querySelector('.map-base')).toBe(base);
	});

	it('shows both landing sites at global coordinates across layer changes', async () => {
		const { container } = await render(LandingAnalysis, { ...props(), alternative });
		await vi.waitFor(() => expect(container.querySelectorAll('.map-site')).toHaveLength(2));
		const marker = container.querySelector<HTMLElement>('[data-site="B"]')!;
		expect(marker.style.left).toBe('62.5%');
		expect(marker.textContent).toBe('Site B');
		await page.getByRole('button', { name: 'LROC + geology', exact: true }).click();
		const url = container.querySelector('.hydrogen-overlay')?.getAttribute('src');
		await page.getByRole('radio', { name: 'Site A', exact: true }).click();
		expect(container.querySelector('[data-site="B"]')).toBe(marker);
		expect(container.querySelector('.hydrogen-overlay')?.getAttribute('src')).toBe(url);
		expect(container.querySelector('[data-site="A"]')?.classList.contains('active')).toBe(true);
	});

	it('shows LOLA relief centred on the site and skips it outside the DEM', async () => {
		const { container } = await render(LandingAnalysis, props());
		const relief = container.querySelector<HTMLImageElement>('.relief')!;
		const src = relief.getAttribute('src')!;
		expect(src).toContain('LRO_LOLA_DEM_SPole75_30mp_v04/ImageServer/exportImage');
		expect(src).toContain('bbox=-42667,-12968,21333,19032');
		expect(src).toContain('size=1024,512');
		expect(decodeURIComponent(src)).toContain('"rasterFunction":"Hillshade"');
		expect(container.querySelector<HTMLElement>('.north')!.style.rotate).toBe('0deg');
		const marker = container.querySelector<HTMLElement>('.relief-site')!;
		expect(parseFloat(marker.style.left)).toBeCloseTo(66.667, 2);
		expect(marker.style.top).toBe('50%');
		expect(marker.textContent).toBe('Site A');
		expect(container.textContent).toContain('Loading shaded relief');
		expect(relief.style.visibility).toBe('hidden');
		relief.dispatchEvent(new Event('load'));
		await vi.waitFor(() => expect(relief.style.visibility).toBe('visible'));
		relief.dispatchEvent(new Event('error'));
		await vi.waitFor(() =>
			expect(container.textContent).toContain('Shaded relief unavailable')
		);
		await cleanup();
		const outside = await render(LandingAnalysis, {
			...props(),
			site: { latitude: -70, longitude: 30 }
		});
		expect(outside.container.querySelector('.relief')).toBeNull();
	});

	it.each([320, 1280])(
		'fits a %ipx viewport with a scrollable body and usable controls',
		async (width) => {
			await page.viewport(width, 896);
			const options = props();
			const { container } = await render(LandingAnalysis, options);
			await vi.waitFor(() => expect(container.textContent).toContain('96.6 ppm'));
			const panel = container.querySelector('aside')!.getBoundingClientRect();
			expect(panel.width).toBeCloseTo(Math.min(640, width - 32), 0);
			expect(getComputedStyle(container.querySelector('aside')!).maxHeight).toBe(
				`${896 - (width >= 1024 ? 18 : 22) * 16}px`
			);
			expect(panel.right).toBeLessThanOrEqual(width);
			expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
			const scroll = container.querySelector('.analysis-scroll')!;
			expect(scroll.scrollHeight).toBeGreaterThan(scroll.clientHeight);
			for (const control of container.querySelectorAll('button, select, summary')) {
				expect(control.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
			}
			await page.getByRole('button', { name: 'Close site analysis' }).click();
			expect(options.onclose).toHaveBeenCalledOnce();
		}
	);
});
