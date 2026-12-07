import { ImageFrame } from '../image-frame';
import { PlaybackState } from './strategy';
import type { PlaybackStrategy, PlaybackUpdate } from './strategy';

type SnapshotFrame = { image: string; fps?: number; frozen?: boolean };

export class SnapshotPlayback implements PlaybackStrategy {
  readonly element = document.createElement('img');
  readonly supported = true;
  visible = $state(false);
  fps = $state(0);
  dimensions = $state('');
  private lastFrame = 0;
  private readonly frame = new ImageFrame(this.element);

  constructor() {
    this.element.id = 'image';
    this.element.alt = 'Snapmaker U1 camera';
    this.element.hidden = true;
  }

  reset() {
    this.frame.clear();
    this.element.hidden = true;
    this.visible = false;
    this.dimensions = '';
    this.fps = this.lastFrame = 0;
  }

  show({ image, fps = 0, frozen }: SnapshotFrame, settled: (update: PlaybackUpdate) => void) {
    this.frame.show(image, (loaded) => {
      if (!loaded) {
        this.reset();
        settled({
          state: PlaybackState.Interrupted,
          message: 'Could not display camera image',
        });
        return;
      }
      const { naturalWidth: width, naturalHeight: height } = this.element;
      this.lastFrame = Date.now();
      this.element.hidden = false;
      this.visible = true;
      this.dimensions = width && height ? `${width} × ${height}` : '';
      this.fps = fps;
      if (frozen) {
        settled({ state: PlaybackState.Interrupted, message: 'Camera not updating' });
      } else {
        settled({ state: PlaybackState.Live, at: this.lastFrame });
      }
    });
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
