/** Retry only explicit admission overload, never scientific-data failures.
 * Aborting a stale request also cancels its retry timer.
 */
export class AnalysisBusyError extends Error {
	constructor() {
		super('Scientific analysis is busy. Please retry shortly.');
	}
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
	signal.throwIfAborted();
	return new Promise((resolve, reject) => {
		const abort = () => {
			clearTimeout(timer);
			reject(signal.reason);
		};
		const timer = setTimeout(() => {
			signal.removeEventListener('abort', abort);
			resolve();
		}, ms);
		signal.addEventListener('abort', abort, { once: true });
	});
}

export async function fetchLandingAnalysis(
	url: string,
	body: string,
	signal: AbortSignal
): Promise<Response> {
	const deadline = Date.now() + 30_000;
	for (let attempt = 0; ; attempt++) {
		signal.throwIfAborted();
		const response = await fetch(url + '/landing_analysis', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			signal,
			body
		});
		const retryAfter = response.headers?.get('Retry-After');
		if (response.status !== 503 || !retryAfter) return response;
		await response.body?.cancel();
		const delay = /^\d+$/.test(retryAfter)
			? Number(retryAfter) * 1000
			: Date.parse(retryAfter) - Date.now();
		const pause = Math.max(250, delay);
		if (!Number.isFinite(pause) || attempt >= 6 || Date.now() + pause > deadline) {
			throw new AnalysisBusyError();
		}
		await wait(pause, signal);
	}
}
