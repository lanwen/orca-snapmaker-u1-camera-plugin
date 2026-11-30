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
  videoVisible = $state(false);
  videoAvailable = $state(false);
  videoSelected = $state(false);
  dimensions = $state('');
  private videoFPS = $state<number | null>(null);
  fps = $state(0);
  now = $state(Date.now());
  issueAt = $state<number | null>(null);
  issue = $state('');
  notice = $state('');
  lightError = $state('');
  statusError = $state('');
  private noticeAt: number | null = null;
  seconds = $derived(this.issueAt === null ? 0 : Math.floor((this.now - this.issueAt) / 1000));
  streamState: StreamState = $derived(
    this.issueAt === null ? 'live' : this.seconds > 5 ? 'error' : 'waiting',
  );
  status = $derived(
    this.issueAt === null
      ? this.videoVisible && this.videoFPS === null
        ? '— FPS'
        : (this.videoFPS ?? this.fps).toFixed(1) + ' FPS'
      : this.seconds > 5
        ? this.issue + ' · ' + this.seconds + 's'
        : (this.imageVisible ? '' : 'Connecting · ') + this.seconds + 's',
  );
  light = $state<boolean | null>(null);
  lightDisabled = $state(true);
  private lightAt: number | null = null;
  stats = $state<PrintStats | null>(null);
  statsAt = $state(0);
  statusInterruptedAt = $state<number | null>(null);
  pauseObservedAt = $state<number | null>(null);
  private active = $state(false);
  statusDelivery: StatusDelivery | null = $derived(
    !this.active || this.targetUnavailable
      ? null
      : this.stats && this.stats.state !== 'unavailable'
        ? 'fresh'
        : this.stats?.state === 'unavailable' ||
            this.statusError ||
            this.statusInterruptedAt !== null
          ? 'retrying'
          : 'waiting',
  );
  private pendingNotice = '';
  private generation = -1;
  private lastFrame = 0;
  private frameURL: string | null = null;
  private peer: RTCPeerConnection | null = null;
  private videoTime = 0;
  private videoFrames = 0;
  private videoFrameRequest: number | null = null;
  private videoFrameSample: VideoFrameCallbackMetadata | null = null;
  private videoRecoveryAt: number | null = null;
  private videoStatsPending = false;

  constructor(
    private bridge: OrcaBridge,
    private image: HTMLImageElement,
    private video: HTMLVideoElement,
  ) {}

  private setStats(stats: PrintStats | null = null, unavailable = false) {
    const at = Date.now();
    const previous = this.stats;
    const continuous =
      previous &&
      previous.state !== 'unavailable' &&
      at >= this.statsAt &&
      at - this.statsAt < 10000;
    if (stats && stats.state !== 'unavailable') {
      this.pauseObservedAt =
        stats.state === 'paused' && continuous
          ? previous.state === 'paused'
            ? this.pauseObservedAt
            : ['printing', 'preparing'].includes(previous.state)
              ? at
              : null
          : null;
      this.statusInterruptedAt = null;
      this.statsAt = at;
    } else {
      this.pauseObservedAt = null;
      if (unavailable)
        this.statusInterruptedAt ??=
          previous && previous.state !== 'unavailable' ? Math.min(at, this.statsAt + 10000) : at;
      else this.statusInterruptedAt = null;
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

  private releaseFrame() {
    this.image.onload = this.image.onerror = null;
    if (this.frameURL !== null) URL.revokeObjectURL(this.frameURL);
    this.frameURL = null;
  }

  private clearImage() {
    this.releaseFrame();
    this.imageVisible = false;
    this.image.removeAttribute('src');
  }

  private closeVideo() {
    this.peer?.close();
    this.peer = null;
    if (this.videoFrameRequest !== null)
      this.video.cancelVideoFrameCallback(this.videoFrameRequest);
    this.videoFrameRequest = this.videoFrameSample = null;
    if (this.video.srcObject) this.video.srcObject = null;
    this.videoVisible = false;
    this.videoFPS = null;
    this.videoTime = this.videoFrames = 0;
    this.videoRecoveryAt = null;
    this.videoStatsPending = false;
  }

  private fallBackToImages() {
    this.closeVideo();
    this.videoSelected = false;
    this.interrupt('Camera not updating');
    this.tick();
  }

  private async recoverVideo(peer: RTCPeerConnection, frameAt: number) {
    this.videoStatsPending = true;
    try {
      const stats = await peer.getStats();
      const stream = this.video.srcObject;
      if (this.peer !== peer || this.lastFrame !== frameAt || !stream) return;
      const receivingVideo = Array.from(stats.values()).some(
        (stat) =>
          stat.type === 'inbound-rtp' &&
          (stat.kind ?? stat.mediaType) === 'video' &&
          Math.abs(stat.timestamp - stat.lastPacketReceivedTimestamp) < 2000,
      );
      if (!receivingVideo) return;
      this.videoRecoveryAt = Date.now();
      this.videoFPS = this.videoFrameSample = null;
      if (!this.video.paused) {
        // Reattach the live track if the browser stopped presenting it without pausing.
        this.video.srcObject = null;
        this.video.srcObject = stream;
        this.videoTime = this.videoFrames = 0;
        this.videoVisible = false;
      }
      await this.video.play();
    } catch {
      // The frame deadline still applies if stats or playback are unavailable.
    } finally {
      if (this.peer === peer) this.videoStatsPending = false;
    }
  }

  private measureVideoFPS(peer: RTCPeerConnection) {
    if (typeof this.video.requestVideoFrameCallback !== 'function') return;
    const sample: VideoFrameRequestCallback = (_, frame) => {
      if (this.peer !== peer) return;
      const previous = this.videoFrameSample;
      if (!previous || frame.presentedFrames < previous.presentedFrames) {
        this.videoFrameSample = frame;
      } else {
        const elapsed = frame.presentationTime - previous.presentationTime;
        if (elapsed >= 250) {
          this.videoFPS = ((frame.presentedFrames - previous.presentedFrames) * 1000) / elapsed;
          this.videoFrameSample = frame;
        }
      }
      this.videoFrameRequest = this.video.requestVideoFrameCallback(sample);
    };
    this.videoFrameRequest = this.video.requestVideoFrameCallback(sample);
  }

  private async connectVideo(sdp: string) {
    const generation = this.generation;
    let attempt: RTCPeerConnection | null = null;
    const current = () => this.playing && this.generation === generation && attempt === this.peer;
    try {
      const peer = new RTCPeerConnection();
      this.peer = attempt = peer;
      this.measureVideoFPS(peer);
      this.lastFrame = Date.now();
      peer.addTransceiver('video', { direction: 'recvonly' });
      peer.ondatachannel = ({ channel }) => {
        if (channel.label === 'keepalive') channel.onmessage = () => channel.send('pong');
      };
      peer.ontrack = ({ track }) => {
        if (!current() || track.kind !== 'video') return;
        this.video.srcObject = new MediaStream([track]);
        this.video.play().catch(() => {
          if (current()) this.fallBackToImages();
        });
      };
      peer.onconnectionstatechange = () => {
        if (current() && peer.connectionState === 'failed') this.fallBackToImages();
      };
      await peer.setRemoteDescription({ type: 'offer', sdp });
      await peer.setLocalDescription(await peer.createAnswer());
      if (!current()) return;
      const sendAnswer = () => {
        if (current() && peer.iceGatheringState === 'complete' && peer.localDescription) {
          peer.onicegatheringstatechange = null;
          this.bridge.postMessage({
            type: 'activity',
            active: true,
            playing: true,
            generation,
            video: peer.localDescription.sdp,
          });
        }
      };
      peer.onicegatheringstatechange = sendAnswer;
      sendAnswer();
    } catch {
      if (current() && this.videoSelected) this.fallBackToImages();
    }
  }

  stop = () => {
    this.playing = false;
    this.clearImage();
    this.closeVideo();
    this.videoSelected = false;
    this.videoAvailable = false;
    this.dimensions = '';
    this.issueAt = null;
    this.issue = '';
    this.fps = 0;
  };

  play = () => {
    if (document.hidden || !this.supported) return;
    this.playing = true;
    this.videoSelected = typeof RTCPeerConnection === 'function';
    this.notice = '';
    this.noticeAt = null;
    this.pendingNotice = '';
    this.lastFrame = Date.now();
    this.issueAt = this.now = Date.now();
    this.issue = 'Camera not responding';
    this.tick();
  };

  switchStream(video: boolean) {
    if (!this.playing || !this.videoAvailable || video === this.videoSelected || document.hidden)
      return;
    this.bridge.postMessage({
      type: 'activity',
      active: true,
      playing: true,
      generation: this.generation,
      video: video ? 'webrtc' : 'snapshots',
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
    if (this.noticeAt !== null && this.now - this.noticeAt > 5000) this.notice = this.pendingNotice;
    if (this.stats && this.stats.state !== 'unavailable' && this.now - this.statsAt >= 10000)
      this.setStats(null, true);
    if (this.lightAt !== null && this.now - this.lightAt >= 10000) {
      this.light = null;
      this.lightDisabled = true;
      this.lightAt = null;
    }
    if (document.hidden) {
      if (this.active) this.hide();
      return;
    }
    this.active = true;
    if (this.peer) {
      const time = this.video.currentTime;
      if (time > this.videoTime) {
        const frames = this.video.getVideoPlaybackQuality?.().totalVideoFrames ?? 0;
        if (
          (this.videoFrameRequest === null || this.videoFPS === null) &&
          this.videoVisible &&
          frames > this.videoFrames &&
          this.now > this.lastFrame
        ) {
          this.videoFPS = ((frames - this.videoFrames) * 1000) / (this.now - this.lastFrame);
        }
        this.videoVisible = true;
        const { videoWidth, videoHeight } = this.video;
        this.dimensions = videoWidth && videoHeight ? `${videoWidth} × ${videoHeight}` : '';
        this.videoTime = time;
        this.videoFrames = frames;
        this.videoRecoveryAt = null;
        this.lastFrame = this.now;
        this.issueAt = null;
        this.issue = '';
      } else if (this.now - (this.videoRecoveryAt ?? this.lastFrame) > 5000) {
        this.fallBackToImages();
        return;
      } else if (this.videoVisible && this.video.srcObject && this.now - this.lastFrame > 1000) {
        this.interrupt('Camera not updating');
        if (this.videoRecoveryAt === null && !this.videoStatsPending)
          void this.recoverVideo(this.peer, this.lastFrame);
      }
    }
    if (this.playing && this.imageVisible && this.now - this.lastFrame > 1000) {
      this.issueAt ??= this.lastFrame;
      if (!this.issue) this.issue = 'Camera not updating';
    }
    this.bridge.postMessage({
      type: 'activity',
      active: true,
      playing: this.playing,
      ...(this.playing && typeof RTCPeerConnection === 'function'
        ? { video: this.videoSelected }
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
    if (!this.active || document.hidden) return;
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
      if (this.generation >= 0 && data.generation < this.generation) return;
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
        this.closeVideo();
        this.dimensions = '';
        if (data.stream_switch) this.videoSelected = data.stream_switch === 'webrtc';
        this.lastFrame = this.now = Date.now();
        this.issueAt = this.playing ? this.lastFrame : null;
        this.issue = this.playing ? 'Camera not responding' : '';
        this.fps = 0;
      }
      this.generation = data.generation;
      this.target = data.target;
      return;
    }
    if (data.generation !== undefined && data.generation !== this.generation) return;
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
        if (this.playing) this.interrupt(data.error);
        else {
          this.noticeAt ??= Date.now();
          this.pendingNotice = data.error;
        }
      }
      return;
    }
    if ('light_error' in data) this.lightError = data.light_error ?? '';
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
      if (this.playing) this.interrupt(data.camera);
      else {
        this.noticeAt ??= Date.now();
        this.pendingNotice = data.camera.replace(/\.$/, '');
      }
    }
    if (!this.playing) return;
    if (data.video_offer && this.videoSelected && !this.peer && !this.imageVisible) {
      this.videoAvailable = true;
      void this.connectVideo(data.video_offer);
    }
    if (data.image) {
      if (this.peer) this.closeVideo();
      this.videoSelected = false;
      const { generation: frameGeneration, fps = 0, frozen } = data;
      const acknowledge = () => {
        if (this.active && this.playing && this.generation === frameGeneration)
          this.bridge.postMessage({ type: 'frame', generation: frameGeneration });
      };
      this.releaseFrame();
      let url: string;
      try {
        const prefix = /^data:(image\/[a-z0-9.+-]+);base64,/i.exec(data.image);
        if (!prefix) throw new Error('Invalid camera image');
        const bytes = Uint8Array.from(atob(data.image.slice(prefix[0].length)), (c) =>
          c.charCodeAt(0),
        );
        url = URL.createObjectURL(new Blob([bytes], { type: prefix[1] }));
      } catch {
        this.clearImage();
        this.interrupt('Could not display camera image');
        acknowledge();
        return;
      }
      this.frameURL = url;
      // Revocable URLs keep WebKit from retaining each frame's encoded data URL.
      this.image.onload = () => {
        if (this.frameURL !== url) return;
        if (this.active && this.playing && this.generation === frameGeneration) {
          this.lastFrame = Date.now();
          this.imageVisible = true;
          const { naturalWidth, naturalHeight } = this.image;
          this.dimensions =
            naturalWidth && naturalHeight ? `${naturalWidth} × ${naturalHeight}` : '';
          this.now = Date.now();
          this.fps = fps;
          if (frozen) this.interrupt('Camera not updating');
          else {
            this.issueAt = null;
            this.issue = '';
          }
        }
        this.releaseFrame();
        acknowledge();
      };
      this.image.onerror = () => {
        if (this.frameURL !== url) return;
        this.clearImage();
        this.interrupt('Could not display camera image');
        acknowledge();
      };
      this.image.src = url;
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
      this.image.onload = this.image.onerror = null;
    };
  }
}
