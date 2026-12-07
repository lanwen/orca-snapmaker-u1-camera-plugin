export class ImageFrame {
  private url: string | null = null;

  constructor(private readonly element: HTMLImageElement) {}

  private release() {
    this.element.onload = this.element.onerror = null;
    if (this.url !== null) {
      URL.revokeObjectURL(this.url);
      this.url = null;
    }
  }

  clear() {
    this.release();
    this.element.removeAttribute('src');
  }

  show(dataURL: string, settled: (loaded: boolean) => void) {
    this.release();
    const prefix = /^data:(image\/[a-z0-9.+-]+);base64,/i.exec(dataURL);
    if (!prefix) {
      settled(false);
      return;
    }
    let url: string;
    try {
      const bytes = Uint8Array.from(atob(dataURL.slice(prefix[0].length)), (c) => c.charCodeAt(0));
      url = URL.createObjectURL(new Blob([bytes], { type: prefix[1] }));
    } catch {
      settled(false);
      return;
    }
    this.url = url;
    const finish = (loaded: boolean) => {
      if (this.url === url) {
        this.release();
        settled(loaded);
      }
    };
    this.element.onload = () => finish(true);
    this.element.onerror = () => finish(false);
    // Revocable URLs keep WebKit from retaining each frame's encoded data URL.
    this.element.src = url;
  }
}
