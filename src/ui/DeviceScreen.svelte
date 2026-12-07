<script lang="ts">
  import { onDestroy, onMount, tick, untrack } from 'svelte';
  import type { Attachment } from 'svelte/attachments';
  import ScreenLock from './ScreenLock.svelte';
  import ScreenSurface from './ScreenSurface.svelte';
  import type { DeviceScreenFrame, DeviceScreenUpdate, ScreenTouchPhase } from './types';

  const frameRadius = 15;
  const tabWidth = 39;
  const resizeDuration = 200;

  let {
    screen,
    onframe,
    onview,
    ontouch,
    attachDock,
  }: {
    screen: DeviceScreenUpdate;
    onframe: (frame: DeviceScreenFrame, loaded: boolean) => void;
    onview: (visible: boolean) => void;
    ontouch: (phase: ScreenTouchPhase, x: number, y: number) => void;
    attachDock: Attachment<HTMLElement>;
  } = $props();

  type Position = { x: number; y: number };
  type ScreenMode =
    | 'collapsed' // A small pill at the dock or at a dragged position.
    | 'floating' // The open screen beside the camera controls.
    | 'focused'; // The enlarged screen over a dimmed camera.
  let mode = $state<ScreenMode>('collapsed');
  const collapsed = $derived(mode === 'collapsed');
  const focused = $derived(mode === 'focused');
  let invalidFrame = $state<number>();
  let locked = $state(true);
  let holding = $state(false);
  let prompted = $state(false);
  let placement = $state<Position>();
  let restoreFrom: DOMRect | undefined;
  const position = $derived(focused ? undefined : placement);
  const docked = $derived(collapsed && !position);
  let card: HTMLElement;
  let surface: HTMLDivElement;
  let layoutChange = 0;
  let sizeAnimations: Animation[] = [];
  let frameWidth = $state(0);
  let frameHeight = $state(0);
  let gripHeight = $state(0);
  let statusHeight = $state(28);
  let restoreButton = $state<HTMLButtonElement>();
  let focusButton = $state<HTMLButtonElement>();
  let promptTimer: number | undefined;
  let drag: { pointer: number; offsetX: number; offsetY: number } | undefined;
  let lock = $state<ScreenLock>();
  let touchscreen = $state<ScreenSurface>();
  const frameOutline = $derived.by(() => {
    if (!frameWidth || !frameHeight || (!focused && !gripHeight)) {
      return '';
    }
    const radius = frameRadius - 0.5;
    const left = tabWidth + 0.5;
    const right = frameWidth - 0.5;
    const bottom = frameHeight - 0.5;
    const gripRadius = Math.min(radius, (gripHeight - 1) / 2);
    const start = focused ? left + radius : 0.5 + gripRadius;
    const outline = [
      `M ${start} 0.5 H ${right - radius}`,
      `A ${radius} ${radius} 0 0 1 ${right} ${0.5 + radius} V ${bottom - radius}`,
      `A ${radius} ${radius} 0 0 1 ${right - radius} ${bottom} H ${left + radius}`,
      `A ${radius} ${radius} 0 0 1 ${left} ${bottom - radius}`,
    ].join(' ');
    if (focused) {
      return `${outline} V ${0.5 + radius} A ${radius} ${radius} 0 0 1 ${start} 0.5 Z`;
    }

    const joinRadius = 8;
    const ledge = gripHeight - 0.5;
    return [
      `${outline} V ${ledge + joinRadius}`,
      `A ${joinRadius} ${joinRadius} 0 0 0 ${left - joinRadius} ${ledge} H ${0.5 + gripRadius}`,
      `A ${gripRadius} ${gripRadius} 0 0 1 0.5 ${ledge - gripRadius} V ${0.5 + gripRadius}`,
      `A ${gripRadius} ${gripRadius} 0 0 1 ${0.5 + gripRadius} 0.5 Z`,
    ].join(' ');
  });

  const focusLabel = $derived(
    focused ? 'Return printer screen to floating view' : 'Focus printer screen',
  );
  const frame = $derived(!collapsed && 'image' in screen ? screen : undefined);
  const failure = $derived(
    'error' in screen
      ? screen.error
      : frame && frame.frame_id === invalidFrame
        ? 'Printer screen unavailable. The image could not be displayed.'
        : '',
  );
  function settleFrame(current: DeviceScreenFrame, loaded: boolean) {
    if (!loaded) {
      invalidFrame = current.frame_id;
    }
    onframe(current, loaded);
  }

  $effect(() => {
    if (!collapsed && !focused && frameWidth && frameHeight) {
      untrack(fit);
    }
  });

  function showHoldHint() {
    prompted = true;
    window.clearTimeout(promptTimer);
    promptTimer = window.setTimeout(() => (prompted = false), 2000);
  }

  function cancelInteractions() {
    lock?.cancelHold();
    touchscreen?.finishTouch();
  }

  function boundedPosition(x: number, y: number): Position {
    const bounds = card.getBoundingClientRect();
    const viewer = card.closest('main')?.getBoundingClientRect();
    const top = (viewer?.top ?? 0) + 8;
    return {
      x: Math.max(8, Math.min(x, window.innerWidth - bounds.width - 8)),
      y: Math.max(top, Math.min(y, window.innerHeight - bounds.height - 8)),
    };
  }

  function move(x: number, y: number) {
    if (focused) {
      return;
    }
    restoreFrom = undefined;
    placement = boundedPosition(x, y);
  }

  function startDrag(event: PointerEvent) {
    if (event.button !== 0 || !event.isPrimary) {
      return;
    }
    stopSizeAnimations();
    const bounds = card.getBoundingClientRect();
    drag = {
      pointer: event.pointerId,
      offsetX: event.clientX - bounds.left,
      offsetY: event.clientY - bounds.top,
    };
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  }

  function dragCard(event: PointerEvent) {
    if (drag?.pointer === event.pointerId) {
      move(event.clientX - drag.offsetX, event.clientY - drag.offsetY);
    }
  }

  function moveWithKeys(event: KeyboardEvent) {
    const { left, top } = card.getBoundingClientRect();
    switch (event.key) {
      case 'ArrowLeft':
        move(left - 12, top);
        break;
      case 'ArrowRight':
        move(left + 12, top);
        break;
      case 'ArrowUp':
        move(left, top - 12);
        break;
      case 'ArrowDown':
        move(left, top + 12);
        break;
      default:
        return;
    }
    stopSizeAnimations();
    event.preventDefault();
  }

  function fit() {
    if (!card) {
      return;
    }
    if (!collapsed && !focused && restoreFrom) {
      const fromRight = restoreFrom.right - card.getBoundingClientRect().width;
      placement = boundedPosition(fromRight >= 8 ? fromRight : restoreFrom.left, restoreFrom.top);
    } else if (position) {
      move(position.x, position.y);
    }
  }

  function stopSizeAnimations() {
    for (const animation of sizeAnimations) {
      animation.cancel();
    }
    sizeAnimations = [];
  }

  function beginSizeChange() {
    const from = surface?.getBoundingClientRect();
    stopSizeAnimations();
    return { from, revision: ++layoutChange, wasCollapsed: collapsed };
  }

  async function animateSize(change: ReturnType<typeof beginSizeChange>) {
    await tick();
    if (change.revision !== layoutChange || !card) {
      return false;
    }
    fit();
    await tick();
    if (change.revision !== layoutChange || !surface) {
      return false;
    }

    const { from, wasCollapsed } = change;
    if (
      !from?.width ||
      !from.height ||
      !surface.animate ||
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    ) {
      return true;
    }

    const to = surface.getBoundingClientRect();
    if (!to.width || !to.height) {
      return true;
    }
    const x = from.left - to.left;
    const y = from.top - to.top;
    const scaleX = from.width / to.width;
    const scaleY = from.height / to.height;
    const opacity = wasCollapsed === collapsed ? 1 : collapsed ? 0.15 : 0.35;
    const minimizing = !wasCollapsed && collapsed;
    const shrinkEnd = 0.55;
    const keyframes: Keyframe[] = [
      {
        transform: `translate(${x}px, ${y}px) scale(${scaleX}, ${scaleY})`,
        opacity,
        easing: 'cubic-bezier(0.2, 0.75, 0.25, 1)',
      },
    ];
    if (minimizing) {
      keyframes.push({
        transform: `translate(${from.right - to.right}px, ${y}px)`,
        opacity: 1,
        offset: shrinkEnd,
        easing: 'ease-in-out',
      });
    }
    keyframes.push({ transform: 'none', opacity: 1 });
    sizeAnimations.push(surface.animate(keyframes, resizeDuration));
    if (wasCollapsed !== collapsed) {
      const contents = surface.querySelectorAll<HTMLElement>(
        collapsed ? '.collapsed > button' : '.rail, .panel',
      );
      for (const element of contents) {
        sizeAnimations.push(
          element.animate(
            [{ opacity: 0 }, { opacity: 0, offset: minimizing ? shrinkEnd : 0.45 }, { opacity: 1 }],
            resizeDuration,
          ),
        );
      }
    }
    if (minimizing) {
      const label = surface.querySelector<HTMLElement>('.restore-label');
      if (label) {
        sizeAnimations.push(
          label.animate([{ opacity: 0 }, { opacity: 1 }], {
            duration: resizeDuration,
            easing: 'step-end',
          }),
        );
      }
    }
    return true;
  }

  async function toggleCollapsed() {
    const change = beginSizeChange();
    cancelInteractions();
    restoreFrom = collapsed ? card.getBoundingClientRect() : undefined;
    mode = collapsed ? 'floating' : 'collapsed';
    placement = undefined;
    frameWidth = 0;
    frameHeight = 0;
    gripHeight = 0;
    if (collapsed) {
      locked = true;
    }
    onview(!collapsed);
    if (!(await animateSize(change))) {
      return;
    }
    if (collapsed) {
      restoreButton?.focus();
    } else {
      focusButton?.focus();
    }
  }

  function toggleFocus() {
    const change = beginSizeChange();
    cancelInteractions();
    mode = focused ? 'floating' : 'focused';
    drag = undefined;
    focusButton?.focus();
    void animateSize(change);
  }

  function handleKeys(event: KeyboardEvent) {
    if (!focused) {
      return;
    }
    if (event.key === 'Escape') {
      toggleFocus();
    } else if (event.key === 'Tab') {
      const buttons = Array.from(card.querySelectorAll<HTMLButtonElement>('.rail button'));
      const active = buttons.indexOf(document.activeElement as HTMLButtonElement);
      if (active < 0 || active === (event.shiftKey ? 0 : buttons.length - 1)) {
        event.preventDefault();
        (event.shiftKey ? buttons[buttons.length - 1] : buttons[0])?.focus();
      }
    }
  }

  onMount(() => onview(false));

  onDestroy(() => {
    layoutChange++;
    stopSizeAnimations();
    window.clearTimeout(promptTimer);
  });
</script>

<svelte:window onresize={fit} onblur={cancelInteractions} onkeydown={handleKeys} />

{#snippet grip()}
  <button
    type="button"
    class="grip"
    aria-label="Move printer screen"
    title="Drag to move, or use the arrow keys"
    onpointerdown={startDrag}
    onpointermove={dragCard}
    onlostpointercapture={() => (drag = undefined)}
    onkeydown={moveWithKeys}
    bind:offsetHeight={gripHeight}
  >
    <svg viewBox="0 0 10 16" aria-hidden="true">
      <path d="M2.5 3h0m5 0h0m-5 5h0m5 0h0m-5 5h0m5 0h0" />
    </svg>
  </button>
{/snippet}

{#if focused}<div id="device-screen-scrim"></div>{/if}
<section
  id="device-screen"
  role={focused ? 'dialog' : undefined}
  aria-modal={focused || undefined}
  aria-label="Printer screen"
  class:focused
  class:docked
  class:minimized={collapsed}
  class:positioned={position !== undefined}
  style:--screen-left={position && `${position.x}px`}
  style:--screen-top={position && `${position.y}px`}
  style:--frame-radius={`${frameRadius}px`}
  style:--tab-width={`${tabWidth}px`}
  style:--status-height={`${statusHeight}px`}
  bind:this={card}
  bind:offsetWidth={frameWidth}
  bind:offsetHeight={frameHeight}
  {@attach docked ? attachDock : undefined}
>
  <div class="screen-motion" bind:this={surface}>
    {#if collapsed}
      <div class="collapsed control-pill">
        {@render grip()}
        <button
          bind:this={restoreButton}
          class="restore"
          type="button"
          aria-label="Show printer screen"
          title={failure || undefined}
          onclick={toggleCollapsed}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <rect x="3" y="4" width="18" height="12" rx="2" /><path d="M9 20h6m-3-4v4" />
          </svg>
          <span class="restore-label">Printer screen</span>
        </button>
      </div>
    {:else}
      <div class="rail">
        <div class="tabs">
          {#if !focused}{@render grip()}{/if}
          <button
            bind:this={focusButton}
            type="button"
            aria-label={focusLabel}
            title={focusLabel}
            onclick={toggleFocus}
          >
            <span class="chip">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  d={focused
                    ? 'M9 4v5H4m11-5v5h5M9 20v-5H4m11 5v-5h5'
                    : 'M4 9V4h5m11 5V4h-5M4 15v5h5m11-5v5h-5'}
                />
              </svg>
            </span>
          </button>
          <button
            type="button"
            aria-label="Collapse printer screen"
            title="Collapse"
            onclick={toggleCollapsed}
          >
            <span class="chip">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12" /></svg>
            </span>
          </button>
        </div>
        {#if frame && !failure}
          <ScreenLock
            bind:this={lock}
            bind:locked
            bind:holding
            onlock={() => touchscreen?.finishTouch()}
            onunlock={() => (prompted = false)}
            onprompt={showHoldHint}
          />
        {/if}
      </div>
      {#if frameOutline}
        <svg
          class="frame-outline"
          viewBox={`0 0 ${frameWidth} ${frameHeight}`}
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          <path d={frameOutline} vector-effect="non-scaling-stroke" />
        </svg>
      {/if}
      <ScreenSurface
        bind:this={touchscreen}
        bind:statusHeight
        {frame}
        {failure}
        {locked}
        {holding}
        {prompted}
        onprompt={showHoldHint}
        onframe={settleFrame}
        {ontouch}
      />
    {/if}
  </div>
</section>

<style>
  #device-screen-scrim {
    position: fixed;
    inset: var(--viewer-top, 0px) 0 0;
    z-index: 4;
    background: #060709b3;
    pointer-events: auto;
  }
  #device-screen {
    --card: #15171b;
    --tab-surface: #101216;
    --amber: #f5b53d;
    --frame-inset: 6px;
    --tab-height: 36px;
    --floating-image-width: max(
      115px,
      min(
        352px,
        calc((100vw - 67px) * 2 / 3),
        calc(100vh - var(--viewer-top, 0px) - 56px),
        calc((100vh - var(--viewer-top, 0px) - 126px) * 1.5)
      )
    );
    --image-width: var(--floating-image-width);
    position: fixed;
    top: calc(var(--viewer-top, 0px) + 84px);
    left: 16px;
    z-index: 5;
    display: flex;
    color: #eef0f3;
    pointer-events: auto;
    filter: drop-shadow(0 12px 24px #0008);
  }
  #device-screen.focused {
    --image-width: calc(var(--floating-image-width) * 1.5);
    top: calc((100% + var(--viewer-top, 0px)) / 2);
    left: 50%;
    transform: translate(-50%, -50%);
  }
  #device-screen.positioned {
    top: var(--screen-top);
    left: var(--screen-left);
    transform: none;
  }
  #device-screen.minimized {
    filter: none;
  }
  .screen-motion {
    position: relative;
    display: flex;
    transform-origin: top left;
  }
  .rail {
    position: relative;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    width: var(--tab-width);
    flex: none;
  }
  .tabs {
    position: relative;
    border-radius: var(--frame-radius) 0 0 var(--frame-radius);
  }
  .tabs::before {
    content: '';
    position: absolute;
    inset: calc(var(--tab-height) - var(--frame-radius)) 0 0;
    border-bottom-left-radius: inherit;
    background: var(--tab-surface);
    pointer-events: none;
  }
  .focused .tabs::before {
    top: 0;
    right: calc(-1 * var(--frame-radius));
    border-top-left-radius: inherit;
  }
  .tabs button,
  .grip {
    display: grid;
    place-items: center;
    width: var(--tab-width);
    height: var(--tab-height);
    padding: 0;
    color: #c9ced6;
  }
  .collapsed button,
  .tabs button {
    background: transparent;
  }
  .tabs button {
    position: relative;
  }
  .tabs button:first-child {
    border-top-left-radius: var(--frame-radius);
  }
  .tabs button:last-child {
    border-bottom-left-radius: var(--frame-radius);
  }
  button:focus-visible {
    z-index: 1;
    outline-offset: -3px;
  }
  .tabs button:not(.grip):is(:hover, :focus-visible) {
    z-index: 2;
  }
  :global(:where(#device-screen) button:hover > .chip) {
    color: #fff;
    background: #252930;
  }
  :global(:where(#device-screen) svg) {
    display: block;
    width: 15px;
    height: 15px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.9;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  button.grip {
    color: #89929e;
    cursor: grab;
    touch-action: none;
  }
  .rail .grip {
    position: relative;
    z-index: 2;
    background: transparent;
  }
  button.grip:active {
    cursor: grabbing;
  }
  .grip svg {
    width: 10px;
    height: 16px;
    stroke-width: 2.8;
  }
  :global(:where(#device-screen) .chip) {
    display: grid;
    place-items: center;
    position: relative;
    width: 28px;
    height: 28px;
    border-radius: 8px;
  }
  .frame-outline {
    position: absolute;
    z-index: 1;
    inset: 0;
    width: 100%;
    height: 100%;
    overflow: visible;
    pointer-events: none;
    fill: var(--card);
    stroke: #414347;
    stroke-width: 1;
    filter: drop-shadow(-3px 2px 6px #0008);
  }
  .collapsed {
    display: flex;
    overflow: hidden;
  }
  .collapsed:is(:hover, :has(.restore:focus-visible)) {
    background: #2b3038;
    border-color: #ffffff4d;
  }
  .collapsed .grip {
    height: auto;
  }
  .restore {
    display: flex;
    align-items: center;
    gap: var(--pill-gap);
    padding: var(--pill-padding-block) var(--pill-padding-inline) var(--pill-padding-block) 4px;
  }
  .restore svg {
    width: 18px;
    height: var(--pill-content-height);
    color: #c9ced6;
  }
  @media (max-height: 340px) {
    #device-screen {
      --tab-height: 29px;
    }
  }
</style>
