import { Clock, ClockRange, JulianDate, type Viewer } from 'cesium';
import { flushSync } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from 'vitest-browser-svelte';
import TimelinePanel from './TimelinePanel.svelte';

const start = JulianDate.fromIso8601('2026-11-14T00:00:00Z');
const hour = 3600;

async function setup(hours = 13) {
	vi.spyOn(JulianDate, 'now').mockImplementation(() =>
		JulianDate.addSeconds(start, 13 * hour, new JulianDate())
	);
	const clock = new Clock({
		startTime: JulianDate.clone(start),
		stopTime: JulianDate.addDays(start, 1, new JulianDate()),
		currentTime: JulianDate.addSeconds(start, hours * hour, new JulianDate()),
		clockRange: ClockRange.UNBOUNDED,
		multiplier: 1,
		shouldAnimate: true
	});
	const viewer = { clock, scene: { requestRender: vi.fn() } } as unknown as Viewer;
	const result = await render(TimelinePanel, { viewer });
	const slider = result.container.querySelector('input')!;

	function advanceTo(hours: number) {
		clock.currentTime = JulianDate.addSeconds(start, hours * hour, new JulianDate());
		clock.onTick.raiseEvent(clock);
		flushSync();
	}

	function click(label: string) {
		result.container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`)!.click();
		flushSync();
	}

	return { ...result, clock, slider, advanceTo, click };
}

afterEach(async () => {
	await cleanup();
	vi.restoreAllMocks();
});

describe('TimelinePanel playback window', () => {
	it('scrolls at 90% and keeps playing beyond the original end', async () => {
		const { clock, slider, advanceTo } = await setup();

		advanceTo(23);
		expect(Number(slider.value)).toBe(86400 * 0.9);
		advanceTo(49);
		expect(Number(slider.value)).toBe(86400 * 0.9);
		expect(clock.shouldAnimate).toBe(true);
		expect(JulianDate.secondsDifference(clock.currentTime, start)).toBe(49 * hour);
		expect(JulianDate.equals(clock.startTime, start)).toBe(true);
		expect(JulianDate.secondsDifference(clock.stopTime, start)).toBe(86400);
	});

	it('does not wrap to the start when playing beyond the original stop', async () => {
		const { clock, advanceTo, click } = await setup();
		advanceTo(25);
		click('Pause simulation');
		click('Play forward');

		expect(JulianDate.secondsDifference(clock.currentTime, start)).toBe(25 * hour);
		expect(clock.shouldAnimate).toBe(true);
	});

	it('clamps reverse playback at the original start and brings it into view', async () => {
		const { clock, slider, advanceTo, click } = await setup(49);
		click('Play backward');
		advanceTo(0.5);
		expect(Number(slider.value)).toBe(0.5 * hour);
		advanceTo(-1);

		expect(JulianDate.equals(clock.currentTime, start)).toBe(true);
		expect(clock.shouldAnimate).toBe(false);
		expect(slider.value).toBe('0');
	});

	it('does not jump to the old end when playing backward at the start', async () => {
		const { clock, click } = await setup(0);
		click('Play backward');

		expect(JulianDate.equals(clock.currentTime, start)).toBe(true);
		expect(clock.shouldAnimate).toBe(false);
	});

	it('seeks relative to the panned window without shifting it during scrubbing', async () => {
		const { clock, slider } = await setup(25);
		const windowStart = 25 * hour - 86400 * 0.9;

		slider.value = '86400';
		slider.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		expect(JulianDate.secondsDifference(clock.currentTime, start)).toBe(windowStart + 86400);
		expect(clock.shouldAnimate).toBe(false);
		expect(slider.value).toBe('86400');

		slider.value = '0';
		slider.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		expect(JulianDate.secondsDifference(clock.currentTime, start)).toBe(windowStart);
	});

	it('returns to now and resumes playback after scrolling several days ahead', async () => {
		const { clock, slider, container } = await setup(100);
		const nowButton = container.querySelector<HTMLButtonElement>(
			'button[title="Jump to current UTC"]'
		)!;

		expect(nowButton.disabled).toBe(false);
		nowButton.click();
		flushSync();
		expect(JulianDate.secondsDifference(clock.currentTime, start)).toBe(13 * hour);
		expect(Number(slider.value)).toBe(13 * hour);
		expect(clock.shouldAnimate).toBe(true);
	});

	it('brings external arrival-time jumps into view while paused in either direction', async () => {
		const { clock, slider, advanceTo } = await setup();
		clock.shouldAnimate = false;
		advanceTo(100);
		expect(Number(slider.value)).toBe(86400 * 0.9);
		expect(clock.shouldAnimate).toBe(false);
		advanceTo(25);
		expect(Number(slider.value)).toBe(86400 * 0.1);
		expect(clock.shouldAnimate).toBe(false);
	});

	it('keeps exactly one clock subscription while scrolling and cleans up on unmount', async () => {
		const { clock, advanceTo, unmount } = await setup();
		advanceTo(23);
		advanceTo(25);
		advanceTo(49);
		expect(clock.onTick.numberOfListeners).toBe(1);

		await unmount();
		expect(clock.onTick.numberOfListeners).toBe(0);
	});
});
