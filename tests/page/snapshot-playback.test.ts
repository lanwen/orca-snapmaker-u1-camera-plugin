import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { flushSync, unmount } from 'svelte';
import {
  activeURLs,
  app,
  button,
  click,
  field,
  frames,
  image,
  lastActiveHeartbeat,
  lastMessage,
  light,
  metrics,
  progress,
  publish,
  receive,
  selectPrinter,
  setVisible,
  settleFrame,
  setupPage,
  start,
  visible,
} from './harness';

setupPage();

for (const outcome of ['load', 'error'] as const) {
  test(`frames are acknowledged after image ${outcome}, allowing the next frame`, () => {
    start();
    publish({ generation: 1, image: 'frame-one' });
    assert.equal(frames().length, 0);
    settleFrame(outcome);
    assert.deepEqual(frames(), [{ type: 'frame', generation: 1 }]);
    assert.equal(visible(image()), outcome === 'load');
    if (outcome === 'error') {
      assert.ok(field('camera').textContent?.trim(), 'A failed image has an explanation');
    }
    publish({ generation: 1, image: 'frame-two' });
    settleFrame();
    assert.equal(visible(image()), true, 'The feed recovers with the next frame');
    assert.equal(frames().length, 2);
  });
}

test('camera frames use a decoded image Blob and release its URL after loading', async () => {
  start();
  publish({ generation: 1, image: 'jpeg bytes', fps: 4 });
  assert.match(image().getAttribute('src')!, /^blob:/);
  const blob = vi.mocked(URL.createObjectURL).mock.calls[0][0] as Blob;
  assert.equal(blob.type, 'image/jpeg');
  assert.equal(await blob.text(), 'jpeg bytes');
  assert.equal(activeURLs.size, 1);
  settleFrame();
  assert.equal(activeURLs.size, 0);
  assert.equal(visible(image()), true, 'Revoking the URL retains the loaded frame');
  assert.equal(image().onload, null, 'A finished frame releases its callback payload');
  assert.equal(image().onerror, null);
});

for (const action of ['error', 'stop', 'hide', 'generation', 'unmount'] as const) {
  test('a pending frame URL is released on ' + action, async () => {
    start();
    publish({ generation: 1, image: 'pending' });
    assert.equal(activeURLs.size, 1);
    if (action === 'error') {
      settleFrame('error');
    }
    if (action === 'stop') {
      click(button('stop'));
    }
    if (action === 'hide') {
      setVisible(false);
    }
    if (action === 'generation') {
      selectPrinter(2);
    }
    if (action === 'unmount') {
      await unmount(app);
    }
    assert.equal(activeURLs.size, 0);
    assert.equal(vi.mocked(URL.revokeObjectURL).mock.calls.length, 1);
  });
}

test('replacing a pending frame releases it and ignores its late load callback', () => {
  start();
  publish({ generation: 1, image: 'first' });
  const oldLoad = image().onload!;
  const oldSource = image().getAttribute('src');
  publish({ generation: 1, image: 'second' });
  assert.equal(activeURLs.size, 1);
  assert.notEqual(image().getAttribute('src'), oldSource);
  flushSync(() => oldLoad.call(image(), new Event('load')));
  assert.equal(frames().length, 0);
  assert.equal(activeURLs.size, 1, 'An old callback cannot release the replacement frame');
  settleFrame();
  assert.equal(frames().length, 1);
  assert.equal(activeURLs.size, 0);
});

test('repeated playback and visibility cycles leave no frame URLs outstanding', () => {
  let generation = 1;
  selectPrinter(generation);
  for (let cycle = 0; cycle < 20; cycle++) {
    click(button('play'));
    selectPrinter(++generation);
    publish({ generation, image: 'frame' });
    if (cycle % 2 === 0) {
      settleFrame();
    }
    if (cycle % 3 === 0) {
      setVisible(false);
      setVisible(true);
      selectPrinter(++generation);
    } else {
      click(button('stop'));
    }
    assert.equal(activeURLs.size, 0);
    assert.equal(visible(button('play')), true);
  }
  assert.equal(vi.mocked(URL.createObjectURL).mock.calls.length, 20);
  assert.equal(vi.mocked(URL.revokeObjectURL).mock.calls.length, 20);
});

for (const invalid of ['data:image/jpeg;base64,%%%', 'data:text/html;base64,aGVsbG8=']) {
  test('invalid frame data is acknowledged and recovers: ' + invalid, () => {
    start();
    flushSync(() => receive({ generation: 1, image: invalid }));
    assert.equal(activeURLs.size, 0);
    assert.deepEqual(frames(), [{ type: 'frame', generation: 1 }]);
    assert.equal(visible(image()), false);
    publish({ generation: 1, image: 'recovered' });
    settleFrame();
    assert.equal(visible(image()), true);
  });
}

test('Stop removes the current frame and late images cannot restart playback', () => {
  start();
  publish({ generation: 1, image: 'frame' });
  settleFrame();
  click(button('stop'));
  assert.equal(lastActiveHeartbeat()?.playing, false);
  assert.equal(visible(image()), false);
  assert.equal(visible(button('play')), true);
  publish({ generation: 1, image: 'late' });
  assert.equal(image().hasAttribute('src'), false);
  const acknowledged = frames().length;
  settleFrame();
  assert.equal(frames().length, acknowledged);
});

test('changing generation rejects old frames and status without losing playback intent', () => {
  start();
  publish({ generation: 1, stats: metrics, light: true, image: 'old frame' });
  const oldLoad = image().onload!;
  selectPrinter(2, 'Other printer');
  const staleFailure = 'Previous printer failure';
  publish({
    generation: 1,
    stats: metrics,
    light: false,
    image: 'late frame',
    error: staleFailure,
  });
  assert.equal(field('status-delivery').dataset.state, 'waiting');
  assert.equal(visible(field('hardware-stat')), false);
  assert.equal(visible(progress()), false);
  assert.equal(image().hasAttribute('src'), false);
  assert.equal(light().disabled, true);
  assert.ok(!field('camera').textContent!.includes(staleFailure));
  flushSync(() => oldLoad.call(image(), new Event('load')));
  assert.equal(frames().length, 0, 'An old load callback cannot acknowledge the new generation');
  publish({ generation: 2, image: 'new frame' });
  assert.equal(
    image().getAttribute('src'),
    vi.mocked(URL.createObjectURL).mock.results.at(-1)!.value,
    'A target announcement preserves playback intent',
  );
  settleFrame();
  assert.deepEqual(lastMessage(), { type: 'frame', generation: 2 });
});

test('the connecting view disappears when the first camera image displays', () => {
  start();
  assert.equal(visible(field('empty')), true);
  assert.equal(field('camera').dataset.state, 'waiting');
  assert.ok(field('empty').textContent?.trim(), 'The initial connection has guidance');
  publish({ generation: 1, image: 'first-frame', fps: 4 });
  settleFrame();
  assert.equal(visible(field('empty')), false);
});
