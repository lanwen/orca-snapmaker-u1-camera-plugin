import type { PrintStats } from './types';

export class ElapsedClock {
  seconds = $state<number | null>(null);
  private anchor: { at: number; elapsed: number; jobId: number | undefined } | null = null;
  private timer: number | undefined;
  private drift = 0;
  private correction = 0;

  update(stats: PrintStats | null, continuous: boolean) {
    const elapsed = stats?.elapsed;
    const active = stats?.state === 'printing' || stats?.state === 'paused';
    const valid = typeof elapsed === 'number' && Number.isFinite(elapsed) && elapsed >= 0;
    if (!active || !valid) {
      window.clearTimeout(this.timer);
      this.anchor = null;
      this.seconds = valid ? Math.floor(elapsed) : null;
      return;
    }

    const now = performance.now();
    const anchor = this.anchor;
    if (!continuous || !anchor || anchor.jobId !== stats.job_id) {
      window.clearTimeout(this.timer);
      this.anchor = { at: now, elapsed, jobId: stats.job_id };
      this.drift = this.correction = 0;
      this.seconds = Math.floor(elapsed);
      this.timer = window.setTimeout(this.tick, 1000);
      return;
    }

    const drift = elapsed - (anchor.elapsed + (now - anchor.at) / 1000);
    const significantDrift = Math.abs(drift) > 10 ? drift : 0;
    this.correction =
      Math.sign(significantDrift) === Math.sign(this.drift) ? Math.round(significantDrift) : 0;
    this.drift = significantDrift;
  }

  private tick = () => {
    const anchor = this.anchor;
    if (!anchor) {
      return;
    }
    if (this.correction) {
      anchor.elapsed += this.correction;
      this.drift = this.correction = 0;
    }
    const passed = performance.now() - anchor.at;
    this.seconds = Math.max(0, Math.floor(anchor.elapsed) + Math.floor(passed / 1000));
    this.timer = window.setTimeout(this.tick, Math.ceil(1000 - (passed % 1000)));
  };
}
