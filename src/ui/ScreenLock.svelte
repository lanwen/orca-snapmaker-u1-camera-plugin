<script lang="ts">
  import { onDestroy } from 'svelte';

  const unlockMs = 600;
  let {
    locked = $bindable(),
    holding = $bindable(false),
    onlock,
    onunlock,
    onprompt,
  }: {
    locked: boolean;
    holding?: boolean;
    onlock: () => void;
    onunlock: () => void;
    onprompt: () => void;
  } = $props();

  let holdTimer: number | undefined;
  let pointerStartedLocked = false;
  let keyboardHold = false;
  const label = $derived(locked ? 'Hold to enable touch' : 'Lock touch');

  export function cancelHold() {
    window.clearTimeout(holdTimer);
    holding = false;
  }

  function startHold() {
    if (!locked || holding) {
      return;
    }
    holding = true;
    holdTimer = window.setTimeout(() => {
      holding = false;
      onunlock();
      locked = false;
    }, unlockMs);
  }

  function lockPointerDown(event: PointerEvent) {
    if (event.button !== 0 || !event.isPrimary) {
      return;
    }
    pointerStartedLocked = locked;
    startHold();
  }

  function lockPointerMove(event: PointerEvent) {
    if (!holding) {
      return;
    }
    const { left, right, top, bottom } = (
      event.currentTarget as HTMLElement
    ).getBoundingClientRect();
    if (
      event.clientX < left ||
      event.clientX >= right ||
      event.clientY < top ||
      event.clientY >= bottom
    ) {
      cancelHold();
    }
  }

  function lockClick(event: MouseEvent) {
    const heldWithPointer = event.detail !== 0 && pointerStartedLocked;
    pointerStartedLocked = false;
    if (locked) {
      onprompt();
    } else if (!heldWithPointer) {
      onlock();
      locked = true;
    }
  }

  function lockKeyDown(event: KeyboardEvent) {
    if ((locked || keyboardHold) && (event.key === ' ' || event.key === 'Enter')) {
      event.preventDefault();
      if (!event.repeat) {
        keyboardHold = true;
        startHold();
      }
    }
  }

  function lockKeyUp(event: KeyboardEvent) {
    if (event.key === ' ' || event.key === 'Enter') {
      if (keyboardHold) {
        event.preventDefault();
      }
      keyboardHold = false;
      cancelHold();
    }
  }

  onDestroy(cancelHold);
</script>

<button
  class="lock"
  class:enabled={!locked}
  class:holding
  style:--unlock-time={`${unlockMs}ms`}
  type="button"
  aria-label={label}
  title={label}
  onpointerdown={lockPointerDown}
  onpointermove={lockPointerMove}
  onpointerleave={cancelHold}
  onpointerup={cancelHold}
  onpointercancel={cancelHold}
  onkeydown={lockKeyDown}
  onkeyup={lockKeyUp}
  onblur={() => {
    keyboardHold = false;
    cancelHold();
  }}
  oncontextmenu={(event) => event.preventDefault()}
  onclick={lockClick}
>
  <span class="chip">
    <svg class="hold-ring" viewBox="0 0 32 32" aria-hidden="true">
      <rect x="1" y="1" width="30" height="30" rx="9" pathLength="100" />
    </svg>
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d={locked ? 'M8 11V8a4 4 0 0 1 8 0v3' : 'M8 11V8a4 4 0 0 1 7.5-2'} />
    </svg>
  </span>
</button>

<style>
  .lock {
    display: grid;
    place-items: center;
    position: relative;
    width: var(--tab-width);
    height: max(28px, var(--status-height));
    margin-bottom: 1px;
    padding: 0;
    color: #c9ced6;
    background: transparent;
    touch-action: none;
  }
  .lock:focus-visible {
    outline-offset: -3px;
  }
  .lock:is(:hover, :focus-visible) {
    z-index: 2;
  }
  .lock:is(.enabled, .holding) > .chip {
    color: var(--amber);
  }
  .lock:is(.enabled, .holding):hover > .chip {
    background: #f5b53d20;
  }
  .hold-ring {
    position: absolute;
    inset: -2px;
    width: 32px;
    height: 32px;
    stroke: var(--amber);
    stroke-dasharray: 100;
    stroke-dashoffset: 100;
    visibility: hidden;
  }
  .holding .hold-ring {
    visibility: visible;
    animation: unlock var(--unlock-time) linear forwards;
  }
  @keyframes unlock {
    to {
      stroke-dashoffset: 0;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .holding .hold-ring {
      animation: none;
      stroke-dasharray: 8 4;
      stroke-dashoffset: 0;
    }
  }
</style>
