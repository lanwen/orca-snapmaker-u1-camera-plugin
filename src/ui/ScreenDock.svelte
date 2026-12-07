<script lang="ts">
  import DeviceScreen from './DeviceScreen.svelte';
  import type { DeviceScreenSession } from './device-screen-session.svelte';

  let { session }: { session: DeviceScreenSession } = $props();

  let screenDock = $state<HTMLDivElement>();
  let screenDockBelow = $state(false);
  let screenPillHeight = $state(0);

  function attachScreenDock(pill: HTMLElement) {
    const slot = screenDock;
    if (!slot) {
      return;
    }
    const placePill = () => {
      const { width, height } = pill.getBoundingClientRect();
      screenDockBelow = width > slot.clientWidth;
      screenPillHeight = height;
    };

    const observer = new ResizeObserver(placePill);
    observer.observe(slot);
    observer.observe(pill);
    placePill();
    return () => observer.disconnect();
  }
</script>

{#if session.update}
  <div
    class="screen-dock"
    class:below={screenDockBelow}
    style:--screen-pill-height={`${screenPillHeight}px`}
    bind:this={screenDock}
  >
    {#key session.generation}
      <DeviceScreen
        screen={session.update}
        onframe={session.settleFrame}
        onview={session.setVisible}
        ontouch={session.touch}
        attachDock={attachScreenDock}
      />
    {/key}
  </div>
{/if}

<style>
  .screen-dock {
    flex: 1 1 0;
  }
  .screen-dock:not(.below) {
    position: relative;
  }
  .screen-dock > :global(#device-screen.docked) {
    position: absolute;
    inset: var(--light-inset) 0 auto auto;
  }
  .screen-dock.below > :global(#device-screen.docked) {
    inset: clamp(
        calc(100% - var(--header-bottom-padding)),
        calc(100vh - var(--viewer-top, 0px) - var(--screen-pill-height)),
        calc(100% + var(--screen-gap))
      )
      calc(var(--header-inline-padding) + var(--light-inset)) auto auto;
  }
</style>
