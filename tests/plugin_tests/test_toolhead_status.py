import pytest
from unittest.mock import Mock, patch

from .support import estimate_status, plugin


class TestToolheadStatus:
    def test_print_metrics_follow_active_physical_tool(self):
        status = {"print_stats": {"state": "printing", "total_duration": 4200,
                                  "print_duration": 3600,
                                  "info": {"current_layer": 100, "total_layer": 200}},
                  "display_status": {"progress": .5}, "toolhead": {"extruder": "extruder2"},
                  "print_task_config": {"filament_type": ["PLA", "PLA", "PETG", "ABS"],
                                        "filament_color_rgba": ["FFFFFFFF", "FFFFFFFF", "12AB34FF"]},
                  "extruder2": {"temperature": 235, "target": 240},
                  "heater_bed": {"temperature": 70, "target": 75}}
        result = plugin.print_metrics(status)
        assert (result['tool'], result['material'], result['color']) == (2, 'PETG', '#12AB34')
        assert (result['elapsed'], result['remaining']) == (4200, None)
        assert result['hotend']['temperature'] == 235
        assert result['current_layer'] == 100
        status["display_status"]["progress"] = 0
        assert plugin.print_metrics(status)['remaining'] is None
        status["print_stats"]["state"] = "complete"
        assert plugin.print_metrics(status)['progress'] == 1
        assert plugin.print_metrics(status)['remaining'] == 0

    def test_four_toolheads_use_physical_status_and_live_nozzle_sizes(self):
        status = {"toolhead": {"extruder": "extruder1"},
                  "extruder": {"state": "PARKED", "temperature": 25, "target": 0, "nozzle_diameter": .4},
                  "extruder1": {"state": "ACTIVATE", "temperature": 180, "target": 240, "nozzle_diameter": .6},
                  "extruder2": {"state": "UNKNOWN", "nozzle_diameter": float("nan")},
                  "print_task_config": {"filament_type": ["PLA", "PETG", "NONE"],
                                        "filament_color_rgba": ["FFFFFFFF", "123456FF", "invalid"],
                                        "filament_exist": [True, False, True], "extruder_map_table": [1]}}
        result = plugin.print_metrics(status, {"slicer": "OrcaSlicer", "filament_name": "PETG profile", "layer_height": .2})
        assert [tool['state'] for tool in result['tools']] == ['parked', 'connected', 'unknown', 'unavailable']
        assert result['tools'][1]['nozzle_diameter'] == 0.6
        assert result['tools'][1]['heater'] == {'temperature': 180, 'target': 240}
        assert result['tools'][1]['color'] is None
        assert result['color'] is None
        assert result['tools'][0]['color'] == '#FFFFFF'
        assert result['tools'][2]['color'] is None
        assert not result['tools'][1]['filament_present']
        assert result['tools'][1]['material_profile'] == 'PETG profile'
        assert result['tools'][2]['material'] is None
        assert result['tools'][2]['nozzle_diameter'] is None
        assert result['layer_height'] == 0.2
        status["extruder1"]["activating_move"] = True
        status["print_task_config"]["filament_exist"][1] = True
        reloaded = plugin.print_metrics(status)
        assert reloaded['tools'][1]['state'] == 'changing'
        assert reloaded['color'] == '#123456'
        empty = plugin.print_metrics({})
        assert len(empty['tools']) == 4
        assert all((tool['state'] == 'unavailable' for tool in empty['tools']))
        assert plugin.print_metrics({}, {'layer_height': -1})['layer_height'] is None

    def test_feeder_status_distinguishes_preloaded_filament_from_loaded_filament(self):
        printer = plugin.Printer("http://printer.local")
        status = {"toolhead": {"extruder": "extruder2"},
                  "extruder": {"state": "PARKED"},
                  "extruder2": {"state": "ACTIVATE"},
                  "print_task_config": {"filament_exist": [True, True, True],
                                        "filament_type": ["NONE", "PLA", "PLA"],
                                        "filament_color_rgba": ["FFFFFFFF", "FFFFFFFF", "E0E0E0FF"]},
                  "filament_feed left": {"extruder0": {"module_exist": True, "filament_detected": True,
                                                       "channel_state": "preload_finish",
                                                       "channel_action_state": "load_finish"},
                                         "extruder1": {"module_exist": True, "filament_detected": True,
                                                       "channel_state": "load_finish"}},
                  "filament_feed right": {"extruder2": {"module_exist": True, "filament_detected": True,
                                                        "channel_state": "load_finish"}}}
        printer.http.query_objects = Mock(return_value=status)

        stats = printer.status()['stats']
        first, second, third, _ = stats['tools']
        assert stats['tool'] == 2
        assert first['filament_present'] is True
        assert first['filament_stage'] == 'preloaded'
        assert first['color'] is None
        assert second['filament_stage'] == third['filament_stage'] == 'loaded'
        assert second['color'] == '#' + status['print_task_config']['filament_color_rgba'][1][:6]
        assert {'filament_feed left', 'filament_feed right'} <= {
            query.name for query in printer.http.query_objects.call_args.args}

    def test_filament_details_follow_physical_tool_and_sliced_mapping(self):
        status = {"toolhead": {"extruder": "extruder2"},
                  "print_task_config": {"filament_type": ["PLA", "PLA", "PETG"],
                                        "filament_vendor": ["Snapmaker", "Generic", " Polymaker "],
                                        "filament_sub_type": ["SnapSpeed", "Basic", " HF "],
                                        "extruder_map_table": [2, 0]}}
        metadata = {"slicer": "OrcaSlicer", "filament_name": 'PETG profile";"PLA profile',
                    "filament_used_mm": [100, 200]}
        result = plugin.print_metrics(status, metadata)
        assert (result['material_vendor'], result['material_subtype'], result['material_profile']) == ('Polymaker', 'HF', 'PETG profile')
        status["toolhead"]["extruder"] = "extruder"
        assert plugin.print_metrics(status, metadata)['material_profile'] == 'PLA profile'
        status["print_task_config"]["extruder_map_table"] = [0, 2]
        assert plugin.print_metrics(status, metadata)['material_profile'] == 'PETG profile'
        status["toolhead"]["extruder"] = "unknown"
        result = plugin.print_metrics(status, metadata)
        for key in ("material", "material_vendor", "material_subtype", "material_profile"):
            assert result[key] is None

    @pytest.mark.parametrize("raw,used,expected", [
        pytest.param('PLA profile;PETG profile', [100, 200], None, id="ambiguous-profiles"),
        pytest.param('PLA profile;PLA profile', [100, 200], 'PLA profile', id="same-profile"),
        pytest.param('PLA profile;Unused profile', [100, 0], 'PLA profile', id="unused-profile"),
        pytest.param('PLA profile;Unused profile', [100, 200, 300], None, id="inconsistent-usage"),
        pytest.param('Custom; PLA', [100], 'Custom; PLA', id="semicolon-in-name"),
        pytest.param('Custom; PLA";"PETG profile', [100, 200], None, id="ambiguous-semicolon"),
        pytest.param('"PLA profile";"PLA profile"', [100, 200], 'PLA profile', id="quoted-profiles"),
        pytest.param('NONE', [100], None, id="none-marker"),
        pytest.param('', [100], None, id="empty"),
    ])
    def test_sliced_profiles_handle_quotes_and_hide_ambiguous_or_missing_details(self, raw, used, expected):
        status = {"toolhead": {"extruder": "extruder"},
                  "print_task_config": {"filament_type": ["PLA"], "filament_vendor": ["NONE"],
                                        "filament_sub_type": [42], "extruder_map_table": [0, 0]}}
        metadata = {"slicer": "SnapmakerOrca", "filament_name": raw, "filament_used_mm": used}
        result = plugin.print_metrics(status, metadata)
        assert result["material_profile"] == expected
        assert result["material_vendor"] is None
        assert result["material_subtype"] is None

    @pytest.mark.parametrize('mapping', [
        pytest.param(None, id='missing'),
        pytest.param([], id='empty'),
        pytest.param([True], id='boolean'),
        pytest.param(['0'], id='string'),
        pytest.param([1], id='wrong-tool'),
    ])
    def test_sliced_profiles_require_valid_tool_mapping(self, mapping):
        status = {"toolhead": {"extruder": "extruder"},
                  "print_task_config": {"filament_type": ["PLA"], "filament_vendor": ["NONE"],
                                        "filament_sub_type": [42], "extruder_map_table": mapping}}
        metadata = {"slicer": "OrcaSlicer", "filament_name": "PLA profile", "filament_used_mm": [100]}
        assert plugin.print_metrics(status, metadata)["material_profile"] is None

    def test_filament_profile_metadata_does_not_require_a_time_estimate(self):
        printer = plugin.Printer("http://printer.local")
        status = estimate_status()
        status.update({"toolhead": {"extruder": "extruder"},
                       "print_task_config": {"extruder_map_table": [0]}})
        printer.http.query_objects = Mock(return_value=status)
        printer.http.file_metadata = Mock(return_value={"slicer": "OrcaSlicer", "filament_name": "PLA profile"})
        assert printer.status()['stats']['material_profile'] is None
        printer.refresh_metadata()
        result = printer.status()["stats"]
        assert result['material_profile'] == 'PLA profile'
        assert result['planned_total'] is None
        fields = next(query.fields for query in printer.http.query_objects.call_args.args
                      if query.name == "print_task_config")
        assert {'filament_vendor', 'filament_sub_type', 'extruder_map_table'}.issubset(fields)
        printer.http.file_metadata.return_value["size"] = 2000
        status["virtual_sdcard"]["file_size"] = 1000
        printer.job.metadata_retry_at = 0
        printer.status()
        printer.refresh_metadata()
        assert printer.status()['stats']['material_profile'] is None

    def test_sliced_profiles_survive_missing_updates_only_within_the_same_print(self):
        printer = plugin.Printer("http://printer.local")
        status = estimate_status()
        status.update({"toolhead": {"extruder": "extruder"},
                       "print_task_config": {"extruder_map_table": [0, 1]}})
        first, second = "PLA profile", "PETG profile"
        planned_total = 2081
        printer.http.query_objects = Mock(return_value=status)
        printer.http.file_metadata = Mock(return_value={
            "slicer": "OrcaSlicer", "estimated_time": planned_total,
            "filament_name": f'"{first}";"{second}"', "filament_used_mm": [100, 200],
        })
        with patch.object(plugin.time, "monotonic", return_value=100) as clock:
            assert printer.status()["stats"]["material_profile"] is None
            printer.refresh_metadata()
            assert printer.status()["stats"]["material_profile"] == first

            mapping = status["print_task_config"].pop("extruder_map_table")
            status["toolhead"]["extruder"] = "extruder1"
            status["print_stats"]["state"] = "paused"
            assert printer.status()["stats"]["material_profile"] == second

            status["print_task_config"]["extruder_map_table"] = mapping
            clock.return_value = 130
            printer.http.file_metadata.side_effect = TimeoutError
            result = printer.status()["stats"]
            assert result["material_profile"] == second
            assert result["planned_total"] == planned_total
            printer.refresh_metadata()
            result = printer.status()["stats"]
            assert result["material_profile"] == second
            assert result["planned_total"] is None

            status["print_task_config"]["extruder_map_table"] = [1, 0]
            assert printer.status()["stats"]["material_profile"] == first

            status["print_stats"]["total_duration"] = 1
            status["print_stats"]["state"] = "printing"
            assert printer.status()["stats"]["material_profile"] is None
