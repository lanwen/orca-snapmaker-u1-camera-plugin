import { SnapshotPlayback } from './playback/snapshots.svelte';
import { StreamMode } from './playback/mode';
import { WebRTCPlayback } from './playback/webrtc.svelte';
import type { HostMessage, OrcaBridge, PrintStats, StatusDelivery } from './types';

type StreamState =
  | 'live' // Fresh images are arriving; show FPS with a blue dot.
  | 'waiting' // Connecting or interrupted for at most five seconds; show an orange counter.
  | 'error'; // Interrupted for more than five seconds; show the reason with a red outline.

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
  imageVisible = $state(false);
  videoAvailable = $state(false);
  selectedMode = $state<StreamMode>(StreamMode.Snapshots);
  private imageDimensions = $state('');
  fps = $state(0);
  now = $state(Date.now());
  issueAt = $state<number | null>(null);
  issue = $state('');
  notice = $state('');
  lightError = $state('');
  statusError = $state('');
  private noticeAt: number | null = null;
  seconds = $derived(this.issueAt === null ? 0 : Math.floor((this.now - this.issueAt) / 1000));
  streamState = $derived.by<StreamState>(() => {
    if (this.issueAt === null) {
      return 'live';
    }
    return this.seconds > 5 ? 'error' : 'waiting';
  });
  status = $derived.by(() => {
    switch (this.streamState) {
      case 'live': {
        const videoFPS = this.webrtc.fps;
        if (this.videoVisible && videoFPS === null) {
          return '— FPS';
        }
        return (videoFPS ?? this.fps).toFixed(1) + ' FPS';
      }
      case 'error':
        return `${this.issue} · ${this.seconds}s`;
      case 'waiting': {
        const seconds = `${this.seconds}s`;
        return this.imageVisible ? seconds : `Connecting · ${seconds}`;
      }
    }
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
      return 'fresh';
    }
    if (
      this.stats?.state === 'unavailable' ||
      this.statusError ||
      this.statusInterruptedAt !== null
    ) {
      return 'retrying';
    }
    return 'waiting';
  });
  private pendingNotice = '';
  private generation = -1;
  private lastSnapshotAt = 0;
  private readonly snapshots: SnapshotPlayback;
  private readonly webrtc: WebRTCPlayback;

  constructor(
    private bridge: OrcaBridge,
    image: HTMLImageElement,
    video: HTMLVideoElement,
  ) {
    this.snapshots = new SnapshotPlayback(image);
    this.webrtc = new WebRTCPlayback(video);
  }

  get videoVisible() {
    return this.webrtc.visible;
  }

  get dimensions() {
    return this.videoVisible ? this.webrtc.dimensions : this.imageDimensions;
  }

  isStreamVisible(mode: StreamMode) {
    switch (mode) {
      case StreamMode.WebRTC:
        return this.videoVisible;
      case StreamMode.Snapshots:
        return this.imageVisible;
    }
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

  private clearImage() {
    this.snapshots.clear();
    this.imageVisible = false;
  }

  private fallBackToImages() {
    this.webrtc.close();
    this.selectedMode = StreamMode.Snapshots;
    this.interrupt('Camera not updating');
    this.tick();
  }

  private connectVideo(sdp: string) {
    const generation = this.generation;
    const current = () =>
      this.playing && this.generation === generation && this.selectedMode === StreamMode.WebRTC;
    void this.webrtc.connect(
      sdp,
      (answer) => {
        if (current()) {
          this.bridge.postMessage({
            type: 'activity',
            active: true,
            playing: true,
            generation,
            video: answer,
          });
        }
      },
      () => {
        if (current()) {
          this.fallBackToImages();
        }
      },
    );
  }

  stop = () => {
    this.playing = false;
    this.clearImage();
    this.webrtc.close();
    this.selectedMode = StreamMode.Snapshots;
    this.videoAvailable = false;
    this.imageDimensions = '';
    this.issueAt = null;
    this.issue = '';
    this.fps = 0;
  };

  play = () => {
    if (document.hidden || !this.supported) {
      return;
    }
    this.playing = true;
    this.selectedMode = this.webrtc.supported ? StreamMode.WebRTC : StreamMode.Snapshots;
    this.notice = '';
    this.noticeAt = null;
    this.pendingNotice = '';
    this.lastSnapshotAt = Date.now();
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
    switch (this.webrtc.sample(this.now)) {
      case 'frame':
        this.issueAt = null;
        this.issue = '';
        break;
      case 'failed':
        this.fallBackToImages();
        return;
      case 'stalled':
        this.interrupt('Camera not updating');
        break;
    }
    if (this.playing && this.imageVisible && this.now - this.lastSnapshotAt > 1000) {
      this.issueAt ??= this.lastSnapshotAt;
      if (!this.issue) {
        this.issue = 'Camera not updating';
      }
    }
    this.bridge.postMessage({
      type: 'activity',
      active: true,
      playing: this.playing,
      ...(this.playing && this.webrtc.supported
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
        this.clearImage();
        this.webrtc.close();
        this.imageDimensions = '';
        if (data.stream_switch) {
          this.selectedMode = data.stream_switch;
        }
        this.lastSnapshotAt = this.now = Date.now();
        this.issueAt = this.playing ? this.lastSnapshotAt : null;
        this.issue = this.playing ? 'Camera not responding' : '';
        this.fps = 0;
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
    if (
      data.video_offer &&
      this.selectedMode === StreamMode.WebRTC &&
      !this.webrtc.active &&
      !this.imageVisible
    ) {
      this.videoAvailable = true;
      this.connectVideo(data.video_offer);
    }
    if (data.image) {
      if (this.webrtc.active) {
        this.webrtc.close();
      }
      this.selectedMode = StreamMode.Snapshots;
      const { generation: frameGeneration, fps = 0, frozen } = data;
      this.snapshots.show(data.image, (size) => {
        if (!size) {
          this.imageVisible = false;
          this.interrupt('Could not display camera image');
        } else if (this.active && this.playing && this.generation === frameGeneration) {
          const { width, height } = size;
          this.lastSnapshotAt = Date.now();
          this.imageVisible = true;
          this.imageDimensions = width && height ? `${width} × ${height}` : '';
          this.now = Date.now();
          this.fps = fps;
          if (frozen) {
            this.interrupt('Camera not updating');
          } else {
            this.issueAt = null;
            this.issue = '';
          }
        }
        if (this.active && this.playing && this.generation === frameGeneration) {
          this.bridge.postMessage({ type: 'frame', generation: frameGeneration });
        }
      });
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
