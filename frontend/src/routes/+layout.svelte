<script lang="ts">
	import '@fontsource/anta';
	import '@fontsource-variable/sen';
	import './layout.css';
	import favicon from '#lib/assets/favicon.ico';

	let { children } = $props();
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
</svelte:head>

{@render children()}
