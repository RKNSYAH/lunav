<script lang="ts">
	import { getAbortSignal, onMount, untrack } from 'svelte';
	import { demReliefUrl, SITE_LEFT_PERCENT } from '../rendering/demRelief';
	import { AnalysisBusyError, fetchLandingAnalysis } from './landingAnalysisRequest';

	type Point = { latitude: number; longitude: number };
	type Window = { start_hour: number; end_hour: number; visible: boolean | null };
	type Visibility = {
		visible_hours: number;
		unknown_hours: number;
		windows: Window[];
		next_loss_hour: number | null;
	};
	type Analysis = {
		lat: number;
		lon: number;
		start_utc: string;
		duration_hours: number;
		elevation_m: number | null;
		slope_deg: number | null;
		slope_baseline_m: number | null;
		sunlight: Visibility;
		earth_visibility: Visibility;
		both_visible: Visibility;
		bounds: number[];
		hydrogen: {
			value_ppm: number;
			sample_lat: number;
			sample_lon: number;
			grid_spacing_deg: number;
			range_ppm: number[];
		} | null;
		geology: {
			code: string;
			name: string;
			description: string;
			interpretation: string;
			color: string;
		} | null;
		geology_legend: { code: string; name: string; color: string }[];
		warnings: string[];
	};
	let {
		site,
		alternative = null,
		arrivalEt,
		duration = $bindable(120),
		apiUrl,
		onclose,
		oncompare,
		onpickalternative
	}: {
		site: Point;
		alternative?: Point | null;
		arrivalEt: number;
		duration?: number;
		apiUrl: string;
		onclose: () => void;
		oncompare: (point: Point) => void;
		onpickalternative: () => void;
	} = $props();
	let tab = $state<'Detail' | 'Compare'>('Detail');
	let active = $state<'A' | 'B'>('A');
	let layer = $state<'context' | 'geology'>('context');
	let retry = $state(0);
	let analysisRetry = $state(0);
	let results = $state.raw<(Analysis | null)[]>([null, null]);
	let errors = $state<(string | null)[]>([null, null]);
	let pending = $state([false, false]);
	const loading = $derived(pending.some(Boolean));
	const completed = new Map<string, { result: Analysis; expires: number }>();
	let latitude = $state<number | undefined>(undefined);
	let longitude = $state<number | undefined>(undefined);
	let mapError = $state(false);
	let mapLoaded = $state(false);
	let reliefLoaded = $state(false);
	let reliefError = $state(false);
	let hydrogenLoaded = $state(false);
	let hydrogenError = $state(false);
	let detailTab: HTMLButtonElement;
	let compareTab: HTMLButtonElement;
	const current = $derived(active === 'B' && alternative ? alternative : site);
	const index = $derived(active === 'B' && alternative ? 1 : 0);
	const data = $derived(results[index]);
	const mapUrl = $derived(
		`${apiUrl}/landing_map?${new URLSearchParams({
			layer: 'geology',
			v: '3'
		})}`
	);
	const hydrogenUrl = $derived(`${apiUrl}/landing_map?layer=hydrogen&v=3`);
	const mapSites = $derived([
		{ label: 'A', point: site },
		...(alternative ? [{ label: 'B', point: alternative }] : [])
	]);
	const relief = $derived(demReliefUrl(current.latitude, current.longitude));

	function coordinates(point: Point) {
		return `${Math.abs(point.latitude).toFixed(3)}° ${point.latitude < 0 ? 'S' : 'N'} / ${Math.abs(point.longitude).toFixed(3)}° ${point.longitude < 0 ? 'W' : 'E'}`;
	}
	function hours(value: Visibility | undefined) {
		return value
			? `${value.visible_hours} h${value.unknown_hours ? ` (+${value.unknown_hours} h unknown)` : ''}`
			: 'Unavailable';
	}
	function number(value: number | null | undefined, suffix: string, scale = 1) {
		return value == null ? 'Unavailable' : `${(value / scale).toFixed(1)}${suffix}`;
	}
	function changeTab(event: KeyboardEvent) {
		if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
		event.preventDefault();
		tab =
			event.key === 'Home'
				? 'Detail'
				: event.key === 'End'
					? 'Compare'
					: tab === 'Detail'
						? 'Compare'
						: 'Detail';
		(tab === 'Detail' ? detailTab : compareTab).focus();
	}
	function compareCoordinates(event: SubmitEvent) {
		event.preventDefault();
		if (latitude === undefined || longitude === undefined) return;
		oncompare({ latitude, longitude });
		active = 'B';
	}
	onMount(() => {
		if (alternative) {
			tab = 'Compare';
			active = 'B';
			compareTab.focus();
		} else detailTab.focus();
	});

	async function loadSite(
		point: Point | null, i: number, et: number, duration_hours: number,
		url: string, signal: AbortSignal
	) {
		errors[i] = null;
		if (!point) {
			results = results.map((value, j) => j === i ? null : value);
			pending[i] = false;
			return;
		}
		const key = JSON.stringify([url, point.latitude, point.longitude, et, duration_hours]);
		const cached = completed.get(key);
		if (cached && cached.expires > Date.now()) {
			completed.delete(key);
			completed.set(key, cached);
			results = results.map((value, j) => j === i ? cached.result : value);
			pending[i] = false;
			return;
		}
		results = results.map((value, j) => j === i ? null : value);
		pending[i] = true;
				try {
					const response = await fetchLandingAnalysis(
						url, JSON.stringify({ lat: point.latitude, lon: point.longitude, et, duration_hours }), signal
					);
					if (!response.ok) throw new Error('Analysis request failed');
					const result: Analysis = await response.json();
					if (
						result.lat !== point.latitude ||
						result.lon !== point.longitude ||
						result.duration_hours !== duration_hours ||
						!Array.isArray(result.bounds) ||
						result.bounds.length !== 4 ||
						!result.bounds.every(Number.isFinite) ||
						typeof result.start_utc !== 'string' ||
						!Number.isFinite(Date.parse(result.start_utc)) ||
						!Array.isArray(result.geology_legend) ||
						!Array.isArray(result.warnings) ||
						![result.sunlight, result.earth_visibility, result.both_visible].every(
							(value) =>
								value &&
								Number.isFinite(value.visible_hours) &&
								Number.isFinite(value.unknown_hours) &&
								value.visible_hours >= 0 &&
								value.unknown_hours >= 0 &&
								value.visible_hours + value.unknown_hours <= duration_hours &&
								Array.isArray(value.windows) &&
								value.windows.every(
									(window) =>
										window &&
										Number.isFinite(window.start_hour) &&
										Number.isFinite(window.end_hour) &&
										window.start_hour >= 0 &&
										window.end_hour <= duration_hours &&
										window.start_hour < window.end_hour &&
										(window.visible === null || typeof window.visible === 'boolean')
								)
						)
					) {
						throw new Error('Invalid analysis response');
					}
					if (!signal.aborted) {
						results = results.map((value, j) => (j === i ? result : value));
						// Do not freeze transient storage failures into the UI cache.
						if (result.warnings.length === 0) {
							completed.set(key, { result, expires: Date.now() + 5 * 60_000 });
							while (completed.size > 8) completed.delete(completed.keys().next().value!);
						}
					}
				} catch (error) {
					if (!signal.aborted)
						errors[i] = error instanceof AnalysisBusyError
							? error.message
							: `Site ${i === 0 ? 'A' : 'B'} analysis could not be loaded. Retry the analysis.`;
				} finally {
					if (!signal.aborted) pending[i] = false;
				}
	}

	// Independent lifecycles: adding/changing B must not cancel a running A.
	$effect(() => {
		const point = site, et = arrivalEt, hours = duration, url = apiUrl;
		void analysisRetry;
		const signal = getAbortSignal();
		untrack(() => void loadSite(point, 0, et, hours, url, signal));
	});
	$effect(() => {
		const point = alternative, et = arrivalEt, hours = duration, url = apiUrl;
		void analysisRetry;
		const signal = getAbortSignal();
		untrack(() => void loadSite(point, 1, et, hours, url, signal));
	});
	$effect(() => {
		void mapUrl;
		void layer;
		void retry;
		mapError = false;
		mapLoaded = false;
	});
	$effect(() => {
		void relief;
		reliefLoaded = false;
		reliefError = false;
	});
	$effect(() => {
		void hydrogenUrl;
		void retry;
		hydrogenLoaded = false;
		hydrogenError = false;
	});
</script>

<svelte:window
	onkeydown={(event) => {
		if (event.key === 'Escape') onclose();
	}}
/>

<aside
	class="analysis pointer-events-auto relative flex max-h-[calc(100dvh-22rem)] w-[min(40rem,calc(100vw-2rem))] flex-col border border-(--rule) bg-(--panel) text-[0.8125rem] text-[#f0f3f4] [--font-mono:ui-monospace,monospace] [--muted:#b6c1c6] [--panel:#101617] [--rule:#626d70] before:pointer-events-none before:absolute before:-top-px before:-right-px before:size-[1.2rem] before:bg-[linear-gradient(45deg,transparent_48%,var(--rule)_49%,var(--rule)_52%,var(--panel)_53%)] before:content-[''] **:focus-visible:outline-2 **:focus-visible:outline-offset-3 **:focus-visible:outline-white lg:max-h-[calc(100dvh-18rem)] [&_:is(th,td)]:border-b [&_:is(th,td)]:border-(--rule) [&_:is(th,td)]:px-1 [&_:is(th,td)]:py-[0.6rem] [&_:is(th,td)]:text-left [&_:is(th,td)]:font-normal [&_:is(th,td)]:[overflow-wrap:anywhere] [&_button]:min-h-11 [&_button]:cursor-pointer [&_caption]:mb-[0.6rem] [&_caption]:text-left [&_caption]:text-(--muted) [&_h3]:font-[inherit] [&_h3]:text-[0.8125rem] [&_h3]:text-(--muted) [&_summary]:min-h-11 [&_summary]:cursor-pointer [&_summary]:content-center [&_table]:my-4 [&_table]:w-full [&_table]:table-fixed [&_table]:border-collapse [&_table]:text-xs [&_th]:text-(--muted)"
	aria-labelledby="analysis-title"
>
	<header class="shrink-0 px-5 pt-3 pb-[1.15rem] max-[400px]:px-[0.85rem]">
		<div class="flex items-center justify-between gap-3">
			<p class="font-mono text-[0.6875rem] tracking-[0.07em] text-(--muted)">LOCATION DETAILS</p>
			<button
				type="button"
				class="min-w-11 text-[1.5rem]"
				aria-label="Close site analysis"
				onclick={onclose}>×</button
			>
		</div>
		<div class="flex items-center justify-between gap-3">
			<h2 id="analysis-title" class="mt-1 mb-[0.65rem] text-[1.4rem] leading-[1.3]">
				Landing region
			</h2>
			<span class="font-mono text-[0.6875rem] text-(--muted)">SITE {active}</span>
		</div>
		<p class="coordinates font-mono text-[0.75rem] text-(--muted)">{coordinates(current)}</p>
	</header>
	<div
		class="flex shrink-0 gap-6 border-y border-(--rule) px-5 max-[400px]:px-[0.85rem]"
		role="tablist"
		aria-label="Site analysis views"
	>
		<button
			class="relative text-(--muted) aria-selected:text-white aria-selected:after:absolute aria-selected:after:inset-x-0 aria-selected:after:bottom-0 aria-selected:after:border-b-2 aria-selected:after:border-white aria-selected:after:content-['']"
			bind:this={detailTab}
			type="button"
			id="analysis-detail"
			role="tab"
			aria-selected={tab === 'Detail'}
			tabindex={tab === 'Detail' ? 0 : -1}
			onkeydown={changeTab}
			onclick={() => (tab = 'Detail')}>Detail</button
		>
		<button
			class="relative text-(--muted) aria-selected:text-white aria-selected:after:absolute aria-selected:after:inset-x-0 aria-selected:after:bottom-0 aria-selected:after:border-b-2 aria-selected:after:border-white aria-selected:after:content-['']"
			bind:this={compareTab}
			type="button"
			id="analysis-compare"
			role="tab"
			aria-selected={tab === 'Compare'}
			tabindex={tab === 'Compare' ? 0 : -1}
			onkeydown={changeTab}
			onclick={() => (tab = 'Compare')}>Compare</button
		>
	</div>
	<div
		class="analysis-scroll min-h-0 [scrollbar-width:thin] [scrollbar-color:#9ba6aa_var(--panel)] overflow-y-auto overscroll-contain px-5 pb-5 max-[400px]:px-[0.85rem]"
	>
		<div class="flex flex-wrap items-center gap-2 py-2 text-(--muted)">
			<label for="stay-duration">Surface stay</label>
			<select
				id="stay-duration"
				class="min-h-11 cursor-pointer border border-(--rule) bg-(--panel) px-2 text-white"
				bind:value={duration}
				><option value={24}>24 h</option><option value={72}>72 h</option><option value={120}
					>120 h</option
				><option value={168}>168 h</option></select
			>
			{#if alternative}<fieldset class="ml-auto flex gap-3">
					<legend class="sr-only">Displayed site</legend>{#each ['A', 'B'] as slot}<label
							class="flex min-h-11 items-center gap-[0.3rem]"
							><input type="radio" name="analysis-site" value={slot} bind:group={active} />Site {slot}</label
						>{/each}
				</fieldset>{/if}
		</div>
		{#if loading}<p role="status" class="my-4 leading-[1.6]">
				Calculating terrain horizons and regional context…
			</p>{/if}
		{#each (tab === 'Compare' ? errors : [errors[index]]).filter(Boolean) as error}<p
				role="alert"
				class="my-4 leading-[1.6]"
			>
				{error}
			</p>{/each}
		{#if tab === 'Compare' ? errors.some(Boolean) : errors[index]}<button
				type="button"
				class="w-full border border-[#929da1] bg-transparent p-[0.6rem] hover:bg-[#303a3e]"
				onclick={() => analysisRetry++}>Retry analysis</button
			>{/if}
		<div
			role="tabpanel"
			aria-labelledby={tab === 'Detail' ? 'analysis-detail' : 'analysis-compare'}
			tabindex="0"
		>
			{#if tab === 'Detail'}
				{#if data}
					<div
						class="grid grid-cols-2 gap-4 pt-4 pb-5 [&>div+div]:border-l [&>div+div]:border-(--rule) [&>div+div]:pl-4"
					>
						{#each [{ label: 'Sunlight', value: data.sunlight }, { label: 'Earth visibility', value: data.earth_visibility }] as metric, i}
							<div>
								<h3>{metric.label}</h3>
								<p>
									<strong class="text-[2rem] font-normal tabular-nums"
										>{metric.value.visible_hours}</strong
									><span class="text-[0.8125rem] text-(--muted)"> / {duration} h</span>
								</p>
								<div class="meter mt-[0.65rem] h-[5px] bg-(--rule)" aria-hidden="true">
									<span
										class={[
											'block h-full',
											i === 1
												? 'bg-[repeating-linear-gradient(90deg,#edf2f5_0_2px,#101617_2px_4px)]'
												: 'bg-[#edf2f5]'
										]}
										style:width={`${(metric.value.visible_hours / duration) * 100}%`}
									></span>
								</div>
								{#if metric.value.unknown_hours}<small>{metric.value.unknown_hours} h unknown</small
									>{/if}
							</div>
						{/each}
					</div>
					<section class="border-y border-(--rule) py-5">
						<div class="mb-4 flex items-center justify-between gap-3 text-(--muted)">
							<h3>Surface windows</h3>
							<span>{duration} h stay</span>
						</div>
						{#each [{ label: 'Sunlight', value: data.sunlight }, { label: 'Earth visibility', value: data.earth_visibility }] as row, i}
							<div
								class="my-[0.6rem] grid grid-cols-[6rem_minmax(0,1fr)_2.5rem] items-center gap-[0.65rem] max-[400px]:grid-cols-[5rem_minmax(0,1fr)_2rem] max-[400px]:gap-[0.4rem]"
							>
								<span class="text-[0.75rem] text-(--muted)">{row.label}</span>
								<div class="window-track relative h-2 bg-(--rule)" aria-hidden="true">
									{#each row.value.windows as window}<span
											class={[
												'absolute h-full',
												window.visible === null
													? 'bg-[repeating-linear-gradient(135deg,#edf2f5_0_1px,#101617_1px_4px)]'
													: window.visible
														? i === 1
															? 'bg-[repeating-linear-gradient(90deg,#edf2f5_0_2px,#101617_2px_4px)]'
															: 'bg-[#edf2f5]'
														: ''
											]}
											style:left={`${(window.start_hour / duration) * 100}%`}
											style:width={`${((window.end_hour - window.start_hour) / duration) * 100}%`}
										></span>{/each}
								</div>
								<b class="text-right font-mono text-[0.6875rem] font-normal"
									>{row.value.visible_hours} h</b
								>
							</div>
						{/each}
						<div
							class="mr-[3.15rem] ml-[6.65rem] flex justify-between font-mono text-[0.625rem] text-(--muted) max-[400px]:mr-[2.4rem] max-[400px]:ml-[5.4rem]"
							aria-hidden="true"
						>
							<span>0 h</span><span>{duration / 2} h</span><span>{duration} h</span>
						</div>
						<p class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)">
							Solid: sunlight · Striped: Earth · Hatched: unknown
						</p>
					</section>
					<dl
						class="mt-5 mb-[0.65rem] flex flex-wrap gap-x-4 gap-y-2 [&_dd]:font-mono [&_dt]:text-(--muted) [&>div]:flex [&>div]:gap-[0.4rem]"
					>
						<div>
							<dt>Slope</dt>
							<dd>{number(data.slope_deg, '°')}</dd>
						</div>
						<div>
							<dt>Elevation</dt>
							<dd>{number(data.elevation_m, ' km', 1000)}</dd>
						</div>
						<div>
							<dt>Both visible</dt>
							<dd>{hours(data.both_visible)}</dd>
						</div>
					</dl>
					<div
						class="flex flex-wrap items-center justify-between gap-3 pb-4 font-mono text-[0.625rem] text-(--muted)"
					>
						<span>ASSUMED LANDING / UTC</span><time datetime={data.start_utc}
							>{data.start_utc.replace('T', ' ').replace('Z', '')}</time
						>
					</div>
					<details class="border-t border-(--rule) py-3 [&_p]:my-2">
						<summary>Next loss events</summary
						>{#each [{ label: 'Sunlight', value: data.sunlight }, { label: 'Earth visibility', value: data.earth_visibility }] as row}<p
							>
								{row.label}: {row.value.next_loss_hour == null
									? 'No known loss transition in this stay.'
									: `loss near +${row.value.next_loss_hour} h.`}
							</p>{/each}
						<table>
							<caption>Surface windows, hours after landing</caption><thead
								><tr
									><th scope="col">Target</th><th scope="col">Hours</th><th scope="col">State</th
									></tr
								></thead
							><tbody
								>{#each [{ label: 'Sun', value: data.sunlight }, { label: 'Earth', value: data.earth_visibility }] as row}{#each row.value.windows as window}<tr
											><th scope="row">{row.label}</th><td>{window.start_hour}–{window.end_hour}</td
											><td
												>{window.visible === null
													? 'Unknown'
													: window.visible
														? 'Visible'
														: 'Blocked'}</td
											></tr
										>{/each}{/each}</tbody
							>
						</table>
					</details>
				{:else if !loading && !errors[index]}<p class="my-4 leading-[1.6]">
						Select a flight to calculate the landing region at arrival.
					</p>{/if}
			{:else}

				<form onsubmit={compareCoordinates}>
					<fieldset class="my-4 min-w-0">
						<legend>Alternative site B</legend>
						<div class="mt-[0.65rem] grid grid-cols-2 gap-3">
							<label for="alternative-lat" class="grid gap-[0.4rem] text-(--muted)"
								>Latitude (° N)<input
									class="min-h-11 w-full min-w-0 border border-(--rule) bg-(--panel) p-2 text-white"
									id="alternative-lat"
									type="number"
									min="-90"
									max="90"
									step="any"
									required
									bind:value={latitude}
								/></label
							><label for="alternative-lon" class="grid gap-[0.4rem] text-(--muted)"
								>Longitude (° E)<input
									class="min-h-11 w-full min-w-0 border border-(--rule) bg-(--panel) p-2 text-white"
									id="alternative-lon"
									type="number"
									min="-180"
									max="180"
									step="any"
									required
									bind:value={longitude}
								/></label
							>
						</div>
					</fieldset>
					<button
						class="mb-[0.65rem] w-full border border-[#929da1] bg-transparent p-[0.6rem] hover:bg-[#303a3e]"
						type="submit">Analyze site B</button
					><button
						class="mb-[0.65rem] w-full border border-[#929da1] bg-transparent p-[0.6rem] hover:bg-[#303a3e]"
						type="button"
						onclick={onpickalternative}>Pick alternative on Moon</button
					>
				</form>
				{#if alternative}<p class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)">
						Site B: {coordinates(alternative)}
					</p>{/if}
				{#if results[0] && results[1]}
					<table class="comparison">
						<caption>Landing-site comparison</caption><thead
							><tr
								><th scope="col">Measure</th><th scope="col">Site A</th><th scope="col">Site B</th
								></tr
							></thead
						><tbody>
							{#each ['Sunlight', 'Earth visibility', 'Both visible', 'Slope', 'Elevation', 'Hydrogen', 'Geologic unit'] as label, i}<tr
									><th scope="row">{label}</th>{#each results as result}<td
											>{#if result}{i === 0
													? hours(result.sunlight)
													: i === 1
														? hours(result.earth_visibility)
														: i === 2
															? hours(result.both_visible)
															: i === 3
																? number(result.slope_deg, '°')
																: i === 4
																	? number(result.elevation_m, ' km', 1000)
																	: i === 5
																		? number(result.hydrogen?.value_ppm, ' ppm')
																		: (result.geology?.code ?? 'Unmapped')}{/if}</td
										>{/each}</tr
								>{/each}
						</tbody>
					</table>
				{:else if !alternative}<p class="my-4 leading-[1.6]">
						Choose site B to compare sunlight, communications, terrain, hydrogen and geology.
					</p>{/if}
			{/if}
		</div>
		{#if relief}
			<section class="border-t border-(--rule) py-3">
				<div class="mb-4 flex items-center justify-between gap-3 text-(--muted)">
					<h3>Site relief</h3>
					<span class="font-mono text-[0.6875rem] text-(--muted)">SITE {active}</span>
				</div>
				<div
					class="relative isolate overflow-hidden border border-(--rule) bg-[#0a0e0f] max-w-[22rem]"
					role="img"
					aria-label={`LOLA shaded relief, 64 by 32 kilometres, with site ${active} at ${coordinates(current)}. North points ${Math.round(current.longitude)}° clockwise from up.`}
				>
					<img
						class="relief block aspect-[2/1] w-full"
						src={relief}
						alt=""
						width="1024"
						height="512"
						decoding="async"
						style:visibility={reliefLoaded && !reliefError ? 'visible' : 'hidden'}
						onload={() => (reliefLoaded = true)}
						onerror={() => (reliefError = true)}
					/>
					<span
						class="relief-site absolute z-1 size-[0.6rem] -translate-x-1/2 -translate-y-1/2"
						style:left={`${SITE_LEFT_PERCENT}%`}
						style:top="50%"
						aria-hidden="true"><i
							class="block size-full border-2 border-white bg-[#101617]/50 outline-1 outline-[#101617]"
						></i><b
							class="absolute bottom-[0.35rem] left-[0.7rem] bg-[#101617] px-[0.35rem] py-[0.2rem] text-[0.625rem] whitespace-nowrap text-white"
							>Site {active}</b
						></span
					>
					<span
						class="north pointer-events-none absolute top-2 right-2 grid size-6 place-items-center rounded-full bg-[#101617]/80 font-mono text-[0.625rem] text-white"
						style:rotate={`${current.longitude}deg`}
						aria-hidden="true">N</span
					>
				</div>
				{#if reliefError}<p role="status" class="my-[0.6rem] leading-[1.6]">
						Shaded relief unavailable; the remaining panels are unaffected.
					</p>{:else if !reliefLoaded}<p role="status" class="my-[0.6rem] leading-[1.6]">
						Loading shaded relief…
					</p>{/if}
			</section>
		{/if}
		<section class="border-t border-(--rule) py-3">
			<div class="mb-4 flex items-center justify-between gap-3 text-(--muted)">
				<h3>Global context</h3>
				<span class="font-mono text-[0.6875rem] text-(--muted)">SITE {active}</span>
			</div>
			<div class="mb-3 flex gap-2" aria-label="Map base">
				{#each [{ id: 'context', label: 'LROC' }, { id: 'geology', label: 'LROC + geology' }] as option}<button
						class="flex-1 border border-(--rule) px-[0.6rem] py-1 hover:bg-[#303a3e] aria-pressed:border-white aria-pressed:underline aria-pressed:underline-offset-4"
						type="button"
						aria-pressed={layer === option.id}
						onclick={() => (layer = option.id as typeof layer)}>{option.label}</button
					>{/each}
			</div>
			<div
				class="relative isolate border border-(--rule)"
				role="img"
				aria-label={`Global lunar map, hydrogen overlay on ${layer === 'context' ? 'LROC' : 'LROC and geologic'} base. ${mapSites.map((marker) => `Site ${marker.label}: ${coordinates(marker.point)}`).join('. ')}`}
			>
				<img
					class="map-base block h-auto w-full brightness-[0.72]"
					src="/textures/lroc_color_2k.jpg"
					alt=""
					width="2000"
					height="1000"
				/>
				{#if layer === 'geology'}{#key mapUrl + retry}<img
							class="map-overlay geology-overlay pointer-events-none absolute inset-0 block h-auto w-full"
							src={mapUrl + `&retry=${retry}`}
							alt=""
							width="1440"
							height="720"
							style:visibility={mapLoaded && !mapError ? 'visible' : 'hidden'}
							onload={() => (mapLoaded = true)}
							onerror={() => (mapError = true)}
						/>{/key}{/if}
				{#key hydrogenUrl + retry}<img
						class="map-overlay hydrogen-overlay pointer-events-none absolute inset-0 block h-auto w-full"
						src={hydrogenUrl + `&retry=${retry}`}
						alt=""
						width="1440"
						height="720"
						style:visibility={hydrogenLoaded && !hydrogenError ? 'visible' : 'hidden'}
						onload={() => (hydrogenLoaded = true)}
						onerror={() => (hydrogenError = true)}
					/>{/key}
				{#each mapSites as marker}
					<span
						class="map-site absolute z-1 size-[0.6rem] -translate-x-1/2 -translate-y-1/2 [&.active_b]:underline [&.active_b]:underline-offset-3 [&.label-below_b]:top-[0.6rem] [&.label-below_b]:bottom-auto [&.label-left_b]:right-[0.7rem] [&.label-left_b]:left-auto"
						data-site={marker.label}
						class:active={active === marker.label}
						class:label-left={marker.point.longitude > 120}
						class:label-below={marker.point.latitude > 60}
						style:left={`${((marker.point.longitude + 180) / 360) * 100}%`}
						style:top={`${((90 - marker.point.latitude) / 180) * 100}%`}
						aria-hidden="true"
						><i
							class="block size-full border-2 border-white bg-[#101617]/50 outline-1 outline-[#101617]"
						></i><b
							class="absolute bottom-[0.35rem] left-[0.7rem] bg-[#101617] px-[0.35rem] py-[0.2rem] text-[0.625rem] whitespace-nowrap text-white"
							>Site {marker.label}</b
						></span
					>
				{/each}
			</div>
			{#if hydrogenError}<p role="status">
					Hydrogen overlay unavailable. <button
						type="button"
						class="underline"
						onclick={() => retry++}>Retry hydrogen overlay</button
					>
				</p>{:else if !hydrogenLoaded}<p role="status">Loading hydrogen overlay…</p>{/if}
			{#if layer === 'geology'}
				{#if mapError}<p role="status">
						Geology overlay unavailable; other map layers remain visible. <button
							type="button"
							class="underline"
							onclick={() => retry++}>Retry geology overlay</button
						>
					</p>{:else if !mapLoaded}<p role="status">Loading {layer} overlay…</p>{/if}
			{/if}
			<p class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)">
				North up · Hydrogen over LROC{layer === 'geology'
					? ' + geology'
					: ''}.
			</p>
			{#if data?.hydrogen}<p class="mt-[0.85rem] flex items-baseline justify-between gap-3">
					<span class="shrink-0 text-(--muted)">Hydrogen</span><b class="text-right font-normal"
						>{number(data.hydrogen.value_ppm, ' ppm')}</b
					>
				</p>{/if}
			{#if data?.geology}<p class="mt-[0.85rem] flex items-baseline justify-between gap-3">
					<span class="shrink-0 text-(--muted)">Geologic unit</span><b
						class="text-right font-normal">{data.geology.code} · {data.geology.name}</b
					>
				</p>
				<p class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)">
					{data.geology.description}
				</p>
				{:else if data}<p class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)">
					No mapped geologic unit at this point.
				</p>{/if}
			{#if layer === 'geology' && data}<details>
					<summary>Map unit legend</summary>
					<ul class="legend">
						{#each data.geology_legend as unit}<li class="my-2 flex items-center gap-2">
								<span
									class="size-4 shrink-0 border border-white"
									style:background={unit.color}
									aria-hidden="true"
								></span><b>{unit.code}</b>
								{unit.name}
							</li>{/each}
					</ul>
				</details>{/if}
			{#if data?.hydrogen}<h4 class="mt-4 text-xs">Hydrogen abundance (ppm)</h4>
				<div
					class="mt-3 h-3 border border-(--rule) bg-[linear-gradient(to_right_in_srgb,rgb(30_42_130/0),rgb(0_114_225/0.014),rgb(0_220_239/0.11),rgb(143_61_243/0.372),rgb(246_0_242/0.882))]"
					aria-hidden="true"
				></div>
				<div class="mt-1 flex justify-between font-mono text-[0.625rem] text-(--muted)">
					{#each [0, 0.25, 0.5, 0.75, 1] as fraction}<span
							>{(
								data.hydrogen.range_ppm[0] +
								fraction * (data.hydrogen.range_ppm[1] - data.hydrogen.range_ppm[0])
							).toFixed(1)}</span
						>{/each}
				</div>
				<p class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)">
					Blue: lower · Cyan: middle · Magenta: higher. Lower values are faint on both bases.
					Interpolated 0.5° samples; contour levels are spaced at 1/12 of the global range and shown
					above 60% of that range.
				</p>{/if}
		</section>
		{#if tab === 'Detail'}<button
				type="button"
				class="my-4 w-full border border-[#929da1] bg-transparent p-[0.6rem] hover:bg-[#303a3e]"
				onclick={() => {
					tab = 'Compare';
					compareTab.focus();
				}}>Compare an alternative <span class="ml-2" aria-hidden="true">⇄</span></button
			>{/if}
		{#if data}{#each data.warnings as warning}<p
					class="my-[0.6rem] text-[0.6875rem] leading-[1.6] text-(--muted)"
				>
					{warning}
				</p>{/each}{/if}
	</div>
</aside>
