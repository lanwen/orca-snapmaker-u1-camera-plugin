import assert from 'node:assert/strict';
import { test } from 'vitest';
import { flushSync, tick } from 'svelte';
import type { Toolhead } from '../../src/ui/types';
import {
  click,
  element,
  field,
  metrics,
  numbers,
  publish,
  receive,
  selectPrinter,
  sent,
  setupPage,
  visible,
} from './harness';

setupPage();

test('toolhead details preserve reported material and expose slicing and layer height on focus or tap', () => {
  selectPrinter();
  const details = {
    layer_height: 0.2,
    material: 'PLA',
    material_vendor: 'Snapmaker',
    material_subtype: 'SnapSpeed',
    material_profile: 'Snapmaker PLA <b>SnapSpeed</b> @U1',
  };
  publish({ generation: 1, stats: { ...metrics, ...details } });
  const tab = element('[data-tool="2"]');
  const material = `${details.material} ${details.material_subtype}`;
  assert.ok(tab.getAttribute('aria-label')!.includes(material));
  assert.ok(field('tool-details-2').textContent!.includes(`${details.layer_height} mm`));
  assert.ok(field('tool-details-2').textContent!.includes(details.material_profile));
  assert.equal(
    field('tool-details-2').querySelector('b'),
    null,
    'Profile text is not parsed as HTML',
  );
  assert.ok(tab.nextElementSibling!.textContent!.includes(material));
  assert.deepEqual(
    Array.from(document.querySelectorAll('.index-tab b'), (node) => node.textContent),
    ['1', '2', '3', '4'],
  );
  for (const id of [0, 1, 3]) {
    assert.equal(document.querySelector('#tool-details-' + id), null);
    assert.equal(element('[data-tool="' + id + '"]').getAttribute('aria-describedby'), null);
  }
  const before = sent.length;
  click(tab);
  assert.equal(tab.getAttribute('aria-expanded'), 'true');
  assert.equal(sent.length, before, 'Inspecting a tab never sends a tool-change command');
  tab.focus();
  assert.equal(document.activeElement, tab);
});

test('feeder-only filament shows a cross by the toolhead and keeps the material visible', () => {
  selectPrinter();
  const tool: Toolhead = {
    state: 'parked',
    material: 'PLA',
    color: '#83CEE5',
    filament_present: true,
    filament_stage: 'preloaded',
  };
  publish({ generation: 1, stats: { ...metrics, tools: [tool] } });
  const tab = element('[data-tool="0"]');
  assert.equal(tab.querySelector('.head-state')?.textContent?.trim(), '×');
  assert.ok(tab.getAttribute('aria-label')?.includes('In feeder'));
  assert.equal(tab.nextElementSibling?.querySelector('strong')?.textContent, tool.material);
  assert.equal(
    element('[data-swatch="0"]').getAttribute('aria-label'),
    'Filament color ' + tool.color,
  );

  publish({ generation: 1, stats: { ...metrics, tools: [{ ...tool, filament_stage: 'loaded' }] } });
  assert.equal(tab.querySelector('.head-state')?.textContent?.trim(), '○');
  assert.ok(!tab.getAttribute('aria-label')?.includes('In feeder'));
});

test('tool tabs and the current heater agree when attachment evidence changes', () => {
  selectPrinter();
  const cases: [Toolhead['state'][], number, number][] = [
    [['changing', 'connected', 'parked', 'unknown'], 1, 1],
    [['connected', 'changing', 'connected', 'unknown'], 1, -1],
    [['parked', 'changing', 'unknown', 'changing'], 1, -1],
    [['connected', 'parked', 'connected', 'unknown'], -1, -1],
    [['unknown', 'parked', 'unavailable', 'unknown'], -1, -1],
  ];
  for (const [states, active, connected] of cases) {
    const tools = states.map((state, id) => ({
      state,
      heater: { temperature: 100 + id, target: 100 + id },
    }));
    publish({ generation: 1, stats: { ...metrics, tools } });
    assert.equal(
      document.querySelector('.index-tab[data-active="true"]')?.getAttribute('data-tool') ?? null,
      active < 0 ? null : String(active),
    );
    assert.equal(visible(field('hotend-value')), active >= 0);
    assert.deepEqual(numbers(field('hotend-value')), active < 0 ? [] : [100 + active]);
    assert.equal(
      document
        .querySelector('.head-state.connected')
        ?.closest('[data-tool]')
        ?.getAttribute('data-tool') ?? null,
      connected < 0 ? null : String(connected),
    );
  }
});

test('standby shows the numbered toolhead stack when the selected toolhead has a temperature', () => {
  selectPrinter();
  const toolNumber = 3;
  const hotend = { temperature: 26, target: 0 };
  const materialProfile = 'Previous print profile';
  const tools: Toolhead[] = Array.from({ length: 4 }, (_, id) =>
    id + 1 === toolNumber
      ? { state: 'connected', heater: hotend, material_profile: materialProfile }
      : { state: 'parked' },
  );
  const stats = { state: 'standby', hotend };
  publish({ generation: 1, stats: { ...stats, tools } });
  const tab = element('.index-tab[data-active="true"]');
  assert.equal(visible(tab), true);
  assert.deepEqual(numbers(tab.querySelector('b')!), [toolNumber]);
  assert.equal(visible(field('hotend-value')), true);
  assert.deepEqual(numbers(field('hotend-value')), [hotend.temperature]);
  assert.equal(Boolean(document.querySelector('.filament-traces')), false);
  assert.ok(!tab.parentElement!.textContent!.includes(materialProfile));

  flushSync(() => receive({ generation: 1, stats }));
  assert.equal(visible(element('.index-stack')), false);
  assert.equal(visible(field('hotend-label')), true);

  publish({ generation: 1, stats: { ...stats, tools: [{ state: 'connected' }] } });
  assert.equal(visible(element('.index-stack')), false);
  assert.equal(visible(field('hotend-value')), false);
  assert.equal(document.querySelector('#hotend-label:not([hidden])'), null);
});

test('missing or null tools allow the hotend fallback while an empty array stays unknown', () => {
  selectPrinter();
  const stats = { ...metrics, hotend: { temperature: 210, target: 210 } };
  for (const tools of [undefined, null]) {
    const message = JSON.parse(JSON.stringify({ generation: 1, stats: { ...stats, tools } }));
    flushSync(() => receive(message));
    assert.equal(visible(field('hotend-value')), true);
    assert.deepEqual(numbers(field('hotend-value')), [stats.hotend.temperature]);
    assert.equal(document.querySelector('.index-tab[data-active="true"]'), null);
  }
  publish({ generation: 1, stats: { ...stats, tools: [] } });
  assert.equal(visible(field('hotend-value')), false);
  assert.equal(document.querySelector('.index-tab[data-active="true"]'), null);
});

test('four toolheads follow physical status and never display another head temperature', () => {
  selectPrinter();
  const tools = [
    { state: 'parked' as const, material: 'PLA', heater: { temperature: 25, target: 0 } },
    {
      state: 'connected' as const,
      material: 'PETG',
      nozzle_diameter: 0.6,
      heater: { temperature: 180, target: 240 },
    },
    { state: 'unknown' as const },
    { state: 'unavailable' as const },
  ];
  publish({ generation: 1, stats: { ...metrics, tools } });
  assert.equal(document.querySelectorAll('[data-tool]').length, 4);
  assert.equal(element('[data-active="true"]').getAttribute('data-tool'), '1');
  assert.deepEqual(numbers(field('hotend-value')), [240, 180]);
  assert.deepEqual(numbers(element('.parked-temperature')), [25]);
  assert.equal(element('.parked-temperature').getAttribute('aria-label'), 'Toolhead 1 temperature');
  assert.equal(document.querySelectorAll('.parked-temperature').length, 1);
  assert.match(element('[data-tool="3"]').getAttribute('aria-label')!, /unavailable/);
  for (const [target, direction, arrow] of [
    [210, 'heating', '↗'],
    [100, 'cooling', '↘'],
  ] as const) {
    publish({
      generation: 1,
      stats: {
        ...metrics,
        tools: tools.map((tool, id) =>
          id === 0 ? { ...tool, heater: { temperature: 157, target } } : tool,
        ),
      },
    });
    assert.equal(element('.parked-temperature .' + direction).textContent, arrow);
    assert.ok(element('.parked-temperature').classList.contains('changing'));
  }
  for (const temperature of [undefined, NaN, Infinity, -1]) {
    publish({
      generation: 1,
      stats: {
        ...metrics,
        tools: tools.map((tool, id) => (id === 0 ? { ...tool, heater: { temperature } } : tool)),
      },
    });
    assert.equal(document.querySelector('.parked-temperature'), null);
  }
  publish({
    generation: 1,
    stats: { ...metrics, tools: tools.map((tool) => ({ ...tool, state: 'parked' })) },
  });
  assert.equal(document.querySelector('.index-tab[data-active="true"]'), null);
  assert.equal(visible(field('hotend-value')), false);
  publish({
    generation: 1,
    stats: { state: 'unavailable', tools, bed: { temperature: 60, target: 60 } },
  });
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(field('bed-value')), false);
  assert.equal(visible(element('[data-tool="0"]')), false);
  assert.equal(document.querySelector('.index-tab[data-active="true"]'), null);
});

test('filament paths show flow only during confirmed model printing', async () => {
  selectPrinter();
  for (const [state, phase, flowing] of [
    ['printing', 'preparing', false],
    ['printing', 'printing', true],
    ['paused', 'printing', false],
    ['printing', 'unknown', false],
    ['printing', 'finishing', false],
    ['printing', 'printing', true],
  ] as const) {
    publish({ generation: 1, stats: { ...metrics, state, phase } });
    await tick();
    flushSync();
    assert.equal(Boolean(document.querySelector('.trace-shimmer')), flowing);
    assert.equal(Boolean(document.querySelector('.trace-draw')), flowing);
    assert.equal(
      element('.trace-base[data-active="true"]').getAttribute('stroke'),
      flowing ? metrics.color : '#a0aab4',
    );
  }
});
