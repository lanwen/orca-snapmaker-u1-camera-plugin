<script lang="ts">
  import type { Fan, PrintStats } from './types';
  import FanIcon from './FanIcon.svelte';
  import FanSpeed from './FanSpeed.svelte';

  let { stats, inHeader = false }: { stats: PrintStats | null; inHeader?: boolean } = $props();
  const number = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value >= 0;
  const reportedFan = (fan?: Fan) =>
    (number(fan?.speed) && fan.speed <= 1) || (number(fan?.rpm) && Math.round(fan.rpm) > 0);
</script>

{#if (stats?.state === 'printing' || stats?.state === 'paused') && [stats?.psu_fan, stats?.hotend_fan, stats?.exhaust_fan, stats?.circulation_fan].some(reportedFan)}
  <div class="fan-islands" class:header-fans={inHeader} aria-label="Additional cooling fans">
    {#if reportedFan(stats?.psu_fan)}<dl class="fan-island">
        <FanIcon size={12} /><FanSpeed label="PSU" value={stats?.psu_fan} />
      </dl>{/if}
    {#if reportedFan(stats?.hotend_fan)}<dl class="fan-island">
        <FanIcon size={12} /><FanSpeed label="Hotend" value={stats?.hotend_fan} />
      </dl>{/if}
    {#if [stats?.exhaust_fan, stats?.circulation_fan].some(reportedFan)}<div
        class="fan-island cover-island"
        role="group"
        aria-label="Top cover fans"
      >
        <FanIcon size={12} /><span>Top cover</span>
        <dl><FanSpeed label="Exhaust" value={stats?.exhaust_fan} /></dl>
        <dl><FanSpeed label="Circulation" value={stats?.circulation_fan} /></dl>
      </div>{/if}
  </div>
{/if}

<style>
  .fan-islands {
    position: absolute;
    right: 0;
    bottom: calc(100% + 8px);
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    align-items: stretch;
    gap: 6px;
    width: max-content;
    max-width: min(calc(100% - 32px), calc(100vw - 68px));
  }
  .fan-island {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 0;
    padding: 7px 6px;
    border: 1px solid transparent;
    border-radius: 10px;
    background: transparent;
  }
  .fan-island:hover,
  .fan-island:focus-within {
    border-color: #ffffff26;
    background: #111820e8;
    box-shadow: 0 4px 16px #0003;
    backdrop-filter: blur(18px);
  }
  .cover-island {
    gap: 8px;
  }
  .cover-island dl {
    margin: 0;
  }
  .cover-island > span {
    color: #a7b5c2;
    font-size: 8px;
    line-height: 10px;
    max-width: 24px;
  }
  .fan-islands::before {
    content: '';
    position: absolute;
    inset: -8px;
    z-index: -1;
  }
  .header-fans {
    position: relative;
    inset: auto;
    justify-content: center;
    max-width: 100%;
    pointer-events: auto;
    font-variant-numeric: tabular-nums;
    text-shadow: 0 1px 3px #000;
  }
</style>
