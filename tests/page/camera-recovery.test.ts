import assert from 'node:assert/strict';
import { test } from 'vitest';
import { flushSync } from 'svelte';
import {
  advance,
  button,
  click,
  field,
  image,
  publish,
  selectPrinter,
  settleFrame,
  setupPage,
  start,
  visible,
} from './harness';

setupPage();

test('a camera 404 retains the last frame through retries and recovers on the next image', () => {
  const failure = {
    generation: 1,
    failed: true,
    camera: 'Printer returned HTTP 404.',
    camera_code: 'C0009',
  };
  start();
  publish({ generation: 1, image: 'last-good-frame', fps: 4 });
  const lastGoodSource = image().getAttribute('src');
  settleFrame();
  publish(failure);
  assert.equal(visible(image()), true);
  assert.equal(image().getAttribute('src'), lastGoodSource);
  assert.equal(field('camera').dataset.state, 'waiting');
  assert.equal(field('camera').querySelector('strong'), null);
  assert.doesNotMatch(field('camera').textContent!, /404/);
  advance(5000);
  assert.equal(field('camera').dataset.state, 'waiting');
  publish(failure);
  advance(7000);
  assert.equal(visible(image()), true);
  assert.equal(image().getAttribute('src'), lastGoodSource);
  assert.equal(field('camera').dataset.state, 'error');
  assert.equal(field('camera').querySelector('strong')?.textContent, failure.camera_code);
  assert.ok(field('camera').textContent?.includes(`${failure.camera_code}:`));
  assert.match(field('camera').textContent!, /404/);
  assert.doesNotMatch(field('camera').textContent!, /404\./);
  flushSync(() => field('stream-indicator').dispatchEvent(new Event('pointerenter')));
  assert.equal(field('stream-trigger').getAttribute('aria-expanded'), 'true');
  const requestDetails = field('stream-panel').querySelector('code')?.textContent;
  assert.ok(requestDetails?.includes('GET /server/files/camera/monitor.jpg'));
  assert.ok(requestDetails?.includes('HTTP 404'));
  flushSync(() => field('stream-indicator').dispatchEvent(new Event('pointerleave')));
  publish({ generation: 1, image: 'recovered-frame', fps: 4 });
  settleFrame();
  assert.notEqual(image().getAttribute('src'), lastGoodSource);
  assert.equal(field('camera').dataset.state, 'live');
  assert.equal(field('camera').querySelector('strong'), null);
  assert.match(field('camera').textContent!, /4.0 FPS/);
  assert.doesNotMatch(field('camera').textContent!, /404/);
  assert.equal(field('stream-panel').querySelector('.stream-error-details'), null);
});

test('brief stream failures recover without exposing error text', () => {
  start();
  publish({ generation: 1, image: 'good', fps: 4 });
  settleFrame();
  publish({ generation: 1, failed: true, camera: 'HTTP 404.' });
  advance(4000);
  assert.equal(field('camera').dataset.state, 'waiting');
  assert.doesNotMatch(field('camera').textContent!, /404/);
  publish({ generation: 1, image: 'recovered', fps: 3.2 });
  settleFrame();
  assert.equal(field('camera').dataset.state, 'live');
  assert.match(field('camera').textContent!, /3.2 FPS/);
});

test('downloaded stale images do not reset the interruption timer', () => {
  start();
  publish({ generation: 1, image: 'stale', frozen: true });
  settleFrame();
  advance(4000);
  publish({ generation: 1, image: 'still-stale', frozen: true });
  settleFrame();
  advance(2000);
  assert.equal(field('camera').dataset.state, 'error');
  assert.ok(field('camera').textContent?.trim(), 'A stalled feed has an explanation');
  publish({ generation: 1, image: 'fresh', frozen: false, fps: 2 });
  settleFrame();
  assert.equal(field('camera').dataset.state, 'live');
});

test('startup errors wait five seconds and Stop clears the stream status', () => {
  start();
  const connectingGuidance = field('empty').textContent;
  assert.ok(connectingGuidance?.trim());
  advance(5000);
  assert.equal(field('camera').dataset.state, 'waiting');
  advance(1000);
  assert.equal(field('camera').dataset.state, 'error');
  const failure = field('camera').textContent;
  assert.ok(failure?.trim());
  assert.ok(field('empty').textContent?.trim(), 'The retrying state has guidance');
  assert.notEqual(field('empty').textContent, connectingGuidance);
  click(button('stop'));
  assert.equal(visible(field('camera')), false);
  click(button('play'));
  assert.equal(field('camera').dataset.state, 'waiting');
  assert.notEqual(field('camera').textContent, failure);
});

test('starting playback moves a connection failure into the stream pill without a duplicate notice', () => {
  selectPrinter();
  publish({ generation: 1, failed: true, camera: 'Cannot reach printer' });
  advance(6000);
  assert.equal(visible(field('notice')), true);
  click(button('play'));
  assert.equal(visible(field('notice')), false);
  publish({ generation: 1, failed: true, camera: 'Cannot reach printer' });
  advance(6000);
  assert.equal(field('camera').dataset.state, 'error');
  assert.equal(visible(field('notice')), false);
});
