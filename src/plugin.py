"""Plugin source. Run mise run build to produce the installable file."""

from collections import namedtuple
import json
from pathlib import Path
import re
import time

import orca

from camera_monitor import DEVICE_SCREEN_COMMANDS, STREAM_COMMANDS, DiagnosticThrottle, Monitor, log_diagnostic
from http_client import ConnectionSettingsError, printer_url


class UnsupportedPrinter(ConnectionSettingsError):
    """The selected Prepare preset is not a Snapmaker U1."""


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


Connection = namedtuple("Connection", "config target error deadline revision")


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
        return {"host": "", "allow_preset_connection": None}

    def get_ui(self):
        log_diagnostic("Orca requested camera HTML")
        self.page_activity_seen = False
        self.reported_connection_sources.clear()
        self.invalidate_connection(preserve_job=True)
        return PAGE

    def invalidate_connection(self, *, preserve_job=False):
        self.connection = None
        self.connection_revision += 1
        self.connection_diagnostic = None
        if self.monitor:
            self.monitor.invalidate(preserve_job=preserve_job)

    def report_connection_failure(self, message):
        if self.connection_diagnostic != message and self.connection_diagnostics.report(message):
            self.connection_diagnostic = message

    def activity_target(self, monitor, token, check_config=True):
        now = time.monotonic()
        cached = self.connection
        revision = self.connection_revision
        if check_config or cached is None or now >= cached.deadline:
            config = json.loads(self.get_config())
            if (revision != self.connection_revision or self.monitor is not monitor
                    or self.connection is not cached):
                return None
            if cached is not None and config != cached.config:
                if monitor:
                    token = monitor.invalidate(token)
                    if (token is None or revision != self.connection_revision or self.monitor is not monitor
                            or self.connection is not cached):
                        return None
                self.connection = cached = None
                self.connection_revision += 1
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
        config = connection.config if token.kind == "device_screen_frame" else json.loads(self.get_config())
        if self.monitor is not monitor or self.connection is not connection:
            return
        if config != connection.config:
            if (monitor.invalidate(token) is not None and self.monitor is monitor
                    and self.connection is connection):
                self.connection = None
                self.connection_revision += 1
                self.post_message({"type": "selection_changed"})
            return
        if token.kind in DEVICE_SCREEN_COMMANDS:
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
        generation = data.get("screen_generation" if kind in DEVICE_SCREEN_COMMANDS else "generation")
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
            self.invalidate_connection(preserve_job=True)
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
            if kind == "activity" and "screen_generation" in data:
                monitor.apply(token, connection.target, enabled, playing, mode,
                              screen_generation=data.get("screen_generation"), screen_view=data.get("screen_view"),
                              screen_visible=data.get("screen_visible"), screen_frame=data.get("screen_frame"))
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
