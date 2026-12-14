<script lang="ts">
  import PrintStats, { estimateDuration } from './PrintStats.svelte';
  import RollingNumber from './RollingNumber.svelte';
  import type { PrintStats as Stats } from './types';

  const examples = [
    { name: 'One digit', layer: [84, 86], elapsed: [454, 514], nozzle: [213, 212] },
    { name: 'Rollover', layer: [99, 100], elapsed: [779, 780], nozzle: [210, 209] },
    { name: 'Large jump', layer: [86, 154], elapsed: [824, 1326], nozzle: [238, 197] },
    { name: 'Hours', layer: [22, 86], elapsed: [720, 2820], nozzle: [208, 214], total: 6600 },
  ];
  const defaultDuration = 100;
  let example = $state.raw(examples[3]);
  let playing = $state(!window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  let step = $state(0);
  let duration = $state(defaultDuration);
  let easing = $state('');
  let slow = $state(false);
  const layer = $derived(example.layer[step]);
  const elapsed = $derived(example.elapsed[step]);
  const estimates = $derived(example.elapsed.map((seconds) => (example.total ?? 1800) - seconds));
  const remaining = $derived(estimates[step]);
  const nozzle = $derived(example.nozzle[step]);
  const stats = $derived<Stats>({
    state: 'printing',
    phase: 'printing',
    progress: layer / 200,
    current_layer: layer,
    total_layer: 200,
    elapsed,
    remaining,
    bed: { temperature: 60, target: 60 },
    cavity_temperature: 32,
    tools: [
      { state: 'parked', material: 'PLA', color: '#fcab75' },
      { state: 'parked', material: 'PETG', color: '#83cee5' },
      { state: 'unavailable' },
      {
        state: 'connected',
        heater: { temperature: nozzle, target: 210 },
        material: 'PLA',
        material_vendor: 'Snapmaker',
        color: '#a5dcff',
        nozzle_diameter: 0.4,
      },
    ],
  });
  const start = Date.now();
  function clock(seconds: number) {
    return new Date(seconds * 1000).toISOString().slice(14, 19);
  }
  $effect(() => {
    if (!playing) {
      return;
    }
    const timer = setInterval(() => (step = 1 - step), slow ? 2200 : 1350);
    return () => clearInterval(timer);
  });
</script>

<svelte:head><title>Rolling numbers · Snapmaker U1</title></svelte:head>

<main
  class="viewer"
  style:--roll-duration={duration * (slow ? 4 : 1) + 'ms'}
  style:--roll-easing={easing || undefined}
>
  <header>
    <div>
      <small>Snapmaker U1 &nbsp; / &nbsp; Motion preview</small>
      <h1>Rolling numbers</h1>
    </div>
    <div class="buttons">
      <button onclick={() => (playing = !playing)}>
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <path d={playing ? 'M3 2h3v12H3zM10 2h3v12h-3z' : 'M3 2l11 6-11 6z'} />
        </svg>
        {playing ? 'Pause' : 'Play'}
      </button>
      <button
        class="step"
        onclick={() => {
          playing = false;
          step = 1 - step;
        }}
      >
        Step
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <path d="M2 2l9 6-9 6zM12 2h2v12h-2z" />
        </svg>
      </button>
    </div>
  </header>

  <section class="stage" aria-label="Number examples">
    <div class="buttons">
      {#each examples as item}
        <button aria-pressed={item === example} onclick={() => (example = item)}>{item.name}</button
        >
      {/each}
    </div>
    {#key example}
      <div class="examples">
        <div>
          <h2>
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M2 6l8-4 8 4-8 4zM2 10l8 4 8-4M2 14l8 4 8-4" />
            </svg>
            Layer
          </h2>
          <strong class="layer"><RollingNumber value={layer} /></strong>
          <span>{example.layer.join(' ↔ ')}</span>
        </div>
        <div>
          <h2>
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <circle cx="10" cy="10" r="8" />
              <path d="M10 5v5l3 2" />
            </svg>
            Elapsed
          </h2>
          <strong>
            <RollingNumber value={elapsed} formatted={clock(elapsed)} easing="linear" />
          </strong>
          <span>{example.elapsed.map(clock).join(' ↔ ')}</span>
        </div>
        <div>
          <h2>
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M4 2h12M4 18h12M5 2v3c0 3 4 3 4 5s-4 2-4 5v3M15 2v3c0 3-4 3-4 5s4 2 4 5v3" />
            </svg>
            Remaining
          </h2>
          <strong class:hours={remaining >= 3600}>
            <RollingNumber
              value={remaining}
              formatted={estimateDuration(remaining)}
              easing="linear"
            />
          </strong>
          <span>{estimates.map(estimateDuration).join(' ↔ ')}</span>
        </div>
        <div>
          <h2>
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M5 2h10v5H5zM4 10h12v3l-5 5H9l-5-5z" />
            </svg>
            Nozzle
          </h2>
          <strong><RollingNumber value={nozzle} /><em>°C</em></strong>
          <span>{example.nozzle.join(' ↔ ')}</span>
        </div>
      </div>
    {/key}
    <div class="tuning">
      <label>
        Duration
        <input type="range" min="60" max="400" step="10" bind:value={duration} />
        <output>{duration} ms</output>
      </label>
      <label>
        Easing
        <select bind:value={easing}>
          <option value="">By reading</option>
          <option value="ease-out">Ease out</option>
          <option value="ease-in-out">Ease in and out</option>
          <option value="linear">Linear</option>
        </select>
      </label>
      <label><input type="checkbox" bind:checked={slow} /> ¼ speed</label>
      <button
        onclick={() => {
          duration = defaultDuration;
          easing = '';
          slow = false;
        }}>Reset</button
      >
    </div>
  </section>
  <p>Reduced motion is on. The numbers update instantly.</p>
  <h2>Print panel <span>Offline sample</span></h2>
  <div class="panel">
    <PrintStats {stats} receivedAt={start + elapsed * 1000} showFanIslands={false} />
  </div>
</main>

<style>
  :global(html body) {
    overflow: auto;
    background: radial-gradient(ellipse at top, #142132, #0b0e12 72%);
  }
  main {
    width: min(897px, 94%);
    margin: clamp(24px, 7vh, 84px) auto;
    color: #edf3f9;
    font-variant-numeric: tabular-nums;
    accent-color: #7abaff;
  }
  header,
  .buttons,
  .tuning,
  label,
  button,
  h2 {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  header,
  .tuning,
  h2 {
    justify-content: space-between;
  }
  header,
  .tuning {
    flex-wrap: wrap;
  }
  header {
    margin-bottom: 24px;
  }
  small {
    color: #91c6ff;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.13em;
    text-transform: uppercase;
  }
  h1 {
    font-size: clamp(28px, 4vw, 36px);
    letter-spacing: -0.035em;
    margin: 4px 0 0;
  }
  h2 {
    font-size: 15px;
    font-weight: 550;
    margin: 32px 0 12px;
  }
  button,
  select {
    border: 1px solid #ffffff24;
    border-radius: 9px;
    background: #19232f;
    font: inherit;
    padding: 9px 14px;
  }
  button:hover,
  select:hover {
    border-color: #7abaff;
  }
  .step {
    background: #96caff;
    color: #0e1b29;
    font-weight: 600;
  }
  svg {
    width: 14px;
    fill: currentColor;
  }
  .stage,
  .panel {
    border: 1px solid #ffffff20;
    border-radius: 16px;
    background: #101720;
  }
  .stage .buttons {
    justify-content: center;
    gap: 2px;
    padding-top: 24px;
  }
  .stage button {
    font-size: 13px;
    color: #adbdcd;
    padding: 7px 12px;
    background: none;
    border-color: transparent;
  }
  .stage button[aria-pressed='true'],
  .stage button:hover {
    background: #7abaff20;
    color: #a0cbff;
  }
  .examples {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    margin: 36px 0;
    text-align: center;
  }
  .examples div + div {
    border-left: 1px solid #ffffff1a;
  }
  .examples h2 {
    justify-content: center;
    color: #c0cbd5;
    margin: 0;
    gap: 6px;
  }
  h2 svg {
    width: 18px;
    fill: none;
    stroke: #91c6ff;
    stroke-width: 1.6;
    stroke-linejoin: round;
    stroke-linecap: round;
  }
  .layer {
    display: flex;
    justify-content: flex-end;
    width: 2.3ch;
    margin-inline: auto;
  }
  strong {
    display: block;
    font-size: clamp(30px, 7vw, 68px);
    line-height: 1;
    font-weight: 550;
    letter-spacing: -0.04em;
    margin: 12px 0 16px;
  }
  .hours {
    font-size: clamp(30px, 5.5vw, 52px);
    line-height: clamp(30px, 7vw, 68px);
  }
  em {
    color: #a0cbff;
    font: 500 0.5em system-ui;
    letter-spacing: 0;
    margin-left: 0.1em;
  }
  span {
    color: #8d9fb2;
    font-size: 13px;
    font-weight: 400;
  }
  .tuning {
    padding: 18px 22px;
    border-top: 1px solid #ffffff1a;
    color: #c0cbd5;
    font-size: 13px;
  }
  input,
  select {
    cursor: pointer;
  }
  output {
    width: 50px;
    color: #a0cbff;
  }
  .panel {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    justify-items: center;
  }
  @media (max-width: 700px) {
    .examples {
      grid-template-columns: 1fr;
      margin: 16px;
    }
    .examples div {
      display: grid;
      grid-template-columns: 1fr 1.4fr;
      text-align: left;
      align-items: center;
    }
    .examples div + div {
      border-left: 0;
      border-top: 1px solid #ffffff1a;
    }
    .examples h2 {
      justify-content: start;
      align-self: end;
    }
    .layer {
      margin-inline: auto 0;
    }
    .examples span {
      align-self: start;
    }
    strong {
      grid-area: 1 / 2 / span 2;
      text-align: right;
      font-size: 40px;
    }
    .hours {
      font-size: min(10vw, 40px);
      line-height: 40px;
    }
    .stage button {
      padding-inline: 8px;
    }
    .tuning {
      padding: 14px;
    }
    label:nth-child(-n + 2) {
      width: 100%;
      justify-content: space-between;
    }
    input[type='range'] {
      flex: 1;
      min-width: 0;
    }
  }
  @media (prefers-reduced-motion: no-preference) {
    p {
      display: none;
    }
  }
</style>
