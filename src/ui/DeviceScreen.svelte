<script lang="ts">
  import { onDestroy, onMount, tick, untrack } from 'svelte';
  import type { DeviceScreenUpdate, ScreenTouchPhase } from './types';

  const unlockMs = 600;
  const frameRadius = 15;
  const tabWidth = 39;
  const resizeDuration = 200;

  let {
    screen,
    onview,
    ontouch,
  }: {
    screen: DeviceScreenUpdate;
    onview: (visible: boolean) => void;
    ontouch: (phase: ScreenTouchPhase, x: number, y: number) => void;
  } = $props();

  type Position = { x: number; y: number };
  let collapsed = $state(true);
  let focused = $state(false);
  let dismissedFrame = $state.raw<DeviceScreenUpdate>();
  let invalidImage = $state('');
  let locked = $state(true);
  let holding = $state(false);
  let prompted = $state(false);
  let floatingPosition = $state<Position>();
  let collapsedPosition = $state<Position>();
  let dockPosition = $state<Position>();
  let restoreFrom: DOMRect | undefined;
  const manualPosition = $derived(
    collapsed ? collapsedPosition : focused ? undefined : floatingPosition,
  );
  const position = $derived(manualPosition ?? (collapsed ? dockPosition : undefined));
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
  let holdTimer: number | undefined;
  let promptTimer: number | undefined;
  let pointerStartedLocked = false;
  let keyboardHold = false;
  let drag: { pointer: number; offsetX: number; offsetY: number } | undefined;
  let contact: { pointer: number; sent: Position; sentAt: number } | undefined;
  let touching = $state(false);
  let trace = $state.raw<Position[]>([]);
  const touchPoint = $derived(trace[trace.length - 1]);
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

  const label = $derived(locked ? 'Hold to enable touch' : 'Lock touch');
  const focusLabel = $derived(
    focused ? 'Return printer screen to floating view' : 'Focus printer screen',
  );
  const image = $derived('image' in screen && screen !== dismissedFrame ? screen.image : '');
  const failure = $derived(
    'error' in screen
      ? screen.error
      : image && image === invalidImage
        ? 'Printer screen unavailable. The image could not be displayed.'
        : '',
  );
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
    if (!image || failure) {
      cancelHold();
      finishTouch();
    }
  });

  $effect(() => {
    if (!collapsed && !focused && frameWidth && frameHeight) {
      untrack(fit);
    }
  });

  $effect(() => {
    if (!collapsed || collapsedPosition) {
      return;
    }
    const viewer = card.closest('main');
    const header = viewer?.querySelector('header');
    const light = header?.querySelector('#light');
    if (!viewer || !header || !light) {
      return;
    }
    const observer = new ResizeObserver(dock);
    observer.observe(header);
    observer.observe(light);
    observer.observe(card);
    viewer.addEventListener('scroll', dock);
    dock();
    return () => {
      observer.disconnect();
      viewer.removeEventListener('scroll', dock);
    };
  });

  function cancelHold() {
    window.clearTimeout(holdTimer);
    holding = false;
  }

  function startHold() {
    if (!locked || holding || !image || failure) {
      return;
    }
    holding = true;
    holdTimer = window.setTimeout(() => {
      holding = false;
      prompted = false;
      locked = false;
    }, unlockMs);
  }

  function showHoldHint() {
    prompted = true;
    window.clearTimeout(promptTimer);
    promptTimer = window.setTimeout(() => (prompted = false), 2000);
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
      showHoldHint();
    } else if (!heldWithPointer) {
      finishTouch();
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
      showHoldHint();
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

  function finishTouch(event?: PointerEvent) {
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

  function stopHolding() {
    cancelHold();
    finishTouch();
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
    const next = boundedPosition(x, y);
    if (collapsed) {
      collapsedPosition = next;
    } else {
      floatingPosition = next;
    }
  }

  function dock() {
    const header = card.closest('main')?.querySelector('header');
    const light = header?.querySelector('#light');
    if (!header || !light) {
      return;
    }
    const gap = 8;
    const { width, height } = card.getBoundingClientRect();
    const lamp = light.getBoundingClientRect();
    const lightArea = light.parentElement!.getBoundingClientRect();
    const left = lightArea.left - gap - width;
    const top = lamp.top + (lamp.height - height) / 2;
    const neighbors = [header.firstElementChild, header.querySelector('.fan-islands')];
    const fitsBesideLight =
      left >= gap &&
      neighbors.every((element) => {
        if (!element) {
          return true;
        }
        const bounds = element.getBoundingClientRect();
        return (
          bounds.right <= left - gap ||
          bounds.left >= left + width + gap ||
          bounds.bottom <= top ||
          bounds.top >= top + height
        );
      });
    dockPosition = fitsBesideLight
      ? boundedPosition(left, top)
      : boundedPosition(lamp.right - width, header.getBoundingClientRect().bottom + gap);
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
      floatingPosition = boundedPosition(
        fromRight >= 8 ? fromRight : restoreFrom.left,
        restoreFrom.top,
      );
    } else if (manualPosition) {
      move(manualPosition.x, manualPosition.y);
    } else if (collapsed) {
      dock();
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
    stopHolding();
    restoreFrom = collapsed ? card.getBoundingClientRect() : undefined;
    dismissedFrame = screen;
    collapsed = !collapsed;
    frameWidth = 0;
    frameHeight = 0;
    gripHeight = 0;
    if (collapsed) {
      locked = true;
      collapsedPosition = undefined;
    }
    focused = false;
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
    stopHolding();
    focused = !focused;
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
    finishTouch();
    window.clearTimeout(holdTimer);
    window.clearTimeout(promptTimer);
  });
</script>

<svelte:window onresize={fit} onblur={stopHolding} onkeydown={handleKeys} />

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
  class:minimized={collapsed}
  class:positioned={position !== undefined}
  style:--screen-left={position && `${position.x}px`}
  style:--screen-top={position && `${position.y}px`}
  style:--unlock-time={`${unlockMs}ms`}
  style:--frame-radius={`${frameRadius}px`}
  style:--tab-width={`${tabWidth}px`}
  style:--status-height={`${statusHeight}px`}
  bind:this={card}
  bind:offsetWidth={frameWidth}
  bind:offsetHeight={frameHeight}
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
        {#if image && !failure}
          <button
            class="lock"
            class:enabled={!locked}
            class:holding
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
      <div class="panel">
        {#if image && !failure}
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
            <img
              alt="Live printer screen"
              draggable="false"
              src={image}
              onerror={() => (invalidImage = image)}
            />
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
    {/if}
  </div>
</section>

<style>
  #device-screen-scrim {
    position: fixed;
    inset: var(--viewer-top, 0px) 0 0;
    z-index: 4;
    background: #060709b3;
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
  .grip,
  .lock {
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
  .lock {
    position: relative;
    height: max(28px, var(--status-height));
    margin-bottom: 1px;
    background: transparent;
    touch-action: none;
  }
  button:focus-visible {
    z-index: 1;
    outline-offset: -3px;
  }
  .tabs button:not(.grip):is(:hover, :focus-visible),
  .lock:is(:hover, :focus-visible) {
    z-index: 2;
  }
  button:hover > .chip {
    color: #fff;
    background: #252930;
  }
  svg {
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
  .chip {
    display: grid;
    place-items: center;
    position: relative;
    width: 28px;
    height: 28px;
    border-radius: 8px;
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
  @media (prefers-reduced-motion: reduce) {
    .touch-feedback {
      animation-timing-function: step-end;
    }
    .holding .hold-ring {
      animation: none;
      stroke-dasharray: 8 4;
      stroke-dashoffset: 0;
    }
  }
</style>
