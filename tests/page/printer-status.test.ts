import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { flushSync, tick } from 'svelte';
import type { HostMessage } from '../../src/ui/types';
import {
  advance,
  button,
  click,
  field,
  light,
  metrics,
  progress,
  publish,
  selectPrinter,
  setVisible,
  settleFrame,
  setupPage,
  start,
  visible,
} from './harness';

setupPage();

test('status measurements expire at the ten-second boundary even for an epoch-zero receipt', () => {
  vi.setSystemTime(0);
  selectPrinter();
  publish({ generation: 1, stats: metrics, light: true });
  advance(9999);
  assert.equal(visible(field('hardware-stat')), true);
  advance(1);
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(progress()), false);
  assert.equal(light().disabled, true);
});

test('header status uses compact labels and only elapsed time after a successful reading is interrupted', () => {
  assert.equal(document.querySelector('header')!.contains(field('status-delivery')), true);
  assert.equal(field('status-delivery-value').textContent, 'Waiting');
  selectPrinter();
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(visible(field('status-delivery-value')), false);
  assert.equal(field('printer').textContent, field('stats-state').textContent);
  assert.equal(visible(field('status-age')), true);
  publish({ generation: 1, stats: metrics });
  assert.equal(field('status-delivery').dataset.state, 'fresh');
  assert.equal(visible(field('status-delivery-value')), false);
  assert.equal(visible(field('status-age')), false);
  advance(3000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(visible(field('status-delivery-value')), false);
  assert.equal(field('status-age').textContent, '…0s');
  assert.equal(field('printer').nextElementSibling, field('status-age'));
  assert.equal(field('status-age').parentElement?.matches('.printer-meta'), true);
  assert.equal(field('status-age').closest('[aria-live]:not([aria-live="off"])'), null);
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(field('status-delivery-value')), false);
  assert.equal(visible(field('status-age')), false);
});

test('first failure starts an interruption clock without inventing a successful reading', () => {
  vi.setSystemTime(0);
  selectPrinter();
  assert.equal(visible(field('status-age')), false);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(visible(field('status-age')), true);
  assert.equal(field('status-age').textContent, '…0s');
  advance(3000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(field('status-age').textContent, '…3s');
});

test('continuous fresh printing to paused starts only an observed pause clock', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  advance(3000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(field('status-age').textContent, '…0s');
  assert.equal(visible(field('status-age')), true);
  assert.match(field('status-age').getAttribute('title')!, /observed/i);
  advance(2000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(field('status-age').textContent, '…2s');
});

test('an observed pause at epoch zero survives fresh samples and camera frames', () => {
  vi.setSystemTime(0);
  start();
  publish({ generation: 1, stats: metrics });
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  advance(7000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  publish({ generation: 1, image: 'live camera', fps: 4 });
  settleFrame();
  advance(7000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(field('status-age').textContent, '…14s');
  assert.match(field('status-age').title, /observed/i);
});

test('late failed status anchors interruption to the known expiry deadline', () => {
  vi.setSystemTime(0);
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  vi.setSystemTime(15000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(field('status-age').textContent, '…5s');
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(field('status-age')), false);
  advance(2000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(field('status-age').textContent, '…0s');
  advance(3000);
  publish({ generation: 1, stats: null, status_error: 'access_denied' });
  selectPrinter();
  assert.equal(field('status-age').textContent, '…3s');
});

for (const previous of [
  { ...metrics, phase: 'preparing' as const },
  { ...metrics, state: 'preparing' },
]) {
  test('fresh preparation can establish an observed pause transition', () => {
    selectPrinter();
    publish({ generation: 1, stats: previous });
    advance(1000);
    publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
    assert.equal(field('status-age').textContent, '…0s');
    assert.equal(visible(field('status-age')), true);
  });
}

test('an already paused reading cannot reveal its current pause duration from cumulative clocks', () => {
  selectPrinter();
  publish({
    generation: 1,
    stats: { ...metrics, state: 'paused', elapsed: 50000, printing_duration: 2 },
  });
  assert.equal(visible(field('status-age')), false);
  advance(2000);
  publish({
    generation: 1,
    stats: { ...metrics, state: 'paused', elapsed: 90000, printing_duration: 5 },
  });
  assert.equal(visible(field('status-age')), false);
  publish({ generation: 1, stats: metrics });
  advance(1000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(visible(field('status-age')), true);
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(field('status-age')), false);
});

for (const end of ['standby', 'complete', 'cancelled', 'error', 'unknown']) {
  test(`a ${end} reading breaks the observed pause run`, () => {
    selectPrinter();
    publish({ generation: 1, stats: metrics });
    publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
    assert.equal(visible(field('status-age')), true);
    publish({ generation: 1, stats: { ...metrics, state: end } });
    assert.equal(visible(field('status-age')), false);
    publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
    assert.equal(visible(field('status-age')), false);
  });
}

test('status loss replaces observed pause age and paused recovery leaves pause start unknown', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  advance(3000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(field('status-age').textContent, '…0s');
  assert.match(field('status-age').getAttribute('title')!, /unavailable/i);
  advance(1000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(visible(field('status-age')), false);
});

test('a fresh paused sample after an unobserved expiry gap cannot establish or continue a pause clock', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  vi.setSystemTime(Date.now() + 10000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(visible(field('status-age')), false);
  publish({ generation: 1, stats: metrics });
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(visible(field('status-age')), true);
  vi.setSystemTime(Date.now() + 10000);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.equal(visible(field('status-age')), false);
});

for (const reset of ['generation', 'target', 'selection', 'hide', 'unsupported']) {
  test(`${reset} clears an observed pause clock`, () => {
    selectPrinter();
    publish({ generation: 1, stats: metrics });
    publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
    assert.equal(visible(field('status-age')), true);
    let generation = 1;
    if (reset === 'generation') {
      selectPrinter((generation = 2));
    }
    if (reset === 'target') {
      selectPrinter(1, 'Another target');
    }
    if (reset === 'selection') {
      publish({ type: 'selection_changed' });
      selectPrinter((generation = 2));
    }
    if (reset === 'hide') {
      setVisible(false);
      setVisible(true);
      selectPrinter((generation = 2));
    }
    if (reset === 'unsupported') {
      publish({ error: 'Unsupported target', supported: false });
      selectPrinter((generation = 2));
    }
    publish({ generation, stats: { ...metrics, state: 'paused' } });
    assert.equal(visible(field('status-age')), false);
  });
}

test('status delivery waits for an actual reading rather than a target, heartbeat or camera frame', () => {
  assert.equal(visible(field('status-delivery')), true);
  assert.equal(field('status-delivery').dataset.state, 'waiting');
  assert.equal(visible(field('status-age')), false);
  selectPrinter();
  click(button('play'));
  advance(3000);
  publish({ generation: 1, image: 'live camera', fps: 4 });
  settleFrame();
  assert.equal(field('camera').dataset.state, 'live');
  assert.equal(field('status-delivery').dataset.state, 'waiting');
  assert.equal(visible(field('status-age')), false);
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(progress()), false);
});

test('a failed first status shows interruption time without inventing prior success', () => {
  selectPrinter();
  publish({ generation: 1, stats: null, status_error: 'invalid_response' });
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.equal(visible(field('status-age')), true);
  assert.match(field('stats-message').textContent!, /response/i);
  assert.equal(field('status-age').textContent, '…0s');
  advance(15000);
  assert.equal(field('status-age').textContent, '…15s');
  assert.equal(visible(field('status-age')), true);
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(light().disabled, true);
});

test('a timeout keeps the last reading and shows its age while camera frames remain live', () => {
  start();
  publish({ generation: 1, stats: { ...metrics, psu_fan: { speed: 0.6 } }, light: true });
  assert.equal(field('status-delivery').dataset.state, 'fresh');
  advance(3000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.equal(visible(field('status-age')), true);
  assert.match(field('status-age').textContent!, /\b0s\b/);
  assert.equal(visible(field('hardware-stat')), true);
  assert.equal(visible(progress()), true);
  assert.equal(visible(field('elapsed-value')), true);
  assert.ok(document.querySelector('.fan-islands'));
  assert.equal(field('printer').dataset.indicator, 'pulse');
  assert.equal(light().disabled, true);
  advance(2000);
  publish({ generation: 1, image: 'continuing camera', fps: 5 });
  settleFrame();
  assert.equal(field('camera').dataset.state, 'live');
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.match(field('status-age').textContent!, /\b2s\b/);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' }, light: false });
  assert.equal(field('status-delivery').dataset.state, 'fresh');
  assert.equal(visible(field('status-age')), false);
  assert.equal(visible(field('hardware-stat')), true);
  assert.equal(light().disabled, false);
  assert.equal(field('stats-state').dataset.state, 'paused');
  assert.equal(field('printer').dataset.indicator, undefined);
});

test('a continuing timeout warns after ten seconds and drops the last reading after twenty', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  advance(3000);
  const timeout = { generation: 1, stats: null, status_error: 'timeout' };
  publish(timeout);
  advance(9000);
  publish(timeout);
  assert.equal(field('printer').dataset.indicator, 'pulse');
  assert.equal(visible(field('remaining-value')), true);
  advance(1000);
  assert.equal(field('printer').dataset.indicator, 'warning');
  assert.equal(visible(field('remaining-value')), true);
  assert.equal(visible(field('finish-value')), true);
  advance(9000);
  publish(timeout);
  assert.equal(field('printer').dataset.indicator, 'warning');
  advance(1000);
  assert.equal(field('printer').dataset.state, 'unavailable');
  assert.equal(field('printer').dataset.indicator, undefined);
  assert.equal(visible(field('remaining-value')), false);
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(field('stats-message')), true);
});

test('a fresh reading after the warning clears it without moving the elapsed tick', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  advance(3000);
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  advance(10500);
  assert.equal(field('printer').dataset.indicator, 'warning');
  const elapsed = field('elapsed-value').textContent;
  assert.equal(elapsed, '1:10:13');
  publish({ generation: 1, stats: { ...metrics, elapsed: metrics.elapsed + 14.1 } });
  assert.equal(field('printer').dataset.indicator, undefined);
  assert.equal(visible(field('status-age')), false);
  advance(499);
  assert.equal(field('elapsed-value').textContent, elapsed);
  advance(1);
  assert.equal(field('elapsed-value').textContent, '1:10:14');
});

test('camera playback changes and failures leave printer estimates and their expiry intact', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics, light: true });
  const finish = field('finish-value').textContent;
  for (const [action, generation] of [
    ['play', 2],
    ['stop', 3],
  ] as const) {
    advance(3000);
    if (action === 'stop') {
      publish({ generation: 2, failed: true, camera: 'Camera connection interrupted' });
      assert.equal(field('status-delivery').dataset.state, 'fresh');
    }
    click(button(action));
    publish({ type: 'target', target: 'Workshop printer', generation, playback_only: true });
    assert.equal(field('status-delivery').dataset.state, 'fresh');
    assert.equal(visible(field('hardware-stat')), true);
    assert.equal(visible(field('remaining-value')), true);
    assert.equal(visible(field('finish-value')), true);
    assert.equal(field('finish-value').textContent, finish);
  }
  advance(4000);
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.match(field('status-age').textContent!, /\b0s\b/);
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(field('remaining-value')), false);
  assert.equal(visible(field('finish-value')), false);
  assert.equal(visible(field('elapsed-value')), false);
});

test('camera frames cannot postpone status or independent light expiry', () => {
  start();
  publish({ generation: 1, stats: metrics, light: true });
  advance(9000);
  publish({ generation: 1, image: 'fresh camera', fps: 3 });
  settleFrame();
  advance(1000);
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.match(field('status-age').textContent!, /\b0s\b/);
  assert.equal(light().disabled, true);
  publish({ generation: 1, light: false });
  assert.equal(light().disabled, false);
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  advance(10000);
  publish({ generation: 1, image: 'another camera frame', fps: 3 });
  settleFrame();
  assert.equal(light().disabled, true);
  assert.equal(visible(field('hardware-stat')), false);
  assert.match(field('status-age').textContent!, /\b10s\b/);
});

for (const [seconds, expected] of [
  [12, '12s'],
  [61, '1m'],
  [3600, '1h'],
] as const) {
  test(`interruption age uses elapsed time and units at ${seconds} seconds`, () => {
    selectPrinter();
    publish({ generation: 1, stats: metrics });
    publish({ generation: 1, stats: null, status_error: 'timeout' });
    vi.setSystemTime(Date.now() + seconds * 1000);
    flushSync(() => window.dispatchEvent(new Event('pageshow')));
    assert.equal(field('status-age').textContent, '…' + expected);
    assert.doesNotMatch(field('status-age').textContent!, /NaN|undefined/);
  });
}

for (const reset of ['generation', 'target', 'selection', 'hide', 'unsupported'] as const) {
  test(`${reset} resets printer status history rather than attributing it to the next session`, () => {
    selectPrinter();
    publish({ generation: 1, stats: metrics, light: true });
    const previousJob = field('printer').textContent;
    advance(3000);
    publish({ generation: 1, stats: null, status_error: 'timeout' });
    assert.equal(visible(field('status-age')), true);
    if (reset === 'generation') {
      selectPrinter(2);
    }
    if (reset === 'target') {
      selectPrinter(1, 'Another target');
    }
    if (reset === 'selection') {
      publish({ type: 'selection_changed' });
    }
    if (reset === 'hide') {
      setVisible(false);
      setVisible(true);
    }
    if (reset === 'unsupported') {
      publish({ error: 'Selected target is unavailable.', supported: false });
      assert.equal(visible(field('status-delivery')), false);
      selectPrinter(2, 'Available target');
    }
    assert.equal(field('status-delivery').dataset.state, 'waiting');
    assert.equal(visible(field('status-age')), false);
    assert.equal(visible(field('hardware-stat')), false);
    assert.equal(visible(progress()), false);
    assert.equal(light().disabled, true);
    assert.notEqual(field('printer').textContent, previousJob);
  });
}

test('repeated current announcements and stale generations cannot fake fresh status', () => {
  selectPrinter(2, 'Current target');
  publish({ generation: 2, stats: metrics });
  advance(3000);
  publish({ generation: 2, stats: null, status_error: 'timeout' });
  selectPrinter(2, 'Current target');
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.match(field('status-age').textContent!, /\b0s\b/);
  selectPrinter(1, 'Old target');
  publish({ generation: 1, stats: metrics, light: true });
  assert.equal(field('target').textContent, 'Current target');
  assert.equal(field('status-delivery').dataset.state, 'retrying');
  assert.equal(light().disabled, true);
  publish({ generation: 2, stats: metrics });
  assert.equal(field('status-delivery').dataset.state, 'fresh');
});

for (const timer of ['interruption', 'observed pause']) {
  test(`${timer} age does not mutate the accessible state announcement`, async () => {
    selectPrinter();
    publish({ generation: 1, stats: metrics });
    publish(
      timer === 'interruption'
        ? { generation: 1, stats: null, status_error: 'timeout' }
        : { generation: 1, stats: { ...metrics, state: 'paused' } },
    );
    const label = field('status-delivery-label');
    const age = field('status-age');
    assert.equal(label.getAttribute('role'), 'status');
    assert.equal(label.getAttribute('aria-atomic'), 'true');
    assert.equal(age.getAttribute('aria-live'), 'off');
    assert.equal(age.closest('[role="status"]'), null);
    const mutations: MutationRecord[] = [];
    const observer = new MutationObserver((records) => mutations.push(...records));
    observer.observe(label, { childList: true, characterData: true, subtree: true });
    advance(3000);
    await tick();
    observer.disconnect();
    assert.equal(mutations.length, 0);
    assert.match(age.textContent!, /\b3s\b/);
  });
}

test('known status categories have distinct guidance and unknown inputs use the generic fallback', () => {
  selectPrinter();
  const guidance = ['timeout', 'access_denied', 'invalid_response', 'unreachable'].map(
    (category) => {
      publish({ generation: 1, stats: null, status_error: category });
      assert.equal(visible(field('stats-message')), true);
      const text = field('stats-message').textContent!.trim();
      assert.ok(text);
      return text;
    },
  );
  assert.equal(new Set(guidance).size, guidance.length);
  const generic = guidance.at(-1);
  for (const category of ['untrusted-secret', '__proto__', undefined]) {
    publish({ generation: 1, stats: null, status_error: category });
    assert.equal(field('stats-message').textContent!.trim(), generic);
    assert.doesNotMatch(document.body.textContent!, /untrusted-secret|__proto__/);
  }
  publish({ generation: 1, stats: null });
  assert.equal(field('stats-message').textContent!.trim(), generic);
});

for (const [category, meaning] of [
  ['access_denied', /access|denied/i],
  ['invalid_response', /response/i],
  ['unreachable', /address|connection/i],
  ['untrusted-secret', /address|connection/i],
  ['__proto__', /address|connection/i],
  [undefined, /address|connection/i],
] as const) {
  test(`status failure ${category} shows safe guidance and recovers independently of the camera`, () => {
    start();
    publish({ generation: 1, stats: metrics, light: true });
    publish({
      generation: 1,
      stats: null,
      light: null,
      status_error: category,
    });
    const guidance = field('stats-message').textContent!.trim();
    assert.equal(visible(field('stats-message')), true);
    assert.ok(guidance);
    assert.match(guidance, meaning);
    assert.equal(visible(field('hardware-stat')), false);
    assert.equal(light().disabled, true);
    publish({ generation: 1, image: 'still live' });
    settleFrame();
    publish({ generation: 1, camera: 'Camera unavailable', failed: true });
    assert.equal(field('stats-message').textContent!.trim(), guidance);
    assert.doesNotMatch(document.body.textContent!, /untrusted-secret|__proto__/);
    publish({ generation: 1, stats: metrics, light: false });
    assert.equal(visible(field('stats-message')), false);
    assert.equal(visible(field('hardware-stat')), true);
    assert.equal(light().disabled, false);
  });
}

test('status failures reset on selection and target changes and reject old generations', () => {
  selectPrinter();
  publish({ generation: 1, stats: null, status_error: 'timeout' });
  const guidance = field('stats-message').textContent;
  assert.ok(guidance?.trim());
  publish({ type: 'selection_changed' });
  assert.equal(visible(field('stats-message')), false);
  assert.notEqual(field('stats-message').textContent, guidance);
  publish({ generation: 1, stats: null, status_error: 'access_denied' });
  assert.equal(
    visible(field('stats-message')),
    false,
    'Selection rejects the previous generation before the next target arrives',
  );
  selectPrinter(2, 'Next printer');
  publish({ generation: 2, stats: metrics, light: true });
  publish({ generation: 1, stats: null, light: null, status_error: 'access_denied' });
  assert.equal(visible(field('hardware-stat')), true);
  assert.equal(light().disabled, false);
  publish({ generation: 2, stats: null, status_error: 'timeout' });
  assert.equal(field('printer').dataset.indicator, 'pulse');
  selectPrinter(3, 'Third printer');
  assert.equal(visible(field('stats-message')), false);
  assert.notEqual(field('stats-message').textContent, guidance);
});

test('the header repeats the print-state label and dot beside the address', () => {
  selectPrinter();
  publish({ generation: 1, stats: { state: 'printing' } });
  assert.equal(field('printer').textContent, 'Printing');
  assert.equal(field('printer').parentElement, field('target').parentElement);
  for (const [state, phase, label] of [
    ['printing', 'printing', 'Printing'],
    ['printing', 'preparing', 'Preparing'],
    ['printing', 'finishing', 'Finishing'],
    ['paused', 'printing', 'Paused'],
    ['complete', 'printing', 'Complete'],
    ['error', 'printing', 'Error'],
    ['cancelled', 'printing', 'Cancelled'],
    ['standby', 'printing', 'Standby'],
    ['unavailable', 'printing', 'Status unavailable'],
  ] as const) {
    publish({ generation: 1, stats: { ...metrics, state, phase } });
    assert.equal(field('printer').textContent, label);
    assert.equal(field('printer').textContent, field('stats-state').textContent);
    assert.equal(field('printer').dataset.state, field('stats-state').dataset.state);
  }
  for (const state of ['Unknown', 'unrecognized']) {
    publish({ generation: 1, stats: { state } });
    assert.equal(field('printer').textContent, state.charAt(0).toUpperCase() + state.slice(1));
  }
  for (const state of [undefined, null, 42, false, '']) {
    publish({ generation: 1, stats: { state } as unknown as HostMessage['stats'] });
    assert.equal(field('printer').textContent, 'Connecting');
  }
});
