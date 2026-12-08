import assert from 'node:assert/strict';
import { test } from 'vitest';
import {
  advance,
  button,
  click,
  field,
  lastMessage,
  light,
  metrics,
  publish,
  selectPrinter,
  sent,
  setVisible,
  setupPage,
  settleFrame,
  visible,
} from './harness';

setupPage();

test('light toggles are host-confirmed and work without starting playback', () => {
  selectPrinter();
  publish({ generation: 1, light: false });
  click(light());
  assert.deepEqual(lastMessage(), { type: 'light', enabled: true, generation: 1 });
  assert.equal(light().getAttribute('aria-checked'), 'false', 'A request is not confirmation');
  publish({ generation: 1, light: true });
  assert.equal(light().getAttribute('aria-checked'), 'true');
  click(light());
  assert.deepEqual(lastMessage(), { type: 'light', enabled: false, generation: 1 });
  const failure = 'The printer rejected the light command';
  publish({ generation: 1, light_error: failure });
  assert.equal(
    field('light-error').textContent,
    failure,
    'Light failures appear beside the control',
  );
  publish({ generation: 1, light: false });
  assert.equal(
    field('light-error').textContent,
    failure,
    'Polling does not dismiss a failed action',
  );
  click(light());
  assert.equal(visible(field('light-error')), false, 'Retry clears the previous action error');
  assert.equal(
    sent.some((message) => message.type === 'activity' && message.active && message.playing),
    false,
  );
});

for (const confirmed of [false, true]) {
  for (const withStats of [false, true]) {
    test(`light ${confirmed} expires and recovers with ${withStats ? 'combined' : 'light-only'} updates`, () => {
      selectPrinter();
      publish({ generation: 1, light: confirmed, ...(withStats ? { stats: metrics } : {}) });
      assert.equal(light().disabled, false);
      advance(6000);
      click(button('play'));
      publish({ generation: 1, image: 'frame' });
      settleFrame();
      selectPrinter();
      publish({ generation: 1, stats: metrics });
      advance(5000);
      assert.equal(light().disabled, true, 'Unrelated messages cannot renew the light reading');
      assert.equal(
        light().getAttribute('aria-checked'),
        'false',
        'Expired light has no current value',
      );
      const commands = sent.filter((message) => message.type === 'light').length;
      click(light());
      assert.equal(sent.filter((message) => message.type === 'light').length, commands);
      publish({ generation: 0, light: confirmed });
      assert.equal(light().disabled, true, 'An old generation cannot restore the control');
      publish({ generation: 1, light: !confirmed });
      assert.equal(light().disabled, false);
      assert.equal(light().getAttribute('aria-checked'), String(!confirmed));
      click(light());
      assert.deepEqual(lastMessage(), { type: 'light', enabled: confirmed, generation: 1 });
    });
  }
}

test('light-only updates renew light freshness while stopped without renewing statistics', () => {
  selectPrinter();
  publish({ generation: 1, light: true, stats: metrics });
  advance(6000);
  publish({ generation: 1, light: false });
  advance(5000);
  assert.equal(light().disabled, false);
  assert.equal(light().getAttribute('aria-checked'), 'false');
  assert.equal(visible(field('hardware-stat')), false, 'Light updates do not renew statistics');
  advance(6000);
  assert.equal(light().disabled, true);
  publish({ generation: 1, light: true });
  assert.equal(light().disabled, false);
  assert.equal(light().getAttribute('aria-checked'), 'true');
  assert.equal(
    sent.some((message) => message.type === 'activity' && message.active && message.playing),
    false,
  );
});

test('hidden light updates cannot restore an expired light on return', () => {
  selectPrinter();
  publish({ generation: 1, light: true });
  setVisible(false);
  advance(11000);
  publish({ generation: 1, light: true });
  setVisible(true);
  publish({ generation: 1, stats: metrics });
  assert.equal(light().disabled, true);
  assert.equal(light().getAttribute('aria-checked'), 'false');
  assert.equal(visible(button('play')), true, 'Returning does not start camera playback');
  selectPrinter(2);
  publish({ generation: 2, light: false });
  assert.equal(light().disabled, false);
  assert.equal(light().getAttribute('aria-checked'), 'false');
});

test('an unavailable light cannot send commands and keeps its last confirmed state', () => {
  assert.equal(light().disabled, true);
  const initialMessages = sent.length;
  click(light());
  assert.equal(sent.length, initialMessages);
  selectPrinter();
  publish({ generation: 1, light: true });
  publish({ generation: 1, error: 'Printer is unreachable' });
  assert.equal(light().disabled, true);
  assert.equal(
    light().getAttribute('aria-checked'),
    'true',
    'Loss of connectivity does not imply the lamp turned off',
  );
  const disconnectedMessages = sent.length;
  click(light());
  assert.equal(sent.length, disconnectedMessages);
  publish({ generation: 1, light: false });
  assert.equal(light().disabled, false);
  assert.equal(light().getAttribute('aria-checked'), 'false');
  click(light());
  assert.deepEqual(lastMessage(), { type: 'light', enabled: true, generation: 1 });
});
