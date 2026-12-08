import pytest

from .support import estimate_status, plugin


class TestPrintEstimates:
    @pytest.mark.parametrize('layer,phase', [
        pytest.param(0, 'preparing', id='preparing-layer-zero'),
        pytest.param(None, 'unknown', id='missing-layer'),
        pytest.param(0.5, 'unknown', id='fractional-layer'),
        pytest.param(True, 'unknown', id='boolean-layer'),
        pytest.param(-1, 'unknown', id='negative-layer'),
        pytest.param(101, 'unknown', id='above-total-layer'),
    ])
    def test_orca_time_plan_uses_confirmed_progress_and_model_phase(self, layer, phase):
        metadata = {"slicer": "OrcaSlicer", "estimated_time": 2081}
        result = plugin.print_metrics(estimate_status(), metadata)
        assert result['remaining'] == pytest.approx(1331.84, abs=0.5 * 10 ** (-7), rel=0)
        assert result['planned_total'] == 2081
        assert result['phase'] == 'printing'
        status = estimate_status()
        status["print_stats"]["info"]["current_layer"] = layer
        result = plugin.print_metrics(status, metadata)
        assert result['phase'] == phase
        assert result['remaining'] is None
        assert result['planned_total'] == 2081

    @pytest.mark.parametrize("section,field,value",
        [("display_status", "progress", value) for value in (None, True, -1, 1.1, float("nan"), float("inf"), .365)] +
        [("virtual_sdcard", "progress", value) for value in (None, .36, True, -1, 2)] +
        [("gcode_move", "speed_factor", value) for value in (None, True, .5, 2)],
        ids=["display-missing", "display-boolean", "display-negative", "display-excessive", "display-nan", "display-infinite", "display-fractional-m73",
             "bytes-missing", "bytes-equals-display", "bytes-boolean", "bytes-negative", "bytes-excessive",
             "speed-missing", "speed-boolean", "speed-slow", "speed-fast"])
    def test_estimation_rejects_ambiguous_or_invalid_sources(self, section, field, value):
        status = estimate_status()
        status[section][field] = value
        metadata = {"slicer": "OrcaSlicer", "estimated_time": 2081}
        assert plugin.print_metrics(status, metadata)["remaining"] is None

    @pytest.mark.parametrize('invalid', [
        pytest.param(None, id='missing'),
        pytest.param([], id='wrong-shape'),
        pytest.param({'estimated_time': 2081}, id='missing-slicer'),
        pytest.param({'slicer': 'SnapmakerOrca', 'estimated_time': 2081}, id='unsupported-slicer'),
    ])
    def test_estimation_requires_matching_slicer_metadata(self, invalid):
        assert plugin.print_metrics(estimate_status(), invalid)["remaining"] is None

    @pytest.mark.parametrize('value', [
        pytest.param(None, id='missing'),
        pytest.param(True, id='boolean'),
        pytest.param(0, id='zero'),
        pytest.param(-1, id='negative'),
        pytest.param('2081', id='string'),
        pytest.param(float('nan'), id='nan'),
        pytest.param(float('inf'), id='infinite'),
    ])
    def test_estimation_rejects_invalid_planned_times(self, value):
        metadata = {"slicer": "OrcaSlicer", "estimated_time": value}
        result = plugin.print_metrics(estimate_status(), metadata)
        assert result["remaining"] is None
        assert result["planned_total"] is None

    @pytest.mark.parametrize('display,byte_progress', [
        pytest.param(0.360000001, 0.3, id='rounded-m73'),
        pytest.param(0.36, 0.3600005, id='byte-progress-fallback'),
    ])
    def test_estimation_uses_tolerant_m73_detection(self, display, byte_progress):
        status = estimate_status()
        status["display_status"]["progress"] = display
        status["virtual_sdcard"]["progress"] = byte_progress
        metadata = {"slicer": "OrcaSlicer", "estimated_time": 2081}
        remaining = plugin.print_metrics(status, metadata)["remaining"]
        assert (remaining is not None) == (byte_progress == .3)

    def test_pause_resume_finishing_and_terminal_estimates(self):
        status = estimate_status()
        metadata = {"slicer": "OrcaSlicer", "estimated_time": 2081}
        for state in ("paused", "cancelled", "error", "standby"):
            status["print_stats"]["state"] = state
            assert plugin.print_metrics(status, metadata)['remaining'] is None
        status["print_stats"]["state"] = "printing"
        assert plugin.print_metrics(status, metadata)['remaining'] == pytest.approx(1331.84, abs=0.5 * 10 ** (-7), rel=0)
        status["display_status"]["progress"] = .30966
        assert plugin.print_metrics(status, metadata)['remaining'] is None
        status["display_status"]["progress"] = 1
        result = plugin.print_metrics(status, metadata)
        assert result['phase'] == 'finishing'
        assert result['remaining'] is None
        status["print_stats"]["state"] = "complete"
        result = plugin.print_metrics(status, metadata)
        assert (result['remaining'], result['progress']) == (0, 1)

    def test_print_metrics_missing_or_invalid_values_remain_unknown(self):
        result = plugin.print_metrics({"display_status": {"progress": float("nan")},
                                       "virtual_sdcard": {"progress": .25},
                                       "toolhead": {"extruder": "unknown"},
                                       "print_stats": {"total_duration": -1}})
        assert result['progress'] == 0.25
        assert result['elapsed'] is None
        assert result['tool'] is None
        assert result['hotend'] == {}
