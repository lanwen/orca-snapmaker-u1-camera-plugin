import assert from 'node:assert/strict';
import { Blob as NodeBlob } from 'node:buffer';
import { afterEach, beforeEach, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import App from '../../src/ui/App.svelte';
import type { HostMessage, OrcaBridge } from '../../src/ui/types';

export let app: ReturnType<typeof mount>;
export let receive: (data: HostMessage) => void;
export let sent: Parameters<OrcaBridge['postMessage']>[0][];
export let activeURLs: Set<string>;

export function setupPage() {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    activeURLs = new Set();
    let serial = 0;
    vi.stubGlobal('Blob', NodeBlob);
    vi.stubGlobal(
      'URL',
      class extends URL {
        static createObjectURL = vi.fn((_blob: Blob) => {
          const url = 'blob:frame-' + ++serial;
          activeURLs.add(url);
          return url;
        });
        static revokeObjectURL = vi.fn((url: string) => activeURLs.delete(url));
      },
    );
    sent = [];
    window.orca = {
      onMessage: (callback) => {
        receive = callback;
      },
      postMessage: (data) => sent.push(data),
    };
    app = mount(App, { target: document.body });
    flushSync();
  });

  afterEach(async () => {
    await unmount(app);
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.replaceChildren();
  });
}

// These helpers interact with the rendered page and host protocol, never Camera internals.
export const element = (selector: string) => {
  const result = document.querySelector<HTMLElement>(selector);
  assert.ok(result, `Expected rendered element: ${selector}`);
  return result;
};
export const field = (id: string) => element(`#${id}`);
export const visible = (node: HTMLElement) => !node.closest('[hidden]');
export const button = (action: 'play' | 'stop') =>
  element(`button[aria-label*="${action}" i]`) as HTMLButtonElement;
export const light = () => element('[role="switch"]') as HTMLButtonElement;
export const image = () => element('img[alt]') as HTMLImageElement;
export const progress = () => element('[role="progressbar"]');
export const numbers = (node: HTMLElement) =>
  (node.textContent?.match(/\d+\.\d+|\d+/g) ?? []).map(Number);
export const publish = (data: HostMessage) => {
  if (data.image && !data.image.startsWith('data:')) {
    data = { ...data, image: 'data:image/jpeg;base64,' + btoa(data.image) };
  }
  if (data.stats && !data.stats.tools) {
    const stats = { ...data.stats };
    data = { ...data, stats };
    stats.tools = Array.from({ length: 4 }, (_, id) => ({
      state: id === stats.tool ? 'connected' : 'unknown',
      ...(id === stats.tool
        ? {
            material: stats.material,
            material_vendor: stats.material_vendor,
            material_subtype: stats.material_subtype,
            material_profile: stats.material_profile,
            color: stats.color,
            heater: stats.hotend,
          }
        : {}),
    }));
    if (stats.tool === undefined && stats.hotend) {
      stats.tools[0] = { state: 'connected', heater: stats.hotend };
    }
  }
  flushSync(() => receive(data));
};
export const click = (node: HTMLElement) => flushSync(() => node.click());
export const advance = (milliseconds: number) =>
  flushSync(() => vi.advanceTimersByTime(milliseconds));
export const settleFrame = (outcome: 'load' | 'error' = 'load') =>
  flushSync(() => image().dispatchEvent(new Event(outcome)));
export const setVisible = (shown: boolean) => {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(!shown);
  flushSync(() => document.dispatchEvent(new Event('visibilitychange')));
};
export const selectPrinter = (generation = 1, target = 'Workshop printer') =>
  publish({ type: 'target', generation, target });

export const lastMessage = () => {
  assert.ok(sent.length);
  return sent.at(-1)!;
};
export const lastActiveHeartbeat = () =>
  sent.filter((message) => message.type === 'activity' && message.active).at(-1);
export const frames = () => sent.filter((message) => message.type === 'frame');
export const metrics = {
  state: 'printing',
  phase: 'printing' as const,
  planned_total: 2081,
  progress: 0.426,
  current_layer: 128,
  total_layer: 300,
  elapsed: 4200,
  remaining: 6000,
  tool: 2,
  material: 'PETG',
  color: '#12ab34',
  bed: { temperature: 69.7, target: 70 },
  hotend: { temperature: 234.5, target: 240 },
};
export const start = () => {
  selectPrinter();
  click(button('play'));
};
