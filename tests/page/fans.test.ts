import assert from 'node:assert/strict';
import { test } from 'vitest';
import { element, metrics, numbers, publish, selectPrinter, setupPage } from './harness';

setupPage();

test('fan readings show reported percent and RPM and clear missing status', () => {
  selectPrinter();
  publish({
    generation: 1,
    stats: { ...metrics, aux_fan: { speed: 0.7, rpm: 3200 }, part_fan: { speed: 0, rpm: 0 } },
  });
  assert.deepEqual(numbers(element('[aria-label="Aux fan"]')), [70, 3200]);
  assert.equal(element('[aria-label="Aux fan"] .fan-tooltip strong').textContent, 'Aux fan');
  assert.deepEqual(numbers(element('[aria-label="Part fan"]')), [0]);
  assert.equal(document.querySelector('[aria-label="Part fan"] .fan-tooltip'), null);
  assert.equal(element('[aria-label="Part fan"]').hasAttribute('tabindex'), false);
  publish({
    generation: 1,
    stats: { ...metrics, aux_fan: { speed: null, rpm: 1234 }, part_fan: { speed: 0.5 } },
  });
  assert.deepEqual(numbers(element('[aria-label="Aux fan"]')), [1234]);
  assert.deepEqual(numbers(element('[aria-label="Part fan"]')), [50]);
  publish({ generation: 1, stats: { ...metrics, aux_fan: { speed: 2, rpm: -1 } } });
  assert.equal(document.querySelector('.fan-speed'), null);
  publish({
    generation: 1,
    stats: { ...metrics, state: 'unavailable', aux_fan: { speed: 1, rpm: 3200 } },
  });
  assert.equal(document.querySelector('.fan-speed'), null);
});

test('fan islands show reported PSU, hotend, and top cover status and clear unavailable data', () => {
  selectPrinter();
  publish({
    generation: 1,
    stats: {
      ...metrics,
      psu_fan: { speed: 0.6 },
      hotend_fan: { speed: 0.75, rpm: 16761 },
      exhaust_fan: { speed: 0.6 },
      circulation_fan: { speed: 0, rpm: 0 },
    },
  });
  assert.equal(document.querySelectorAll('.fan-island').length, 3);
  assert.deepEqual(numbers(element('[aria-label="PSU fan"]')), [60]);
  assert.deepEqual(numbers(element('[aria-label="Hotend fan"]')), [75, 16761]);
  assert.deepEqual(numbers(element('[aria-label="Exhaust fan"]')), [60]);
  assert.deepEqual(numbers(element('[aria-label="Circulation fan"]')), [0]);
  assert.equal(document.querySelector('[aria-label="Circulation fan"] .fan-tooltip'), null);
  publish({
    generation: 1,
    stats: {
      ...metrics,
      psu_fan: { speed: 0.6 },
      hotend_fan: { speed: 0.75, rpm: 16761 },
      exhaust_fan: { speed: null, rpm: null },
      circulation_fan: { speed: null, rpm: null },
    },
  });
  assert.equal(document.querySelector('.cover-island'), null);
  assert.equal(document.querySelectorAll('.fan-island').length, 2);
  assert.deepEqual(numbers(element('[aria-label="PSU fan"]')), [60]);
  assert.deepEqual(numbers(element('[aria-label="Hotend fan"]')), [75, 16761]);
  publish({
    generation: 1,
    stats: {
      ...metrics,
      psu_fan: { speed: 0 },
      exhaust_fan: { speed: null },
      circulation_fan: { rpm: null },
    },
  });
  assert.equal(document.querySelectorAll('.fan-island').length, 1);
  assert.deepEqual(numbers(element('[aria-label="PSU fan"]')), [0]);
  publish({ generation: 1, stats: { ...metrics, state: 'unavailable', psu_fan: { speed: 0.6 } } });
  assert.equal(document.querySelector('.fan-islands'), null);
  publish({ generation: 1, stats: { ...metrics, psu_fan: { rpm: 0 } } });
  assert.equal(document.querySelector('.fan-islands'), null);
  publish({ generation: 1, stats: { ...metrics, psu_fan: { speed: 2 } } });
  assert.equal(document.querySelector('.fan-islands'), null);
});

test('all fan readouts are hidden after a job ends and while idle', () => {
  selectPrinter();
  const fans = {
    aux_fan: { speed: 0.7, rpm: 3200 },
    part_fan: { speed: 1, rpm: 8200 },
    psu_fan: { speed: 0.6 },
    hotend_fan: { speed: 0.75, rpm: 16761 },
    exhaust_fan: { speed: 0.6 },
    circulation_fan: { speed: 0.5, rpm: 1500 },
  };
  for (const state of [
    'printing',
    'paused',
    'complete',
    'standby',
    'cancelled',
    'error',
    'unavailable',
    'printing',
  ]) {
    publish({ generation: 1, stats: { ...metrics, ...fans, state } });
    const active = state === 'printing' || state === 'paused';
    assert.equal(document.querySelectorAll('.fan-speed').length, active ? 6 : 0, state);
    assert.equal(document.querySelectorAll('.fan-island').length, active ? 3 : 0, state);
    assert.equal(Boolean(document.querySelector('.bed-fans')), active, state);
  }
});
