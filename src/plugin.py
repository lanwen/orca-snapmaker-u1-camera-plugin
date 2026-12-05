"""Plugin source. Run mise run build to produce the installable file."""

import base64
import csv
from collections import deque, namedtuple
from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import threading
import time

import orca

from http_client import (
    AccessDenied, CameraOperation, ConnectionSettingsError, HttpClient, InvalidResponse,
    LightCommand, ObjectQuery, VideoClientLimit, camera_failure, printer_url,
)


class UnsupportedPrinter(ConnectionSettingsError):
    """The selected Prepare preset is not a Snapmaker U1."""


def log_diagnostic(message):
    try:
        sys.stderr.write(f"[Snapmaker U1 Tab] {message}\n")
    except (AttributeError, OSError, ValueError):
        pass


class DiagnosticThrottle:
    def __init__(self):
        self.next_log_at = -math.inf

    def report(self, message):
        now = time.monotonic()
        if now < self.next_log_at:
            return False
        self.next_log_at = now + 60
        log_diagnostic(message)
        return True


def setting(value):
    return value.strip().strip('"') if isinstance(value, str) else ""


def is_u1_preset(preset):
    model = setting(preset.config_value("printer_model"))
    candidates = [model] if model else [preset.name, preset.config_value("inherits")]
    return any(re.search(r"\bsnapmaker[ _-]+u1\b", setting(value), re.IGNORECASE)
               for value in candidates)


def saved_connection(preset):
    """Read only the exact JSON preset identified by Orca, never its private app config."""
    path = Path(setting(preset.file))
    if path.suffix.lower() != ".json":
        return "", ""
    try:
        with path.open("rb") as source:
            raw = source.read(512_001)
        if len(raw) > 512_000:
            return "", ""
        data = json.loads(raw)
        if not isinstance(data, dict):
            return "", ""
        return setting(data.get("print_host")), setting(data.get("printhost_apikey"))
    except (OSError, ValueError):
        return "", ""


def nonnegative(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def filament_text(value):
    return value.strip() if isinstance(value, str) and value.strip() and value.strip().upper() != "NONE" else None


def filament_profile(metadata, mapping, tool):
    raw = metadata.get("filament_name")
    if (tool is None or metadata.get("slicer") not in ("OrcaSlicer", "SnapmakerOrca")
            or not isinstance(raw, str) or not isinstance(mapping, list)):
        return None
    used = metadata.get("filament_used_mm")
    parsed = set()
    # Snapmaker's metadata parser strips the outer quotes from serialized profile lists.
    candidates = (raw,) if raw.startswith('"') and raw.endswith('"') else (raw, '"' + raw + '"')
    for candidate in candidates:
        try:
            names = next(csv.reader([candidate], delimiter=";", escapechar="\\", doublequote=False, strict=True))
        except (csv.Error, StopIteration):
            continue
        if isinstance(used, list) and len(names) != len(used):
            continue
        parsed.add(tuple(filament_text(name) for name in names))
    if len(parsed) != 1:
        return None
    names = parsed.pop()
    if len(mapping) < len(names):
        return None
    profiles = {name for logical, name in enumerate(names)
                if type(mapping[logical]) is int and mapping[logical] == tool
                and (not isinstance(used, list) or nonnegative(used[logical]) != 0)}
    # Several sliced filaments can share a physical head; only show an unambiguous profile.
    return profiles.pop() if len(profiles) == 1 else None


def print_metrics(status, metadata=None, *, slice_source=None):
    stats = status.get("print_stats") or {}
    state = stats.get("state", "Unknown")

    def fraction(value):
        value = nonnegative(value)
        return value if value is not None and value <= 1 else None

    def layer(value):
        value = nonnegative(value)
        return value if value is not None and value == int(value) else None

    display = fraction((status.get("display_status") or {}).get("progress"))
    byte_progress = fraction((status.get("virtual_sdcard") or {}).get("progress"))
    progress = display if display is not None else byte_progress
    duration = nonnegative(stats.get("print_duration"))
    info = stats.get("info") or {}
    current, total = layer(info.get("current_layer")), layer(info.get("total_layer"))
    phase = "unknown"  # Missing or contradictory layer markers cannot establish a phase.
    if current is not None and (total is None or current <= total):
        phase = "preparing" if current == 0 else "printing"
    metadata = metadata if isinstance(metadata, dict) else {}
    planned = nonnegative(metadata.get("estimated_time")) or None
    speed = nonnegative((status.get("gcode_move") or {}).get("speed_factor"))
    # Standard U1 fallback equals byte progress; retained Orca M73 is integer percent.
    m73 = (metadata.get("slicer") == "OrcaSlicer" and planned is not None
           and display is not None and byte_progress is not None
           and abs(display - byte_progress) > 0.000001
           and abs(display * 100 - round(display * 100)) <= 0.000001)
    remaining = None
    if state == "printing" and phase == "printing" and m73:
        if display == 1:
            phase = "finishing"  # M73 is complete but the printer still has work to finish.
        elif speed is not None and abs(speed - 1) <= 0.000001:
            remaining = planned * (1 - display)
    if state == "complete":
        progress, remaining = 1, 0
    name = (status.get("toolhead") or {}).get("extruder")
    match = re.fullmatch(r"extruder([1-3]?)", name) if isinstance(name, str) else None
    index = int(match[1] or 0) if match else None
    config = status.get("print_task_config") or {}
    slice_metadata, mapping = slice_source or (metadata, config.get("extruder_map_table"))

    def filament(field, tool):
        values = config.get(field)
        return values[tool] if isinstance(values, list) and tool < len(values) else None

    tools = []
    for tool in range(4):
        extruder = status.get("extruder" + (str(tool) if tool else ""))
        head = extruder if isinstance(extruder, dict) else {}
        physical = head.get("state")
        head_state = ("unavailable" if not isinstance(extruder, dict) else
                      "changing" if head.get("activating_move") is True else
                      "connected" if physical == "ACTIVATE" else
                      "parked" if physical == "PARKED" else
                      "unknown" if physical is not None else
                      "connected" if tool == index else "unknown")
        feeder = status.get("filament_feed left" if tool < 2 else "filament_feed right") or {}
        channel = feeder.get("extruder%d" % tool)
        channel = channel if isinstance(channel, dict) and channel.get("module_exist") is True else {}
        detected = channel.get("filament_detected")
        present = detected if type(detected) is bool else filament("filament_exist", tool)
        stage = None
        if detected is True:
            state_name = channel.get("channel_state")
            stage = "preloaded" if state_name == "preload_finish" else "loaded" if state_name == "load_finish" else None
        material = filament_text(filament("filament_type", tool))
        color = filament("filament_color_rgba", tool) if present is not False else None
        color = "#" + color[:6] if isinstance(color, str) and re.fullmatch(r"[0-9a-fA-F]{8}", color) else None
        if material is None and color and color.upper() == "#FFFFFF":
            color = None
        tools.append({"state": head_state,
                      "material": material,
                      "material_vendor": filament_text(filament("filament_vendor", tool)),
                      "material_subtype": filament_text(filament("filament_sub_type", tool)),
                      "material_profile": filament_profile(slice_metadata, mapping, tool),
                      "filament_present": present if type(present) is bool else None,
                      "filament_stage": stage,
                      "color": color, "nozzle_diameter": nonnegative(head.get("nozzle_diameter")) or None,
                      "heater": {key: nonnegative(head.get(key)) for key in ("temperature", "target")}})
    connected = [tool for tool, head in enumerate(tools) if head["state"] == "connected"]

    def fan(source):
        source = source if isinstance(source, dict) else {}
        speed = nonnegative(source.get("speed"))
        return {"speed": speed if speed is not None and speed <= 1 else None,
                "rpm": nonnegative(source.get("rpm"))}

    part_fan = ("fan" if connected[0] == 0 else "fan_generic e%d_fan" % connected[0]) if len(connected) == 1 else None
    hotend_fan = "heater_fan e%d_nozzle_fan" % connected[0] if len(connected) == 1 else None
    purifier = status.get("purifier")
    purifier = purifier if isinstance(purifier, dict) and purifier.get("power_detected") is True else {}
    circulation = fan(purifier.get("inner_fan"))
    circulation["rpm"] = nonnegative(purifier.get("inner_fan_rpm"))
    cavity_temperature = (status.get("temperature_sensor cavity") or {}).get("temperature")
    if type(cavity_temperature) not in (int, float) or not math.isfinite(cavity_temperature):
        cavity_temperature = None
    active = tools[index] if index is not None else {}
    return {"state": state, "progress": progress,
            "current_layer": current,
            "total_layer": total,
            "elapsed": nonnegative(stats.get("total_duration")), "printing_duration": duration,
            "remaining": remaining, "planned_total": planned, "phase": phase,
            "tool": index, "tools": tools,
            "aux_fan": fan(status.get("fan_generic cavity_fan")), "part_fan": fan(status.get(part_fan)),
            "psu_fan": fan(status.get("heater_fan power_fan")),
            "hotend_fan": fan(status.get(hotend_fan)),
            "exhaust_fan": fan(purifier.get("exhaust_fan")), "circulation_fan": circulation,
            "layer_height": nonnegative(metadata.get("layer_height")) or None,
            "material": active.get("material"),
            "material_vendor": active.get("material_vendor"),
            "material_subtype": active.get("material_subtype"),
            "material_profile": active.get("material_profile"),
            "color": active.get("color"), "bed": status.get("heater_bed") or {},
            "cavity_temperature": cavity_temperature,
            "hotend": status.get(name) or {} if match else {}}


class Printer:
    def __init__(self, address, api_key=""):
        self.http = HttpClient(address, api_key)
        self.last_hash = None
        self.frame_times = deque(maxlen=30)
        self.previous_run = None
        self.metadata = None
        self.metadata_retry_at = 0
        self.slice_metadata = {}
        self.slice_mapping = None

    def start_monitor(self):
        self.http.start_monitor()

    def video_offer(self):
        return self.http.camera_video_offer()

    def video_answer(self, session, sdp):
        self.http.camera_video_answer(session, sdp)

    def snapshot(self):
        snapshot = self.http.camera_snapshot()
        data = snapshot.data
        digest = hashlib.sha256(data).digest()
        now = time.monotonic()
        if digest != self.last_hash:
            self.last_hash = digest
            self.frame_times.append(now)
        fps = ((len(self.frame_times) - 1) / (now - self.frame_times[0])
               if len(self.frame_times) > 1 else 0)
        return {"image": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
                "fps": round(fps, 1),
                "frozen": snapshot.modified_at is not None and time.time() - snapshot.modified_at > 5}

    def status(self):
        status = self.http.query_objects(ObjectQuery("webhooks"), ObjectQuery("print_stats"),
                                         ObjectQuery("led cavity_led"), ObjectQuery("display_status"),
                                         ObjectQuery("virtual_sdcard", ("progress", "file_position", "file_size")),
                                         ObjectQuery("gcode_move", ("speed_factor",)),
                                         ObjectQuery("toolhead", ("extruder",)),
                                         ObjectQuery("print_task_config", ("filament_type", "filament_color_rgba",
                                                                          "filament_vendor", "filament_sub_type",
                                                                          "extruder_map_table", "filament_exist")),
                                         ObjectQuery("filament_feed left", ("extruder0", "extruder1")),
                                         ObjectQuery("filament_feed right", ("extruder2", "extruder3")),
                                         ObjectQuery("heater_bed", ("temperature", "target")),
                                         ObjectQuery("temperature_sensor cavity", ("temperature",)),
                                         ObjectQuery("purifier", ("power_detected", "exhaust_fan", "inner_fan", "inner_fan_rpm")),
                                         *(ObjectQuery(name, ("speed", "rpm")) for name in
                                           ("fan_generic cavity_fan", "fan", "fan_generic e1_fan",
                                            "fan_generic e2_fan", "fan_generic e3_fan", "heater_fan power_fan",
                                            "heater_fan e0_nozzle_fan", "heater_fan e1_nozzle_fan",
                                            "heater_fan e2_nozzle_fan", "heater_fan e3_nozzle_fan")),
                                         *(ObjectQuery(name, ("temperature", "target", "nozzle_diameter",
                                                              "state", "activating_move")) for name in
                                           ("extruder", "extruder1", "extruder2", "extruder3")))
        stats = status.get("print_stats") or {}
        sd = status.get("virtual_sdcard") or {}
        state = stats.get("state")
        active = state in ("printing", "paused")
        filename = stats.get("filename")
        run = (state, filename, nonnegative(stats.get("total_duration")),
               nonnegative(sd.get("file_position")), nonnegative(sd.get("file_size")))
        previous = self.previous_run
        new_run = (previous is None or filename != previous[1] or run[4] != previous[4]
                   or active and previous[0] not in ("printing", "paused")
                   or any(run[i] is not None and previous[i] is not None and run[i] < previous[i]
                          for i in (2, 3)))
        self.previous_run = run
        if new_run or not active:
            self.metadata, self.metadata_retry_at = None, 0
            self.slice_metadata, self.slice_mapping = {}, None
        if time.monotonic() >= self.metadata_retry_at:
            self.metadata = None
        if active:
            mapping = (status.get("print_task_config") or {}).get("extruder_map_table")
            if isinstance(mapping, list) and mapping:
                self.slice_mapping = mapping
        led = status.get("led cavity_led", {}).get("color_data")
        return {"light": bool(led[0][3]) if led else None,
                "stats": print_metrics(status, self.metadata, slice_source=(self.slice_metadata, self.slice_mapping))}

    def refresh_metadata(self):
        """Fetch after publishing live status; use the cache on the next live query."""
        run = self.previous_run
        now = time.monotonic()
        if (run is None or run[0] not in ("printing", "paused")
                or not isinstance(run[1], str) or not run[1] or now < self.metadata_retry_at):
            return
        self.metadata_retry_at = now + 30
        self.metadata = None
        try:
            metadata = self.http.file_metadata(run[1])
            if isinstance(metadata, dict) and self.previous_run is run:
                size = nonnegative(metadata.get("size"))
                if size is None or run[4] is None or size == run[4]:
                    self.metadata = metadata
                    if metadata.get("filament_name"):
                        self.slice_metadata = metadata
                else:
                    self.slice_metadata = {}
        except Exception:
            pass  # Optional metadata must not hide live printer status.

    def set_light(self, enabled):
        self.http.set_light(LightCommand(enabled))

    def close(self):
        self.http.close()


def status_failure(error):
    if isinstance(error, TimeoutError):
        return "timeout"  # The live status operation exceeded its deadline.
    if isinstance(error, AccessDenied):
        return "access_denied"  # HTTP authentication or LAN access was denied.
    if isinstance(error, (InvalidResponse, ValueError, TypeError, KeyError, AttributeError)):
        return "invalid_response"  # Parsing or expected status data was invalid.
    return "unreachable"  # Network and unexpected failures use safe generic guidance.


SessionToken = namedtuple("SessionToken", "monitor generation incoming kind active expires")
Connection = namedtuple("Connection", "config target error deadline revision")


class StreamPhase(Enum):
    SNAPSHOTS = "snapshots"  # Poll JPEGs after selection or video fallback.
    DISCOVER_VIDEO = "discover_video"  # Look for a WebRTC offer for the current generation.
    VIDEO = "video"  # The printer accepted the answer and sends video directly.


@dataclass(frozen=True)
class PendingVideo:
    offer_id: str
    answer: str | None = None


STREAM_COMMANDS = ("stream_mode", "video_answer", "video_failed")
DEVICE_SCREEN_COMMANDS = ("device_screen_view", "device_screen_touch")


class DeviceScreenMonitor:
    """Poll the touchscreen independently of printer status and camera playback."""

    def __init__(self, monitor):
        self.monitor = monitor
        self.condition = monitor.condition
        self.target = None
        self.client = None
        self.view_revision = 0
        self.select(None)
        self.thread = threading.Thread(target=self.run, name="U1 printer screen", daemon=True)
        self.thread.start()

    def select(self, target):
        if self.client is not None:
            self.client.close()
        self.target = target
        self.client = HttpClient(*target) if target else None
        self.visible = False
        self.supported = None
        self.snapshot = None
        self.announced = False
        self.failed = False
        self.touches = deque()
        self.touch_size = None
        self.next_at = 0

    def set_visible(self, visible):
        if type(visible) is bool and visible != self.visible:
            if not visible and self.client is not None:
                self.client.close()
                self.client = HttpClient(*self.target)
            self.visible = visible
            self.view_revision += 1
            self.snapshot = None
            self.touches.clear()
            self.touch_size = None
            self.next_at = 0
            self.condition.notify_all()

    def queue_touch(self, phase, x, y):
        if (not self.visible or phase not in ("down", "move", "up")
                or not all(type(value) in (int, float) and 0 <= value < 1 for value in (x, y))):
            return
        if phase == "down":
            if self.touch_size is not None or not self.snapshot or len(self.touches) >= 24:
                return
            self.touch_size = self.snapshot.width, self.snapshot.height
        elif self.touch_size is None:
            return
        width, height = self.touch_size
        touch = phase, min(width - 1, int(x * width + .5)), min(height - 1, int(y * height + .5))
        if phase == "move" and self.touches and self.touches[-1][0] == "move":
            self.touches[-1] = touch
        else:
            self.touches.append(touch)
        if phase == "up":
            self.touch_size = None
        self.condition.notify_all()

    @staticmethod
    def release_touch(client, point):
        try:
            client.touch_device_screen("up", *point)
        except (OSError, RuntimeError):
            pass
        finally:
            client.close()

    def run(self):
        monitor = self.monitor
        touch_client = contact_source = contact_point = None
        while True:
            with self.condition:
                generation = monitor.generation
                client = self.client
                view_revision = self.view_revision
                source = client, view_revision
                active = client is not None and monitor.current(generation)
                visible = self.visible
                release = touch_client is not None and (not active or not visible or contact_source != source)
                if not release and monitor.closed:
                    return
                if not release and (not active or (not visible and self.supported is True)):
                    self.condition.wait()
                    continue
                touch = self.touches.popleft() if self.touches and not release else None
                remaining = self.next_at - time.monotonic()
                if not release and touch is None and remaining > 0:
                    self.condition.wait(timeout=min(remaining, max(0, monitor.expires - time.monotonic())))
                    continue
                target = self.target
                supported = self.supported is True
                snapshot = self.snapshot
            if release:
                self.release_touch(touch_client, contact_point)
                touch_client = None
                continue
            failure = None
            updated = None
            try:
                if touch is not None:
                    phase, x, y = touch
                    if phase == "down":
                        touch_client = HttpClient(*target)
                        contact_source = source
                    if touch_client is not None:
                        contact_point = x, y
                        touch_client.touch_device_screen(*touch)
                        if phase == "up":
                            touch_client.close()
                            touch_client = None
                else:
                    supported = supported or client.supports_device_screen()
                    if supported and visible:
                        updated = client.device_screen_snapshot(snapshot.etag if snapshot else None)
            except Exception:
                failure = ("Printer screen touch failed. Check the printer connection."
                           if touch is not None else
                           "Printer screen unavailable. Check that Remote Screen is enabled on the printer.")
                if touch_client is not None:
                    self.release_touch(touch_client, contact_point)
                    touch_client = None
            with self.condition:
                if (client is not self.client or view_revision != self.view_revision
                        or not monitor.current(generation)):
                    continue
                now = time.monotonic()
                if failure:
                    self.touches.clear()
                    self.touch_size = None
                    if not self.failed:
                        monitor.emit(generation, {"type": "device_screen", "device_screen": {"error": failure}})
                    self.snapshot = None
                    self.supported = None
                    self.failed = self.announced = True
                    self.next_at = now + 3
                elif not supported:
                    if self.announced:
                        monitor.emit(generation, {"type": "device_screen", "device_screen": None})
                    self.announced = self.failed = False
                    self.next_at = now + 30
                elif touch is None:
                    if not visible:
                        monitor.emit(generation, {"type": "device_screen", "device_screen": {"available": True}})
                        self.announced = True
                    elif updated is not None and (snapshot is None or updated.data != snapshot.data):
                        image = "data:image/png;base64," + base64.b64encode(updated.data).decode()
                        monitor.emit(generation, {"type": "device_screen", "device_screen": {"image": image}})
                        self.announced = True
                    self.snapshot = updated or snapshot
                    self.supported = True
                    self.failed = False
                    self.next_at = now + .1


class Monitor:
    """One worker; short page leases prevent abandoned views from keeping cameras awake."""

    def __init__(self, publish, client_factory=Printer):
        self.publish = publish
        self.client_factory = client_factory
        self.condition = threading.Condition()
        self.target = None
        self.generation = 0
        self.expires = 0
        self.light = None
        self.playing = False
        self.frame_ready = True
        self.stream: StreamPhase | PendingVideo = StreamPhase.SNAPSHOTS
        self.closed = False
        self.client = None
        self.device_screen = None
        self.reset_device_screen = False
        self.thread = threading.Thread(target=self.run, name="U1 camera", daemon=True)
        self.thread.start()

    def _update(self, target, enabled=None, playing=None, invalidate=False, mode=None, switch=False):
        if self.closed:
            return self.generation
        target_changed = (invalidate or target != self.target
                          or bool(target) and time.monotonic() >= self.expires)
        playback_changed = type(playing) is bool and playing != self.playing
        if target_changed or playback_changed or switch:
            if self.client is not None:
                self.close_client(self.client)
            self.generation += 1
            self.frame_ready = True
            self.stream = StreamPhase.DISCOVER_VIDEO if mode == "webrtc" else StreamPhase.SNAPSHOTS
        if target_changed:
            self.light = None
            if self.device_screen and self.device_screen.target:
                self.reset_device_screen |= self.device_screen.announced
                self.device_screen.select(None)
        self.target = target
        if type(playing) is bool:
            self.playing = playing
        if target is None:
            self.playing = False
        self.expires = time.monotonic() + 3.5 if target else 0
        if type(enabled) is bool and target:
            self.light = enabled
        # Announce the generation before the worker can publish a frame for it.
        if target and (target_changed or playback_changed or switch):
            message = {"type": "target", "target": target[0], "generation": self.generation}
            if self.playing:
                message["mode"] = "webrtc" if self.stream is StreamPhase.DISCOVER_VIDEO else "snapshots"
            if switch:
                message["stream_switch"] = True
            if self.reset_device_screen:
                message["device_screen"] = None
                self.reset_device_screen = False
            self.publish(message)
        self.condition.notify_all()
        return self.generation

    def update(self, target, enabled=None, playing=None):
        with self.condition:
            return self._update(target, enabled, playing)

    def session(self, kind, generation):
        with self.condition:
            if self.closed or (generation is not None and
                               (type(generation) is not int or generation != self.generation)):
                return None
            active = self.current(self.generation)
            if (kind == "frame" or kind in STREAM_COMMANDS) and (
                    generation is None or not active or not self.playing):
                return None
            if kind in DEVICE_SCREEN_COMMANDS and (generation is None or not active):
                return None
            if kind == "light" and generation is not None and not active:
                return None
            return SessionToken(self, self.generation, generation, kind, active, self.expires)

    def _matches(self, token):
        return (token.monitor is self and not self.closed and token.generation == self.generation
                and token.active == self.current(self.generation)
                and (not token.active or time.monotonic() < token.expires))

    def invalidate(self, token=None):
        with self.condition:
            if self.closed or token is not None and not self._matches(token):
                return None
            self._update(None, invalidate=True)
            return SessionToken(self, self.generation, None,
                                token.kind if token else "activity", False, 0)

    def apply(self, token, target, enabled=None, playing=None, mode=None, *, device_screen=False):
        with self.condition:
            if not self._matches(token):
                return False
            if token.kind == "frame":
                if target != self.target:
                    self._update(target)
                self.frame_loaded(token.incoming)
            elif not (token.incoming is not None
                      and self.renew(target, token.incoming, enabled, playing)):
                if token.incoming is None and self.target is not None:
                    self._update(None)  # A fresh page needs its own target handshake.
                self._update(target, enabled, playing, mode=mode)
            if device_screen:
                if self.device_screen is None:
                    self.device_screen = DeviceScreenMonitor(self)
                if target != self.device_screen.target:
                    self.device_screen.select(target)
                    self.condition.notify_all()
            return True

    def apply_device_screen_command(self, token, target, data):
        with self.condition:
            screen = self.device_screen
            if (not self._matches(token) or not token.active or token.incoming != self.generation
                    or screen is None or screen.target != target):
                return
            if token.kind == "device_screen_view":
                screen.set_visible(data.get("visible"))
            else:
                screen.queue_touch(data.get("phase"), data.get("x"), data.get("y"))

    def apply_stream_command(self, token, target, value):
        with self.condition:
            if not (token.active and token.incoming == self.generation and self._matches(token)
                    and self.playing and target == self.target):
                return
            stream = self.stream
            match token.kind:
                case "stream_mode":
                    if value in ("webrtc", "snapshots"):
                        self._update(target, mode=value, switch=True)
                case "video_answer":
                    if (isinstance(stream, PendingVideo) and stream.answer is None
                            and isinstance(value, str) and len(value) <= 32_768 and value.startswith("v=0")):
                        self.stream = PendingVideo(stream.offer_id, value)
                        self.condition.notify_all()
                case "video_failed":
                    self._fall_back_to_snapshots()

    def _fall_back_to_snapshots(self, *, video_busy=False):
        if self.stream is not StreamPhase.SNAPSHOTS:
            self.stream = StreamPhase.SNAPSHOTS
            message = {"type": "stream_mode", "mode": "snapshots"}
            if video_busy:
                message["video_busy"] = True
            self.emit(self.generation, message)
            self.condition.notify_all()

    def _advance_video(self, client, generation, stream):
        offer = None
        video_busy = False
        try:
            if stream is StreamPhase.DISCOVER_VIDEO:
                offer = client.video_offer()
                next_stream = PendingVideo(offer["id"]) if offer else StreamPhase.SNAPSHOTS
            elif isinstance(stream, PendingVideo) and stream.answer is not None:
                client.video_answer(stream.offer_id, stream.answer)
                next_stream = StreamPhase.VIDEO
            else:
                return
        except VideoClientLimit:
            next_stream = StreamPhase.SNAPSHOTS
            video_busy = True
        except (OSError, RuntimeError):
            next_stream = StreamPhase.SNAPSHOTS
        with self.condition:
            if not self.current(generation) or self.stream is not stream:
                return
            if next_stream is StreamPhase.SNAPSHOTS:
                self._fall_back_to_snapshots(video_busy=video_busy)
                return
            self.stream = next_stream
            if offer:
                self.emit(generation, {"type": "video_offer", "sdp": offer["sdp"]})

    def renew(self, target, generation, enabled=None, playing=None):
        with self.condition:
            if (not self.current(generation) or target != self.target
                    or type(playing) is bool and playing != self.playing):
                return False
            self.expires = time.monotonic() + 3.5
            if type(enabled) is bool:
                self.light = enabled
            self.condition.notify_all()
            return True

    def frame_loaded(self, generation):
        with self.condition:
            if self.current(generation) and self.playing:
                self.frame_ready = True
                self.expires = time.monotonic() + 3.5
                self.condition.notify_all()

    def current(self, generation):
        with self.condition:
            return (not self.closed and self.target is not None
                    and generation == self.generation and time.monotonic() < self.expires)

    def emit(self, generation, data):
        if self.current(generation):
            self.publish(dict(data, generation=generation))

    def run(self):
        client, generation = None, -1
        keepalive_at = status_at = retry_at = 0
        last_camera_failure = None
        camera_diagnostics = DiagnosticThrottle()
        try:
            while True:
                with self.condition:
                    if self.closed:
                        return
                    now = time.monotonic()
                    target = self.target if now < self.expires else None
                    selected_generation = self.generation
                    playing = self.playing
                    if generation != selected_generation:
                        retry_at = 0
                    if client is not None and (not target or generation != selected_generation):
                        self.close_client(client)
                        client = None
                        retry_at = 0
                    if not target:
                        self.condition.wait(timeout=300)
                        continue
                    if client is None:
                        if now < retry_at:
                            self.condition.wait(timeout=min(self.expires, retry_at) - now)
                            continue
                    else:
                        stream = self.stream
                        snapshots = stream is StreamPhase.SNAPSHOTS
                        camera_due = playing and now >= retry_at and (
                            (now >= keepalive_at or self.frame_ready) if snapshots else
                            stream is StreamPhase.DISCOVER_VIDEO
                            or isinstance(stream, PendingVideo) and stream.answer is not None
                        )
                        if self.light is None and now < status_at and not camera_due:
                            deadlines = [self.expires, status_at]
                            if playing and now < retry_at:
                                deadlines.append(retry_at)
                            elif playing and snapshots:
                                deadlines.append(keepalive_at)
                            self.condition.wait(timeout=min(deadlines) - now)
                            continue
                camera_operation = CameraOperation.SETUP
                try:
                    if client is None:
                        generation = selected_generation
                        client = self.client_factory(*target)
                        with self.condition:
                            self.client = client
                            if self.closed or generation != self.generation:
                                self.close_client(client)
                        keepalive_at = 0
                        status_at = time.monotonic()
                    if not self.current(generation):
                        continue
                    with self.condition:
                        if generation != self.generation:
                            continue
                        light, self.light = self.light, None
                    if light is not None:
                        try:
                            client.set_light(light)
                        except Exception:
                            self.emit(generation, {"light_error": "Could not change light — try again"})
                        status_at = time.monotonic()
                    if not self.current(generation):
                        continue
                    now = time.monotonic()
                    if now >= status_at:
                        # Skip missed ticks before I/O; never replay a backlog of polls.
                        status_at += (int((now - status_at) // 3) + 1) * 3
                        if status_at <= now:
                            status_at += 3
                        try:
                            self.emit(generation, client.status())
                        except Exception as error:
                            self.emit(generation, {"light": None, "stats": None,
                                                   "status_error": status_failure(error)})
                        else:
                            if self.current(generation):
                                client.refresh_metadata()
                    if not self.current(generation):
                        continue
                    if not playing or time.monotonic() < retry_at:
                        continue
                    with self.condition:
                        if generation != self.generation:
                            continue
                        stream = self.stream
                    if stream is not StreamPhase.SNAPSHOTS:
                        self._advance_video(client, generation, stream)
                        continue
                    if time.monotonic() >= keepalive_at:
                        camera_operation = CameraOperation.START
                        client.start_monitor()
                        keepalive_at = time.monotonic() + 60
                    if not self.current(generation):
                        continue
                    with self.condition:
                        fetch_frame = (generation == self.generation
                                       and self.playing and self.frame_ready)
                        if fetch_frame:
                            self.frame_ready = False
                    if fetch_frame:
                        camera_operation = CameraOperation.JPEG
                        self.emit(generation, client.snapshot())
                        last_camera_failure = None
                except Exception as error:
                    message, code = camera_failure(camera_operation, error)
                    failure = (generation, code, message)
                    if failure != last_camera_failure and self.current(generation):
                        if camera_diagnostics.report(f"Camera failure {code}: {message}"):
                            last_camera_failure = failure
                    self.emit(generation, {"camera": message, "camera_code": code, "failed": True})
                    keepalive_at = 0
                    with self.condition:
                        self.frame_ready = True
                    retry_at = time.monotonic() + 3 if self.current(generation) else 0
        finally:
            if client is not None:
                self.close_client(client)

    def close_client(self, client):
        with self.condition:
            if self.client is client:
                self.client = None
                client.close()

    def close(self):
        with self.condition:
            self.closed = True
            if self.client is not None:
                self.close_client(self.client)
            if self.device_screen:
                self.device_screen.select(None)
            self.condition.notify_all()
        self.thread.join(timeout=3)
        if self.device_screen:
            self.device_screen.thread.join(timeout=3)


PAGE = "__CAMERA_HTML__"
ICON = "__CAMERA_SVG__"


class U1Page(orca.pages.PagesPluginCapabilityBase):
    def __init__(self):
        super().__init__()
        self.monitor = None
        self.preset_connection_prompt_open = False
        self.preset_connection_save_failed = False
        self.connection = None
        self.connection_revision = 0
        self.page_activity_seen = False
        self.connection_diagnostic = None
        self.connection_diagnostics = DiagnosticThrottle()
        self.reported_connection_sources = set()
        log_diagnostic("Page capability created")

    def get_name(self):
        return "Snapmaker U1"

    def get_icon(self):
        # Orca's native tab needs a file path, not an HTML favicon or data URL.
        path = Path(__file__).with_suffix(".svg")
        path.write_text(ICON, encoding="utf-8")
        return str(path)

    def get_default_config(self):
        return {"host": "", "allow_preset_connection": None, "device_screen": False}

    def get_ui(self):
        log_diagnostic("Orca requested camera HTML")
        self.page_activity_seen = False
        self.reported_connection_sources.clear()
        self.invalidate_connection()
        return PAGE

    def invalidate_connection(self):
        self.connection = None
        self.connection_revision += 1
        self.connection_diagnostic = None
        if self.monitor:
            self.monitor.invalidate()

    def report_connection_failure(self, message):
        if self.connection_diagnostic != message and self.connection_diagnostics.report(message):
            self.connection_diagnostic = message

    def activity_target(self, monitor, token, check_config=True):
        now = time.monotonic()
        cached = self.connection
        revision = self.connection_revision
        if check_config or cached is None or now >= cached.deadline:
            config = json.loads(self.get_config())
            if revision != self.connection_revision or self.monitor is not monitor:
                return None
            if cached is not None and config != cached.config:
                self.connection = None
                self.connection_revision += 1
                if monitor:
                    token = monitor.invalidate(token)
                    if token is None:
                        return None
                cached = None
            if cached is None or now >= cached.deadline:
                revision = self.connection_revision
                try:
                    target = self.selected_target(config)
                    effective = json.loads(self.get_config())
                    approved = dict(config, allow_preset_connection=True)
                    if effective != config and effective != approved:
                        raise ConnectionSettingsError("Printer connection settings changed. Try again.")
                except Exception as error:
                    if revision != self.connection_revision or self.monitor is not monitor:
                        return None
                    detail = str(error) if isinstance(error, ConnectionSettingsError) else type(error).__name__
                    self.report_connection_failure(f"Printer connection blocked: {detail}")
                    error_type = (UnsupportedPrinter if isinstance(error, UnsupportedPrinter)
                                  else ValueError if isinstance(error, ValueError) else RuntimeError)
                    # Keep public error data, not tracebacks that retain live host handles.
                    cached = Connection(config, None, (error_type, str(error)),
                                        time.monotonic() + 2, revision)
                else:
                    if revision != self.connection_revision or self.monitor is not monitor:
                        return None
                    source = "manual host" if effective.get("host") else "selected preset"
                    if source not in self.reported_connection_sources:
                        log_diagnostic(f"Printer address resolved from {source}")
                        self.reported_connection_sources.add(source)
                    if cached is not None and cached.error:
                        self.connection_diagnostic = None
                    cached = Connection(effective, target, None, time.monotonic() + 2, revision)
                # No config-change event exists; UI callbacks bound stale settings.
                self.connection = cached
        cached = self.connection
        if cached is None or cached.revision != self.connection_revision or self.monitor is not monitor:
            return None
        return cached, token

    def page_command(self, monitor, token, data):
        connection = self.connection
        if connection is None or connection.error:
            return
        config = json.loads(self.get_config())
        if self.monitor is not monitor or self.connection is not connection:
            return
        if config != connection.config:
            if monitor.invalidate(token) is not None and self.connection is connection:
                self.connection = None
                self.connection_revision += 1
            return
        if token.kind in DEVICE_SCREEN_COMMANDS:
            if config.get("device_screen") is True:
                monitor.apply_device_screen_command(token, connection.target, data)
        else:
            value = data.get("sdp") if token.kind == "video_answer" else data.get("mode")
            monitor.apply_stream_command(token, connection.target, value)

    def allow_preset_connection(self, config):
        allowed = config.get("allow_preset_connection")
        if type(allowed) is bool:
            return allowed
        if self.preset_connection_prompt_open or self.preset_connection_save_failed:
            return False
        # Fail closed if the modal dialog lets another page message run.
        self.preset_connection_prompt_open = True
        try:
            choice = orca.host.ui.message(
                "Allow this plugin to read the selected Snapmaker U1 preset's printer address and API key?\n\n"
                "The connection fields are print_host and printhost_apikey. "
                "If Orca's API has no address, it reads only the selected preset's JSON file.\n\n"
                "Your choice applies to all selected U1 presets and is saved in plugin Config "
                "as allow_preset_connection. Choose No to set host manually instead.",
                title="Snapmaker U1: printer connection access", buttons="yes_no", icon="question")
            config = json.loads(self.get_config())
            if config.get("allow_preset_connection") is False:
                return False
            allowed = choice == "yes"
            if not self.save_config(json.dumps(dict(config, allow_preset_connection=allowed))):
                self.preset_connection_save_failed = True
                raise ConnectionSettingsError('Could not save your preset access choice. Set "host" manually or reload the plugin to retry.')
            effective = json.loads(self.get_config()).get("allow_preset_connection")
            if effective is not allowed:
                self.preset_connection_save_failed = True
                raise ConnectionSettingsError('Could not confirm your preset access choice. Check Config or set "host" manually.')
            return allowed
        finally:
            self.preset_connection_prompt_open = False

    def selected_target(self, config=None):
        if config is None:
            config = json.loads(self.get_config())
        # A manual host must never receive another selected printer's credentials.
        if config.get("host"):
            return printer_url(config["host"]), ""
        bundle = orca.host.preset_bundle()
        preset = bundle.current_printer_preset()
        selection = setting(preset.file), setting(preset.name)
        if not is_u1_preset(preset):
            raise UnsupportedPrinter('Cannot determine a Snapmaker U1 address. Select a U1 preset or set "host" in plugin Config.')
        if not self.allow_preset_connection(config):
            raise ConnectionSettingsError('Preset connection access is disabled. Set "host" in plugin Config, '
                                          'or reset "allow_preset_connection" to null to ask again.')
        # The dialog can change settings and selection; refresh config before connection fields.
        effective = json.loads(self.get_config())
        if effective.get("host"):
            return printer_url(effective["host"]), ""
        if effective.get("allow_preset_connection") is not True:
            raise ConnectionSettingsError("Preset connection access is disabled.")
        bundle = orca.host.preset_bundle()
        preset = bundle.current_printer_preset()
        if selection != (setting(preset.file), setting(preset.name)) or not is_u1_preset(preset):
            raise ConnectionSettingsError("Printer selection changed. Try again with the selected preset.")
        address = setting(preset.config_value("print_host")) or setting(bundle.full_config_value("print_host"))
        effective = json.loads(self.get_config())
        if effective.get("host"):
            return printer_url(effective["host"]), ""
        if effective.get("allow_preset_connection") is not True:
            raise ConnectionSettingsError("Preset connection access is disabled.")
        key = setting(preset.config_value("printhost_apikey")) or setting(bundle.full_config_value("printhost_apikey"))
        if not address:
            address, key = saved_connection(preset)
        return printer_url(address), key

    def on_lifecycle_event(self, event, ctx):
        if (event == orca.LifecycleEvent.DeviceSelected
                or event == getattr(orca.LifecycleEvent, "PresetSaved", None)
                or event == orca.LifecycleEvent.PresetSelected and ctx.msg == "printer"):
            self.invalidate_connection()
            # Resolve fresh host handles later, in the page's UI-thread message callback.
            self.post_message({"type": "selection_changed"})

    def on_message(self, data):
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind not in ("activity", "light", "frame", *STREAM_COMMANDS, *DEVICE_SCREEN_COMMANDS):
            return
        generation = data.get("generation")
        monitor = self.monitor
        if monitor is None:
            if generation is not None or kind == "frame" or kind in (*STREAM_COMMANDS, *DEVICE_SCREEN_COMMANDS):
                return
            token = None
        else:
            token = monitor.session(kind, generation)
            if token is None:
                return
        if kind == "activity" and data.get("active") is not True:
            self.invalidate_connection()
            return
        if kind == "activity" and not self.page_activity_seen:
            log_diagnostic("Camera page sent activity")
            self.page_activity_seen = True
        revision = self.connection_revision
        try:
            if kind in (*STREAM_COMMANDS, *DEVICE_SCREEN_COMMANDS):
                self.page_command(monitor, token, data)
                return
            resolved = self.activity_target(monitor, token, check_config=kind != "frame")
            if resolved is None:
                return
            connection, token = resolved
            revision = connection.revision
            if revision != self.connection_revision or self.monitor is not monitor:
                return
            if connection.error:
                error_type, message = connection.error
                if monitor and monitor.invalidate(token) is None:
                    return
                if not issubclass(error_type, ValueError):
                    message = "Cannot read the selected printer. Set host in plugin Config."
                self.post_message({"error": message, "supported": not issubclass(error_type, UnsupportedPrinter)})
                return
            if monitor is None:
                self.monitor = monitor = Monitor(self.post_message)
                token = monitor.session(kind, generation)
            if revision != self.connection_revision or self.monitor is not monitor:
                return
            enabled = data.get("enabled") if kind == "light" else None
            playing = data.get("playing") if kind == "activity" else None
            mode = data.get("mode") if playing is True else None
            if kind == "activity" and connection.config.get("device_screen") is True:
                monitor.apply(token, connection.target, enabled, playing, mode, device_screen=True)
            else:
                monitor.apply(token, connection.target, enabled, playing, mode)
        except Exception as error:
            if revision != self.connection_revision or self.monitor is not monitor:
                return
            if monitor and monitor.invalidate(token) is None:
                return
            self.report_connection_failure(f"Camera page callback failed: {type(error).__name__}")
            message = str(error) if isinstance(error, ValueError) else "Cannot read the selected printer. Set host in plugin Config."
            self.post_message({"error": message, "supported": not isinstance(error, UnsupportedPrinter)})

    def on_unload(self):
        self.connection = None
        self.connection_revision += 1
        if self.monitor:
            self.monitor.close()
            self.monitor = None


@orca.plugin
class U1Plugin(orca.base):
    def register_capabilities(self):
        orca.request_permissions(threading=True)
        orca.register_capability(U1Page)
