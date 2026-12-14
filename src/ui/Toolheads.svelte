<script lang="ts">
  import { onMount, tick, type Snippet } from 'svelte';
  import type { PrintStats, Toolhead } from './types';
  import { selectTool } from './tool-selection';
  import RollingNumber from './RollingNumber.svelte';
  let {
    stats,
    standbyToolhead,
    hotend,
    bed,
    cavity,
  }: {
    stats: PrintStats | null;
    standbyToolhead: boolean;
    hotend: Snippet;
    bed: Snippet;
    cavity: Snippet<[number]>;
  } = $props();
  let root: HTMLElement;
  let dismissed = $state<number | null>(null);
  let open = $state<number | null>(null);
  let idleDismissed = $state(false);
  const tools = $derived(
    Array.from({ length: 4 }, (_, id): Toolhead =>
      stats?.state === 'unavailable'
        ? { state: 'unknown' }
        : (stats?.tools?.[id] ?? { state: 'unknown' }),
    ),
  );
  const showTabs = $derived(
    standbyToolhead || (stats?.state !== 'standby' && stats?.state !== 'complete'),
  );
  const showTraces = $derived(showTabs && !standbyToolhead);
  const flowing = $derived(stats?.state === 'printing' && stats.phase === 'printing');
  const selection = $derived(selectTool(tools));
  const connected = $derived(selection.connected);
  const active = $derived(selection.active);
  const color = (tool: Toolhead) =>
    typeof tool.color === 'string' && /^#[0-9a-f]{6}$/i.test(tool.color) ? tool.color : null;
  const material = (tool: Toolhead) =>
    [...new Set([tool.material, tool.material_subtype].filter(Boolean))].join(' ') ||
    'Not reported';
  const status = (tool: Toolhead) =>
    stats?.state === 'unavailable'
      ? 'Status unavailable'
      : {
          connected: 'Connected',
          changing: 'Changing toolhead',
          parked: 'Parked',
          unavailable: 'Toolhead unavailable',
          unknown: 'Attachment unknown',
        }[tool.state];
  const slicing = (tool: Toolhead) =>
    [
      tool.material_profile
        ? 'Sliced with: ' + tool.material_profile
        : 'Slicing profile not reported',
      stats?.layer_height
        ? 'Layer height: ' + stats.layer_height + ' mm'
        : 'Layer height not reported',
    ].join(' · ');
  let tooltipBottom = $state(0);
  let hoverBridge = $state({ height: 0, left: 0, right: 0 });
  function revealToolDetails() {
    dismissed = null;
    measure();
  }
  let paths = $state<{ id: number; d: string; color: string; active: boolean }[]>([]);
  function measure() {
    if (!root) {
      return;
    }
    if (!showTabs) {
      paths = [];
      return;
    }
    const origin = root.getBoundingClientRect();
    const row = root.querySelector('.chosen');
    if (row) {
      const rowBounds = row.getBoundingClientRect();
      const tab = row.querySelector('.index-tab')!.getBoundingClientRect();
      const tooltip = row.querySelector('.tool-tooltip')!.getBoundingClientRect();
      const card = root.closest('#stats')!.getBoundingClientRect();
      const viewer = root.closest('.viewer')!.getBoundingClientRect();
      tooltipBottom = Math.min(
        rowBounds.bottom - card.top + 4,
        rowBounds.bottom - viewer.top - tooltip.height - 4,
      );
      hoverBridge = {
        height: Math.max(0, tooltipBottom - rowBounds.height + 2),
        left: tab.left - tooltip.left - 6,
        right: tab.right - tooltip.left + 6,
      };
    }
    if (!showTraces) {
      paths = [];
      return;
    }
    const temp = (
      root.querySelector('.current-temperature .temperature-current') ??
      root.querySelector('.current-temperature dd')!
    ).getBoundingClientRect();
    const bedBounds = root.querySelector('.bed-temperature')!.getBoundingClientRect();
    paths = tools.map((tool, id) => {
      const tab = root.querySelector(`[data-tool="${id}"]`)!.getBoundingClientRect();
      const swatch = root.querySelector(`[data-swatch="${id}"]`)!.getBoundingClientRect();
      const y = tab.y + tab.height / 2 - origin.y;
      let d = `M ${swatch.x - origin.x - 4} ${y} H ${tab.right - origin.x + 4}`;
      if (id === active && root.querySelector('.current-temperature dd:not([hidden])')) {
        const start = tab.left - origin.x - 4;
        const end = bedBounds.right - origin.x + 5;
        d += ` M ${start} ${y} H ${temp.right - origin.x + 3} M ${temp.left - origin.x - 6} ${y} H ${end} M ${end} ${y - 3} V ${y + 3}`;
      }
      return {
        id,
        d,
        color: flowing ? (color(tool) ?? '#a0aab4') : '#a0aab4',
        active: id === connected && tool.filament_stage !== 'preloaded',
      };
    });
  }
  $effect(() => {
    void [stats, active];
    void tick().then(measure);
  });
  $effect(() => {
    void active;
    void stats?.state;
    open = null;
  });
  onMount(() => {
    const card = root.closest('#stats')!;
    const restoreIdle = () => {
      idleDismissed = false;
    };
    card.addEventListener('pointerenter', restoreIdle);
    card.addEventListener('focusin', restoreIdle);
    const observer = new ResizeObserver(measure);
    observer.observe(root);
    observer.observe(card);
    const viewer = root.closest('.viewer')!;
    viewer.addEventListener('scroll', measure, { passive: true });
    observer.observe(viewer);
    observer.observe(root.querySelector('.current-temperature')!);
    return () => {
      observer.disconnect();
      viewer.removeEventListener('scroll', measure);
      card.removeEventListener('pointerenter', restoreIdle);
      card.removeEventListener('focusin', restoreIdle);
    };
  });
</script>

{#snippet swatch(value: string | null, id?: number)}
  <span
    class="swatch"
    class:unknown={!value}
    data-swatch={id}
    style:background-color={value}
    aria-label={value ? 'Filament color ' + value : 'Color not reported'}
  ></span>
{/snippet}

<svelte:window
  onkeydown={(event) => {
    if (event.key === 'Escape') {
      open = null;
      dismissed = active;
      if (!showTabs) idleDismissed = true;
    }
  }}
/>

<div
  id="hardware-stat"
  class:idle={!showTabs}
  class:standby={stats?.state === 'standby'}
  style:--active-tool={Math.max(active, 0)}
  hidden={!stats || stats.state === 'unavailable'}
  bind:this={root}
  role="group"
  aria-label="Toolheads and temperatures"
>
  <dl class="sheet">
    <div class="bed-temperature">{@render bed()}</div>
    {#if stats?.state !== 'unavailable' && typeof stats?.cavity_temperature === 'number' && Number.isFinite(stats.cavity_temperature)}
      <div class="cavity-temperature" class:cavity-bottom={active < 2}>
        {@render cavity(stats.cavity_temperature)}
      </div>
    {/if}
    <div class="current-temperature" hidden={stats?.state === 'complete'}>{@render hotend()}</div>
  </dl>
  <div class="index-stack" hidden={!showTabs}>
    {#each tools as tool, id}
      {@const feederOnly = tool.filament_stage === 'preloaded'}
      {@const cross = tool.state === 'unavailable' || (feederOnly && tool.state !== 'changing')}
      {@const label =
        'Toolhead ' +
        (id + 1) +
        ' · ' +
        status(tool) +
        (feederOnly ? ' · In feeder' : '') +
        ' · ' +
        material(tool)}
      {#snippet tabContents()}
        {#if id === active}<span class="nozzle-size"
            >{tool.nozzle_diameter ?? '—'}<small>mm</small></span
          >{/if}
        <b>{id + 1}</b><span
          class="head-state"
          class:dot={!cross && (id === connected || tool.state === 'parked')}
          class:connected={id === connected}
          class:cross
          style:color={id === connected && !cross ? color(tool) : undefined}
          aria-hidden="true"
          >{tool.state === 'changing'
            ? '↻'
            : cross
              ? '×'
              : id === connected
                ? '●'
                : tool.state === 'parked'
                  ? '○'
                  : '?'}</span
        >
      {/snippet}
      <div
        class="index-row"
        class:chosen={id === active}
        data-open={open === id}
        data-dismissed={dismissed === id}
      >
        {#if id !== active && tool.state !== 'unavailable' && typeof tool.heater?.temperature === 'number' && Number.isFinite(tool.heater.temperature) && tool.heater.temperature >= 0}
          {@const target = tool.heater.target}
          {@const changing =
            typeof target === 'number' &&
            Number.isFinite(target) &&
            target > 0 &&
            Math.abs(target - tool.heater.temperature) > 2}
          <span
            class="parked-temperature"
            class:changing
            aria-label={'Toolhead ' + (id + 1) + ' temperature'}
            >{#if changing}<span
                class="temperature-arrow"
                class:heating={target > tool.heater.temperature}
                class:cooling={target < tool.heater.temperature}
                aria-label={'Target ' + Math.round(target) + ' °C'}
                >{target > tool.heater.temperature ? '↗' : '↘'}</span
              >{/if}<RollingNumber value={Math.round(tool.heater.temperature)} />
            <small>°C</small></span
          >
        {/if}
        {#if id === active}
          <button
            class="index-tab"
            data-tool={id}
            data-active={id === active}
            aria-label={label}
            aria-describedby={'tool-details-' + id}
            aria-expanded={open === id}
            onfocus={revealToolDetails}
            onpointerenter={revealToolDetails}
            onclick={() => {
              dismissed = open === id ? id : null;
              open = open === id ? null : id;
            }}
          >
            {@render tabContents()}
          </button>
        {:else}
          <span class="index-tab" data-tool={id} data-active="false" role="img" aria-label={label}
            >{@render tabContents()}</span
          >
        {/if}
        <div class="filament">
          {@render swatch(color(tool), id)}
          <span class="material-copy">
            <strong>{material(tool)}</strong>
            <small
              >{tool.state === 'unavailable'
                ? 'Toolhead unavailable'
                : id === active && !standbyToolhead
                  ? 'Slice: ' + (tool.material_profile ?? 'Not reported')
                  : tool.filament_present === false
                    ? 'No filament detected'
                    : (tool.material_vendor ?? status(tool))}</small
            >
          </span>
        </div>
        {#if id === active}<span
            class="tool-tooltip"
            style:bottom={tooltipBottom + 'px'}
            style:--bridge-height={hoverBridge.height + 'px'}
            style:--bridge-left={hoverBridge.left + 'px'}
            style:--bridge-right={hoverBridge.right + 'px'}
            id={'tool-details-' + id}
            role="tooltip"
          >
            Toolhead {id + 1} · {status(tool)} · {material(tool)}{tool.material_vendor
              ? ' · ' + tool.material_vendor
              : ''}<br />
            {feederOnly
              ? 'In feeder · '
              : tool.filament_present === false
                ? 'No filament detected · '
                : ''}{color(tool) ? '' : 'Color not reported · '}
            Nozzle: {tool.nozzle_diameter ?? '—'} mm{#if !standbyToolhead}<br />{slicing(tool)}{/if}
          </span>{/if}
      </div>
    {/each}
  </div>
  {#if !showTabs}
    <div
      class="idle-filaments"
      data-dismissed={idleDismissed}
      role="group"
      aria-label="Toolhead filament"
    >
      {#each tools as tool, id}
        {@const present = tool.state === 'unavailable' ? null : tool.filament_present}
        {@const reportedColor = present === true ? color(tool) : null}
        {@const filamentStatus =
          tool.filament_stage === 'preloaded'
            ? 'In feeder'
            : tool.filament_stage === 'loaded'
              ? 'Loaded'
              : 'Filament detected'}
        {@const description =
          tool.state === 'unavailable'
            ? 'Toolhead unavailable'
            : present === false
              ? 'No filament detected'
              : present === true
                ? filamentStatus +
                  ' · ' +
                  material(tool) +
                  (tool.material_vendor ? ' · ' + tool.material_vendor : '') +
                  ' · ' +
                  (reportedColor ?? 'Color not reported')
                : 'Filament presence not reported'}
        <div class="idle-row">
          <button
            class="idle-filament"
            aria-label={'Toolhead ' + (id + 1) + ' · ' + description}
            aria-describedby={'filament-details-' + id}
          >
            <b>{id + 1}</b>
            {#if present === false}
              <span aria-hidden="true">×</span>
            {:else}
              {@render swatch(reportedColor)}
            {/if}
          </button>
          <span class="tool-tooltip" id={'filament-details-' + id} role="tooltip">
            Toolhead {id + 1} · {description}
          </span>
        </div>
      {/each}
    </div>
  {/if}
  {#if showTraces}<svg class="filament-traces" class:flowing aria-hidden="true">
      {#each paths as path}
        <path class="trace-base" data-active={path.id === active} d={path.d} stroke={path.color} />
        {#if path.active && flowing}
          {#key connected}
            <path class="trace-draw" d={path.d} stroke={path.color} pathLength="1" />
            <path class="trace-shimmer" d={path.d} stroke={path.color} pathLength="1" />
          {/key}
        {/if}
      {/each}
    </svg>{/if}
</div>

<style>
  #hardware-stat {
    grid-column: 3;
    position: relative;
    display: grid;
    grid-template-columns: 205px minmax(0, 1fr);
    height: 88px;
    min-width: 0;
    border-left: 1px solid #ffffff28;
    padding-left: 9px;
    grid-template-rows: 88px;
  }
  .sheet {
    margin: 0;
    padding: 0 0 0 4px;
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 5px;
    align-items: start;
  }
  .current-temperature,
  .bed-temperature {
    position: relative;
    width: max-content;
    white-space: nowrap;
  }
  .bed-temperature {
    align-self: stretch;
  }
  .cavity-temperature {
    width: max-content;
    white-space: nowrap;
  }
  #hardware-stat:not(.idle) :is(.cavity-temperature, .current-temperature) {
    grid-area: 1 / 2;
  }
  #hardware-stat:is(.standby, :not(.idle)) .cavity-temperature {
    margin-left: 12px;
  }
  #hardware-stat:not(.idle) .cavity-bottom {
    align-self: end;
  }
  #hardware-stat:has(.filament-traces) .bed-temperature:has(:global(dd:not([hidden])))::after {
    content: '';
    position: absolute;
    top: 0;
    bottom: 0;
    right: -5px;
    width: 1px;
    background: #c0cbd5;
  }
  .current-temperature {
    width: auto;
    margin-right: 23px;
    transform: translateY(calc(var(--active-tool) * 22px - 7px));
  }
  .current-temperature :global(.heater-temperature) {
    position: relative;
    left: 100%;
    width: max-content;
    transform: translateX(calc(-100% - 15px));
  }
  .index-stack {
    display: grid;
    grid-template-rows: repeat(4, 22px);
    min-width: 0;
  }
  .index-row {
    position: relative;
    display: grid;
    grid-template-columns: 34px minmax(0, 1fr);
    grid-template-rows: 22px;
    gap: 18px;
    align-items: center;
    min-width: 0;
    min-height: 0;
    height: 22px;
  }
  .index-tab {
    position: relative;
    isolation: isolate;
    --status-clearance: 3.5px;
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    align-items: center;
    width: 34px;
    height: 22px;
    margin-left: -5px;
    padding: 0 4px;
    border: 1px solid transparent;
    border-radius: 0 5px 5px 0;
    background: transparent;
    color: #a7b5c2;
    font: inherit;
    cursor: default;
    box-shadow: none;
  }
  .index-row:first-child:not(.chosen) .index-tab {
    border-top-left-radius: 5px;
  }
  .index-row:last-child .index-tab {
    border-bottom-left-radius: 5px;
  }
  .index-tab::before {
    content: '';
    position: absolute;
    inset: -1px;
    border: 1px solid #465360;
    border-radius: inherit;
    z-index: -1;
    mask-image: radial-gradient(
      circle at calc(100% - 0.5px) 50%,
      transparent var(--status-clearance),
      #000 var(--status-clearance)
    );
    mask-origin: border-box;
    mask-clip: border-box;
    pointer-events: none;
  }
  .index-tab::after {
    content: '';
    position: absolute;
    top: 50%;
    left: -4px;
    width: 3px;
    height: 5px;
    transform: translateY(-50%);
    border-radius: 2px 0 0 2px;
    background: #465360;
    pointer-events: none;
  }
  .index-tab:has(.head-state.cross) {
    --status-clearance: 4.5px;
  }
  .index-tab[data-active='true'] {
    width: 56px;
    height: 28px;
    margin-left: -19px;
    z-index: 3;
    border-radius: 5px;
    color: #111820;
  }
  .index-tab[data-active='true']::before {
    inset: -1px;
    border: 1px solid #000;
    border-radius: 5px;
    background: #e0e7ef;
  }
  .index-tab[data-active='true']::after {
    left: -5px;
    width: 5px;
    height: 7px;
    background: #65717e;
  }
  .index-tab:focus-visible {
    outline: 2px solid #7abaff;
    outline-offset: 2px;
  }
  .index-row:has(+ .chosen) .index-tab::before {
    clip-path: inset(0 0 3px 0);
  }
  .chosen + .index-row .index-tab::before {
    clip-path: inset(3px 0 0 0);
  }
  .index-row:not(.chosen):has(+ .index-row:not(.chosen)) .index-tab::before {
    border-bottom-right-radius: 0;
  }
  .index-row:not(.chosen) + .index-row:not(.chosen) .index-tab::before {
    border-top: 0;
    border-top-right-radius: 0;
  }
  .index-tab b {
    grid-column: 2;
    text-align: center;
    font-size: 11px;
    font-weight: 500;
    line-height: 1;
  }
  .index-tab[data-active='true'] b {
    font-size: 22px;
  }
  .head-state {
    position: absolute;
    top: 50%;
    right: -4px;
    transform: translateY(-50%);
    display: flex;
    align-items: center;
    justify-content: center;
    width: 7px;
    height: 7px;
    color: #a7b5c2;
    font-size: 7px;
    line-height: 1;
  }
  .head-state.dot {
    right: -3px;
    width: 5px;
    height: 5px;
    font-size: 0;
  }
  .head-state.dot::after {
    content: '';
    box-sizing: border-box;
    flex: none;
    width: 5px;
    height: 5px;
    border: 1px solid currentColor;
    border-radius: 50%;
  }
  .head-state.dot.connected::after {
    background: currentColor;
  }
  .head-state.cross {
    font-size: 0;
  }
  .head-state.cross::before,
  .head-state.cross::after {
    content: '';
    position: absolute;
    top: 0;
    left: 3px;
    width: 1px;
    height: 7px;
    background: currentColor;
    transform: rotate(45deg);
  }
  .head-state.cross::after {
    transform: rotate(-45deg);
  }
  .nozzle-size {
    display: inline-flex;
    flex-direction: column;
    align-items: center;
    gap: 1px;
    line-height: 1;
    font-size: 10px;
    font-weight: 700;
    white-space: nowrap;
  }
  .nozzle-size small {
    font-size: 8px;
    font-weight: 600;
    color: #65717e;
  }
  .filament {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }
  .swatch {
    flex: 0 0 10px;
    width: 10px;
    height: 10px;
    border: 1px solid #ffffff70;
    border-radius: 2px;
    box-shadow:
      0 2px 4px #0005,
      inset 0 1px 1px #ffffff50;
  }
  .chosen .swatch {
    flex-basis: 15px;
    width: 15px;
    height: 15px;
  }
  .swatch.unknown {
    background: repeating-linear-gradient(135deg, transparent 0 3px, #a0aab4 3px 4px);
  }
  .material-copy {
    display: grid;
    min-width: 0;
  }
  .material-copy strong {
    font-size: 10px;
    font-weight: 500;
    line-height: 11px;
    color: #e0e9f0;
  }
  .material-copy small {
    font-size: 8px;
    line-height: 9px;
    color: #a9b8c5;
  }
  .material-copy > * {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
  .index-tab:not([data-active='true']) + .filament,
  .parked-temperature,
  .trace-base[data-active='false'] {
    visibility: hidden;
  }
  :global(#stats:is(:hover, :focus-within)) .filament,
  .parked-temperature.changing,
  :global(#stats:is(:hover, :focus-within)) .parked-temperature,
  :global(#stats:is(:hover, :focus-within)) .trace-base {
    visibility: visible;
  }
  .parked-temperature {
    position: absolute;
    right: calc(100% + 13.25px);
    white-space: nowrap;
    color: #a9b8c5;
    font-size: 10px;
    line-height: 16px;
  }
  .parked-temperature small {
    font-size: 7px;
  }
  .temperature-arrow {
    margin-right: 3px;
  }
  .heating {
    color: #ffbb77;
  }
  .cooling {
    color: #7abaff;
  }
  .tool-tooltip {
    position: absolute;
    right: 0;
    bottom: calc(100% + 8px);
    z-index: 6;
    width: max-content;
    max-width: min(300px, calc(100vw - 68px));
    padding: 8px 10px;
    border: 1px solid #ffffff38;
    border-radius: 8px;
    background: #111820fa;
    color: #edf3f9;
    font-size: 11px;
    line-height: 1.5;
    visibility: hidden;
    transition: visibility 0s linear 250ms;
    cursor: text;
    user-select: text;
    overflow-wrap: anywhere;
  }
  .tool-tooltip::after {
    content: '';
    position: absolute;
    top: calc(100% - 1px);
    left: 0;
    width: 100%;
    height: var(--bridge-height);
    clip-path: polygon(0 0, 100% 0, var(--bridge-right) 100%, var(--bridge-left) 100%);
    cursor: default;
  }
  .index-row:focus-within:not([data-dismissed='true']) .tool-tooltip,
  .index-row[data-open='true'] .tool-tooltip {
    visibility: visible;
    transition-delay: 0s;
  }
  .index-row[data-dismissed='true'] .tool-tooltip {
    transition: none;
  }
  @media (hover: hover) {
    .index-row:hover:not([data-dismissed='true']) .tool-tooltip {
      visibility: visible;
      transition-delay: 0s;
    }
  }
  #hardware-stat.idle {
    position: static;
    grid-template-columns: max-content max-content;
    column-gap: 36px;
    width: max-content;
    justify-self: end;
  }
  .idle-filaments {
    display: grid;
    grid-template-rows: repeat(4, 22px);
    visibility: hidden;
  }
  .idle-row {
    display: flex;
    align-items: center;
  }
  .idle-filament {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    height: 22px;
    width: 28px;
    padding: 0;
    border: 0;
    background: transparent;
    color: #a7b5c2;
    font: inherit;
    font-size: 11px;
    cursor: default;
  }
  .idle-filament b {
    font-weight: 500;
  }
  .idle-filament:focus-visible {
    outline: 2px solid #7abaff;
    outline-offset: 2px;
  }
  .idle-row .tool-tooltip::after {
    height: 10px;
    clip-path: none;
  }
  .idle-row .tool-tooltip {
    max-width: min(300px, 100%);
    transition: none;
  }
  :global(#stats:is(:hover, :focus-within)) .idle-filaments:not([data-dismissed='true']),
  :global(#stats:is(:hover, :focus-within))
    .idle-filaments:not([data-dismissed='true'])
    .idle-row:is(:hover, :focus-within)
    .tool-tooltip {
    visibility: visible;
    transition-delay: 0s;
  }
  .filament-traces {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 4;
    overflow: visible;
  }
  path {
    fill: none;
    stroke-width: 1.6;
    stroke-linecap: round;
    stroke-linejoin: round;
    filter: drop-shadow(0 1px 1px #0005) drop-shadow(0 0 2px #0003);
  }
  .trace-base {
    opacity: 0.45;
  }
  .filament-traces:not(.flowing) .trace-base {
    stroke-dasharray: 6 3;
  }
  .filament-traces:not(.flowing) .trace-base[data-active='true'] {
    opacity: 1;
    stroke-width: 1.2;
  }
  .trace-draw {
    stroke-width: 2.5;
    stroke-dasharray: 1;
    animation: trace-draw 0.9s ease-in-out both;
  }
  .trace-shimmer {
    stroke-width: 3;
    stroke-dasharray: 0.055 0.945;
    filter: brightness(1.6) drop-shadow(0 0 2px #ffffff40);
    animation: trace-flow 2.5s linear 0.9s infinite;
  }
  @keyframes trace-draw {
    from {
      stroke-dashoffset: 1;
    }
    to {
      stroke-dashoffset: 0;
    }
  }
  @keyframes trace-flow {
    from {
      stroke-dashoffset: 1;
      opacity: 0;
    }
    20%,
    85% {
      opacity: 0.9;
    }
    to {
      stroke-dashoffset: 0;
      opacity: 0;
    }
  }
  #hardware-stat.standby {
    grid-column: 2;
    border-top: 0;
    border-left: 1px solid #ffffff28;
    padding: 0 0 0 6px;
  }
  #hardware-stat.standby:not(.idle) {
    width: 360px;
    max-width: 100%;
  }
  #hardware-stat.standby.idle {
    grid-template-rows: auto;
    height: auto;
  }
  .standby.idle .sheet {
    grid-template-columns: none;
    grid-auto-flow: column;
    grid-auto-columns: max-content;
  }
  .standby.idle .current-temperature {
    width: max-content;
    margin-right: 0;
    transform: none;
  }
  .standby.idle .current-temperature :global(.heater-temperature) {
    left: auto;
    transform: none;
  }
  .standby.idle .current-temperature:has(:global(dd[hidden])) {
    display: none;
  }
  @media (max-width: 1080px), (max-height: 550px) {
    #hardware-stat {
      grid-column: 2;
      grid-row: 1 / span 2;
      align-self: center;
      border-left: 0;
      padding-left: 0;
    }
  }
  @media (max-width: 850px) {
    #hardware-stat:not(.standby) {
      grid-column: 1 / -1;
      grid-row: 3;
      border-top: 1px solid #ffffff28;
      padding-top: 12px;
      height: 101px;
    }
    #hardware-stat:not(.idle) {
      grid-template-columns: min(205px, 72%) minmax(0, 1fr);
    }
    #hardware-stat:not(.standby) .sheet {
      padding-left: 0;
    }
  }
  @media (max-width: 550px) {
    .index-row {
      column-gap: 10px;
    }
    .tool-tooltip {
      max-width: min(300px, calc(100vw - 130px));
    }
  }
  @media (hover: none) {
    .index-tab:not([data-active='true']) + .filament,
    .parked-temperature,
    .trace-base[data-active='false'] {
      visibility: visible;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .trace-draw,
    .trace-shimmer {
      animation: none;
    }
    .trace-shimmer {
      display: none;
    }
  }
</style>
