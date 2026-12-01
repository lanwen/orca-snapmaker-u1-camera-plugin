<script lang="ts">
  import type { Camera } from './camera.svelte';
  import { StreamMode } from './playback/mode';
  import { StreamState } from './types';

  const modes = Object.values(StreamMode);
  const modeDetails = {
    [StreamMode.WebRTC]: {
      label: 'WebRTC video',
      description: 'Continuous H.264 video',
      estimateId: 'webrtc-fps-estimate',
      estimatedFPS: 25,
    },
    [StreamMode.Snapshots]: {
      label: 'JPEG snapshots',
      description: 'Individual JPEG frames',
      estimateId: 'snapshot-fps-estimate',
      estimatedFPS: 4,
    },
  } satisfies Record<
    StreamMode,
    { label: string; description: string; estimateId: string; estimatedFPS: number }
  >;
  const streamStatusPrefixes = {
    [StreamState.Live]: 'Live: ',
    [StreamState.Error]: 'Stream error: ',
    [StreamState.Waiting]: 'Waiting: ',
  } satisfies Record<StreamState, string>;

  let { camera }: { camera: Camera | undefined } = $props();
  let streamTrigger: HTMLButtonElement;
  let streamStatusHeight = $state(0);
  let streamHovered = $state(false);
  let streamPinned = $state(false);
  const streamOpen = $derived(streamHovered || streamPinned);
  const streamTitle = $derived(
    camera?.streamVisible ? modeDetails[camera.selectedMode].label : 'Camera stream',
  );
  const streamStatusPrefix = $derived(
    streamStatusPrefixes[camera?.streamStatus.state ?? StreamState.Waiting],
  );
  function closeStreamPanel() {
    streamHovered = streamPinned = false;
  }
  function dismissStreamPanel(event: KeyboardEvent) {
    if (event.defaultPrevented || event.key !== 'Escape' || !streamOpen) {
      return;
    }
    if (streamTrigger.parentElement?.contains(document.activeElement)) {
      streamTrigger.focus();
    }
    closeStreamPanel();
  }
  $effect(() => {
    if (!camera?.playing) {
      closeStreamPanel();
    }
  });
</script>

<svelte:window
  onkeydown={dismissStreamPanel}
  onpointerdown={(event) => {
    if (streamPinned && !streamTrigger.parentElement?.contains(event.target as Node)) {
      closeStreamPanel();
    }
  }}
/>

<div class="stream-controls" hidden={!camera?.playing}>
  <div
    id="stream-indicator"
    role="group"
    aria-label="Camera playback"
    data-open={streamOpen || undefined}
    style:--fps-height={`${streamStatusHeight}px`}
    onpointerenter={(event) => {
      if (event.pointerType !== 'touch') {
        streamHovered = true;
      }
    }}
    onpointerleave={() => (streamHovered = false)}
    onfocusout={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
        streamPinned = false;
      }
    }}
  >
    <div
      id="camera"
      role="status"
      data-state={camera?.streamStatus.state}
      bind:offsetHeight={streamStatusHeight}
    >
      <span><span class="sr-only">{streamStatusPrefix}</span>{camera?.streamStatus.text ?? ''}</span
      >
      <span class="stream-dot" aria-hidden="true"></span>
    </div>
    <button
      bind:this={streamTrigger}
      id="stream-trigger"
      type="button"
      aria-label="Camera stream details"
      aria-expanded={streamOpen}
      aria-controls="stream-panel"
      onclick={() => {
        if (streamPinned) {
          closeStreamPanel();
        } else {
          streamPinned = true;
        }
      }}
    ></button>
    <section
      id="stream-panel"
      aria-label={camera?.videoAvailable ? 'Stream mode' : streamTitle}
      data-modes={camera?.videoAvailable || undefined}
      inert={!streamOpen}
      onfocusin={() => (streamPinned = true)}
    >
      {#if camera?.videoAvailable}
        <h2 class="stream-heading">Stream mode</h2>
        <div class="stream-modes" role="group" aria-label="Stream mode">
          {#each modes as mode (mode)}
            {@const details = modeDetails[mode]}
            {@const selected = camera.selectedMode === mode}
            {@const visible = selected && camera.streamVisible}
            {@const busy = mode === StreamMode.WebRTC && camera.videoBusy}
            <button
              type="button"
              aria-label={busy ? 'Retry WebRTC video' : details.label}
              aria-pressed={selected}
              aria-describedby={busy
                ? 'video-busy-help'
                : selected
                  ? undefined
                  : details.estimateId}
              onclick={() => camera?.switchStream(mode)}
            >
              <span class="mode-icon" aria-hidden="true">
                <svg viewBox="0 0 24 24">
                  {#if mode === StreamMode.WebRTC}
                    <rect x="3" y="6" width="13" height="12" rx="2" />
                    <path d="m16 10 5-3v10l-5-3" />
                  {:else}
                    <rect x="3" y="5" width="18" height="14" rx="2" />
                    <circle cx="9" cy="10" r="1.5" />
                    <path d="m5 19 8-8 8 7" />
                  {/if}
                </svg>
              </span>
              <span class="mode-label">
                <strong>{details.label}</strong>
                <span id={busy ? 'video-busy-help' : undefined}>
                  {#if busy}
                    All video slots are in use. Close any live view in the Device tab or another
                    app.
                  {:else if visible && camera.issueAt !== null}
                    Last image retained while the camera reconnects.
                  {:else}
                    {details.description}
                  {/if}
                </span>
              </span>
              <span class="mode-metrics">
                {#if !selected && !busy}
                  <span id={details.estimateId}>~{details.estimatedFPS} FPS</span>
                {:else if visible && camera.issueAt === null && camera.dimensions}
                  <span>{camera.dimensions}</span>
                {/if}
              </span>
              <span class="mode-check" class:retry={busy} aria-hidden="true">
                {#if busy}
                  <svg viewBox="0 0 20 20"><path d="M17 3v5h-5m5 0a7 7 0 1 0-.7 6.5" /></svg>
                {:else if selected}
                  <svg viewBox="0 0 20 20"><path d="m3 10 4 4 10-10" /></svg>
                {/if}
              </span>
            </button>
          {/each}
        </div>
      {:else}
        <div class="stream-description">
          <strong>{streamTitle}</strong>
          {#if camera?.streamVisible && camera.issueAt === null && camera.dimensions}
            <span>{camera.dimensions}</span>
          {/if}
        </div>
        <p>
          {#if !camera?.streamVisible}
            Waiting for camera frames.
          {:else if camera.issueAt === null}
            Individual JPEG frames from the printer.
          {:else}
            Last image retained while the camera reconnects.
          {/if}
        </p>
      {/if}
    </section>
  </div>
  <button
    id="stop"
    type="button"
    aria-label="Stop camera"
    onclick={() => {
      camera?.stop();
      camera?.tick();
    }}
    ><svg viewBox="0 0 12 12" aria-hidden="true"><rect width="12" height="12" rx="2" /></svg
    >Stop</button
  >
</div>

<style>
  .stream-controls {
    display: flex;
    flex-direction: column;
    align-items: end;
    gap: 8px;
    max-width: min(300px, 100%);
  }
  #stream-indicator {
    position: relative;
    max-width: 100%;
    pointer-events: auto;
  }
  #camera {
    position: relative;
    z-index: 1;
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 6px 10px;
    border: 1px solid transparent;
    border-radius: 14px;
    background: transparent;
    font-variant-numeric: tabular-nums;
    font-size: 12px;
    color: #d7dee7;
    line-height: 1.5;
  }
  #camera[data-state='error'] {
    border-color: #ff9999;
  }
  #stream-indicator[data-open] #camera {
    border-color: transparent;
  }
  #stream-trigger {
    position: absolute;
    z-index: 2;
    inset: 0;
    border-radius: 14px;
    background: transparent;
  }
  #stream-panel {
    position: absolute;
    inset: auto 0 0 auto;
    width: max(100%, min(264px, calc(100vw - 36px)));
    padding: 13px 13px calc(var(--fps-height) + 4px);
    border: 1px solid #ffffff40;
    border-radius: 14px;
    background: #17202b;
    box-shadow: 0 10px 30px #0007;
    opacity: 0;
    pointer-events: none;
    visibility: hidden;
    transform: scale(0.9);
    transform-origin: bottom right;
    transition:
      opacity 90ms ease-out,
      transform 90ms ease-out,
      visibility 0ms linear 90ms;
  }
  #stream-indicator[data-open] #stream-panel {
    opacity: 1;
    pointer-events: auto;
    visibility: visible;
    transform: none;
    transition-delay: 0ms;
  }
  #stream-panel[data-modes] {
    width: max(100%, min(352px, calc(100vw - 36px)));
    padding: 8px 7px calc(var(--fps-height) + 4px);
  }
  .stream-description {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
  }
  .stream-description span,
  #stream-panel p {
    color: #c0cbd5;
    font-size: 12px;
    line-height: 1.5;
  }
  .stream-description span {
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  #stream-panel p {
    margin: 4px 0 0;
  }
  .stream-heading {
    margin: 6px 10px 8px;
    color: #a4afbd;
    font-size: 11px;
    letter-spacing: 0.1em;
    text-transform: uppercase;
  }
  .stream-modes button {
    display: grid;
    grid-template-columns: 34px minmax(0, 1fr) max-content 14px;
    align-items: center;
    gap: 9px;
    width: 100%;
    min-height: 60px;
    padding: 8px 10px;
    border-radius: 10px;
    background: transparent;
    text-align: left;
  }
  .stream-modes button[aria-pressed='false']:hover {
    background: #1d2834;
  }
  .stream-modes button[aria-pressed='true'] {
    background: #263445;
  }
  .stream-modes button:focus-visible {
    outline-offset: -2px;
  }
  .mode-icon {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: 9px;
    background: #10171e;
    color: #c0cbd5;
  }
  button[aria-pressed='true'] .mode-icon {
    background: #314258;
    color: #d3e4ff;
  }
  .mode-icon svg,
  .mode-check svg {
    display: block;
    width: 18px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .mode-label,
  .mode-metrics {
    display: grid;
    gap: 3px;
    line-height: 1.25;
  }
  .mode-label strong {
    color: #edf3fa;
    font-size: 13px;
  }
  .mode-label > span {
    color: #a4afbd;
    font-size: 11px;
  }
  .mode-metrics {
    color: #c0cbd5;
    font-size: 12px;
    text-align: right;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  .mode-check {
    color: #7abaff;
  }
  .mode-check.retry {
    color: #ffbb77;
  }
  .mode-check svg {
    width: 14px;
  }
  @media (prefers-reduced-motion: reduce) {
    #stream-panel {
      transition: none;
    }
  }
  .stream-dot {
    flex: 0 0 6px;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: #7abaff;
  }
  #camera[data-state='waiting'] .stream-dot {
    background: #ffbb77;
  }
  #camera[data-state='error'] .stream-dot {
    background: #ff9999;
  }
  #stop {
    pointer-events: auto;
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 10px 16px;
    border: 1px solid #ffffff40;
    border-radius: 999px;
    background: #17202bd9;
    opacity: var(--camera-stop-opacity, 0);
    transition: opacity 0.15s;
  }
  #stop svg {
    width: 12px;
    height: 12px;
    fill: currentColor;
  }
  @media (max-width: 1080px), (max-height: 550px) {
    .stream-controls {
      gap: 4px;
      width: 74px;
    }
    #stop {
      padding: 6px 10px;
      font-size: 12px;
    }
    #camera {
      gap: 4px;
      padding-inline: 5px;
      overflow-wrap: anywhere;
    }
  }
  @media (hover: none) {
    #stop {
      opacity: 1;
    }
  }
</style>
