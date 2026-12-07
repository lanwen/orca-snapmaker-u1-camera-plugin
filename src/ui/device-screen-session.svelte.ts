import type {
  DeviceScreenFrame,
  DeviceScreenUpdate,
  HostMessage,
  OrcaBridge,
  ScreenFrameSettlement,
  ScreenTouchPhase,
} from './types';

export class DeviceScreenSession {
  update = $state.raw<DeviceScreenUpdate | null>(null);
  generation = $state<number | null>(null);
  private visible = false;
  private view = 0;
  private lastScreenFrame = 0;
  private settledFrame?: ScreenFrameSettlement;

  constructor(
    private readonly bridge: OrcaBridge,
    private readonly isActive: () => boolean,
  ) {}

  get activityFields() {
    if (this.generation === null) {
      return {};
    }
    return {
      screen_generation: this.generation,
      screen_view: this.view,
      screen_visible: this.visible,
      ...(this.settledFrame && { screen_frame: this.settledFrame }),
    };
  }

  hide() {
    if (this.visible) {
      this.setVisible(false);
    }
    this.select(null);
  }

  receive({ device_screen: update, screen_generation, screen_view }: HostMessage) {
    if (
      this.generation === null ||
      screen_generation !== this.generation ||
      update === undefined ||
      (update !== null && screen_view !== this.view)
    ) {
      return;
    }
    if (update && 'image' in update) {
      if (
        !this.visible ||
        !Number.isSafeInteger(update.frame_id) ||
        update.frame_id <= this.lastScreenFrame
      ) {
        return;
      }
      this.lastScreenFrame = update.frame_id;
      this.settledFrame = undefined;
    } else if (update === null && this.visible) {
      this.setVisible(false);
    }
    this.update = update;
  }

  setVisible = (visible: boolean) => {
    if (this.isActive() && (!visible || !document.hidden) && this.generation !== null) {
      if (visible !== this.visible) {
        this.visible = visible;
        this.view++;
        this.settledFrame = undefined;
      }
      if (!visible && this.update && 'image' in this.update) {
        this.update = { available: true };
      }
      this.bridge.postMessage({
        type: 'device_screen_view',
        screen_generation: this.generation,
        screen_view: this.view,
        visible,
      });
    }
  };

  settleFrame = (frame: DeviceScreenFrame, loaded: boolean) => {
    if (
      this.isActive() &&
      !document.hidden &&
      this.visible &&
      this.generation !== null &&
      frame === this.update
    ) {
      this.settledFrame = { frame_id: frame.frame_id, loaded };
      this.bridge.postMessage({
        type: 'device_screen_frame',
        screen_generation: this.generation,
        screen_view: this.view,
        ...this.settledFrame,
      });
    }
  };

  touch = (phase: ScreenTouchPhase, x: number, y: number) => {
    if (
      this.isActive() &&
      !document.hidden &&
      this.visible &&
      this.generation !== null &&
      this.update &&
      'image' in this.update
    ) {
      this.bridge.postMessage({
        type: 'device_screen_touch',
        screen_generation: this.generation,
        screen_view: this.view,
        phase,
        x,
        y,
      });
    }
  };

  select(generation: number | null) {
    if (generation !== this.generation) {
      this.generation = generation;
      this.visible = false;
      this.view = this.lastScreenFrame = 0;
      this.settledFrame = undefined;
      this.update = null;
    }
  }
}
