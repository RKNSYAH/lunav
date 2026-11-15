export const TIMELINE_DURATION_SECONDS = 86400;

const windowMilliseconds = TIMELINE_DURATION_SECONDS * 1000;
const tickMilliseconds = 15 * 60 * 1000;

export function panTimelineStart(
	start: number,
	current: number,
	minimum: number,
	direction: number
) {
	const offset = current - start;

	if (direction > 0 && offset > windowMilliseconds * 0.9) {
		return Math.max(minimum, current - windowMilliseconds * 0.9);
	}

	if (direction < 0 && offset < windowMilliseconds * 0.1) {
		return Math.max(minimum, current - windowMilliseconds * 0.1);
	}

	return Math.max(minimum, start);
}

export function createTimelineTicks(start: number) {
	// Anchor ticks to UTC quarter-hours, not to the moving window's start.
	const first = Math.ceil(start / tickMilliseconds);
	const last = Math.floor((start + windowMilliseconds) / tickMilliseconds);
	const firstMajor = Math.ceil(first / 16) * 16;

	return Array.from({ length: last - first + 1 }, (_, i) => {
		const index = first + i;
		const milliseconds = index * tickMilliseconds;

		return {
			index,
			milliseconds,
			left: ((milliseconds - start) / windowMilliseconds) * 100,
			major: index % 16 === 0,
			medium: index % 4 === 0,
			showDate: index === firstMajor || index % 96 === 0
		};
	});
}
