type ImageSize = { width: number; height: number };

export class SnapshotPlayback {
  private frameURL: string | null = null;

  constructor(private image: HTMLImageElement) {}

  private releaseFrame() {
    this.image.onload = this.image.onerror = null;
    if (this.frameURL !== null) {
      URL.revokeObjectURL(this.frameURL);
    }
    this.frameURL = null;
  }

  clear() {
    this.releaseFrame();
    this.image.removeAttribute('src');
  }

  show(source: string, settled: (size: ImageSize | null) => void) {
    this.releaseFrame();
    let url: string;
    try {
      const prefix = /^data:(image\/[a-z0-9.+-]+);base64,/i.exec(source);
      if (!prefix) {
        throw new Error('Invalid camera image');
      }
      const bytes = Uint8Array.from(atob(source.slice(prefix[0].length)), (c) => c.charCodeAt(0));
      url = URL.createObjectURL(new Blob([bytes], { type: prefix[1] }));
    } catch {
      this.clear();
      settled(null);
      return;
    }
    this.frameURL = url;
    // Revocable URLs keep WebKit from retaining each frame's encoded data URL.
    this.image.onload = () => {
      if (this.frameURL !== url) {
        return;
      }
      const { naturalWidth, naturalHeight } = this.image;
      this.releaseFrame();
      settled({ width: naturalWidth, height: naturalHeight });
    };
    this.image.onerror = () => {
      if (this.frameURL !== url) {
        return;
      }
      this.clear();
      settled(null);
    };
    this.image.src = url;
  }
}
