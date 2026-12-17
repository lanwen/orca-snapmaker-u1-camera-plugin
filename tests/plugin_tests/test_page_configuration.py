import json
import pytest
import threading
import types
from pathlib import Path
from unittest.mock import Mock, patch

from .support import orca, plugin


class TestTarget:

    @pytest.mark.parametrize('choice', [
        pytest.param('yes', id='yes'),
        pytest.param('no', id='no'),
        pytest.param('cancel', id='cancel'),
    ])
    def test_preset_connection_reads_require_consent_and_remember_the_decision(self, make_page, choice):
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local",
                               "printhost_apikey": "secret"}, {})
        orca.host.ui.message.return_value = choice
        with patch.object(plugin, "saved_connection") as read_file:
            for _ in range(2):
                if choice == "yes":
                    assert page.selected_target() == ('http://printer.local', 'secret')
                else:
                    with pytest.raises(ValueError, match='access is disabled'):
                        page.selected_target()
            read_file.assert_not_called()
        orca.host.ui.message.assert_called_once()
        page.save_config.assert_called_once_with(json.dumps({
            "allow_preset_connection": choice == "yes",
        }))
        if choice != "yes":
            preset = orca.host.preset_bundle().current_printer_preset()
            assert 'print_host' not in [call.args[0] for call in preset.config_value.call_args_list]
            assert 'printhost_apikey' not in [call.args[0] for call in preset.config_value.call_args_list]

    def test_saved_denial_skips_prompt_and_file_read(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1"}, {"allow_preset_connection": False})
        with patch.object(plugin, "saved_connection") as read_file:
            with pytest.raises(ValueError, match='access is disabled'):
                page.selected_target()
            read_file.assert_not_called()
        orca.host.ui.message.assert_not_called()

    def test_cleared_saved_approval_does_not_fall_back_to_cached_yes(self, make_page):
        config = {}
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local"}, config)
        orca.host.ui.message.return_value = "yes"
        assert page.selected_target() == ('http://printer.local', '')
        config.clear()
        orca.host.ui.message.return_value = "no"
        with pytest.raises(ValueError, match='access is disabled'):
            page.selected_target()
        assert orca.host.ui.message.call_count == 2

    def test_one_approval_covers_future_u1_preset_selections(self, make_page):
        values = {"printer_model": "Snapmaker U1", "print_host": "first.local", "printhost_apikey": "first-key"}
        page = make_page(values, {}, file="/profiles/first.json")
        orca.host.ui.message.return_value = "yes"
        assert page.selected_target() == ('http://first.local', 'first-key')
        preset = orca.host.preset_bundle().current_printer_preset()
        preset.file = "/profiles/second.json"
        values.update(print_host="second.local", printhost_apikey="second-key")
        page.on_lifecycle_event(orca.LifecycleEvent.PresetSelected, types.SimpleNamespace(msg="printer"))
        assert page.selected_target() == ('http://second.local', 'second-key')
        orca.host.ui.message.assert_called_once()

    def test_revocation_blocks_connection_reads_after_selection(self, make_page):
        config = {}
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local",
                               "printhost_apikey": "key"}, config)
        orca.host.ui.message.return_value = "yes"
        page.selected_target()
        config["allow_preset_connection"] = False
        preset = orca.host.preset_bundle().current_printer_preset()
        preset.config_value.reset_mock()
        page.monitor = Mock(condition=threading.Condition(), target=None, generation=0)
        page.on_lifecycle_event(orca.LifecycleEvent.PresetSelected, types.SimpleNamespace(msg="printer"))
        with patch.object(plugin, "saved_connection") as read_file:
            page.on_message({"type": "activity", "active": True, "playing": True})
            read_file.assert_not_called()
        page.monitor.invalidate.assert_called_with(page.monitor.session.return_value)
        assert 'print_host' not in [call.args[0] for call in preset.config_value.call_args_list]
        assert 'printhost_apikey' not in [call.args[0] for call in preset.config_value.call_args_list]

    def test_existing_global_approval_does_not_prompt_again(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local"},
                              {"allow_preset_connection": True})
        assert page.selected_target() == ('http://printer.local', '')
        orca.host.ui.message.assert_not_called()

    def test_failed_permission_save_does_not_allow_connection_reads(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local"}, {})
        page.save_config.side_effect = None
        page.save_config.return_value = False
        orca.host.ui.message.return_value = "yes"
        with pytest.raises(ValueError, match='(?:save|confirm).*access choice'):
            page.selected_target()
        preset = orca.host.preset_bundle().current_printer_preset()
        assert 'print_host' not in [call.args[0] for call in preset.config_value.call_args_list]

    def test_saved_approval_must_be_visible_in_effective_config(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local"}, {})
        # A preset override can hide a successful global save from get_config().
        page.get_config = lambda: "{}"
        orca.host.ui.message.return_value = "yes"
        with pytest.raises(ValueError, match='(?:save|confirm).*access choice'):
            page.selected_target()
        with pytest.raises(ValueError, match='access is disabled'):
            page.selected_target()
        orca.host.ui.message.assert_called_once()
        preset = orca.host.preset_bundle().current_printer_preset()
        assert 'print_host' not in [call.args[0] for call in preset.config_value.call_args_list]

    def test_selection_change_during_consent_cannot_mix_connections(self, make_page):
        values = {"printer_model": "Snapmaker U1", "print_host": "first.local"}
        page = make_page(values, {}, file="/profiles/first.json")
        preset = orca.host.preset_bundle().current_printer_preset()

        def confirm(*args, **kwargs):
            preset.file = "/profiles/second.json"
            values.update(print_host="second.local", printhost_apikey="unapproved-key")
            return "yes"

        orca.host.ui.message.side_effect = confirm
        with pytest.raises(ValueError, match='selection changed'):
            page.selected_target()
        assert 'print_host' not in [call.args[0] for call in preset.config_value.call_args_list]
        assert 'printhost_apikey' not in [call.args[0] for call in preset.config_value.call_args_list]

    def test_disabling_access_during_consent_cannot_be_overwritten_by_yes(self, make_page):
        config = {}
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local"}, config)

        def confirm(*args, **kwargs):
            config["allow_preset_connection"] = False
            return "yes"

        orca.host.ui.message.side_effect = confirm
        with pytest.raises(ValueError, match='access is disabled'):
            page.selected_target()
        page.save_config.assert_not_called()
        preset = orca.host.preset_bundle().current_printer_preset()
        assert 'print_host' not in [call.args[0] for call in preset.config_value.call_args_list]

    def test_pending_consent_blocks_reentrant_page_messages(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local"}, {})

        def confirm(*args, **kwargs):
            with pytest.raises(ValueError, match='access is disabled'):
                page.selected_target()
            return "yes"

        orca.host.ui.message.side_effect = confirm
        assert page.selected_target() == ('http://printer.local', '')
        orca.host.ui.message.assert_called_once()

    def test_consent_covers_the_selected_file_fallback(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1"}, {})
        orca.host.ui.message.return_value = "yes"
        with patch.object(plugin, "saved_connection", return_value=("printer.local", "key")) as read_file:
            assert page.selected_target() == ('http://printer.local', 'key')
            read_file.assert_called_once()
        orca.host.ui.message.assert_called_once()

    def test_selected_preset_and_manual_host_credential_isolation(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1", "print_host": "printer.local",
                               "printhost_apikey": "secret"})
        assert page.selected_target() == ('http://printer.local', 'secret')
        page.get_config = lambda: '{"host":"http://other.local"}'
        assert page.selected_target() == ('http://other.local', '')

    def test_saved_selected_preset_supplies_address_and_its_own_key(self, tmp_path, make_page):
        directory = str(tmp_path)
        path = Path(directory) / "selected.json"
        path.write_text(json.dumps({"print_host": "saved-printer.local:7125", "printhost_apikey": "saved-key"}))
        page = make_page({"printer_model": "Snapmaker U1", "printhost_apikey": "unrelated-key"}, file=str(path))
        assert page.selected_target() == ('http://saved-printer.local:7125', 'saved-key')

    def test_manual_host_works_with_other_presets_without_reading_their_credentials(self, make_page):
        page = make_page({"printer_model": "Bambu Lab A1", "printhost_apikey": "unrelated-key"},
                              {"host": "u1.local"})
        assert page.selected_target() == ('http://u1.local', '')
        with patch.object(orca.host, "preset_bundle", side_effect=RuntimeError("No preset available")):
            assert page.selected_target() == ('http://u1.local', '')
        page.monitor = Mock(condition=threading.Condition(), target=None, generation=0)
        page.on_message({"type": "activity", "active": True, "playing": True})
        page.monitor.apply.assert_called_once_with(page.monitor.session.return_value, ("http://u1.local", ""), None, True, None)
        page.get_config = lambda: '{"host":"file:///tmp/invalid"}'
        with pytest.raises(ValueError):
            page.selected_target()

    def test_other_printer_without_manual_host_reports_address_warning(self, make_page):
        page = make_page({"printer_model": "Bambu Lab A1", "print_host": "other-printer.local"})
        page.monitor = Mock(condition=threading.Condition(), target=None, generation=0)
        for message in [{"type": "activity", "active": True, "playing": True},
                        {"type": "light", "enabled": True}]:
            page.on_message(message)
            page.monitor.invalidate.assert_called_with(page.monitor.session.return_value)
            assert not page.post_message.call_args.args[0]['supported']
            assert page.post_message.call_args.args[0]['error'], 'An unavailable target includes an explanation'

    def test_u1_without_address_reports_configuration_warning(self, make_page):
        page = make_page({"printer_model": "Snapmaker U1"})
        page.monitor = Mock(condition=threading.Condition(), target=None, generation=0)
        page.on_message({"type": "activity", "active": True, "playing": True})
        page.monitor.invalidate.assert_called_once_with(page.monitor.session.return_value)
        assert page.post_message.call_args.args[0]['supported']
        assert page.post_message.call_args.args[0]['error'], 'An unavailable target includes an explanation'

    def test_inherited_u1_model_and_similar_names(self):
        preset = Mock()
        preset.name = "Quiet printer"
        preset.config_value.side_effect = {"inherits": "Snapmaker U1 (0.4 nozzle)"}.get
        assert plugin.is_u1_preset(preset)
        preset.config_value.side_effect = {"printer_model": "Snapmaker U10"}.get
        assert not plugin.is_u1_preset(preset)
        preset.name = "Snapmaker U1 copy"
        preset.config_value.side_effect = {"printer_model": "Other printer"}.get
        assert not plugin.is_u1_preset(preset)

    def test_printer_selection_stops_monitor_and_refreshes_page(self):
        page = plugin.U1Page()
        page.monitor = Mock(condition=threading.Condition(), target=None, generation=0)
        page.post_message = Mock()
        page.on_lifecycle_event(orca.LifecycleEvent.PresetSelected, types.SimpleNamespace(msg="printer"))
        page.monitor.invalidate.assert_called_once_with(preserve_job=False)
        page.post_message.assert_called_once_with({"type": "selection_changed"})
        page.monitor.reset_mock()
        page.on_lifecycle_event(orca.LifecycleEvent.PresetSelected, types.SimpleNamespace(msg="filament"))
        page.monitor.invalidate.assert_not_called()
