import { SnapshotPlayback } from './playback/snapshots.svelte';
import { StreamMode } from './playback/mode';
import { PlaybackState } from './playback/strategy';
import type { PlaybackStrategy, PlaybackUpdate } from './playback/strategy';
import { WebRTCPlayback } from './playback/webrtc.svelte';
import { StatusDelivery, StreamState } from './types';
import type {
  DeviceScreenFrame,
  DeviceScreenUpdate,
  HostMessage,
  OrcaBridge,
  PrintStats,
  ScreenFrameSettlement,
  ScreenTouchPhase,
} from './types';

type CameraIssue = { message: string; code?: string };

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
  videoBusy = $state(false);
  private mode = $state<StreamMode>(StreamMode.Snapshots);
  now = $state(Date.now());
  issueAt = $state<number | null>(null);
  private issue = $state<CameraIssue | null>(null);
  notice = $state<CameraIssue | null>(null);
  lightError = $state('');
  statusError = $state('');
  deviceScreen = $state.raw<DeviceScreenUpdate | null>(null);
  deviceScreenGeneration = $state<number | null>(null);
  private noticeAt: number | null = null;
  streamStatus = $derived.by<{ state: StreamState; text: string; code?: string }>(() => {
    if (this.issueAt === null) {
      const { fps } = this.playback;
      const text = fps === null ? '— FPS' : fps.toFixed(1) + ' FPS';
      return { state: StreamState.Live, text };
    }
    const elapsed = Math.floor((this.now - this.issueAt) / 1000);
    const seconds = `${elapsed}s`;
    if (elapsed > 5) {
      return {
        state: StreamState.Error,
        text: `${this.issue?.message ?? 'Camera not responding'} · ${seconds}`,
        code: this.issue?.code,
      };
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
  private pendingNotice: CameraIssue | null = null;
  private generation = -1;
  private deviceScreenVisible = false;
  private deviceScreenView = 0;
  private lastScreenFrame = 0;
  private settledScreenFrame?: ScreenFrameSettlement;
  private readonly strategies = {
    [StreamMode.Snapshots]: new SnapshotPlayback(),
    [StreamMode.WebRTC]: new WebRTCPlayback(),
  } satisfies Record<StreamMode, PlaybackStrategy>;

  constructor(
    private bridge: OrcaBridge,
    viewport: HTMLElement,
  ) {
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
    this.lightError = '';
    this.notice = this.pendingNotice = null;
    this.noticeAt = null;
  }

  private selectPlayback(mode: StreamMode, restart = false) {
    if (restart || this.selectedMode !== mode) {
      this.playback.reset();
      this.mode = mode;
    }
  }

  private requestSnapshotFallback() {
    this.playback.reset();
    this.interrupt('Camera not updating');
    this.bridge.postMessage({ type: 'video_failed', generation: this.generation });
  }

  private updatePlayback(update: PlaybackUpdate) {
    switch (update.state) {
      case PlaybackState.Live:
        this.now = update.at;
        this.issueAt = null;
        this.issue = null;
        return;
      case PlaybackState.Interrupted:
        if (update.since === undefined) {
          this.interrupt(update.message);
        } else {
          this.issueAt ??= update.since;
          this.issue ??= { message: update.message };
        }
        return;
      case PlaybackState.Failed:
        this.requestSnapshotFallback();
        return;
      default:
        throw new Error(`Unexpected playback update ${update satisfies never}`);
    }
  }

  stop = () => {
    this.playing = false;
    this.selectPlayback(StreamMode.Snapshots, true);
    this.videoAvailable = false;
    this.videoBusy = false;
    this.issueAt = null;
    this.issue = null;
  };

  play = () => {
    if (document.hidden || !this.supported) {
      return;
    }
    this.playing = true;
    this.selectPlayback(
      this.strategies[StreamMode.WebRTC].supported ? StreamMode.WebRTC : StreamMode.Snapshots,
    );
    this.notice = null;
    this.noticeAt = null;
    this.pendingNotice = null;
    this.issueAt = this.now = Date.now();
    this.issue = { message: 'Camera not responding' };
    this.tick();
  };

  switchStream(mode: StreamMode) {
    if (!this.playing || !this.videoAvailable || mode === this.selectedMode || document.hidden) {
      return;
    }
    this.bridge.postMessage({
      type: 'stream_mode',
      generation: this.generation,
      mode,
    });
  }

  setLight = (enabled: boolean) => {
    if (this.active && !document.hidden && !this.lightDisabled && this.light !== null) {
      this.lightError = '';
      this.bridge.postMessage({ type: 'light', enabled, generation: this.generation });
    }
  };

  setDeviceScreenVisible = (visible: boolean) => {
    if (this.active && (!visible || !document.hidden) && this.deviceScreenGeneration !== null) {
      if (visible !== this.deviceScreenVisible) {
        this.deviceScreenVisible = visible;
        this.deviceScreenView++;
        this.settledScreenFrame = undefined;
      }
      if (!visible && this.deviceScreen && 'image' in this.deviceScreen) {
        this.deviceScreen = { available: true };
      }
      this.bridge.postMessage({
        type: 'device_screen_view',
        screen_generation: this.deviceScreenGeneration,
        screen_view: this.deviceScreenView,
        visible,
      });
    }
  };

  settleDeviceScreenFrame = (frame: DeviceScreenFrame, loaded: boolean) => {
    if (
      this.active &&
      !document.hidden &&
      this.deviceScreenVisible &&
      this.deviceScreenGeneration !== null &&
      frame === this.deviceScreen
    ) {
      this.settledScreenFrame = { frame_id: frame.frame_id, loaded };
      this.bridge.postMessage({
        type: 'device_screen_frame',
        screen_generation: this.deviceScreenGeneration,
        screen_view: this.deviceScreenView,
        ...this.settledScreenFrame,
      });
    }
  };

  touchDeviceScreen = (phase: ScreenTouchPhase, x: number, y: number) => {
    if (
      this.active &&
      !document.hidden &&
      this.deviceScreenVisible &&
      this.deviceScreenGeneration !== null &&
      this.deviceScreen &&
      'image' in this.deviceScreen
    ) {
      this.bridge.postMessage({
        type: 'device_screen_touch',
        screen_generation: this.deviceScreenGeneration,
        screen_view: this.deviceScreenView,
        phase,
        x,
        y,
      });
    }
  };

  private selectDeviceScreen(generation: number | null) {
    if (generation !== this.deviceScreenGeneration) {
      this.deviceScreenGeneration = generation;
      this.deviceScreenVisible = false;
      this.deviceScreenView = this.lastScreenFrame = 0;
      this.settledScreenFrame = undefined;
      this.deviceScreen = null;
    }
  }

  private interrupt(message: string, code?: string) {
    this.issueAt ??= Date.now();
    this.now = Date.now();
    this.issue = { message: message.replace(/\.$/, ''), code };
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
    }
    this.bridge.postMessage({
      type: 'activity',
      active: true,
      playing: this.playing,
      ...(this.playing && this.strategies[StreamMode.WebRTC].supported
        ? { mode: this.selectedMode }
        : {}),
      ...(this.generation >= 0 ? { generation: this.generation } : {}),
      ...(this.deviceScreenGeneration !== null
        ? {
            screen_generation: this.deviceScreenGeneration,
            screen_view: this.deviceScreenView,
            screen_visible: this.deviceScreenVisible,
            ...(this.settledScreenFrame ? { screen_frame: this.settledScreenFrame } : {}),
          }
        : {}),
    });
  };

  private hide = () => {
    this.stop();
    this.resetStatus();
    if (this.deviceScreenVisible) {
      this.setDeviceScreenVisible(false);
    }
    this.selectDeviceScreen(null);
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
      this.selectDeviceScreen(null);
      this.stop();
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
        this.notice = null;
        this.noticeAt = null;
      }
      this.targetUnavailable = false;
      if (this.generation !== data.generation) {
        this.videoBusy = false;
        this.selectPlayback(data.mode ?? this.selectedMode, true);
        this.now = Date.now();
        this.issueAt = this.playing ? this.now : null;
        this.issue = this.playing ? { message: 'Camera not responding' } : null;
      }
      this.generation = data.generation;
      this.target = data.target;
      this.selectDeviceScreen(data.screen_generation ?? null);
      return;
    }
    if (data.type === 'device_screen') {
      const update = data.device_screen;
      if (
        this.deviceScreenGeneration !== null &&
        data.screen_generation === this.deviceScreenGeneration &&
        update !== undefined &&
        (update === null || data.screen_view === this.deviceScreenView)
      ) {
        if (update && 'image' in update) {
          if (
            !this.deviceScreenVisible ||
            !Number.isSafeInteger(update.frame_id) ||
            update.frame_id <= this.lastScreenFrame
          ) {
            return;
          }
          this.lastScreenFrame = update.frame_id;
          this.settledScreenFrame = undefined;
        } else if (update === null && this.deviceScreenVisible) {
          this.setDeviceScreenVisible(false);
        }
        this.deviceScreen = update;
      }
      return;
    }
    if (data.generation !== undefined && data.generation !== this.generation) {
      return;
    }
    if (data.error) {
      this.setStats(null, true);
      if (typeof data.supported === 'boolean') {
        this.resetStatus();
        this.selectDeviceScreen(null);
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
          this.pendingNotice = { message: data.error };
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
        this.notice = null;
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
        this.interrupt(data.camera, data.camera_code);
      } else {
        this.noticeAt ??= Date.now();
        this.pendingNotice = { message: data.camera.replace(/\.$/, ''), code: data.camera_code };
      }
    }
    const { generation, type, mode, sdp, image, fps, frozen } = data;
    if (!this.playing || generation === undefined) {
      return;
    }
    if (type === 'stream_mode' && mode) {
      this.videoBusy = data.video_busy === true;
      this.videoAvailable ||= this.videoBusy;
      this.selectPlayback(mode);
      return;
    }
    if (this.selectedMode === StreamMode.WebRTC && type === 'video_offer' && sdp) {
      this.videoAvailable = true;
      this.videoBusy = false;
      void this.strategies[StreamMode.WebRTC].connect(
        sdp,
        (sdp) => this.bridge.postMessage({ type: 'video_answer', generation, sdp }),
        () => this.requestSnapshotFallback(),
      );
    } else if (this.selectedMode === StreamMode.Snapshots && image) {
      this.strategies[StreamMode.Snapshots].show({ image, fps, frozen }, (update) => {
        this.updatePlayback(update);
        this.bridge.postMessage({ type: 'frame', generation });
      });
    }
  };

  start() {
    this.bridge.onMessage(this.receive);
    const error = (event: ErrorEvent) => {
      this.notice = { message: 'Player error: ' + event.message };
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
