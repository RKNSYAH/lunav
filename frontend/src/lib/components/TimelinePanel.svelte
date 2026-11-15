<script lang="ts">
    import { untrack } from "svelte";
    import { JulianDate, type Viewer } from "cesium";
    import { createTimelineTicks, panTimelineStart, TIMELINE_DURATION_SECONDS } from "./timeline";

    let {viewer}: {viewer: Viewer} = $props();

    let elapsed = $state(0)
    const duration = TIMELINE_DURATION_SECONDS
    let playing = $state(true)
    let speed = $state(1)
    let direction = $state(1)
    let startMilliseconds = $state(0)
    let currentMilliseconds = $state(0)
    let canJumpToNow = $state(false)

    const speeds = [1, 10, 60, 600, 3600, 86400]

    const dateFormatter = new Intl.DateTimeFormat('en-GB', {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        timeZone: 'UTC'
    });

    const shortDateFormatter = new Intl.DateTimeFormat('en-GB', {
        timeZone: 'UTC',
        day: '2-digit',
        month: 'short',
    })

    const timeFormatter = new Intl.DateTimeFormat('en-GB', {
        timeZone: 'UTC',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hourCycle: 'h23'
    })

    const tickFormatter = new Intl.DateTimeFormat('en-GB', {
        timeZone: 'UTC',
        hour: '2-digit',
        minute: '2-digit',
        hourCycle: 'h23'
    })

    let progress = $derived(Math.max(0, Math.min(1, elapsed / duration)) * 100);
    let dateLabel = $derived(dateFormatter.format(currentMilliseconds).toUpperCase());
    let timeLabel = $derived(timeFormatter.format(currentMilliseconds).toUpperCase());
    let isoTime = $derived(new Date(currentMilliseconds).toISOString())

    let ticks = $derived(
        createTimelineTicks(startMilliseconds).map((tick) => ({
            ...tick,
            label: tick.showDate
                ? `${shortDateFormatter.format(tick.milliseconds).toUpperCase()} ${tickFormatter.format(tick.milliseconds)}`
                : tickFormatter.format(tick.milliseconds)
        }))
    )

    function syncClock(followPlayback = true) {
        const clock = viewer.clock
        const now = JulianDate.now()

        // Keep the original start as a hard lower bound, even after the ruler pans.
        if (JulianDate.lessThanOrEquals(clock.currentTime, clock.startTime)) {
            clock.currentTime = JulianDate.clone(clock.startTime)
            startMilliseconds = JulianDate.toDate(clock.startTime).getTime()
            if (clock.multiplier < 0) {
                clock.shouldAnimate = false
            }
        }

        currentMilliseconds = JulianDate.toDate(clock.currentTime).getTime()
        playing = clock.shouldAnimate
        speed = Math.abs(clock.multiplier)
        direction = clock.multiplier < 0 ? -1 : 1

        const outsideWindow = currentMilliseconds < startMilliseconds ||
            currentMilliseconds > startMilliseconds + duration * 1000;
        if (followPlayback && (playing || outsideWindow)) {
            startMilliseconds = panTimelineStart(
                startMilliseconds,
                currentMilliseconds,
                JulianDate.toDate(clock.startTime).getTime(),
                outsideWindow ? (currentMilliseconds < startMilliseconds ? -1 : 1) : direction
            )
        }

        elapsed = Math.max(0, Math.min(duration, (currentMilliseconds - startMilliseconds) / 1000))
        canJumpToNow = JulianDate.greaterThanOrEquals(now, clock.startTime)
    }

    $effect(() => {
        if (!viewer) return;
        const clock = viewer.clock

        untrack(() => {
            startMilliseconds = JulianDate.toDate(clock.startTime).getTime()
            syncClock()
        })

        return clock.onTick.addEventListener(() => syncClock())
    })

    function play(playDirection: number) {
        const clock = viewer.clock
        clock.multiplier = playDirection * Math.max(1, speed)
        clock.shouldAnimate = true
        syncClock()
        viewer.scene.requestRender()
    }

    function togglePlayback(){
        if (viewer.clock.shouldAnimate){
            viewer.clock.shouldAnimate = false
            syncClock()
        } else {
            play(direction)
        }
    }

    function changeSpeed(value: number) {
		viewer.clock.multiplier = direction * value;
		syncClock();
	}

    function seek(seconds: number) {
		const clock = viewer.clock;

		clock.shouldAnimate = false;
		clock.currentTime = JulianDate.fromDate(new Date(
            startMilliseconds + Math.max(0, Math.min(duration, seconds)) * 1000
        ));

		syncClock(false);
		viewer.scene.requestRender();
	}

    function jumpToNow() {
		const now = JulianDate.now();
		const clock = viewer.clock;

		if (JulianDate.lessThan(now, clock.startTime)) {
			return;
		}

        const date = JulianDate.toDate(now);
        startMilliseconds = Math.max(
            JulianDate.toDate(clock.startTime).getTime(),
            Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate())
        );
		clock.shouldAnimate = true;
		clock.currentTime = now;
        clock.multiplier = direction * 1;

		syncClock();
		viewer.scene.requestRender();
	}


</script>

<section
	aria-label="Simulation timeline"
	class="pointer-events-auto grid w-full grid-cols-1 items-center gap-3 border border-outline bg-surface px-3 py-2 font-sans text-foreground shadow-lg scheme-dark lg:grid-cols-[auto_minmax(0,1fr)_auto] lg:gap-4"
>
	<!-- Playback controls -->
	<div class="flex items-center gap-2">
		<button
			type="button"
			onclick={() => play(-1)}
			aria-label="Play backward"
			title="Play backward"
			class="flex size-8 items-center justify-center text-foreground transition-colors hover:text-accent focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent pointer-coarse:size-11"
		>
			<svg
				viewBox="0 0 24 24"
				class="size-5"
				fill="currentColor"
				aria-hidden="true"
			>
				<path d="M11 5 1 12l10 7V5Zm11 0-10 7 10 7V5Z" />
			</svg>
		</button>

		<button
			type="button"
			onclick={togglePlayback}
			aria-label={playing ? 'Pause simulation' : 'Play simulation'}
			title={playing ? 'Pause simulation' : 'Play simulation'}
			class="flex size-8 items-center justify-center text-accent transition-colors hover:text-[#8bd471] focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent pointer-coarse:size-11"
		>
			<svg
				viewBox="0 0 24 24"
				class="size-5"
				fill="currentColor"
				aria-hidden="true"
			>
				{#if playing}
					<path d="M6 5h4v14H6V5Zm8 0h4v14h-4V5Z" />
				{:else}
					<path d="m7 4 14 8-14 8V4Z" />
				{/if}
			</svg>
		</button>

		<button
			type="button"
			onclick={() => play(1)}
			aria-label="Play forward"
			title="Play forward"
			class="flex size-8 items-center justify-center text-foreground transition-colors hover:text-accent focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent pointer-coarse:size-11"
		>
			<svg
				viewBox="0 0 24 24"
				class="size-5"
				fill="currentColor"
				aria-hidden="true"
			>
				<path d="m2 5 10 7-10 7V5Zm11 0 10 7-10 7V5Z" />
			</svg>
		</button>

		<select
			aria-label="Playback speed"
			value={speed}
			onchange={(event) => changeSpeed(Number(event.currentTarget.value))}
			class="ml-1 min-h-8 cursor-pointer border border-outline bg-surface px-2 py-1 text-xs tabular-nums focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent pointer-coarse:min-h-11"
		>
			{#if !speeds.includes(speed)}
				<option value={speed}>{speed}×</option>
			{/if}

			{#each speeds as value (value)}
				<option value={value}>{value}×</option>
			{/each}
		</select>
	</div>

	<!-- UTC ruler -->
	<div
		class="min-w-0 border-y border-[#484e4c] py-2 lg:border-x lg:border-y-0 lg:px-4 lg:py-0"
	>
		<label
			for="simulation-time"
			class="mb-0.5 block font-primary text-[10px] leading-3 tracking-wide text-[#c4c8c6]"
		>
			SIMULATION TIME
		</label>

		<div class="relative mr-1 ml-11 h-10">
			<!-- Ruler baseline -->
			<div
				class="pointer-events-none absolute inset-x-0 bottom-2 h-px bg-[#969d99]"
				aria-hidden="true"
			></div>

			<!-- Labels and tick marks -->
			{#each ticks as tick (tick.index)}
				<div
					class="pointer-events-none absolute inset-y-0"
					style:left={`${tick.left}%`}
					aria-hidden="true"
				>
					{#if tick.major && tick.left < (tick.showDate ? 85 : 94)}
						<span
							class={[
								'absolute top-0 left-0 -translate-x-1/2 whitespace-nowrap text-[10px] leading-4 tabular-nums sm:text-[11px]',
								tick.index % 32 !== 0 ? 'hidden sm:block' : ''
							]}
						>
							{tick.label}
						</span>
					{/if}

					<span
						class={[
							'absolute bottom-2 left-0 w-px bg-[#969d99]',
							tick.major ? 'h-3.5' : tick.medium ? 'h-2' : 'h-1'
						]}
					></span>
				</div>
			{/each}

			<!-- Custom playhead -->
			<div
				class="pointer-events-none absolute bottom-0 top-4 z-10 w-0.5 -translate-x-1/2 bg-accent"
				style:left={`${progress}%`}
				aria-hidden="true"
			>
				<span
					class="absolute left-1/2 top-0 size-1.5 -translate-x-1/2 bg-foreground shadow-sm"
				></span>
			</div>

			<!-- Native slider: invisible visuals, real keyboard/touch interaction -->
			<input
				id="simulation-time"
				type="range"
				min="0"
				max={duration}
				step="1"
				value={elapsed}
				aria-valuetext={`${dateLabel}, ${timeLabel} UTC`}
				oninput={(event) => seek(Number(event.currentTarget.value))}
				class="absolute inset-0 z-20 m-0 h-full w-full cursor-pointer appearance-none bg-transparent focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent [&::-moz-range-thumb]:size-5 [&::-moz-range-thumb]:border-0 [&::-moz-range-thumb]:bg-transparent [&::-moz-range-track]:bg-transparent [&::-webkit-slider-runnable-track]:bg-transparent [&::-webkit-slider-thumb]:size-5 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:bg-transparent"
			/>
		</div>
	</div>

	<!-- Current UTC time -->
	<div class="flex items-center justify-between gap-3 lg:justify-start">
		<div class="min-w-0">
			<p class="text-[10px] leading-3 text-[#c4c8c6]">
				{dateLabel}
			</p>

			<time
				datetime={isoTime}
				class="mt-1 block whitespace-nowrap font-mono text-base leading-5 tabular-nums"
			>
				{timeLabel} UTC
			</time>
		</div>

		<button
			type="button"
			onclick={jumpToNow}
			disabled={!canJumpToNow}
			title={canJumpToNow
				? 'Jump to current UTC'
				: 'Current UTC is before the simulation start'}
			class="min-h-8 border border-outline px-3 py-1 text-xs transition-colors enabled:hover:border-accent enabled:hover:text-accent hover:cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-40 pointer-coarse:min-h-11"
		>
			Now
		</button>
	</div>
</section>
