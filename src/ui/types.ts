import type { StreamMode } from './playback/mode';

export const StatusDelivery = {
  Waiting: 'waiting', // No successful reading or failed update in this session yet.
  Fresh: 'fresh', // Current readings arrived within the status expiry window.
  Retrying: 'retrying', // A failed or expired reading is waiting for automatic recovery.
} as const;

export type StatusDelivery = (typeof StatusDelivery)[keyof typeof StatusDelivery];

export type PrintStatusIndicator =
  | 'pulse' // The last reading is shown during the first ten seconds of a timeout.
  | 'warning'; // The last reading is shown during the final ten seconds of a timeout.

export const StreamState = {
  Live: 'live', // Fresh frames are arriving and the FPS can be displayed.
  Waiting: 'waiting', // Playback is connecting or has been interrupted for at most five seconds.
  Error: 'error', // Playback has been interrupted for more than five seconds.
} as const;

export type StreamState = (typeof StreamState)[keyof typeof StreamState];

export interface Heater {
  temperature?: number;
  target?: number;
}

export interface Toolhead {
  state:
    | 'connected' // Physically attached, or selected on firmware without park sensors.
    | 'changing' // Firmware is executing a tool change.
    | 'parked' // Park sensor confirms the head is docked.
    | 'unavailable' // No status object for this head.
    | 'unknown'; // Status exists but attachment is not established.
  material?: string | null;
  material_vendor?: string | null;
  material_subtype?: string | null;
  material_profile?: string | null;
  filament_present?: boolean | null;
  filament_stage?:
    | 'preloaded' // The feeder has filament waiting to be loaded into the toolhead.
    | 'loaded' // The feeder confirms loading into the toolhead.
    | null;
  color?: string | null;
  nozzle_diameter?: number | null;
  heater?: Heater;
}

export interface Fan {
  speed?: number | null;
  rpm?: number | null;
}

export interface PrintStats {
  psu_fan?: Fan;
  hotend_fan?: Fan;
  exhaust_fan?: Fan;
  circulation_fan?: Fan;
  aux_fan?: Fan;
  part_fan?: Fan;
  state: string;
  job_id?: number;
  progress?: number;
  current_layer?: number;
  total_layer?: number;
  elapsed?: number;
  printing_duration?: number;
  // Eligible current estimate; zero only after completion.
  remaining?: number | null;
  planned_total?: number | null;
  phase?:
    | 'preparing' // Layer zero, including purge and heating.
    | 'printing' // A valid positive model layer.
    | 'finishing' // Confirmed M73 completion while the job remains active.
    | 'unknown'; // Missing or contradictory phase evidence.
  tool?: number;
  tools?: Toolhead[];
  layer_height?: number | null;
  material?: string;
  material_vendor?: string | null;
  material_subtype?: string | null;
  material_profile?: string | null;
  color?: string;
  bed?: Heater;
  cavity_temperature?: number | null;
  hotend?: Heater;
}

export interface HostMessage {
  type?: string;
  generation?: number;
  target?: string;
  error?: string;
  supported?: boolean;
  stats?: PrintStats | null;
  status_error?: string; // Failure category; unknown values use generic guidance.
  light?: boolean | null;
  camera?: string;
  camera_code?: string;
  fps?: number;
  frozen?: boolean;
  light_error?: string;
  failed?: boolean;
  image?: string;
  sdp?: string;
  mode?: StreamMode;
  video_busy?: true;
  playback_only?: true;
  screen_generation?: number | null;
  screen_view?: number;
  device_screen?: DeviceScreenUpdate | null;
}

export type DeviceScreenFrame = { image: string; frame_id: number };
export type DeviceScreenUpdate = { available: true } | DeviceScreenFrame | { error: string };
export type ScreenFrameSettlement = { frame_id: number; loaded: boolean };
export type ScreenTouchPhase =
  | 'down' // Start a touch at this point.
  | 'move' // Move the active touch.
  | 'up'; // Release the active touch.

type PageMessage =
  | {
      type: 'activity';
      active: true;
      playing: boolean;
      generation?: number;
      mode?: StreamMode;
      screen_generation?: number;
      screen_view?: number;
      screen_visible?: boolean;
      screen_frame?: ScreenFrameSettlement;
    }
  | { type: 'activity'; active: false; generation?: number }
  | { type: 'light'; enabled: boolean; generation: number }
  | { type: 'frame' | 'video_failed'; generation: number }
  | { type: 'video_answer'; sdp: string; generation: number }
  | { type: 'stream_mode'; mode: StreamMode; generation: number }
  | { type: 'device_screen_view'; screen_generation: number; screen_view: number; visible: boolean }
  | ({
      type: 'device_screen_frame';
      screen_generation: number;
      screen_view: number;
    } & ScreenFrameSettlement)
  | {
      type: 'device_screen_touch';
      screen_generation: number;
      screen_view: number;
      phase: ScreenTouchPhase;
      x: number;
      y: number;
    };

export interface OrcaBridge {
  onMessage(callback: (message: HostMessage) => void): void;
  postMessage(message: PageMessage): void;
}

declare global {
  interface Window {
    orca: OrcaBridge;
  }
}
