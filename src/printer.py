"""Printer operations and translation of live readings for the camera page."""

import base64
from collections import deque
import csv
from dataclasses import dataclass, replace
import hashlib
import math
import re
import time

from http_client import HttpClient, LightCommand, ObjectQuery


RECONNECT_ELAPSED_TOLERANCE = 10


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


@dataclass(frozen=True)
class PrintRun:
    state: str | None
    filename: str | None
    elapsed: int | float | None
    file_position: int | float | None
    file_size: int | float | None
    observed_at: float

    @property
    def active(self):
        return self.state in ("printing", "paused")

    def matches_metadata(self, metadata):
        size = nonnegative(metadata.get("size"))
        return size is None or self.file_size is None or size == self.file_size

    def follows(self, previous, *, reconnected):
        if self.filename != previous.filename or self.active and not previous.active:
            return False
        if self.file_size is not None and previous.file_size is not None and self.file_size != previous.file_size:
            return False
        if (self.file_position is not None and previous.file_position is not None
                and self.file_position < previous.file_position):
            return False
        if self.elapsed is None or previous.elapsed is None:
            return not reconnected
        elapsed_change = self.elapsed - previous.elapsed
        return elapsed_change >= 0 and (
            not reconnected
            or abs(elapsed_change - (self.observed_at - previous.observed_at)) <= RECONNECT_ELAPSED_TOLERANCE
        )


class PrintJob:
    def __init__(self):
        self.id = 0
        self.previous_run = None
        self.metadata = None
        self.metadata_retry_at = 0
        self.slice_metadata = {}
        self.slice_mapping = None

    def observe(self, status, *, reconnected):
        stats = status.get("print_stats") or {}
        sd = status.get("virtual_sdcard") or {}
        run = PrintRun(stats.get("state"), stats.get("filename"), nonnegative(stats.get("total_duration")),
                       nonnegative(sd.get("file_position")), nonnegative(sd.get("file_size")), time.monotonic())
        previous = self.previous_run
        new_run = previous is None or not run.follows(previous, reconnected=reconnected)
        if not new_run and run.file_size is None:
            run = replace(run, file_size=previous.file_size)
        self.previous_run = run
        if new_run:
            self.id += 1
        if new_run or not run.active:
            self.metadata, self.metadata_retry_at = None, 0
            self.slice_metadata, self.slice_mapping = {}, None
        if run.active:
            if self.metadata is not None and not run.matches_metadata(self.metadata):
                self.metadata, self.metadata_retry_at = None, 0
            if not run.matches_metadata(self.slice_metadata):
                self.slice_metadata, self.metadata_retry_at = {}, 0
            mapping = (status.get("print_task_config") or {}).get("extruder_map_table")
            if isinstance(mapping, list) and mapping:
                self.slice_mapping = mapping

    def refresh_metadata(self, http):
        run = self.previous_run
        now = time.monotonic()
        if (run is None or not run.active or not isinstance(run.filename, str) or not run.filename
                or now < self.metadata_retry_at):
            return
        try:
            metadata = http.file_metadata(run.filename)
        except Exception:
            metadata = None
        if http.closed or self.previous_run is not run:
            return
        self.metadata_retry_at = now + 30
        self.metadata = None
        if isinstance(metadata, dict):
            if run.matches_metadata(metadata):
                self.metadata = metadata
                if metadata.get("filament_name"):
                    self.slice_metadata = metadata
            else:
                self.slice_metadata = {}


class Printer:
    def __init__(self, address, api_key=""):
        self.http = HttpClient(address, api_key)
        self.last_hash = None
        self.frame_times = deque(maxlen=30)
        self.job = PrintJob()
        self.first_status = True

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
        self.job.observe(status, reconnected=self.first_status)
        self.first_status = False
        led = status.get("led cavity_led", {}).get("color_data")
        metrics = print_metrics(status, self.job.metadata,
                                slice_source=(self.job.slice_metadata, self.job.slice_mapping))
        metrics["job_id"] = self.job.id
        return {"light": bool(led[0][3]) if led else None, "stats": metrics}

    def refresh_metadata(self):
        """Fetch after publishing live status; use the cache on the next live query."""
        self.job.refresh_metadata(self.http)

    def set_light(self, enabled):
        self.http.set_light(LightCommand(enabled))

    def close(self):
        self.http.close()
