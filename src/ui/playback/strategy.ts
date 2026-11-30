import type { HostMessage } from '../types';

export const PlaybackState = {
  Live: 'live', // Fresh frames are reaching the player.
  Interrupted: 'interrupted', // Playback can recover using the same strategy.
  Failed: 'failed', // Playback requires a fallback.
} as const;

export type PlaybackUpdate =
  | { state: typeof PlaybackState.Live; at: number }
  | { state: typeof PlaybackState.Interrupted; message: string; since?: number }
  | { state: typeof PlaybackState.Failed };

type PlaybackReply =
  | { type: 'activity'; active: true; playing: true; video: string }
  | { type: 'frame' };

export interface PlaybackSession {
  isCurrent(): boolean;
  update(update: PlaybackUpdate): void;
  reply(message: PlaybackReply): void;
}

export interface PlaybackStrategy {
  readonly element: HTMLElement;
  readonly supported: boolean;
  readonly visible: boolean;
  readonly fps: number | null;
  readonly dimensions: string;
  // Return true when the strategy accepts a media payload from the host.
  receive(message: HostMessage, session: PlaybackSession): boolean;
  sample(now: number): PlaybackUpdate | undefined;
  reset(): void;
}
