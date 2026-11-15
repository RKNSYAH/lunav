<script lang="ts">
	let { weather }: { weather?: unknown } = $props();

	interface Weather {
		status: 'within_limits' | 'delay_risk' | 'not_assessed';
		reasons: string[];
		readings: Record<'wind_m_s' | 'gust_m_s' | 'precip_mm_1h' | 'temperature_c', number | null>;
		fetched_at: string | null;
	}

	function validated(value: unknown): Weather | null {
		if (!value || typeof value !== 'object') return null;
		const candidate = value as Weather;
		if (
			!['within_limits', 'delay_risk', 'not_assessed'].includes(candidate.status) ||
			!Array.isArray(candidate.reasons) ||
			!candidate.reasons.length ||
			!candidate.reasons.every((reason) => typeof reason === 'string') ||
			!candidate.readings ||
			typeof candidate.readings !== 'object' ||
			!['wind_m_s', 'gust_m_s', 'precip_mm_1h', 'temperature_c'].every((key) => {
				const reading = candidate.readings[key as keyof Weather['readings']];
				return (
					reading === null ||
					(typeof reading === 'number' &&
						Number.isFinite(reading) &&
						![-999, -888, -777, -666].includes(reading) &&
						(key === 'temperature_c' || reading >= 0))
				);
			}) ||
			!(candidate.fetched_at === null || typeof candidate.fetched_at === 'string')
		)
			return null;
		if (
			candidate.status === 'within_limits' &&
			Object.values(candidate.readings).some((reading) => reading === null)
		)
			return null;
		return candidate;
	}

	const forecast = $derived(validated(weather));
	const labels = {
		within_limits: 'Within limits',
		delay_risk: 'Potential delay risk',
		not_assessed: 'Not assessed'
	};
	const fields = [
		['wind_m_s', 'Wind (10 m)', 'm/s'],
		['gust_m_s', 'Gusts (10 m, 1h)', 'm/s'],
		['precip_mm_1h', 'Precipitation (1h)', 'mm'],
		['temperature_c', 'Temperature', '°C']
	] as const;
</script>

<span class="mt-2 block font-medium"
	>Launch weather: {forecast ? labels[forecast.status] : 'Not assessed'}</span
>
{#if forecast}
	{#each fields as [key, label, unit]}
		{#if forecast.readings[key] !== null}
			<span class="block">{label}: {forecast.readings[key]?.toFixed(1)} {unit}</span>
		{/if}
	{/each}
	{#each forecast.reasons as reason}
		<span class="block">{reason}</span>
	{/each}
{:else}
	<span class="block">Forecast unavailable. Search again to retry.</span>
{/if}
