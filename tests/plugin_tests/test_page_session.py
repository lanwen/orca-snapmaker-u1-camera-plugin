import json
import pytest
import threading
import types
from pathlib import Path
from unittest.mock import Mock, patch

from .support import orca, plugin


@pytest.mark.parametrize("kind", ["device_screen_touch", "stream_mode"])
def test_page_command_recovers_when_config_changes_before_activity(http_endpoint, kind):
    page = plugin.U1Page()
    config = dict(page.get_default_config(), host=http_endpoint)
    page.get_config = lambda: json.dumps(config)
    activity = {"type": "activity", "active": True, "playing": True}
    messages = []

    def post_message(message):
        if message.get("type") in ("selection_changed", "target"):
            messages.append(message)
        if message.get("type") == "selection_changed":
            page.on_message(activity)

    page.post_message = post_message
    try:
        page.on_message(activity)
        selection, = messages
        if kind == "device_screen_touch":
            command = {"screen_generation": selection["screen_generation"], "phase": "down", "x": .5, "y": .5}
        else:
            command = {"generation": selection["generation"], "mode": "webrtc"}

        config["allow_preset_connection"] = False
        page.on_message(dict(command, type=kind))
        page.on_message(dict(command, type=kind))

        assert [message["type"] for message in messages] == ["target", "selection_changed", "target"]
        recovered = messages[-1]
        assert recovered["target"] == selection["target"]
        assert recovered["generation"] > selection["generation"]
        assert recovered["screen_generation"] > selection["screen_generation"]
        assert recovered["mode"] == selection["mode"]
    finally:
        page.on_unload()


def test_stale_activity_during_config_change_does_not_keep_old_screen_session(http_endpoint):
    page = plugin.U1Page()
    config = dict(page.get_default_config(), host=http_endpoint)
    activity = {"type": "activity", "active": True, "playing": False}
    targets = []
    change_settings = False

    def read_config():
        nonlocal change_settings
        if change_settings:
            change_settings = False
            page.on_message(dict(activity, generation=targets[-1]["generation"], playing=True))
            config["allow_preset_connection"] = False
        return json.dumps(config)

    def post_message(message):
        if message.get("type") == "target":
            targets.append(message)

    page.get_config = read_config
    page.post_message = post_message
    try:
        page.on_message(activity)
        initial, = targets
        assert initial["screen_generation"] is not None
        change_settings = True
        page.on_message(dict(activity, generation=initial["generation"]))
        _, playing = targets
        assert playing["generation"] > initial["generation"]
        assert playing["screen_generation"] == initial["screen_generation"]

        page.on_message(dict(activity, generation=playing["generation"], playing=True))
        assert len(targets) == 3
        assert targets[-1]["generation"] > playing["generation"]
        assert targets[-1]["screen_generation"] > playing["screen_generation"]
    finally:
        page.on_unload()


class TestHeartbeat:
    def test_unchanged_activity_resolves_only_at_the_fixed_refresh_deadline(self, heartbeat_page):
        state = heartbeat_page
        for second in range(11):
            state.now = 100 + second
            state.activity()
        assert state.resolve.call_count == 6
        assert state.saved.call_count == 6
        assert len(state.targets) == 1
        assert state.monitor.generation == state.targets[0]["generation"]
        assert state.monitor.expires == 113.5

    def test_selected_json_is_read_only_at_the_fixed_refresh_deadline(self, heartbeat_page, tmp_path):
        state = heartbeat_page
        selected = tmp_path / "selected.json"
        selected.write_text(json.dumps({"print_host": "saved.local", "printhost_apikey": "saved-key"}))
        preset = orca.host.preset_bundle().current_printer_preset()
        preset.file = str(selected)
        state.saved.side_effect = state.saved_function
        reads = []
        open_file = Path.open
        def read(path, *args, **kwargs):
            if path == selected:
                reads.append(state.now)
            return open_file(path, *args, **kwargs)
        with patch.object(Path, "open", read):
            for second in range(11):
                state.now = 100 + second
                state.activity()
        assert reads == [100, 102, 104, 106, 108, 110]
        assert state.monitor.target == ("http://saved.local", "saved-key")
        assert len(state.targets) == 1

    def test_absent_target_uses_a_bounded_negative_resolution(self, heartbeat_page):
        state = heartbeat_page
        state.saved.return_value = ("", "")
        for second in range(11):
            state.now = 100 + second
            state.activity()
        assert state.resolve.call_count == 6
        assert state.saved.call_count == 6
        assert not state.targets
        assert state.monitor.target is None
        state.config["host"] = "manual.local"
        state.activity()
        assert state.monitor.target == ("http://manual.local", "")

    def test_manual_config_change_during_consent_stops_old_session_before_prompt(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.config.clear()
        preset = orca.host.preset_bundle().current_printer_preset()
        preset.config_value.reset_mock()
        def confirm(*args, **kwargs):
            assert state.monitor.target is None
            state.config["host"] = "manual.local"
            return "yes"
        orca.host.ui.message.side_effect = confirm
        state.activity()
        assert state.monitor.target is None
        assert not any(call.args[0] in ("print_host", "printhost_apikey")
                       for call in preset.config_value.call_args_list)
        state.activity()
        assert state.monitor.target == ("http://manual.local", "")

    def test_config_change_invalidates_before_resolution_and_keeps_manual_host_keyless(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        previous = state.monitor.generation
        state.config["host"] = "manual.local"
        state.activity()
        assert state.monitor.target == ("http://manual.local", "")
        assert state.monitor.generation > previous
        assert len(state.targets) == 2
        assert state.saved.call_count == 1
        state.saved.assert_called_once()

    @pytest.mark.parametrize("field,value", [
        pytest.param("print_host", "changed.local", id="address"),
        pytest.param("printhost_apikey", "changed-key", id="key"),
    ])
    def test_api_connection_changes_refresh_by_the_bounded_fallback(self, heartbeat_page, field, value):
        state = heartbeat_page
        state.values.update(print_host="printer.local", printhost_apikey="initial-key")
        state.activity()
        previous = state.monitor.generation
        state.values[field] = value
        state.now += 1
        state.activity()
        assert state.monitor.generation == previous
        state.now += 1
        state.activity()
        assert state.monitor.target == ("http://changed.local" if field == "print_host" else "http://printer.local",
                                        value if field == "printhost_apikey" else "initial-key")
        assert state.monitor.generation > previous
        assert len(state.targets) == 2

    def test_saved_connection_changes_refresh_without_a_selection_event(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.saved.return_value = ("changed.local", "changed-key")
        state.now += 2
        state.activity()
        assert state.monitor.target == ("http://changed.local", "changed-key")
        assert len(state.targets) == 2

    @pytest.mark.parametrize("allowed", [False, None])
    def test_permission_revocation_blocks_reads_and_old_frame_renewals(self, heartbeat_page, allowed):
        state = heartbeat_page
        state.activity(playing=True)
        generation = state.monitor.generation
        state.config["allow_preset_connection"] = allowed
        state.activity()
        assert state.monitor.target is None
        calls = state.saved.call_count
        expires = state.monitor.expires
        state.page.on_message({"type": "frame", "generation": generation})
        assert state.monitor.expires == expires
        assert state.saved.call_count == calls == 1
        assert state.page.post_message.call_args.args[0]["error"]

    def test_restored_permission_recovers_with_a_fresh_page_handshake(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        old_generation = state.monitor.generation
        state.config["allow_preset_connection"] = False
        state.activity()
        assert state.monitor.target is None
        state.config["allow_preset_connection"] = True
        state.page.on_message({"type": "activity", "active": True, "playing": False})
        assert state.monitor.target == ("http://printer.local", "initial-key")
        assert state.monitor.generation > old_generation
        expires = state.monitor.expires
        state.page.on_message({"type": "activity", "active": True, "playing": True,
                               "generation": old_generation})
        assert state.monitor.expires == expires
        assert not state.monitor.playing

    def test_frames_refresh_permissions_even_without_activity_ticks(self, heartbeat_page):
        state = heartbeat_page
        state.activity(playing=True)
        generation = state.monitor.generation
        state.config["allow_preset_connection"] = False
        state.now += 2.01
        state.page.on_message({"type": "frame", "generation": generation})
        assert state.monitor.target is None
        assert state.saved.call_count == 1

    def test_expired_frame_cannot_reactivate_a_session(self, heartbeat_page):
        state = heartbeat_page
        state.activity(playing=True)
        generation = state.monitor.generation
        state.now += 3.5
        expires = state.monitor.expires
        state.page.on_message({"type": "frame", "generation": generation})
        assert state.monitor.expires == expires
        assert not state.monitor.current(generation)
        state.activity()
        assert state.monitor.current(state.monitor.generation)
        assert state.monitor.generation > generation
        assert len(state.targets) == 2

    def test_stale_activity_and_light_cannot_renew_or_command_a_new_generation(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        generation = state.monitor.generation
        state.page.on_lifecycle_event(orca.LifecycleEvent.DeviceSelected, types.SimpleNamespace())
        expires = state.monitor.expires
        for message in [{"type": "activity", "active": True, "playing": True},
                        {"type": "activity", "active": False},
                        {"type": "light", "enabled": True}]:
            state.page.on_message(dict(message, generation=generation))
        assert state.monitor.target is None
        assert state.monitor.expires == expires
        assert state.monitor.light is None
        assert state.resolve.call_count == 1

    @pytest.mark.parametrize("event", ["DeviceSelected", "PresetSelected", "PresetSaved"])
    def test_supported_events_invalidate_and_resolve_on_the_next_ui_callback(self, heartbeat_page, event):
        state = heartbeat_page
        state.activity()
        state.saved.return_value = ("selected.local", "selected-key")
        state.page.on_lifecycle_event(getattr(orca.LifecycleEvent, event), types.SimpleNamespace(msg="printer"))
        assert state.monitor.target is None
        state.page.on_message({"type": "activity", "active": True, "playing": False})
        assert state.monitor.target == ("http://selected.local", "selected-key")
        assert state.saved.call_count == 2

    def test_hide_show_reload_and_playback_transitions_reannounce_before_work(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        first = state.monitor.generation
        state.activity(playing=True)
        assert state.monitor.generation > first
        assert len(state.targets) == 2
        state.page.on_message({"type": "activity", "active": False, "generation": state.monitor.generation})
        assert state.monitor.target is None
        state.page.on_message({"type": "activity", "active": True, "playing": False})
        assert len(state.targets) == 3
        state.page.get_ui()
        assert state.monitor.target is None
        state.page.on_message({"type": "activity", "active": True, "playing": False})
        assert len(state.targets) == 4
        state.page.on_unload()
        assert state.page.monitor is None

    def test_light_command_uses_validated_session_without_resolution_or_announcement(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.page.on_message({"type": "light", "enabled": True, "generation": state.monitor.generation})
        assert state.monitor.light is True
        assert state.resolve.call_count == 1
        assert len(state.targets) == 1

    def test_unchanged_direct_update_does_not_repeat_the_target_announcement(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.monitor.update(state.monitor.target, playing=False)
        assert len(state.targets) == 1

    def test_stream_switch_restarts_playback_and_rejects_old_page_messages(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.activity(playing=True)
        generation = state.monitor.generation
        switch = {"type": "stream_mode"}
        state.page.on_message(dict(switch, generation=generation, mode="webrtc"))
        assert state.targets[-1]["stream_switch"] is True
        assert state.targets[-1]["mode"] == "webrtc"
        assert state.monitor.generation > generation
        state.page.on_message(dict(switch, generation=generation, mode="snapshots"))
        assert state.targets[-1]["mode"] == "webrtc"
        state.page.on_message(dict(switch, generation=state.monitor.generation, mode="snapshots"))
        assert state.targets[-1]["mode"] == "snapshots"

    @pytest.mark.parametrize("kind", ["activity", "light"])
    def test_selection_at_atomic_application_boundary_cannot_restore_or_command_the_old_target(self, heartbeat_page, kind):
        state = heartbeat_page
        state.activity()
        generation = state.monitor.generation
        apply = state.monitor.apply
        def apply_after_selection(*args):
            state.page.on_lifecycle_event(orca.LifecycleEvent.DeviceSelected, types.SimpleNamespace())
            return apply(*args)
        state.monitor.apply = apply_after_selection
        state.page.on_message({"type": kind, "generation": generation, "active": True,
                               "playing": False, "enabled": True})
        assert state.monitor.target is None
        assert state.monitor.light is None
        assert len(state.targets) == 1

    def test_selection_at_initial_application_boundary_cannot_restore_the_old_target(self, heartbeat_page):
        state = heartbeat_page
        activity_target = state.page.activity_target
        def resolve(*args, **kwargs):
            result = activity_target(*args, **kwargs)
            state.page.on_lifecycle_event(orca.LifecycleEvent.DeviceSelected, types.SimpleNamespace())
            return result
        state.page.activity_target = resolve
        state.activity()
        assert state.monitor.target is None
        assert not state.targets

    def test_revocation_during_address_lookup_prevents_key_reads(self, heartbeat_page):
        state = heartbeat_page
        preset = orca.host.preset_bundle().current_printer_preset()
        def value(name):
            if name == "print_host":
                state.config["allow_preset_connection"] = False
                return "printer.local"
            return state.values.get(name)
        preset.config_value.side_effect = value
        state.activity()
        assert state.monitor.target is None
        assert "printhost_apikey" not in [call.args[0] for call in preset.config_value.call_args_list]
        assert not state.targets

    def test_config_change_during_resolution_is_not_cached_against_the_old_target(self, heartbeat_page):
        state = heartbeat_page
        def resolve(*args):
            state.config["host"] = "manual.local"
            return ("http://obsolete.local", "obsolete-key")
        state.resolve.side_effect = resolve
        state.activity()
        assert state.monitor.target is None
        assert not state.targets
        assert state.page.post_message.call_args.args[0]["error"]

    def test_selection_event_during_resolution_cannot_restart_the_old_target(self, heartbeat_page):
        state = heartbeat_page
        def resolve(*args):
            state.page.on_lifecycle_event(orca.LifecycleEvent.DeviceSelected, types.SimpleNamespace())
            return ("http://obsolete.local", "obsolete-key")
        state.resolve.side_effect = resolve
        state.activity()
        assert state.monitor.target is None
        assert not state.targets


    @pytest.mark.parametrize("kind", ["activity", "frame", "light"])
    def test_lease_expiring_during_discovery_cannot_be_applied(self, heartbeat_page, kind):
        state = heartbeat_page
        state.activity(playing=True)
        generation, expires = state.monitor.generation, state.monitor.expires
        state.now += 2
        def resolve(config):
            target = plugin.U1Page.selected_target(state.page, config)
            state.now = expires
            return target
        state.resolve.side_effect = resolve
        state.page.on_message({"type": kind, "generation": generation, "active": True,
                               "playing": False, "enabled": True})
        assert state.monitor.expires == expires
        assert state.monitor.generation == generation
        assert state.monitor.light is None
        assert not state.monitor.current(generation)
        assert len(state.targets) == 1

    def test_expired_light_is_rejected_before_host_discovery(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.now = state.monitor.expires
        config = Mock(wraps=state.page.get_config)
        state.page.get_config = config
        state.page.on_message({"type": "light", "generation": state.monitor.generation, "enabled": True})
        config.assert_not_called()
        assert state.resolve.call_count == 1
        assert state.monitor.light is None

    @pytest.mark.parametrize("initial", [False, True])
    @pytest.mark.parametrize("failure", [False, True])
    def test_discovery_or_its_error_cannot_modify_a_replacement_worker(self, heartbeat_page, initial, failure):
        state = heartbeat_page
        if initial:
            state.page.monitor = None
        else:
            state.activity()
            state.now += 2
        messages = []
        replacement = plugin.Monitor(messages.append)
        replacement.update(("http://replacement.local", ""), playing=False)
        expires = replacement.expires
        def resolve(config):
            state.page.on_unload()
            state.page.monitor = replacement
            if failure:
                raise ValueError("Obsolete lookup failure")
            return ("http://obsolete.local", "obsolete-key")
        state.resolve.side_effect = resolve
        state.page.post_message.reset_mock()
        try:
            state.page.on_message({"type": "activity", "active": True, "playing": True})
            assert state.page.monitor is replacement
            assert replacement.target == ("http://replacement.local", "")
            assert replacement.expires == expires
            assert replacement.current(replacement.generation)
            assert len(messages) == 1
            state.page.post_message.assert_not_called()
        finally:
            replacement.close()

    def test_unload_during_discovery_does_not_create_a_new_worker(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        state.now += 2
        def resolve(config):
            state.page.on_unload()
            return ("http://obsolete.local", "obsolete-key")
        state.resolve.side_effect = resolve
        state.activity()
        assert state.page.monitor is None
        assert state.monitor.closed
        assert len(state.targets) == 1

    def test_initial_absence_creates_only_its_own_validated_worker(self, heartbeat_page):
        state = heartbeat_page
        state.page.monitor = None
        state.page.on_message({"type": "activity", "active": True, "playing": False})
        monitor = state.page.monitor
        try:
            assert monitor is not state.monitor
            assert monitor.target == ("http://printer.local", "initial-key")
            assert monitor.current(monitor.generation)
            assert state.resolve.call_count == 1
            assert state.page.post_message.call_args.args[0]["type"] == "target"
        finally:
            monitor.close()

    def test_pending_empty_worker_token_is_invalidated_without_a_target(self, heartbeat_page):
        monitor = heartbeat_page.monitor
        token = monitor.session("activity", None)
        monitor.invalidate()
        assert not monitor.apply(token, ("http://obsolete.local", ""), playing=True)
        assert monitor.target is None
        assert not heartbeat_page.targets

    def test_token_cannot_outlive_its_captured_lease_even_after_another_renewal(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        token = state.monitor.session("light", state.monitor.generation)
        state.now += 2
        assert state.monitor.renew(state.monitor.target, state.monitor.generation)
        renewed = state.monitor.expires
        state.now += 2
        assert state.monitor.current(state.monitor.generation)
        assert not state.monitor.apply(token, state.monitor.target, enabled=True)
        assert state.monitor.light is None
        assert state.monitor.expires == renewed

    def test_equal_generation_does_not_make_a_token_belong_to_another_worker(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        token = state.monitor.session("light", state.monitor.generation)
        replacement = plugin.Monitor(lambda data: None)
        try:
            replacement.update(state.monitor.target)
            assert replacement.generation == state.monitor.generation
            assert not replacement.apply(token, replacement.target, enabled=True)
            assert replacement.light is None
        finally:
            replacement.close()

    def test_host_discovery_does_not_hold_the_worker_lock(self, heartbeat_page):
        state = heartbeat_page
        entered = threading.Event()
        def resolve(config):
            def acquire():
                with state.monitor.condition:
                    entered.set()
            thread = threading.Thread(target=acquire)
            thread.start()
            try:
                assert entered.wait(1), "Host discovery must not hold the worker lock"
            finally:
                thread.join(1)
            assert not thread.is_alive()
            return plugin.U1Page.selected_target(state.page, config)
        state.resolve.side_effect = resolve
        state.activity()
        assert state.monitor.target == ("http://printer.local", "initial-key")

    def test_reentrant_config_read_cannot_reuse_the_previous_connection(self, heartbeat_page):
        state = heartbeat_page
        state.activity()
        config = state.page.get_config
        def read():
            state.page.on_lifecycle_event(orca.LifecycleEvent.DeviceSelected, types.SimpleNamespace())
            return config()
        state.page.get_config = read
        state.activity()
        assert state.monitor.target is None
        assert state.resolve.call_count == 1
        assert len(state.targets) == 1


@pytest.fixture
def heartbeat_page(make_page, monkeypatch):
    state = types.SimpleNamespace(now=100.0, values={"printer_model": "Snapmaker U1"},
                                  config={"allow_preset_connection": True}, targets=[])
    monkeypatch.setattr(plugin, "time", types.SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(plugin, "threading", types.SimpleNamespace(
        Condition=threading.Condition, Lock=threading.Lock, Thread=lambda **kwargs: Mock()))
    state.page = make_page(state.values, state.config, file="/profiles/selected.json")
    state.monitor = plugin.Monitor(state.targets.append)
    state.page.monitor = state.monitor
    state.saved_function = plugin.saved_connection
    state.saved = Mock(return_value=("printer.local", "initial-key"))
    monkeypatch.setattr(plugin, "saved_connection", state.saved)
    state.resolve = Mock(wraps=state.page.selected_target)
    monkeypatch.setattr(state.page, "selected_target", state.resolve)
    def activity(playing=False):
        state.page.on_message({"type": "activity", "active": True, "playing": playing,
                               "generation": state.monitor.generation} if state.monitor.target else
                              {"type": "activity", "active": True, "playing": playing})
    state.activity = activity
    yield state
    state.monitor.close()
