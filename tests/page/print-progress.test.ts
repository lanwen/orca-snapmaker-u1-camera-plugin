import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import {
  advance,
  button,
  click,
  element,
  field,
  lastActiveHeartbeat,
  metrics,
  numbers,
  progress,
  publish,
  selectPrinter,
  setupPage,
  visible,
} from './harness';

setupPage();

test('print statistics display incoming measurements while the camera is stopped', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(progress()), true);
  assert.equal(
    Number(progress().getAttribute('aria-valuenow')),
    42,
    'Progress rounds down to a whole percent',
  );
  assert.deepEqual(numbers(field('layers-value')), [128, 300]);
  assert.equal(field('elapsed-value').textContent, '1:10:00');
  assert.deepEqual(numbers(field('remaining-value')), [1, 40]);
  assert.equal(
    element('.chosen .material-copy strong').textContent,
    metrics.material,
    'Reported material reaches the user',
  );
  assert.deepEqual(numbers(element('.chosen .index-tab b')), [metrics.tool + 1]);
  assert.deepEqual(numbers(field('bed-value')), [70]);
  assert.deepEqual(numbers(field('hotend-value')), [240, 235]);
  assert.equal(visible(element('.chosen .swatch')), true);
  const swatch = element('.chosen .swatch').style.backgroundColor;
  publish({ generation: 1, stats: { ...metrics, color: '#ffffff' } });
  assert.notEqual(
    element('.chosen .swatch').style.backgroundColor,
    swatch,
    'The swatch follows the reported material color',
  );
  assert.equal(lastActiveHeartbeat()?.playing, false);
});

test('a fresh print clock starts on whole printer seconds', () => {
  selectPrinter();
  const readings = [
    [0, '00:00'],
    [59.9, '00:59'],
    [60, '01:00'],
    [3599, '59:59'],
    [3600, '1:00:00'],
    [4207.9, '1:10:07'],
    [NaN, '—'],
  ] as const;
  for (const [job_id, [elapsed, clock]] of readings.entries()) {
    publish({ generation: 1, stats: { ...metrics, job_id, elapsed } });
    assert.equal(field('elapsed-value').textContent, clock);
  }
  assert.equal(visible(field('elapsed-value')), false);
});

test('printer updates between ticks keep the elapsed clock on its one-second cadence', () => {
  selectPrinter();
  const clock = () => field('elapsed-value').textContent;
  const stats = { ...metrics, job_id: 1 };
  publish({ generation: 1, stats: { ...stats, phase: 'preparing', elapsed: 4200.95 } });
  advance(3000);
  assert.equal(clock(), '1:10:03');
  advance(80);
  publish({ generation: 1, stats: { ...stats, state: 'paused', elapsed: 4204.03 } });
  assert.equal(clock(), '1:10:03');
  advance(919);
  assert.equal(clock(), '1:10:03');
  advance(1);
  assert.equal(clock(), '1:10:04');
  publish({ generation: 1, stats: { ...stats, state: 'complete', elapsed: 4203.9 } });
  advance(2000);
  assert.equal(clock(), '1:10:03');
});

test('elapsed time corrects sustained drift at a tick and starts fresh for a new job', () => {
  selectPrinter();
  const clock = () => field('elapsed-value').textContent;
  const stats = { ...metrics, job_id: 1 };
  publish({ generation: 1, stats: { ...stats, elapsed: 100 } });
  advance(2250);
  publish({ generation: 1, stats: { ...stats, elapsed: 112.25 } });
  assert.equal(clock(), '01:42');
  advance(1000);
  assert.equal(clock(), '01:43');
  publish({ generation: 1, stats: { ...stats, elapsed: 113.25 } });
  advance(749);
  assert.equal(clock(), '01:43');
  advance(1);
  assert.equal(clock(), '01:44');
  advance(250);
  publish({ generation: 1, stats: { ...stats, elapsed: 115.25 } });
  advance(3000);
  publish({ generation: 1, stats: { ...stats, elapsed: 118.25 } });
  assert.equal(clock(), '01:47');
  advance(750);
  assert.equal(clock(), '01:59');
  publish({ generation: 1, stats: { ...stats, job_id: 2, elapsed: 0.5 } });
  assert.equal(clock(), '00:00');
  advance(1000);
  assert.equal(clock(), '00:01');
});

test('camera start and stop keep print estimates until status expires', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  const finish = field('finish-value').textContent;
  for (const [action, generation] of [
    ['play', 2],
    ['stop', 3],
  ] as const) {
    click(button(action));
    advance(1000);
    publish({ type: 'target', target: 'Workshop printer', generation, playback_only: true });
    assert.equal(visible(field('remaining-value')), true);
    assert.equal(visible(field('finish-value')), true);
    assert.equal(field('finish-value').textContent, finish);
  }
  advance(8000);
  assert.equal(visible(field('remaining-value')), false);
  assert.equal(visible(field('finish-value')), false);
  assert.equal(visible(field('elapsed-value')), false);
});

test('preparation gives a dated after-time from the current slicer plan and no false percentage', () => {
  vi.setSystemTime(new Date(2026, 10, 4, 23, 50, 0));
  selectPrinter();
  publish({
    generation: 1,
    stats: { ...metrics, phase: 'preparing', current_layer: 0, remaining: null },
  });
  const baseline = new Date(Date.now() + metrics.planned_total * 1000);
  const expected =
    'after ' +
    baseline.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) +
    ', ' +
    baseline.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  assert.equal(field('finish-value').textContent, expected);
  assert.equal(progress().hasAttribute('aria-valuenow'), false);
  publish({
    generation: 1,
    stats: {
      ...metrics,
      phase: 'preparing',
      current_layer: 0,
      remaining: null,
      planned_total: null,
    },
  });
  assert.equal(
    visible(field('finish-value')),
    false,
    'Missing plans cannot create a finish baseline',
  );
  publish({
    generation: 1,
    stats: { ...metrics, state: 'paused', phase: 'preparing', remaining: null },
  });
  assert.equal(visible(field('finish-value')), false, 'A pause has no finish forecast');
  assert.equal(progress().getAttribute('aria-valuenow'), '42');
});

test('pausing hides moving estimates and resuming restores them', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  const activeLabel = field('stats-state').textContent;
  assert.equal(visible(field('remaining-value')), true);
  assert.equal(visible(field('finish-value')), true);
  publish({ generation: 1, stats: { ...metrics, state: 'paused' } });
  assert.notEqual(
    field('stats-state').textContent,
    activeLabel,
    'The user can distinguish a paused job',
  );
  assert.equal(visible(field('remaining-value')), false);
  assert.equal(visible(field('finish-value')), false);
  assert.equal(progress().hasAttribute('data-shimmer'), true);
  assert.equal(visible(progress()), true, 'Pausing retains completed progress');
  assert.equal(visible(element('.chosen .index-tab b')), true);
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(field('remaining-value')), true);
  assert.equal(visible(field('finish-value')), true);
});

for (const state of ['complete', 'cancelled', 'error']) {
  test(`${state} jobs retain measurements but hide running estimates and tool, and show cooling targets`, () => {
    selectPrinter();
    publish({
      generation: 1,
      stats: {
        ...metrics,
        state,
        progress: state === 'complete' ? 1 : metrics.progress,
        hotend: { temperature: 235, target: 0 },
      },
    });
    assert.equal(visible(field('remaining-value')), false);
    assert.equal(visible(field('finish-value')), false);
    assert.equal(document.querySelectorAll('[data-tool]').length, 4);
    assert.equal(progress().hasAttribute('data-shimmer'), false);
    assert.deepEqual(numbers(field('hotend-value')), [235]);
    assert.equal(field('hotend-value').querySelector('sub'), null);
    const cooling = field('hotend-value').querySelector('.temperature-arrow.cooling');
    assert.ok(cooling);
    assert.ok(cooling.closest('[title]')?.getAttribute('title')?.trim());
    assert.equal(visible(progress()), true);
    if (state === 'complete') {
      assert.equal(Number(progress().getAttribute('aria-valuenow')), 100);
      assert.equal(visible(element('.index-stack')), false);
      assert.equal(visible(field('hotend-value')), false);
      assert.equal(visible(field('bed-value')), true);
      assert.equal(document.querySelector('.filament-traces'), null);
    }
  });
}

test('the preparation bar is warm only while a reported heater is below target', () => {
  selectPrinter();
  for (const [bed, hotend, heating] of [
    [{ temperature: 40, target: 60 }, { temperature: 210, target: 210 }, true],
    [{ temperature: 58, target: 60 }, { temperature: 209, target: 210 }, false],
    [{ temperature: 60, target: 60 }, { temperature: 205, target: 210 }, true],
    [{ temperature: NaN, target: 60 }, { temperature: 210, target: 0 }, false],
  ] as const) {
    publish({
      generation: 1,
      stats: { ...metrics, phase: 'preparing', current_layer: 0, remaining: null, bed, hotend },
    });
    assert.equal(progress().hasAttribute('data-heating'), heating);
    assert.equal(progress().hasAttribute('aria-valuenow'), false);
  }
  publish({ generation: 1, stats: metrics });
  assert.equal(
    progress().hasAttribute('data-heating'),
    false,
    'Printing stays blue even if reheating',
  );
  assert.equal(field('progress-fill').style.width, metrics.progress * 100 + '%');
});

test('layer-zero purge keeps preparation and its plan separate from remaining time', () => {
  selectPrinter();
  publish({
    generation: 1,
    stats: {
      ...metrics,
      phase: 'preparing',
      printing_duration: 60,
      current_layer: 0,
      remaining: null,
    },
  });
  assert.equal(field('stats-state').textContent, 'Preparing');
  assert.equal(visible(progress()), true);
  assert.equal(progress().hasAttribute('aria-valuenow'), false);
  assert.match(progress().getAttribute('aria-valuetext')!, /prepar/i);
  assert.equal(visible(field('remaining-value')), false);
  assert.equal(visible(field('plan-value')), true);
  assert.match(field('plan-stat').textContent!, /35m\s*\+ preparation/);
  assert.equal(visible(field('elapsed-value')), true);
  assert.equal(visible(field('finish-value')), true);
  assert.match(field('finish-value').textContent!, /^after /);
  publish({ generation: 1, stats: { ...metrics, remaining: 1331.84 } });
  assert.equal(visible(progress()), true);
  assert.deepEqual(numbers(field('remaining-value')), [23]);
  assert.equal(visible(field('finish-value')), true);
  assert.equal(visible(field('plan-value')), false);
  const finish = field('finish-value').textContent;
  advance(3000);
  assert.equal(field('finish-value').textContent, finish, 'No countdown between snapshots');
});

for (const phase of ['printing', 'unknown', 'finishing'] as const) {
  test(`${phase} without an eligible estimate shows the known plan and hides unavailable estimates`, () => {
    selectPrinter();
    publish({ generation: 1, stats: { ...metrics, phase, remaining: null } });
    assert.equal(visible(field('remaining-value')), false);
    assert.equal(visible(field('plan-value')), true);
    assert.deepEqual(numbers(field('plan-value')), [35]);
    assert.equal(visible(field('finish-value')), false);
    if (phase === 'unknown') {
      assert.equal(visible(field('stats-message')), false);
    }
    if (phase === 'finishing') {
      assert.equal(field('stats-state').textContent, 'Finishing');
    }
    assert.equal(progress().hasAttribute('data-shimmer'), true);
  });
}

test('idle and missing status never present old job details as current', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics });
  publish({ generation: 1, stats: { ...metrics, state: 'standby' } });
  assert.equal(visible(field('layers-value')), false);
  assert.equal(visible(progress()), false);
  assert.equal(visible(field('bed-value')), true);
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(element('.index-stack')), true);
  publish({ generation: 1, stats: { state: 'standby', color: 'url(untrusted)' } });
  assert.equal(document.querySelector('.chosen .material-copy'), null);
  assert.equal(visible(field('layers-value')), false);
  assert.equal(visible(progress()), false);
  assert.equal(document.querySelector('.chosen .swatch'), null);
  assert.equal(
    progress().hasAttribute('aria-valuenow'),
    false,
    'Missing progress is not announced as zero',
  );
  publish({ generation: 1, stats: null });
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(field('hotend-value')), false);
  assert.equal(visible(field('elapsed-value')), false);
  assert.equal(visible(field('stats-message')), true);
  assert.ok(field('stats-message').textContent?.trim(), 'Missing status has an explanation');
  publish({ generation: 1, stats: metrics });
  assert.equal(visible(field('hotend-value')), true);
  assert.equal(visible(field('elapsed-value')), true);
  advance(11000);
  assert.equal(visible(field('hardware-stat')), false, 'Status expires even without playback');
  assert.equal(visible(field('elapsed-value')), false);
});

test('unknown or invalid measurements stay unknown rather than becoming NaN or zero progress', () => {
  selectPrinter();
  publish({
    generation: 1,
    stats: {
      state: 'printing',
      progress: NaN,
      current_layer: -1,
      tool: 9,
      color: 'url(untrusted)',
    },
  });
  assert.equal(progress().hasAttribute('aria-valuenow'), false);
  for (const id of ['layers-value', 'remaining-value']) {
    assert.equal(visible(field(id)), false, `${id} hides missing measurements`);
    assert.deepEqual(numbers(field(id)), [], `${id} does not invent a measurement`);
    assert.doesNotMatch(field(id).textContent!, /NaN|undefined|null/);
  }
  assert.equal(document.querySelector('.chosen .swatch'), null);
  assert.equal(document.querySelector('.chosen .material-copy'), null);
  assert.equal(visible(field('elapsed-value')), false);
  assert.equal(visible(field('progress-value')), false);
  assert.equal(progress().hasAttribute('data-shimmer'), true);
  publish({ generation: 1, stats: { ...metrics, progress: 1.5 } });
  assert.equal(
    Number(progress().getAttribute('aria-valuenow')),
    100,
    'Progress cannot exceed completion',
  );
});
