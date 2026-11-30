import type { HostMessage } from '../types';
import { PlaybackState } from './strategy';
import type { PlaybackSession, PlaybackStrategy, PlaybackUpdate } from './strategy';

export class WebRTCPlayback implements PlaybackStrategy {
  readonly element = document.createElement('video');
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

  constructor() {
    this.element.defaultMuted = true;
    this.element.muted = true;
    this.element.playsInline = true;
    this.element.setAttribute('aria-hidden', 'true');
    this.element.style.pointerEvents = 'none';
    this.setVisible(false);
  }

  get supported() {
    return typeof RTCPeerConnection === 'function';
  }

  private setVisible(visible: boolean) {
    this.visible = visible;
    this.element.style.opacity = visible ? '1' : '0';
  }

  reset() {
    this.peer?.close();
    this.peer = null;
    if (this.videoFrameRequest !== null) {
      this.element.cancelVideoFrameCallback(this.videoFrameRequest);
    }
    this.videoFrameRequest = this.videoFrameSample = null;
    if (this.element.srcObject) {
      this.element.srcObject = null;
    }
    this.setVisible(false);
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
      const stream = this.element.srcObject;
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
      if (!this.element.paused) {
        // Reattach the live track if the browser stopped presenting it without pausing.
        this.element.srcObject = null;
        this.element.srcObject = stream;
        this.videoTime = this.videoFrames = 0;
        this.setVisible(false);
      }
      await this.element.play();
    } catch {
      // The frame deadline still applies if stats or playback are unavailable.
    } finally {
      if (this.peer === peer) {
        this.videoStatsPending = false;
      }
    }
  }

  private measureVideoFPS(peer: RTCPeerConnection) {
    if (typeof this.element.requestVideoFrameCallback !== 'function') {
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
      this.videoFrameRequest = this.element.requestVideoFrameCallback(sample);
    };
    this.videoFrameRequest = this.element.requestVideoFrameCallback(sample);
  }

  receive({ video_offer }: HostMessage, session: PlaybackSession) {
    if (!video_offer || this.peer) {
      return false;
    }
    void this.connect(video_offer, session);
    return true;
  }

  private async connect(sdp: string, session: PlaybackSession) {
    let attempt: RTCPeerConnection | null = null;
    const current = () => attempt === this.peer;
    const fail = () => {
      if (current()) {
        session.update({ state: PlaybackState.Failed });
      }
    };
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
        this.element.srcObject = new MediaStream([track]);
        this.element.play().catch(fail);
      };
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === 'failed') {
          fail();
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
          session.reply({
            type: 'activity',
            active: true,
            playing: true,
            video: peer.localDescription.sdp,
          });
        }
      };
      peer.onicegatheringstatechange = sendAnswer;
      sendAnswer();
    } catch {
      fail();
    }
  }

  sample(now: number): PlaybackUpdate | undefined {
    if (!this.peer) {
      return;
    }
    const time = this.element.currentTime;
    if (time > this.videoTime) {
      const frames = this.element.getVideoPlaybackQuality?.().totalVideoFrames ?? 0;
      if (
        (this.videoFrameRequest === null || this.fps === null) &&
        this.visible &&
        frames > this.videoFrames &&
        now > this.lastFrame
      ) {
        this.fps = ((frames - this.videoFrames) * 1000) / (now - this.lastFrame);
      }
      this.setVisible(true);
      const { videoWidth, videoHeight } = this.element;
      this.dimensions = videoWidth && videoHeight ? `${videoWidth} × ${videoHeight}` : '';
      this.videoTime = time;
      this.videoFrames = frames;
      this.videoRecoveryAt = null;
      this.lastFrame = now;
      return { state: PlaybackState.Live, at: now };
    }
    if (now - (this.videoRecoveryAt ?? this.lastFrame) > 5000) {
      return { state: PlaybackState.Failed };
    }
    if (this.visible && this.element.srcObject && now - this.lastFrame > 1000) {
      if (this.videoRecoveryAt === null && !this.videoStatsPending) {
        void this.recoverVideo(this.peer, this.lastFrame);
      }
      return { state: PlaybackState.Interrupted, message: 'Camera not updating' };
    }
  }
}
