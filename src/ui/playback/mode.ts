export const StreamMode = {
  WebRTC: 'webrtc', // Continuous video from the printer's WebRTC camera.
  Snapshots: 'snapshots', // Individual images from the printer's snapshot feed.
} as const;

export type StreamMode = (typeof StreamMode)[keyof typeof StreamMode];
