<script lang="ts">
  import { onDestroy } from 'svelte';
  import { ImageFrame } from './image-frame';
  import type { DeviceScreenFrame, ScreenTouchPhase } from './types';

  let {
    frame,
    failure,
    locked,
    holding,
    prompted,
    statusHeight = $bindable(28),
    onprompt,
    onframe,
    ontouch,
  }: {
    frame?: DeviceScreenFrame;
    failure: string;
    locked: boolean;
    holding: boolean;
    prompted: boolean;
    statusHeight?: number;
    onprompt: () => void;
    onframe: (frame: DeviceScreenFrame, loaded: boolean) => void;
    ontouch: (phase: ScreenTouchPhase, x: number, y: number) => void;
  } = $props();

  type Position = { x: number; y: number };
  let contact: { pointer: number; sent: Position; sentAt: number } | undefined;
  let touching = $state(false);
  let trace = $state.raw<Position[]>([]);
  const touchPoint = $derived(trace[trace.length - 1]);
  const help = $derived(
    holding
      ? 'Keep holding to enable touch…'
      : !locked
        ? 'Touch on · Disable with lock'
        : prompted
          ? 'Touch is locked · Hold the lock to unlock'
          : 'View only · Hold the lock to interact',
  );

  $effect(() => {
    if (!frame || failure || locked) {
      finishTouch();
    }
  });

  function attachFrame(element: HTMLImageElement) {
    const loader = new ImageFrame(element);
    $effect(() => {
      const current = frame;
      if (current) {
        loader.show(current.image, (loaded) => {
          if (current !== frame) {
            return;
          }
          onframe(current, loaded);
        });
      }
    });
    return () => loader.clear();
  }

  function point(event: PointerEvent): Position {
    const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(0.999999, (event.clientX - bounds.left) / bounds.width)),
      y: Math.max(0, Math.min(0.999999, (event.clientY - bounds.top) / bounds.height)),
    };
  }

  function startTouch(event: PointerEvent) {
    if (event.button !== 0 || !event.isPrimary || contact) {
      return;
    }
    if (locked) {
      onprompt();
      return;
    }
    const start = point(event);
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    contact = { pointer: event.pointerId, sent: start, sentAt: event.timeStamp };
    trace = [start];
    touching = true;
    ontouch('down', start.x, start.y);
  }

  function moveTouch(event: PointerEvent) {
    if (contact?.pointer !== event.pointerId) {
      return;
    }
    const next = point(event);
    trace = [...trace.slice(-11), next];
    if (event.timeStamp - contact.sentAt >= 30) {
      ontouch('move', next.x, next.y);
      contact.sent = next;
      contact.sentAt = event.timeStamp;
    }
  }

  export function finishTouch(event?: PointerEvent) {
    if (!contact || (event && contact.pointer !== event.pointerId)) {
      return;
    }
    const end = event?.type === 'pointerup' ? point(event) : (touchPoint ?? contact.sent);
    if (end.x !== contact.sent.x || end.y !== contact.sent.y) {
      ontouch('move', end.x, end.y);
    }
    ontouch('up', end.x, end.y);
    contact = undefined;
    touching = false;
    trace = [...trace.slice(-11), end];
  }

  onDestroy(() => finishTouch());
</script>

<div class="panel">
  {#if frame && !failure}
    <button
      class="screen"
      class:enabled={!locked}
      class:prompted
      type="button"
      aria-label="Printer touchscreen"
      aria-disabled={locked}
      tabindex={-1}
      onpointerdown={startTouch}
      onpointermove={moveTouch}
      onpointerup={finishTouch}
      onpointercancel={finishTouch}
      onlostpointercapture={finishTouch}
      oncontextmenu={(event) => event.preventDefault()}
    >
      <img alt="Live printer screen" draggable="false" {@attach attachFrame} />
      {#if touchPoint}
        <span class="touch-feedback" class:touching aria-hidden="true">
          <svg viewBox="0 0 1000 1000" preserveAspectRatio="none">
            <polyline
              points={trace.map(({ x, y }) => `${x * 1000},${y * 1000}`).join(' ')}
              vector-effect="non-scaling-stroke"
            />
          </svg>
          <span
            class="touch-point"
            style:left={`${touchPoint.x * 100}%`}
            style:top={`${touchPoint.y * 100}%`}
          ></span>
        </span>
      {/if}
    </button>
    <div
      class="status"
      class:enabled={!locked}
      class:prompted
      class:holding
      role="status"
      bind:offsetHeight={statusHeight}
    >
      {#if !locked}
        <svg class="lock-pointer" viewBox="0 0 12 12" aria-hidden="true">
          <path d="M10 6H2m3-3L2 6l3 3" />
        </svg>
      {/if}
      <span>{help}</span>
    </div>
  {:else}
    <div class="failure" role="status">{failure || 'Waiting for the printer screen…'}</div>
  {/if}
</div>

<style>
  .panel {
    position: relative;
    z-index: 1;
    display: flex;
    flex-direction: column;
    flex: none;
    min-height: calc(var(--tab-height) * 4 + 8px);
    width: calc(var(--image-width) + 2 * var(--frame-inset));
    padding: var(--frame-inset) var(--frame-inset) 1px;
  }
  .screen {
    display: block;
    position: relative;
    width: var(--image-width);
    height: calc(var(--image-width) * 2 / 3);
    overflow: hidden;
    border-radius: calc(var(--frame-radius) - var(--frame-inset));
    background: #000;
    padding: 0;
    cursor: default;
    touch-action: none;
  }
  .screen.enabled {
    cursor: pointer;
  }
  .screen.enabled,
  .screen.prompted {
    box-shadow:
      0 0 7px #f5b53d80,
      0 0 14px #f5b53d38;
  }
  img {
    display: block;
    width: 100%;
    height: 100%;
    user-select: none;
  }
  .touch-feedback {
    position: absolute;
    inset: 0;
    pointer-events: none;
    animation: touch-fade 300ms ease-out forwards;
  }
  .touch-feedback.touching {
    animation: none;
  }
  @keyframes touch-fade {
    from {
      opacity: 1;
    }
    to {
      opacity: 0;
    }
  }
  .touch-feedback svg {
    width: 100%;
    height: 100%;
    stroke: var(--amber);
    opacity: 0.8;
  }
  .touch-point {
    position: absolute;
    width: 18px;
    height: 18px;
    transform: translate(-50%, -50%);
    border: 2px solid #fff;
    border-radius: 50%;
    background: #f5b53d99;
    box-shadow: 0 0 0 1px #0009;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 6px;
    flex: none;
    min-height: 28px;
    margin-top: auto;
    padding: 3px 4px;
    color: #a9afb8;
    font-size: 11px;
  }
  .status.enabled,
  .status.holding,
  .status.prompted {
    color: #f5c46a;
  }
  .lock-pointer {
    flex: none;
    width: 12px;
    height: 12px;
    stroke-width: 1.2;
  }
  .failure {
    display: grid;
    flex: 1;
    min-height: calc(var(--image-width) * 2 / 3 + 28px);
    align-items: center;
    padding: 12px;
    color: #f5c46a;
    font-size: 13px;
  }
  @media (prefers-reduced-motion: reduce) {
    .touch-feedback {
      animation-timing-function: step-end;
    }
  }
</style>
