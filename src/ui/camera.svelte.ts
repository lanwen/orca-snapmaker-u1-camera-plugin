import { SnapshotPlayback } from './playback/snapshots.svelte';
import { StreamMode } from './playback/mode';
import { PlaybackState } from './playback/strategy';
import type { PlaybackStrategy, PlaybackUpdate } from './playback/strategy';
import { WebRTCPlayback } from './playback/webrtc.svelte';
import { StatusDelivery, StreamState } from './types';
import type { HostMessage, OrcaBridge, PrintStats } from './types';

function statusGuidance(category: string | undefined): string {
  switch (category) {
    case 'timeout': // The live status operation exceeded its deadline.
      return 'Status timed out. Check the printer connection.';
    case 'access_denied': // The printer denied authentication or LAN access.
      return 'The printer denied access. Check its connection settings.';
    case 'invalid_response': // The response cannot supply valid printer readings.
      return 'Invalid status response. Check the printer address.';
    default: // Unreachable, unknown and missing categories use safe generic guidance.
      return 'Status unavailable. Check the printer address and connection.';
  }
}

export class Camera {
  playing = $state(false);
  supported = $state(false);
  targetUnavailable = $state(false);
  target = $state('Selected printer');
  warning = $state('Set the printer address in plugin Config.');
  videoAvailable = $state(false);
  private mode = $state<StreamMode>(StreamMode.Snapshots);
  now = $state(Date.now());
  issueAt = $state<number | null>(null);
  issue = $state('');
  notice = $state('');
  lightError = $state('');
  statusError = $state('');
  private noticeAt: number | null = null;
  streamStatus = $derived.by<{ state: StreamState; text: string }>(() => {
    if (this.issueAt === null) {
      const { fps } = this.playback;
      const text = fps === null ? '— FPS' : fps.toFixed(1) + ' FPS';
      return { state: StreamState.Live, text };
    }
    const elapsed = Math.floor((this.now - this.issueAt) / 1000);
    const seconds = `${elapsed}s`;
    if (elapsed > 5) {
      return { state: StreamState.Error, text: `${this.issue} · ${seconds}` };
    }
    return {
      state: StreamState.Waiting,
      text:
        this.selectedMode === StreamMode.Snapshots && this.streamVisible
          ? seconds
          : `Connecting · ${seconds}`,
    };
  });
  light = $state<boolean | null>(null);
  lightDisabled = $state(true);
  private lightAt: number | null = null;
  stats = $state<PrintStats | null>(null);
  statsAt = $state(0);
  statusInterruptedAt = $state<number | null>(null);
  pauseObservedAt = $state<number | null>(null);
  private active = $state(false);
  statusDelivery = $derived.by<StatusDelivery | null>(() => {
    if (!this.active || this.targetUnavailable) {
      return null;
    }
    if (this.stats && this.stats.state !== 'unavailable') {
      return StatusDelivery.Fresh;
    }
    if (
      this.stats?.state === 'unavailable' ||
      this.statusError ||
      this.statusInterruptedAt !== null
    ) {
      return StatusDelivery.Retrying;
    }
    return StatusDelivery.Waiting;
  });
  private pendingNotice = '';
  private generation = -1;
  private readonly strategies: Record<StreamMode, PlaybackStrategy>;

  constructor(
    private bridge: OrcaBridge,
    viewport: HTMLElement,
  ) {
    this.strategies = {
      [StreamMode.Snapshots]: new SnapshotPlayback(),
      [StreamMode.WebRTC]: new WebRTCPlayback(),
    };
    viewport.append(...Object.values(this.strategies).map((strategy) => strategy.element));
  }

  private get playback() {
    return this.strategies[this.selectedMode];
  }

  get selectedMode() {
    return this.mode;
  }

  get streamVisible() {
    return this.playback.visible;
  }

  get dimensions() {
    return this.playback.dimensions;
  }

  private setStats(stats: PrintStats | null = null, unavailable = false) {
    const at = Date.now();
    const previous = this.stats;
    const continuous =
      previous &&
      previous.state !== 'unavailable' &&
      at >= this.statsAt &&
      at - this.statsAt < 10000;
    if (stats && stats.state !== 'unavailable') {
      if (stats.state !== 'paused' || !continuous) {
        this.pauseObservedAt = null;
      } else {
        switch (previous.state) {
          case 'paused':
            break;
          case 'printing':
          case 'preparing':
            this.pauseObservedAt = at;
            break;
          default:
            this.pauseObservedAt = null;
        }
      }
      this.statusInterruptedAt = null;
      this.statsAt = at;
    } else {
      this.pauseObservedAt = null;
      if (unavailable) {
        this.statusInterruptedAt ??=
          previous && previous.state !== 'unavailable' ? Math.min(at, this.statsAt + 10000) : at;
      } else {
        this.statusInterruptedAt = null;
      }
      this.statsAt = 0;
    }
    this.stats = stats ?? (unavailable ? { state: 'unavailable' } : null);
    this.now = at;
  }

  private resetStatus() {
    this.setStats();
    this.statusError = '';
    this.light = null;
    this.lightAt = null;
    this.lightDisabled = true;
    this.lightError = this.notice = this.pendingNotice = '';
    this.noticeAt = null;
  }

  private selectPlayback(mode: StreamMode, restart = false) {
    if (restart || this.selectedMode !== mode) {
      this.playback.reset();
      this.mode = mode;
    }
  }

  private fallBackToSnapshots() {
    this.selectPlayback(StreamMode.Snapshots);
    this.interrupt('Camera not updating');
    this.tick();
  }

  private updatePlayback(update: PlaybackUpdate) {
    switch (update.state) {
      case PlaybackState.Live:
        this.now = update.at;
        this.issueAt = null;
        this.issue = '';
        return;
      case PlaybackState.Interrupted:
        if (update.since === undefined) {
          this.interrupt(update.message);
        } else {
          this.issueAt ??= update.since;
          this.issue ||= update.message;
        }
        return;
      case PlaybackState.Failed:
        this.fallBackToSnapshots();
        return;
      default:
        throw new Error(`Unexpected playback update ${update satisfies never}`);
    }
  }

  private receivePlayback(data: HostMessage) {
    if (data.image) {
      // The host can fall back to snapshots before the browser sees a video offer.
      this.selectPlayback(StreamMode.Snapshots);
    }
    const mode = this.selectedMode;
    const generation = this.generation;
    const isCurrent = () =>
      this.active && this.playing && this.generation === generation && this.selectedMode === mode;
    const accepted = this.playback.receive(data, {
      isCurrent: () => isCurrent() && data.generation === generation,
      update: (update) => {
        if (isCurrent()) {
          this.updatePlayback(update);
        }
      },
      reply: (message) => {
        if (isCurrent() && (message.type !== 'frame' || data.generation === generation)) {
          this.bridge.postMessage({ ...message, generation });
        }
      },
    });
    if (mode === StreamMode.WebRTC && accepted) {
      this.videoAvailable = true;
    }
  }

  stop = () => {
    this.playing = false;
    this.selectPlayback(StreamMode.Snapshots, true);
    this.videoAvailable = false;
    this.issueAt = null;
    this.issue = '';
  };

  play = () => {
    if (document.hidden || !this.supported) {
      return;
    }
    this.playing = true;
    this.selectPlayback(
      this.strategies[StreamMode.WebRTC].supported ? StreamMode.WebRTC : StreamMode.Snapshots,
    );
    this.notice = '';
    this.noticeAt = null;
    this.pendingNotice = '';
    this.issueAt = this.now = Date.now();
    this.issue = 'Camera not responding';
    this.tick();
  };

  switchStream(mode: StreamMode) {
    if (!this.playing || !this.videoAvailable || mode === this.selectedMode || document.hidden) {
      return;
    }
    this.bridge.postMessage({
      type: 'activity',
      active: true,
      playing: true,
      generation: this.generation,
      video: mode,
    });
  }

  setLight = (enabled: boolean) => {
    if (this.active && !document.hidden && !this.lightDisabled && this.light !== null) {
      this.lightError = '';
      this.bridge.postMessage({ type: 'light', enabled, generation: this.generation });
    }
  };

  private interrupt(message: string) {
    this.issueAt ??= Date.now();
    this.now = Date.now();
    this.issue = message.replace(/\.$/, '');
  }

  tick = () => {
    this.now = Date.now();
    if (this.noticeAt !== null && this.now - this.noticeAt > 5000) {
      this.notice = this.pendingNotice;
    }
    if (this.stats && this.stats.state !== 'unavailable' && this.now - this.statsAt >= 10000) {
      this.setStats(null, true);
    }
    if (this.lightAt !== null && this.now - this.lightAt >= 10000) {
      this.light = null;
      this.lightDisabled = true;
      this.lightAt = null;
    }
    if (document.hidden) {
      if (this.active) {
        this.hide();
      }
      return;
    }
    this.active = true;
    const sample = this.playback.sample(this.now);
    if (sample) {
      this.updatePlayback(sample);
      if (sample.state === PlaybackState.Failed) {
        return;
      }
    }
    this.bridge.postMessage({
      type: 'activity',
      active: true,
      playing: this.playing,
      ...(this.playing && this.strategies[StreamMode.WebRTC].supported
        ? { video: this.selectedMode === StreamMode.WebRTC }
        : {}),
      ...(this.generation >= 0 ? { generation: this.generation } : {}),
    });
  };

  private hide = () => {
    this.stop();
    this.resetStatus();
    this.active = false;
    this.lightDisabled = true;
    this.bridge.postMessage({
      type: 'activity',
      active: false,
      ...(this.generation >= 0 ? { generation: this.generation } : {}),
    });
    this.generation = -1;
  };

  private receive = (data: HostMessage) => {
    if (!this.active || document.hidden) {
      return;
    }
    if (data.type === 'selection_changed') {
      this.generation = -1;
      this.resetStatus();
      this.stop();
      this.notice = this.lightError = '';
      this.noticeAt = null;
      this.supported = false;
      this.lightDisabled = true;
      this.tick();
      return;
    }
    if (data.type === 'target' && data.generation !== undefined && data.target !== undefined) {
      if (this.generation >= 0 && data.generation < this.generation) {
        return;
      }
      const changed = this.generation !== data.generation || this.target !== data.target;
      if (changed && !data.stream_switch) {
        this.resetStatus();
        this.videoAvailable = false;
      }
      this.supported = true;
      if (this.targetUnavailable) {
        this.warning = '';
        this.notice = '';
        this.noticeAt = null;
      }
      this.targetUnavailable = false;
      if (this.generation !== data.generation) {
        this.selectPlayback(data.stream_switch ?? this.selectedMode, true);
        this.now = Date.now();
        this.issueAt = this.playing ? this.now : null;
        this.issue = this.playing ? 'Camera not responding' : '';
      }
      this.generation = data.generation;
      this.target = data.target;
      return;
    }
    if (data.generation !== undefined && data.generation !== this.generation) {
      return;
    }
    if (data.error) {
      this.setStats(null, true);
      if (typeof data.supported === 'boolean') {
        this.resetStatus();
        this.lightError = this.notice = '';
        this.noticeAt = null;
        this.targetUnavailable = true;
        this.generation = -1;
        this.stop();
        this.supported = false;
        this.target = 'Printer address unavailable';
        this.warning = data.error;
      }
      this.lightDisabled = true;
      if (!this.targetUnavailable) {
        if (this.playing) {
          this.interrupt(data.error);
        } else {
          this.noticeAt ??= Date.now();
          this.pendingNotice = data.error;
        }
      }
      return;
    }
    if ('light_error' in data) {
      this.lightError = data.light_error ?? '';
    }
    if ('light' in data) {
      this.light = data.light ?? null;
      this.lightDisabled = this.light === null;
      this.lightAt = this.light !== null ? Date.now() : null;
      if (this.light !== null) {
        this.notice = '';
        this.noticeAt = null;
      }
    }
    if ('stats' in data || 'status_error' in data) {
      const failed = 'status_error' in data || !data.stats || data.stats.state === 'unavailable';
      this.setStats(failed ? null : data.stats, true);
      this.statusError = failed ? statusGuidance(data.status_error) : '';
      if (failed) {
        this.light = null;
        this.lightDisabled = true;
        this.lightAt = null;
      }
    }
    if (data.failed && data.camera) {
      if (this.playing) {
        this.interrupt(data.camera);
      } else {
        this.noticeAt ??= Date.now();
        this.pendingNotice = data.camera.replace(/\.$/, '');
      }
    }
    if (!this.playing) {
      return;
    }
    if (data.image || data.video_offer) {
      this.receivePlayback(data);
    }
  };

  start() {
    this.bridge.onMessage(this.receive);
    const error = (event: ErrorEvent) => {
      this.notice = 'Player error: ' + event.message;
    };
    document.addEventListener('visibilitychange', this.tick);
    window.addEventListener('pageshow', this.tick);
    window.addEventListener('pagehide', this.hide);
    window.addEventListener('error', error);
    const timer = window.setInterval(this.tick, 1000);
    this.tick();
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', this.tick);
      window.removeEventListener('pageshow', this.tick);
      window.removeEventListener('pagehide', this.hide);
      window.removeEventListener('error', error);
      this.hide();
    };
  }
}
