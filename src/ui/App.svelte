<script lang="ts">
  import { onMount } from 'svelte';
  import { Camera } from './camera.svelte';
  import PrintStats from './PrintStats.svelte';
  import FanIslands from './FanIslands.svelte';
  import PrintState from './PrintState.svelte';
  import LightControl from './LightControl.svelte';
  import StreamControls from './StreamControls.svelte';
  import DeviceScreen from './DeviceScreen.svelte';
  import { StatusDelivery, StreamState } from './types';

  const statusAnnouncements = {
    [StatusDelivery.Waiting]: 'Waiting for printer status.',
    [StatusDelivery.Fresh]: 'Printer status current.',
    [StatusDelivery.Retrying]: 'Printer status unavailable. Waiting for a new reading.',
  } satisfies Record<StatusDelivery, string>;

  let viewport: HTMLDivElement;
  let screenDock = $state<HTMLDivElement>();
  let screenDockBelow = $state(false);
  let screenPillHeight = $state(0);
  let windowWidth = $state(0);
  let windowHeight = $state(0);
  const compact = $derived(windowWidth <= 1080 || windowHeight <= 550);
  let camera = $state<Camera>();
  const statusRetrying = $derived(camera?.statusDelivery === StatusDelivery.Retrying);
  const statusWaiting = $derived(camera?.statusDelivery === StatusDelivery.Waiting);
  const streamRetrying = $derived(camera?.streamStatus.state === StreamState.Error);
  const timerStart = $derived(
    statusRetrying ? (camera?.statusInterruptedAt ?? null) : (camera?.pauseObservedAt ?? null),
  );
  const stateAge = $derived(
    timerStart === null ? null : Math.max(0, Math.floor(((camera?.now ?? 0) - timerStart) / 1000)),
  );
  const timerMeaning = $derived(
    statusRetrying
      ? 'Time since printer status became unavailable'
      : 'Time since the printer pause was observed',
  );
  const deliveryAnnouncement = $derived.by(() => {
    if (!statusRetrying && camera?.pauseObservedAt != null) {
      return 'Printer pause observed. Timer shows time since it was observed.';
    }
    return statusAnnouncements[camera?.statusDelivery ?? StatusDelivery.Waiting];
  });
  function age(seconds: number) {
    return seconds < 60
      ? seconds + 's'
      : seconds < 3600
        ? Math.floor(seconds / 60) + 'm'
        : Math.floor(seconds / 3600) + 'h';
  }
  const warning = $derived.by(() => {
    const message = camera?.warning ?? '';
    const boundary = message.indexOf('. ');
    return {
      title: boundary < 0 ? message : message.slice(0, boundary + 1),
      recommendation: boundary < 0 ? '' : message.slice(boundary + 2),
    };
  });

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

  onMount(() => {
    camera = new Camera(window.orca, viewport);
    return camera.start();
  });
</script>

<svelte:window bind:innerWidth={windowWidth} bind:innerHeight={windowHeight} />

<main class="viewer" aria-label="Snapmaker U1 camera">
  <div class="stream-view" bind:this={viewport}></div>
  <header>
    <div class="printer-summary">
      <div class="printer-title">
        <h1>Snapmaker U1</h1>
        <span
          id="status-delivery"
          data-state={camera?.statusDelivery}
          class:sr-only={!statusWaiting}
          hidden={!camera?.statusDelivery}
        >
          <span id="status-delivery-label" class="sr-only" role="status" aria-atomic="true"
            >{deliveryAnnouncement}</span
          >
          <span id="status-delivery-value" aria-hidden="true" hidden={!statusWaiting}>Waiting</span>
        </span>
      </div>
      <div class="printer-meta">
        <span id="target" title={camera?.target}>{camera?.target ?? 'Selected printer'}</span>
        <PrintState
          id="printer"
          stats={camera?.stats ?? null}
          fallback={camera?.targetUnavailable
            ? 'Unavailable'
            : typeof camera?.stats?.state === 'string' && camera.stats.state
              ? camera.stats.state
              : 'Connecting'}
        />
        <span
          id="status-age"
          aria-live="off"
          title={timerMeaning}
          aria-label={stateAge === null ? undefined : timerMeaning + ': ' + age(stateAge)}
          hidden={stateAge === null}>{stateAge === null ? '' : '…' + age(stateAge)}</span
        >
      </div>
    </div>
    {#if compact}<FanIslands stats={camera?.stats ?? null} inHeader />{/if}
    <div class="header-controls">
      {#if camera?.deviceScreen}
        <div
          class="screen-dock"
          class:below={screenDockBelow}
          style:--screen-pill-height={`${screenPillHeight}px`}
          bind:this={screenDock}
        >
          {#key camera.deviceScreenGeneration}
            <DeviceScreen
              screen={camera.deviceScreen}
              onframe={camera.settleDeviceScreenFrame}
              onview={camera.setDeviceScreenVisible}
              ontouch={camera.touchDeviceScreen}
              attachDock={attachScreenDock}
            />
          {/key}
        </div>
      {/if}
      <div class="light-area" data-error={Boolean(camera?.lightError) || undefined}>
        <LightControl
          value={camera?.light ?? null}
          disabled={camera?.lightDisabled ?? true}
          onchange={(enabled) => camera?.setLight(enabled)}
        />
        <div id="light-error" role="status" hidden={!camera?.lightError}>{camera?.lightError}</div>
      </div>
    </div>
  </header>
  <button
    id="play"
    type="button"
    aria-label="Play camera"
    disabled={!camera?.supported}
    hidden={camera?.playing || camera?.targetUnavailable}
    onclick={() => camera?.play()}
    ><span class="play-circle"
      ><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 3v18l16-9z" /></svg></span
    ><span id="play-label" class="play-label">Play camera</span></button
  >
  <div id="warning" role="status" hidden={!camera?.targetUnavailable}>
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 2 21h20zM12 9v5m0 3v.01" /></svg>
    <div id="warning-label">
      {#if camera?.warning}
        <strong id="warning-title">{warning.title}</strong>
        <span id="warning-recommendation" hidden={!warning.recommendation}>
          {#each warning.recommendation.split(/"([a-z][a-z0-9_]*)"/g) as part, index}
            {#if index % 2}<code>{part}</code>{:else}{part}{/if}
          {/each}
        </span>
      {/if}
    </div>
  </div>
  <div
    id="empty"
    hidden={!camera?.playing || camera?.streamVisible}
    data-retrying={streamRetrying || undefined}
  >
    <div class="connection-pending">
      <svg viewBox="0 0 56 40" fill="none" stroke-linecap="round" aria-hidden="true">
        <path
          class="viewfinder"
          d="M15 4H8a4 4 0 0 0-4 4v6M41 4h7a4 4 0 0 1 4 4v6M52 26v6a4 4 0 0 1-4 4h-7M15 36H8a4 4 0 0 1-4-4v-6"
        />
        <circle class="connection-lens" cx="28" cy="20" r="8" />
        <g class="connection-sweep">
          <circle cx="28" cy="20" r="8" stroke-dasharray="12 39" />
        </g>
      </svg>
      <span role="status">
        {streamRetrying ? 'Retrying connection…' : 'Connecting to camera…'}
      </span>
    </div>
  </div>
  <footer>
    <div class="stats-area">
      <PrintStats
        stats={camera?.stats ?? null}
        receivedAt={camera?.statsAt ?? 0}
        statusError={camera?.statusError ?? ''}
        showFanIslands={!compact}
      />
    </div>
    <div id="notice" role="status" hidden={!camera?.notice}>
      {#if camera?.notice?.code}<strong>{camera.notice.code}</strong>{': '}{/if}
      {camera?.notice?.message ?? ''}
    </div>
    <StreamControls {camera} />
  </footer>
</main>

<style>
  .viewer {
    position: fixed;
    inset: var(--viewer-top, 0px) 0 0;
    isolation: isolate;
    background: #0b0e12;
  }
  .stream-view,
  .stream-view > :global(*) {
    position: absolute;
    inset: 0;
  }
  .stream-view > :global(*) {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
  }
  header {
    --header-inline-padding: 30px;
    --header-bottom-padding: 50px;
    --screen-gap: 8px;
    position: absolute;
    inset: 0 0 auto;
    padding: 26px var(--header-inline-padding) var(--header-bottom-padding);
    display: flex;
    align-items: start;
    justify-content: space-between;
    gap: 24px;
    pointer-events: none;
  }
  header::before {
    content: '';
    position: absolute;
    inset: 0;
    background: linear-gradient(#0009, transparent);
    z-index: 3;
  }
  .printer-summary,
  .light-area,
  header > :global(.fan-islands) {
    position: relative;
    z-index: 3;
  }
  h1 {
    font-size: 19px;
    font-weight: 600;
    margin: 0;
    letter-spacing: -0.3px;
  }
  .printer-title {
    display: flex;
    align-items: baseline;
    gap: 10px;
    margin-bottom: 5px;
  }
  #status-delivery {
    flex: 0 0 auto;
    color: #a7b5c2;
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .printer-summary {
    min-width: 0;
  }
  #target {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 12px;
    color: #ffffffa0;
  }
  .printer-meta {
    --print-state-font-size: 12px;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  #target {
    margin-right: 6px;
  }
  .printer-meta :global(#printer),
  #status-age {
    flex: 0 0 auto;
  }
  #status-age {
    color: #a7b5c2;
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  #play,
  #warning {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 18px;
    background: radial-gradient(ellipse at center, #26313c80, transparent 70%);
    z-index: 2;
  }
  #warning {
    color: #f3c568;
    padding: 30px;
    text-align: center;
    pointer-events: none;
  }
  #warning-label {
    display: grid;
    gap: 10px;
    max-width: 480px;
    overflow-wrap: anywhere;
    line-height: 1.5;
  }
  #warning-title {
    font-size: 18px;
    font-weight: 550;
  }
  #warning-recommendation {
    color: #d5dee7;
    font-size: 14px;
  }
  #warning-recommendation code {
    padding: 1px 5px;
    border: 1px solid #ffffff38;
    border-radius: 4px;
    background: #ffffff0d;
    color: #edf3f9;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 0.95em;
  }
  #warning svg {
    width: 64px;
    height: 64px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.5;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .play-circle {
    width: 88px;
    height: 88px;
    border: 1px solid #ffffff4d;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: #ffffff10;
    transition:
      background 0.15s,
      transform 0.15s;
  }
  #play:hover .play-circle {
    background: #ffffff20;
    transform: scale(1.04);
  }
  #play svg {
    width: 30px;
    height: 30px;
    margin-left: 5px;
    fill: currentColor;
  }
  .play-label {
    font-size: 15px;
    color: #e0e5ec;
    max-width: 480px;
    padding: 0 24px;
  }
  #empty {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    pointer-events: none;
  }
  .connection-pending {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 14px;
    width: 220px;
    color: #c0cbd5;
    font-size: 13px;
    font-weight: 500;
    line-height: 20px;
  }
  .connection-pending svg {
    width: 56px;
    height: 40px;
    overflow: visible;
    stroke-width: 1.5;
  }
  .viewfinder {
    stroke: #748493;
  }
  .connection-lens {
    stroke: #ffbb7738;
  }
  .connection-sweep {
    stroke: #ffbb77;
    filter: drop-shadow(0 0 4px #ffbb7750);
    transform-origin: 28px 20px;
    animation: connection-search 2.4s linear infinite;
  }
  #empty[data-retrying] .connection-sweep {
    animation-duration: 4s;
  }
  @keyframes connection-search {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .connection-sweep {
      animation: none;
    }
  }
  footer {
    position: absolute;
    inset: auto 0 0;
    padding: 36px 30px 24px;
    display: grid;
    grid-template-columns: minmax(0, 895px) minmax(0, 1fr);
    align-items: end;
    gap: 12px 20px;
    background: linear-gradient(transparent, #0009);
    z-index: 3;
    pointer-events: none;
  }
  .header-controls {
    --light-inset: calc(var(--light-padding, 0px) + var(--light-border-width, 0px));
    display: flex;
    flex: 1 0 max-content;
    justify-content: flex-end;
    gap: var(--screen-gap);
  }
  .header-controls:has(> .light-area[data-error]) {
    --light-padding: 10px;
    --light-border-width: 1px;
  }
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
  .light-area {
    display: grid;
    flex: none;
    justify-items: end;
    gap: 8px;
    max-width: 240px;
  }
  .light-area[data-error] {
    padding: var(--light-padding);
    border: var(--light-border-width) solid #ff9999;
    border-radius: 20px;
    pointer-events: auto;
  }
  .light-area[data-error]:hover {
    background: #17202be8;
  }
  #light-error,
  #notice {
    color: #ffb5b5;
    font-size: 12px;
    line-height: 1.5;
  }
  #notice {
    grid-column: 1 / -1;
    grid-row: 1;
  }
  .stats-area {
    container: stats-area / inline-size;
    grid-column: 1;
    grid-row: 2;
  }
  footer > :global(.stream-controls) {
    grid-column: 2;
    grid-row: 2;
    justify-self: end;
  }
  .viewer:hover,
  .viewer:focus-within {
    --camera-stop-opacity: 1;
  }
  @media (max-width: 1080px), (max-height: 550px) {
    header {
      --header-inline-padding: 18px;
      --header-bottom-padding: 12px;
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 4px 12px;
      padding: var(--header-bottom-padding) var(--header-inline-padding);
    }
    header:has(> :global(.fan-islands)) {
      grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
    }
    .header-controls {
      grid-column: -2;
      grid-row: 1;
    }
    header > :global(.fan-islands) {
      grid-column: 2;
      grid-row: 1;
      justify-self: center;
    }
    footer {
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 4px 12px;
      padding: 24px 18px 12px;
      background: linear-gradient(transparent, #000b 45%, #000d);
    }
  }
  @media (max-width: 850px) {
    header {
      --header-bottom-padding: 8px;
    }
    header:has(> :global(.fan-islands)) {
      grid-template-columns: minmax(0, 1fr) auto;
    }
    header > :global(.fan-islands) {
      grid-column: 1 / -1;
      grid-row: 2;
    }
  }
  @media (max-width: 550px) {
    footer {
      padding-inline: 12px;
      column-gap: 6px;
    }
    #target {
      max-width: 180px;
    }
  }
  @media (max-height: 550px) {
    .viewer {
      display: grid;
      grid-template-rows: auto minmax(min-content, 1fr) auto;
      overflow: hidden auto;
      overflow-anchor: none;
      scrollbar-width: thin;
    }
    .stream-view {
      position: fixed;
      inset: var(--viewer-top, 0px) 0 0;
      pointer-events: none;
    }
    .viewer > :is(header, footer, #play, #warning, #empty) {
      position: relative;
      inset: auto;
    }
    header {
      grid-row: 1;
    }
    :is(#play, #warning, #empty) {
      grid-row: 2;
    }
    footer {
      grid-row: 3;
      padding-top: 8px;
    }
    #play:not([hidden]) {
      gap: 8px;
      padding: 8px;
    }
    .play-circle {
      width: 56px;
      height: 56px;
    }
    #play svg {
      width: 22px;
      height: 22px;
    }
    #play:focus-visible {
      outline-offset: -5px;
    }
  }
</style>
