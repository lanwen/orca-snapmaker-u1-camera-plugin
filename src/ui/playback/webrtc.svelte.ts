export const PlaybackSample = {
  Frame: 'frame', // Playback advanced and the dimensions and FPS can be displayed.
  Stalled: 'stalled', // The last frame is still displayed while playback recovers.
  Failed: 'failed', // The frame deadline expired and playback should fall back.
} as const;

export type PlaybackSample = (typeof PlaybackSample)[keyof typeof PlaybackSample];

export class WebRTCPlayback {
  visible = $state(false);
  fps = $state<number | null>(null);
  dimensions = $state('');
  private peer: RTCPeerConnection | null = null;
  private lastFrame = 0;
  private videoTime = 0;
  private videoFrames = 0;
  private videoFrameRequest: number | null = null;
  private videoFrameSample: VideoFrameCallbackMetadata | null = null;
  private videoRecoveryAt: number | null = null;
  private videoStatsPending = false;

  constructor(private video: HTMLVideoElement) {}

  get supported() {
    return typeof RTCPeerConnection === 'function';
  }

  get active() {
    return this.peer !== null;
  }

  close() {
    this.peer?.close();
    this.peer = null;
    if (this.videoFrameRequest !== null) {
      this.video.cancelVideoFrameCallback(this.videoFrameRequest);
    }
    this.videoFrameRequest = this.videoFrameSample = null;
    if (this.video.srcObject) {
      this.video.srcObject = null;
    }
    this.visible = false;
    this.dimensions = '';
    this.fps = null;
    this.videoTime = this.videoFrames = 0;
    this.videoRecoveryAt = null;
    this.videoStatsPending = false;
  }

  private async recoverVideo(peer: RTCPeerConnection, frameAt: number) {
    this.videoStatsPending = true;
    try {
      const stats = await peer.getStats();
      const stream = this.video.srcObject;
      if (this.peer !== peer || this.lastFrame !== frameAt || !stream) {
        return;
      }
      const receivingVideo = Array.from(stats.values()).some(
        (stat) =>
          stat.type === 'inbound-rtp' &&
          (stat.kind ?? stat.mediaType) === 'video' &&
          Math.abs(stat.timestamp - stat.lastPacketReceivedTimestamp) < 2000,
      );
      if (!receivingVideo) {
        return;
      }
      this.videoRecoveryAt = Date.now();
      this.fps = this.videoFrameSample = null;
      if (!this.video.paused) {
        // Reattach the live track if the browser stopped presenting it without pausing.
        this.video.srcObject = null;
        this.video.srcObject = stream;
        this.videoTime = this.videoFrames = 0;
        this.visible = false;
      }
      await this.video.play();
    } catch {
      // The frame deadline still applies if stats or playback are unavailable.
    } finally {
      if (this.peer === peer) {
        this.videoStatsPending = false;
      }
    }
  }

  private measureVideoFPS(peer: RTCPeerConnection) {
    if (typeof this.video.requestVideoFrameCallback !== 'function') {
      return;
    }
    const sample: VideoFrameRequestCallback = (_, frame) => {
      if (this.peer !== peer) {
        return;
      }
      const previous = this.videoFrameSample;
      if (!previous || frame.presentedFrames < previous.presentedFrames) {
        this.videoFrameSample = frame;
      } else {
        const elapsed = frame.presentationTime - previous.presentationTime;
        if (elapsed >= 250) {
          this.fps = ((frame.presentedFrames - previous.presentedFrames) * 1000) / elapsed;
          this.videoFrameSample = frame;
        }
      }
      this.videoFrameRequest = this.video.requestVideoFrameCallback(sample);
    };
    this.videoFrameRequest = this.video.requestVideoFrameCallback(sample);
  }

  async connect(sdp: string, onAnswer: (answer: string) => void, onFailure: () => void) {
    let attempt: RTCPeerConnection | null = null;
    const current = () => attempt === this.peer;
    try {
      const peer = new RTCPeerConnection();
      this.peer = attempt = peer;
      this.measureVideoFPS(peer);
      this.lastFrame = Date.now();
      peer.addTransceiver('video', { direction: 'recvonly' });
      peer.ondatachannel = ({ channel }) => {
        if (channel.label === 'keepalive') {
          channel.onmessage = () => channel.send('pong');
        }
      };
      peer.ontrack = ({ track }) => {
        if (!current() || track.kind !== 'video') {
          return;
        }
        this.video.srcObject = new MediaStream([track]);
        this.video.play().catch(() => {
          if (current()) {
            onFailure();
          }
        });
      };
      peer.onconnectionstatechange = () => {
        if (current() && peer.connectionState === 'failed') {
          onFailure();
        }
      };
      await peer.setRemoteDescription({ type: 'offer', sdp });
      await peer.setLocalDescription(await peer.createAnswer());
      if (!current()) {
        return;
      }
      const sendAnswer = () => {
        if (current() && peer.iceGatheringState === 'complete' && peer.localDescription) {
          peer.onicegatheringstatechange = null;
          onAnswer(peer.localDescription.sdp);
        }
      };
      peer.onicegatheringstatechange = sendAnswer;
      sendAnswer();
    } catch {
      if (current()) {
        onFailure();
      }
    }
  }

  sample(now: number): PlaybackSample | undefined {
    if (!this.peer) {
      return;
    }
    const time = this.video.currentTime;
    if (time > this.videoTime) {
      const frames = this.video.getVideoPlaybackQuality?.().totalVideoFrames ?? 0;
      if (
        (this.videoFrameRequest === null || this.fps === null) &&
        this.visible &&
        frames > this.videoFrames &&
        now > this.lastFrame
      ) {
        this.fps = ((frames - this.videoFrames) * 1000) / (now - this.lastFrame);
      }
      this.visible = true;
      const { videoWidth, videoHeight } = this.video;
      this.dimensions = videoWidth && videoHeight ? `${videoWidth} × ${videoHeight}` : '';
      this.videoTime = time;
      this.videoFrames = frames;
      this.videoRecoveryAt = null;
      this.lastFrame = now;
      return PlaybackSample.Frame;
    }
    if (now - (this.videoRecoveryAt ?? this.lastFrame) > 5000) {
      return PlaybackSample.Failed;
    }
    if (this.visible && this.video.srcObject && now - this.lastFrame > 1000) {
      if (this.videoRecoveryAt === null && !this.videoStatsPending) {
        void this.recoverVideo(this.peer, this.lastFrame);
      }
      return PlaybackSample.Stalled;
    }
  }
}
