import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { flushSync, tick } from 'svelte';
import { StreamMode } from '../../src/ui/playback/mode';
import { StreamState } from '../../src/ui/types';
import {
  advance,
  button,
  click,
  element,
  field,
  image,
  publish,
  selectPrinter,
  sent,
  settleFrame,
  setupPage,
  visible,
} from './harness';

setupPage();

test('failed WebRTC playback falls back to snapshots for the same session', async () => {
  const peer = {
    close: vi.fn(),
    addTransceiver: vi.fn(),
    setRemoteDescription: vi.fn().mockRejectedValue(new Error()),
  };
  vi.stubGlobal('RTCPeerConnection', function () {
    return peer;
  });
  selectPrinter();
  click(button('play'));
  assert.deepEqual(sent.at(-1), {
    type: 'activity',
    active: true,
    playing: true,
    mode: 'webrtc',
    generation: 1,
  });
  selectPrinter(2);
  publish({ type: 'video_offer', generation: 2, sdp: 'v=0\r\n' });
  await tick();
  assert.equal(peer.close.mock.calls.length, 1);
  assert.deepEqual(sent.at(-1), { type: 'video_failed', generation: 2 });
  publish({ generation: 2, image: 'unannounced snapshot' });
  assert.equal(image().hasAttribute('src'), false);
  publish({ type: 'stream_mode', mode: 'snapshots', generation: 2 });
  publish({ generation: 2, image: 'fallback snapshot' });
  settleFrame();
  assert.equal(visible(image()), true);
});

test('the FPS panel switches streams and keeps printer status', async () => {
  const answer = { type: 'answer', sdp: 'v=0\r\ns=Browser answer\r\n' };
  const peer = {
    close: vi.fn(),
    addTransceiver: vi.fn(),
    setRemoteDescription: vi.fn(),
    createAnswer: vi.fn().mockResolvedValue(answer),
    setLocalDescription: vi.fn(),
    iceGatheringState: 'complete',
    localDescription: answer,
  };
  vi.stubGlobal('RTCPeerConnection', function () {
    return peer;
  });
  selectPrinter();
  click(button('play'));
  selectPrinter(2);
  const trigger = field('stream-trigger');
  const panel = field('stream-panel');
  const modes = () => Array.from(panel.querySelectorAll('button'));
  assert.equal(trigger.getAttribute('aria-expanded'), 'false');
  click(trigger);
  assert.equal(trigger.getAttribute('aria-expanded'), 'true');
  assert.match(panel.textContent!, /waiting for camera frames/i);
  assert.equal(modes().length, 0);

  const video = element('video') as HTMLVideoElement;
  let onVideoFrame: VideoFrameRequestCallback;
  video.requestVideoFrameCallback = vi.fn((callback) => {
    onVideoFrame = callback;
    return 1;
  });
  video.cancelVideoFrameCallback = vi.fn();
  publish({ generation: 2, stats: { state: 'printing' } });
  publish({ type: 'video_offer', generation: 2, sdp: 'v=0\r\n' });
  await vi.advanceTimersByTimeAsync(0);
  assert.deepEqual(sent.at(-1), { type: 'video_answer', generation: 2, sdp: answer.sdp });
  Object.defineProperties(video, { videoWidth: { value: 1920 }, videoHeight: { value: 1080 } });
  video.currentTime = 1;
  advance(1000);
  assert.match(panel.textContent!, /WebRTC video/);
  assert.match(panel.textContent!, /1920 × 1080/);
  assert.match(field('camera').textContent!, /— FPS/);
  flushSync(() => {
    onVideoFrame(100, { presentationTime: 100, presentedFrames: 1 } as VideoFrameCallbackMetadata);
    onVideoFrame(500, { presentationTime: 500, presentedFrames: 11 } as VideoFrameCallbackMetadata);
  });
  assert.match(field('camera').textContent!, /25\.0 FPS/);
  assert.doesNotMatch(modes()[0].textContent!, /FPS/);
  assert.match(modes()[1].textContent!, /~4 FPS/);
  assert.doesNotMatch(modes()[1].textContent!, /1920 × 1080/);

  click(modes()[1]);
  assert.deepEqual(sent.at(-1), { type: 'stream_mode', mode: 'snapshots', generation: 2 });
  publish({
    type: 'target',
    generation: 3,
    target: 'Workshop printer',
    stream_switch: true,
    mode: 'snapshots',
  });
  assert.equal(peer.close.mock.calls.length, 1);
  assert.equal(vi.mocked(video.cancelVideoFrameCallback).mock.calls.length, 1);
  assert.equal(field('stats').dataset.state, 'printing');
  publish({ generation: 2, image: 'stale frame' });
  assert.equal(visible(image()), false);
  publish({ generation: 3, image: 'selected snapshot', fps: 5 });
  settleFrame();
  assert.match(panel.textContent!, /JPEG snapshots/);
  assert.equal(modes()[1].getAttribute('aria-pressed'), 'true');
  assert.match(field('camera').textContent!, /5.0 FPS/);
  assert.doesNotMatch(modes()[1].textContent!, /FPS/);
  assert.match(modes()[0].textContent!, /~25 FPS/);
  assert.doesNotMatch(modes()[0].textContent!, /1920 × 1080/);

  publish({ generation: 3, failed: true, camera: 'Camera unavailable' });
  assert.match(panel.textContent!, /Last image retained/);
  assert.doesNotMatch(modes()[1].textContent!, /FPS/);
  click(modes()[0]);
  assert.deepEqual(sent.at(-1), { type: 'stream_mode', mode: 'webrtc', generation: 3 });
});

test('a busy video stream stays visible and can be retried from JPEG playback', () => {
  vi.stubGlobal('RTCPeerConnection', function () {});
  selectPrinter();
  click(button('play'));
  selectPrinter(2);
  publish({ type: 'stream_mode', generation: 2, mode: 'snapshots', video_busy: true });
  publish({ generation: 2, image: 'fallback snapshot', fps: 5 });
  settleFrame();
  assert.equal(visible(image()), true);
  assert.equal(field('camera').dataset.state, StreamState.Live);

  click(field('stream-trigger'));
  const retry = element('#stream-panel button[aria-pressed="false"]');
  const helpId = retry.getAttribute('aria-describedby');
  assert.ok(helpId);
  assert.ok(field(helpId).textContent?.trim());
  assert.ok(retry.querySelector('.mode-check svg'));
  click(retry);
  assert.deepEqual(sent.at(-1), { type: 'stream_mode', mode: StreamMode.WebRTC, generation: 2 });
  publish({
    type: 'target',
    generation: 3,
    target: 'Workshop printer',
    stream_switch: true,
    mode: 'webrtc',
  });
  assert.equal(document.getElementById(helpId), null);
  publish({ type: 'stream_mode', generation: 2, mode: 'snapshots', video_busy: true });
  assert.equal(document.getElementById(helpId), null);
});

test('the FPS panel supports hover and Escape with snapshots only', () => {
  selectPrinter();
  click(button('play'));
  selectPrinter(2);
  publish({ generation: 2, image: 'stock snapshot', fps: 5 });
  settleFrame();
  const indicator = field('stream-indicator');
  const trigger = field('stream-trigger');
  const panel = field('stream-panel');
  flushSync(() => indicator.dispatchEvent(new Event('pointerenter')));
  assert.equal(trigger.getAttribute('aria-expanded'), 'true');
  assert.match(panel.textContent!, /JPEG snapshots/);
  assert.equal(panel.querySelector('button'), null);
  flushSync(() => indicator.dispatchEvent(new Event('pointerleave')));
  assert.equal(trigger.getAttribute('aria-expanded'), 'false');
  click(trigger);
  flushSync(() => window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })));
  assert.equal(trigger.getAttribute('aria-expanded'), 'false');
});

test('WebRTC resumes a playback pause during resize and falls back when packets stop', async () => {
  const getStats = vi
    .fn()
    .mockResolvedValue(
      new Map([
        [
          'video',
          { type: 'inbound-rtp', kind: 'video', timestamp: 1000, lastPacketReceivedTimestamp: 995 },
        ],
      ]),
    );
  const peer = {
    close: vi.fn(),
    addTransceiver: vi.fn(),
    setRemoteDescription: vi.fn(),
    createAnswer: vi.fn(),
    setLocalDescription: vi.fn(),
    getStats,
  };
  vi.stubGlobal('RTCPeerConnection', function () {
    return peer;
  });
  selectPrinter();
  click(button('play'));
  selectPrinter(2);
  publish({ type: 'video_offer', generation: 2, sdp: 'v=0\r\n' });
  await tick();
  const video = element('video') as HTMLVideoElement;
  const resume = vi.spyOn(video, 'play').mockResolvedValue();
  video.srcObject = {} as MediaStream;
  video.currentTime = 1;
  advance(1000);
  window.dispatchEvent(new Event('resize'));
  await vi.advanceTimersByTimeAsync(3000);
  assert.equal(resume.mock.calls.length, 1);
  assert.equal(peer.close.mock.calls.length, 0);

  video.currentTime = 2;
  advance(1000);
  assert.equal(field('camera').dataset.state, 'live');
  getStats.mockResolvedValue(new Map());
  await vi.advanceTimersByTimeAsync(6000);
  assert.equal(peer.close.mock.calls.length, 1);
  assert.deepEqual(
    sent.filter((message) => message.type === 'video_failed'),
    [{ type: 'video_failed', generation: 2 }],
  );
});
