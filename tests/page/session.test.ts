import assert from 'node:assert/strict';
import { test } from 'vitest';
import { flushSync, unmount } from 'svelte';
import {
  advance,
  app,
  button,
  click,
  field,
  image,
  lastActiveHeartbeat,
  lastMessage,
  light,
  metrics,
  progress,
  publish,
  selectPrinter,
  sent,
  setVisible,
  setupPage,
  settleFrame,
  start,
  visible,
} from './harness';

setupPage();

test('opening the page monitors status but requires an explicit Play to fetch camera frames', () => {
  assert.deepEqual(lastMessage(), { type: 'activity', active: true, playing: false });
  assert.equal(button('play').disabled, true);
  selectPrinter();
  assert.equal(button('play').disabled, false);
  assert.equal(visible(button('play')), true);
  assert.equal(visible(button('stop')), false);
  click(button('play'));
  assert.deepEqual(lastMessage(), { type: 'activity', active: true, playing: true, generation: 1 });
  assert.equal(visible(button('play')), false);
  assert.equal(visible(button('stop')), true);
});

test('activity renewals carry the selected generation while a reappearing page handshakes afresh', () => {
  selectPrinter(4);
  advance(1000);
  assert.deepEqual(lastMessage(), {
    type: 'activity',
    active: true,
    playing: false,
    generation: 4,
  });
  setVisible(false);
  assert.deepEqual(lastMessage(), { type: 'activity', active: false, generation: 4 });
  setVisible(true);
  assert.deepEqual(lastMessage(), { type: 'activity', active: true, playing: false });
  publish({ type: 'selection_changed' });
  assert.deepEqual(lastMessage(), { type: 'activity', active: true, playing: false });
});

test('an unavailable target restarts the handshake so corrected configuration can recover', () => {
  selectPrinter(7);
  publish({ error: 'Connection details are missing.', supported: true });
  advance(1000);
  assert.deepEqual(lastMessage(), { type: 'activity', active: true, playing: false });
  selectPrinter(8, 'Recovered printer');
  publish({ generation: 8, stats: metrics, light: false });
  advance(1000);
  assert.deepEqual(lastMessage(), {
    type: 'activity',
    active: true,
    playing: false,
    generation: 8,
  });
  assert.equal(button('play').disabled, false);
  assert.equal(visible(field('hardware-stat')), true);
});

test('a new generation for the same printer waits for its own statistics and light', () => {
  selectPrinter();
  publish({ generation: 1, stats: metrics, light: true });
  click(button('play'));
  selectPrinter(2);
  assert.equal(field('status-delivery').dataset.state, 'waiting');
  assert.equal(visible(progress()), false);
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(light().disabled, true);
  publish({ generation: 2, stats: metrics, light: false });
  assert.equal(field('status-delivery').dataset.state, 'fresh');
  assert.equal(visible(progress()), true);
  assert.equal(light().disabled, false);
  assert.equal(light().getAttribute('aria-checked'), 'false');
});

test('visibility stops monitoring once, ignores late loads, and returning requires Play again', () => {
  start();
  publish({ generation: 1, image: 'frame' });
  setVisible(false);
  assert.deepEqual(lastMessage(), { type: 'activity', active: false, generation: 1 });
  const inactiveCount = sent.length;
  settleFrame();
  advance(5000);
  click(light());
  assert.equal(
    sent.length,
    inactiveCount,
    'Hidden pages do not acknowledge frames, send commands, or keep monitoring',
  );
  assert.equal(visible(image()), false);
  setVisible(true);
  assert.deepEqual(lastMessage(), { type: 'activity', active: true, playing: false });
  assert.equal(visible(button('play')), true);
});

test('window focus does not control playback, but a stale image is no longer presented as live', () => {
  start();
  publish({ generation: 1, image: 'frame' });
  settleFrame();
  window.dispatchEvent(new Event('blur'));
  advance(1000);
  assert.equal(lastActiveHeartbeat()?.playing, true);
  assert.equal(visible(image()), true);
  advance(6000);
  assert.equal(visible(image()), true, 'A stalled feed retains its last frame');
  assert.equal(field('camera').dataset.state, 'error');
  assert.ok(field('camera').textContent?.trim(), 'A stalled feed has an explanation');
});

test('selection changes stop playback, explain unavailable targets, and allow later recovery', () => {
  start();
  publish({ type: 'selection_changed' });
  assert.equal(lastActiveHeartbeat()?.playing, false);
  assert.equal(button('play').disabled, true);
  for (const supported of [false, true]) {
    const reason = supported
      ? 'A configured address is required'
      : 'This preset cannot supply a camera';
    publish({ error: reason, supported });
    assert.equal(visible(button('play')), false);
    assert.equal(light().disabled, true);
    const warning = [...document.querySelectorAll<HTMLElement>('[role="status"]')].find(
      (node) => visible(node) && node.textContent?.includes(reason),
    );
    assert.ok(warning, 'The host-provided reason is visible');
    const messageCount = sent.length;
    click(button('play'));
    assert.equal(sent.length, messageCount);
    setVisible(false);
    setVisible(true);
    assert.equal(visible(button('play')), false, 'Returning does not bypass target resolution');
  }
  selectPrinter(2);
  assert.equal(button('play').disabled, false);
  assert.equal(visible(button('play')), true);
  click(button('play'));
  assert.equal(lastActiveHeartbeat()?.playing, true);
  publish({ generation: 2, light: false });
  assert.equal(light().disabled, false);
  publish({ error: 'Temporary connection failure' });
  assert.equal(
    visible(button('stop')),
    true,
    'A transport error does not reclassify the selected preset',
  );
  assert.equal(visible(field('warning')), false);
});

test('unmount ends monitoring and later browser events or host messages cannot restart it', async () => {
  start();
  publish({ generation: 1, image: 'frame' });
  const pendingLoad = image().onload!;
  const pendingImage = image();
  await unmount(app);
  assert.deepEqual(lastMessage(), { type: 'activity', active: false, generation: 1 });
  const messageCount = sent.length;
  advance(5000);
  flushSync(() => {
    window.dispatchEvent(new Event('pageshow'));
    document.dispatchEvent(new Event('visibilitychange'));
    pendingLoad.call(pendingImage, new Event('load'));
  });
  publish({ type: 'target', generation: 2, target: 'After unmount' });
  assert.equal(sent.length, messageCount);
});

test('resolved consent clears its warning before playback starts', () => {
  publish({ error: 'Reset allow_preset_connection to null', supported: true });
  assert.equal(visible(field('warning')), true);
  selectPrinter();
  assert.equal(visible(field('warning')), false);
  assert.equal(field('warning-label').textContent, '');
  assert.equal(visible(field('notice')), false);
  assert.equal(visible(button('play')), true);
});

test('configuration warnings separate the title from advice and mark config properties as code', () => {
  const title = 'Missing endpoint.';
  const property = 'host';
  const advice = `Configure "${property}" to reach the printer.`;
  publish({ error: `${title} ${advice}`, supported: true });
  assert.equal(field('warning-title').textContent, title);
  assert.equal(field('warning-recommendation').textContent?.trim(), advice.replaceAll('"', ''));
  assert.equal(field('warning-recommendation').querySelector('code')?.textContent, property);
});
