import assert from 'node:assert/strict';
import { test } from 'vitest';
import {
  advance,
  field,
  metrics,
  numbers,
  publish,
  selectPrinter,
  setupPage,
  visible,
} from './harness';

setupPage();

test('heater targets show the direction only outside the temperature tolerance', () => {
  selectPrinter();
  for (const [temperature, target, displayed] of [
    [230, 240, [240, 230]],
    [238, 240, [238]],
    [250, 240, [240, 250]],
    [242, 240, [242]],
    [90, 0, [90]],
  ] as const) {
    publish({ generation: 1, stats: { ...metrics, hotend: { temperature, target } } });
    assert.deepEqual(numbers(field('hotend-value')), displayed);
    const changing = Math.abs(temperature - target) > 2;
    const tag = temperature < target ? 'sup' : 'sub';
    assert.equal(
      field('hotend-value').querySelector(tag)?.textContent ?? null,
      changing && target > 0 ? target + ' °C' : null,
    );
    assert.equal(
      field('hotend-value').querySelector('.temperature-arrow')?.textContent ?? null,
      changing ? (temperature < target ? '↑' : '↓') : null,
    );
  }
});

test('off heaters hide cooling indicators near room temperature and resume on sustained cooling', () => {
  selectPrinter();
  const update = (bed: number, hotend: number, target = 0) =>
    publish({
      generation: 1,
      stats: {
        state: 'standby',
        bed: { temperature: bed, target },
        hotend: { temperature: hotend, target },
      },
    });
  update(24, 90);
  for (let seconds = 5; seconds <= 60; seconds += 5) {
    advance(5000);
    update(seconds % 10 === 0 ? 24 : 25.5, 90 - seconds / 5);
    assert.equal(field('bed-value').querySelector('.temperature-arrow') === null, seconds === 60);
    assert.ok(
      field('hotend-value').querySelector('.temperature-arrow'),
      'Falling temperatures keep cooling',
    );
  }
  assert.deepEqual(numbers(field('bed-value')), [24]);
  for (let seconds = 5; seconds <= 60; seconds += 5) {
    advance(5000);
    update(seconds % 10 === 0 ? 24 : 25.5, 78);
    assert.equal(field('bed-value').querySelector('.temperature-arrow'), null);
  }
  assert.equal(field('hotend-value').querySelector('.temperature-arrow'), null);
  for (let seconds = 5; seconds <= 30; seconds += 5) {
    advance(5000);
    update(24, 78);
    assert.equal(field('bed-value').querySelector('.temperature-arrow'), null);
  }
  advance(5000);
  update(23, 78);
  assert.equal(field('bed-value').querySelector('.temperature-arrow'), null);
  for (let seconds = 5; seconds <= 60; seconds += 5) {
    advance(5000);
    update(23 - seconds / 10, 78);
  }
  assert.equal(field('bed-value').querySelector('.temperature-arrow')?.textContent, '↓');
  for (let seconds = 5; seconds <= 60; seconds += 5) {
    advance(5000);
    update(17, 78);
  }
  assert.equal(field('bed-value').querySelector('.temperature-arrow'), null);
  advance(5000);
  update(17, 78, 20);
  assert.equal(field('bed-value').querySelector('sup')?.textContent, '20 °C');
  advance(5000);
  update(17, 78);
  assert.ok(
    field('bed-value').querySelector('.temperature-arrow'),
    'Changing the target resets stability',
  );
});

test('off heaters show slower cooling while well above the cavity temperature', () => {
  selectPrinter();
  const cavity = 25;
  for (let seconds = 0; seconds <= 60; seconds += 5) {
    if (seconds > 0) {
      advance(5000);
    }
    publish({
      generation: 1,
      stats: {
        state: 'standby',
        cavity_temperature: cavity,
        bed: { temperature: cavity + 4 - seconds / 100, target: 0 },
        hotend: { temperature: cavity + 15 - seconds / 100, target: 0 },
      },
    });
  }
  assert.equal(field('hotend-value').querySelector('.temperature-arrow')?.textContent, '↓');
  assert.equal(field('bed-value').querySelector('.temperature-arrow'), null);
});

test('missing readings and printer changes cannot establish cooling stability', () => {
  selectPrinter();
  const update = (hotend = { temperature: 25, target: 0 }, generation = 1) =>
    publish({
      generation,
      stats: { state: 'standby', hotend },
    });
  update();
  for (let seconds = 5; seconds <= 55; seconds += 5) {
    advance(5000);
    update();
  }
  update({ temperature: NaN, target: 0 });
  advance(5000);
  update();
  assert.ok(field('hotend-value').querySelector('.temperature-arrow'));
  advance(11000);
  update();
  assert.ok(
    field('hotend-value').querySelector('.temperature-arrow'),
    'A status gap resets observations',
  );
  for (let seconds = 5; seconds <= 60; seconds += 5) {
    advance(5000);
    update();
  }
  assert.equal(field('hotend-value').querySelector('.temperature-arrow'), null);
  selectPrinter(2, 'Other printer');
  update(undefined, 2);
  assert.ok(
    field('hotend-value').querySelector('.temperature-arrow'),
    'A different printer starts fresh',
  );
});

test('a known heater target is shown without inventing a current temperature', () => {
  selectPrinter();
  publish({ generation: 1, stats: { ...metrics, bed: { target: 60 }, hotend: { target: 210 } } });
  assert.equal(field('bed-value').textContent, 'Target 60 °C');
  assert.equal(field('hotend-value').textContent, 'Target 210 °C');
  assert.equal(visible(field('hotend-value')), true);
  publish({ generation: 1, stats: { ...metrics, state: 'complete', bed: {}, hotend: {} } });
  assert.equal(visible(field('bed-value')), false);
  assert.equal(visible(field('hotend-value')), false);
});

test('the cavity shows only its current sensor reading in degrees Celsius', () => {
  selectPrinter();
  const temperature = 31.6;
  for (const state of ['printing', 'standby', 'complete']) {
    publish({ generation: 1, stats: { ...metrics, state, cavity_temperature: temperature } });
    assert.equal(field('cavity-label').textContent, 'Cavity');
    assert.equal(field('cavity-value').textContent?.trim(), Math.round(temperature) + ' °C');
    assert.equal(visible(field('cavity-value')), true);
  }
  for (const cavity_temperature of [null, undefined, NaN, Infinity]) {
    publish({ generation: 1, stats: { ...metrics, cavity_temperature } });
    assert.equal(document.getElementById('cavity-label'), null);
    assert.equal(document.getElementById('cavity-value'), null);
    assert.equal(visible(field('bed-value')), true);
  }
  publish({ generation: 1, stats: { state: 'unavailable', cavity_temperature: temperature } });
  assert.equal(document.getElementById('cavity-value'), null);
});
