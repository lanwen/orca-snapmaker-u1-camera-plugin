export const PlaybackState = {
  Live: 'live', // Fresh frames are reaching the player.
  Interrupted: 'interrupted', // Playback can recover using the same strategy.
  Failed: 'failed', // Playback requires a fallback.
} as const;

export type PlaybackUpdate =
  | { state: typeof PlaybackState.Live; at: number }
  | { state: typeof PlaybackState.Interrupted; message: string; since?: number }
  | { state: typeof PlaybackState.Failed };

export interface PlaybackStrategy {
  readonly element: HTMLElement;
  readonly supported: boolean;
  readonly visible: boolean;
  readonly fps: number | null;
  readonly dimensions: string;
  sample(now: number): PlaybackUpdate | undefined;
  reset(): void;
}
