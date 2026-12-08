import assert from 'node:assert/strict';
import { test } from 'vitest';
import { flushSync } from 'svelte';
import type { HostMessage } from '../../src/ui/types';
import {
  activeURLs,
  advance,
  click,
  element,
  publish,
  sent,
  setVisible,
  setupPage,
} from './harness';

setupPage();

const screen_generation = 42;
const screenTarget = 'Workshop printer';
const selectScreenPrinter = () =>
  publish({ type: 'target', generation: 1, target: screenTarget, screen_generation });
const sendScreen = (
  device_screen: HostMessage['device_screen'],
  screen_view = 0,
  generation = screen_generation,
) => publish({ type: 'device_screen', screen_generation: generation, screen_view, device_screen });
const sendScreenFrame = (view: number, frame_id: number) =>
  sendScreen({ image: 'data:image/png;base64,QQ==', frame_id }, view);
const showPrinterScreen = () =>
  click(element('#device-screen button[aria-label="Show printer screen"]'));

test('the printer screen unlocks on a hold and can be locked again explicitly', () => {
  selectScreenPrinter();
  assert.equal(document.querySelector('#device-screen'), null);
  sendScreen({ available: true });
  showPrinterScreen();
  sendScreenFrame(1, 1);
  const lock = () => element('#device-screen button[aria-label*="touch" i]:not([aria-disabled])');
  const touchscreen = element('#device-screen button[aria-label="Printer touchscreen"]');
  const locked = () => touchscreen.getAttribute('aria-disabled') === 'true';
  const hold = (event: 'keydown' | 'keyup') =>
    flushSync(() => lock().dispatchEvent(new KeyboardEvent(event, { bubbles: true, key: ' ' })));

  assert.equal(locked(), true);
  hold('keydown');
  hold('keyup');
  advance(1000);
  assert.equal(locked(), true);
  hold('keydown');
  advance(1000);
  hold('keyup');
  assert.equal(locked(), false);
  advance(30_000);
  assert.equal(locked(), false);
  click(lock());
  assert.equal(locked(), true);
});

test('screen visibility survives a stream change and resets for another printer', () => {
  selectScreenPrinter();
  sendScreen({ available: true });
  assert.equal(document.querySelector('#device-screen img'), null);
  assert.deepEqual(sent.at(-1), {
    type: 'device_screen_view',
    screen_generation,
    screen_view: 0,
    visible: false,
  });
  showPrinterScreen();
  sendScreenFrame(1, 1);
  publish({
    type: 'target',
    generation: 2,
    target: screenTarget,
    screen_generation,
    stream_switch: true,
  });
  assert.ok(document.querySelector('#device-screen img'));
  click(element('#device-screen button[aria-label="Collapse printer screen"]'));
  assert.deepEqual(sent.at(-1), {
    type: 'device_screen_view',
    screen_generation,
    screen_view: 2,
    visible: false,
  });
  advance(1000);
  assert.deepEqual(sent.at(-1), {
    type: 'activity',
    active: true,
    playing: false,
    generation: 2,
    screen_generation,
    screen_view: 2,
    screen_visible: false,
  });
  showPrinterScreen();
  assert.deepEqual(sent.at(-1), {
    type: 'device_screen_view',
    screen_generation,
    screen_view: 3,
    visible: true,
  });
  assert.equal(document.querySelector('#device-screen img'), null);
  sendScreenFrame(3, 2);
  assert.ok(document.querySelector('#device-screen img'));

  publish({ type: 'selection_changed' });
  publish({
    type: 'target',
    generation: 3,
    target: screenTarget,
    screen_generation: screen_generation + 1,
  });
  sendScreenFrame(3, 3);
  assert.equal(document.querySelector('#device-screen'), null);
  const error = 'Printer screen unavailable. Check the printer connection.';
  sendScreen({ error }, 0, screen_generation + 1);
  showPrinterScreen();
  assert.equal(element('#device-screen [role="status"]').textContent?.trim(), error);
  assert.equal(document.querySelector('#device-screen img'), null);
});

test('screen support can be withdrawn after changing views', () => {
  selectScreenPrinter();
  sendScreen({ available: true });
  showPrinterScreen();
  click(element('#device-screen button[aria-label="Collapse printer screen"]'));
  showPrinterScreen();

  const withdrawal = { type: 'device_screen', screen_view: 1, device_screen: null } as const;
  publish({ ...withdrawal, screen_generation: screen_generation - 1 });
  assert.ok(document.querySelector('#device-screen'));
  publish({ ...withdrawal, screen_generation });
  assert.equal(document.querySelector('#device-screen'), null);
});

test('screen frames settle once and expire when the screen is hidden', () => {
  selectScreenPrinter();
  sendScreen({ available: true });
  const acknowledgments = () => sent.filter((message) => message.type === 'device_screen_frame');

  showPrinterScreen();
  sendScreenFrame(1, 1);
  const firstFrame = element('#device-screen img') as HTMLImageElement;
  assert.equal(new URL(firstFrame.src).protocol, 'blob:');
  assert.equal(activeURLs.size, 1);
  assert.equal(acknowledgments().length, 0);
  flushSync(() => firstFrame.dispatchEvent(new Event('load')));
  flushSync(() => firstFrame.dispatchEvent(new Event('load')));
  assert.equal(activeURLs.size, 0);
  assert.deepEqual(acknowledgments(), [
    {
      type: 'device_screen_frame',
      screen_generation,
      screen_view: 1,
      frame_id: 1,
      loaded: true,
    },
  ]);
  advance(1000);
  assert.deepEqual(sent.at(-1), {
    type: 'activity',
    active: true,
    playing: false,
    generation: 1,
    screen_generation,
    screen_view: 1,
    screen_visible: true,
    screen_frame: { frame_id: 1, loaded: true },
  });

  sendScreenFrame(1, 2);
  const pendingFrame = element('#device-screen img');
  click(element('#device-screen button[aria-label="Collapse printer screen"]'));
  assert.equal(activeURLs.size, 0);
  showPrinterScreen();
  sendScreenFrame(1, 2);
  assert.equal(document.querySelector('#device-screen img'), null);
  flushSync(() => pendingFrame.dispatchEvent(new Event('load')));
  assert.equal(acknowledgments().length, 1);

  sendScreenFrame(3, 3);
  const brokenFrame = element('#device-screen img');
  flushSync(() => brokenFrame.dispatchEvent(new Event('error')));
  assert.equal(activeURLs.size, 0);
  assert.deepEqual(acknowledgments().at(-1), {
    type: 'device_screen_frame',
    screen_generation,
    screen_view: 3,
    frame_id: 3,
    loaded: false,
  });

  sendScreenFrame(3, 4);
  const hiddenFrame = element('#device-screen img');
  assert.equal(activeURLs.size, 1);
  setVisible(false);
  assert.equal(activeURLs.size, 0);
  flushSync(() => hiddenFrame.dispatchEvent(new Event('error')));
  assert.equal(acknowledgments().length, 2);
});
