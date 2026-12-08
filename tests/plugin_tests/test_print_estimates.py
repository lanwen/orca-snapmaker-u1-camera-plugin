import pytest

from .support import estimate_status, plugin


@pytest.fixture
def slicer_plan():
    return {"slicer": "OrcaSlicer", "estimated_time": 2081}


class TestPrintEstimates:
    def test_confirmed_printing_progress_uses_the_slicer_plan(self, slicer_plan):
        result = plugin.print_metrics(estimate_status(), slicer_plan)

        assert result["remaining"] == pytest.approx(1331.84, abs=0.5 * 10 ** (-7), rel=0)
        assert result["planned_total"] == slicer_plan["estimated_time"]
        assert result["phase"] == "printing"

    @pytest.mark.parametrize('layer,phase', [
        pytest.param(0, 'preparing', id='preparing-layer-zero'),
        pytest.param(None, 'unknown', id='missing-layer'),
        pytest.param(0.5, 'unknown', id='fractional-layer'),
        pytest.param(True, 'unknown', id='boolean-layer'),
        pytest.param(-1, 'unknown', id='negative-layer'),
        pytest.param(101, 'unknown', id='above-total-layer'),
    ])
    def test_layer_reading_controls_the_phase_and_remaining_time(self, slicer_plan, layer, phase):
        status = estimate_status()
        status["print_stats"]["info"]["current_layer"] = layer

        result = plugin.print_metrics(status, slicer_plan)

        assert result['phase'] == phase
        assert result['remaining'] is None
        assert result['planned_total'] == slicer_plan["estimated_time"]

    @pytest.mark.parametrize("section,field,value", [
        pytest.param("display_status", "progress", None, id="display-missing"),
        pytest.param("display_status", "progress", True, id="display-boolean"),
        pytest.param("display_status", "progress", -1, id="display-negative"),
        pytest.param("display_status", "progress", 1.1, id="display-excessive"),
        pytest.param("display_status", "progress", float("nan"), id="display-nan"),
        pytest.param("display_status", "progress", float("inf"), id="display-infinite"),
        pytest.param("display_status", "progress", .365, id="display-fractional-m73"),
        pytest.param("virtual_sdcard", "progress", None, id="bytes-missing"),
        pytest.param("virtual_sdcard", "progress", .36, id="bytes-equals-display"),
        pytest.param("virtual_sdcard", "progress", True, id="bytes-boolean"),
        pytest.param("virtual_sdcard", "progress", -1, id="bytes-negative"),
        pytest.param("virtual_sdcard", "progress", 2, id="bytes-excessive"),
        pytest.param("gcode_move", "speed_factor", None, id="speed-missing"),
        pytest.param("gcode_move", "speed_factor", True, id="speed-boolean"),
        pytest.param("gcode_move", "speed_factor", .5, id="speed-slow"),
        pytest.param("gcode_move", "speed_factor", 2, id="speed-fast"),
    ])
    def test_estimation_rejects_ambiguous_or_invalid_sources(self, slicer_plan, section, field, value):
        status = estimate_status()
        status[section][field] = value

        assert plugin.print_metrics(status, slicer_plan)["remaining"] is None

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
    def test_estimation_rejects_invalid_planned_times(self, slicer_plan, value):
        slicer_plan["estimated_time"] = value
        result = plugin.print_metrics(estimate_status(), slicer_plan)
        assert result["remaining"] is None
        assert result["planned_total"] is None

    @pytest.mark.parametrize('display,byte_progress,has_estimate', [
        pytest.param(0.360000001, 0.3, True, id='rounded-m73'),
        pytest.param(0.36, 0.3600005, False, id='byte-progress-fallback'),
    ])
    def test_estimation_uses_tolerant_m73_detection(self, slicer_plan, display, byte_progress, has_estimate):
        status = estimate_status()
        status["display_status"]["progress"] = display
        status["virtual_sdcard"]["progress"] = byte_progress
        remaining = plugin.print_metrics(status, slicer_plan)["remaining"]
        assert (remaining is not None) is has_estimate

    @pytest.mark.parametrize("state", ["paused", "cancelled", "error", "standby"])
    def test_inactive_job_states_have_no_remaining_time(self, slicer_plan, state):
        status = estimate_status()
        status["print_stats"]["state"] = state

        assert plugin.print_metrics(status, slicer_plan)["remaining"] is None

    def test_pause_resume_finishing_and_terminal_estimates(self, slicer_plan):
        status = estimate_status()
        status["print_stats"]["state"] = "paused"
        assert plugin.print_metrics(status, slicer_plan)['remaining'] is None
        status["print_stats"]["state"] = "printing"
        assert plugin.print_metrics(status, slicer_plan)['remaining'] == pytest.approx(1331.84, abs=0.5 * 10 ** (-7), rel=0)
        status["display_status"]["progress"] = .30966
        assert plugin.print_metrics(status, slicer_plan)['remaining'] is None
        status["display_status"]["progress"] = 1
        result = plugin.print_metrics(status, slicer_plan)
        assert result['phase'] == 'finishing'
        assert result['remaining'] is None
        status["print_stats"]["state"] = "complete"
        result = plugin.print_metrics(status, slicer_plan)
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
