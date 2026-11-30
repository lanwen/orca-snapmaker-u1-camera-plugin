import type { HostMessage } from '../types';
import { PlaybackState } from './strategy';
import type { PlaybackSession, PlaybackStrategy, PlaybackUpdate } from './strategy';

export class SnapshotPlayback implements PlaybackStrategy {
  readonly element = document.createElement('img');
  readonly supported = true;
  visible = $state(false);
  fps = $state(0);
  dimensions = $state('');
  private lastFrame = 0;
  private frameURL: string | null = null;

  constructor() {
    this.element.id = 'image';
    this.element.alt = 'Snapmaker U1 camera';
    this.element.hidden = true;
  }

  private releaseFrame() {
    this.element.onload = this.element.onerror = null;
    if (this.frameURL !== null) {
      URL.revokeObjectURL(this.frameURL);
    }
    this.frameURL = null;
  }

  reset() {
    this.releaseFrame();
    this.element.removeAttribute('src');
    this.element.hidden = true;
    this.visible = false;
    this.dimensions = '';
    this.fps = this.lastFrame = 0;
  }

  receive({ image, fps = 0, frozen }: HostMessage, session: PlaybackSession) {
    if (!image) {
      return false;
    }
    this.releaseFrame();
    const failed = () => {
      this.reset();
      session.update({
        state: PlaybackState.Interrupted,
        message: 'Could not display camera image',
      });
      session.reply({ type: 'frame' });
    };
    let url: string;
    try {
      const prefix = /^data:(image\/[a-z0-9.+-]+);base64,/i.exec(image);
      if (!prefix) {
        throw new Error('Invalid camera image');
      }
      const bytes = Uint8Array.from(atob(image.slice(prefix[0].length)), (c) => c.charCodeAt(0));
      url = URL.createObjectURL(new Blob([bytes], { type: prefix[1] }));
    } catch {
      failed();
      return true;
    }
    this.frameURL = url;
    // Revocable URLs keep WebKit from retaining each frame's encoded data URL.
    this.element.onload = () => {
      if (this.frameURL !== url) {
        return;
      }
      this.releaseFrame();
      if (!session.isCurrent()) {
        return;
      }
      const { naturalWidth: width, naturalHeight: height } = this.element;
      this.lastFrame = Date.now();
      this.element.hidden = false;
      this.visible = true;
      this.dimensions = width && height ? `${width} × ${height}` : '';
      this.fps = fps;
      if (frozen) {
        session.update({ state: PlaybackState.Interrupted, message: 'Camera not updating' });
      } else {
        session.update({ state: PlaybackState.Live, at: this.lastFrame });
      }
      session.reply({ type: 'frame' });
    };
    this.element.onerror = () => {
      if (this.frameURL !== url) {
        return;
      }
      failed();
    };
    this.element.src = url;
    return true;
  }

  sample(now: number): PlaybackUpdate | undefined {
    if (this.visible && now - this.lastFrame > 1000) {
      return {
        state: PlaybackState.Interrupted,
        message: 'Camera not updating',
        since: this.lastFrame,
      };
    }
  }
}
