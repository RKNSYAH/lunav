import { describe, expect, it } from 'vitest';
import { createTimelineTicks, panTimelineStart, TIMELINE_DURATION_SECONDS } from './timeline';

const hour = 3600 * 1000;
const day = TIMELINE_DURATION_SECONDS * 1000;
const start = Date.UTC(2026, 10, 14);

describe('timeline auto-panning', () => {
	it('keeps the initial UTC day until the playhead passes 90%', () => {
		expect(panTimelineStart(start, start + day * 0.9, start, 1)).toBe(start);
	});

	it('scrolls forward with a fixed span and 10% of future time visible', () => {
		const current = start + 23 * hour;
		const next = panTimelineStart(start, current, start, 1);

		expect((current - next) / day).toBeCloseTo(0.9);
		expect(next + day - current).toBe(day * 0.1);
	});

	it('handles jumps several days beyond the original end', () => {
		const current = start + 5 * day;

		expect(panTimelineStart(start, current, start, 1)).toBe(current - day * 0.9);
	});

	it('does not jump back when reverse playback starts in the middle of the window', () => {
		expect(panTimelineStart(start + day, start + day * 1.5, start, -1)).toBe(start + day);
	});

	it('follows reverse playback without scrolling before the original start', () => {
		const current = start + day;
		expect(panTimelineStart(start + day, current, start, -1)).toBe(current - day * 0.1);
		expect(panTimelineStart(start, start, start, -1)).toBe(start);
		expect(panTimelineStart(start, start - hour, start, -1)).toBe(start);
	});
});

describe('timeline ticks', () => {
	it('starts with midnight and four-hour labels on the initial day', () => {
		const ticks = createTimelineTicks(start);

		expect(ticks).toHaveLength(97);
		expect(ticks[0]).toMatchObject({ milliseconds: start, left: 0, showDate: true });
		expect(ticks.filter((tick) => tick.major).map((tick) => tick.milliseconds)).toEqual(
			Array.from({ length: 7 }, (_, index) => start + index * 4 * hour)
		);
	});

	it('keeps ticks aligned to UTC while the window scrolls', () => {
		const windowStart = start + 2.12345 * hour;
		const ticks = createTimelineTicks(windowStart);

		expect(ticks).toHaveLength(96);
		for (const tick of ticks) {
			expect(tick.milliseconds % (15 * 60 * 1000)).toBe(0);
			expect(tick.left).toBeGreaterThanOrEqual(0);
			expect(tick.left).toBeLessThanOrEqual(100);
			if (tick.major) {
				expect(new Date(tick.milliseconds).getUTCHours() % 4).toBe(0);
			}
		}
	});

	it('marks the first major tick and midnight with a date after scrolling', () => {
		const ticks = createTimelineTicks(start + 18 * hour);

		expect(ticks.find((tick) => tick.major)).toMatchObject({
			milliseconds: start + 20 * hour,
			showDate: true
		});
		expect(ticks.find((tick) => tick.milliseconds === start + day)).toMatchObject({
			major: true,
			showDate: true
		});
	});
});
