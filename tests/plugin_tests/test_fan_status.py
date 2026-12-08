import pytest

from .support import plugin


class TestFanStatus:
    @pytest.mark.parametrize("tool,head,part_fan", [
        pytest.param(0, "extruder", "fan", id="tool-0"),
        pytest.param(1, "extruder1", "fan_generic e1_fan", id="tool-1"),
        pytest.param(2, "extruder2", "fan_generic e2_fan", id="tool-2"),
        pytest.param(3, "extruder3", "fan_generic e3_fan", id="tool-3"),
    ])
    def test_part_and_hotend_fans_follow_connected_tool(self, tool, head, part_fan):
        status = {
            "toolhead": {"extruder": head},
            head: {"state": "ACTIVATE"},
            part_fan: {"speed": .5, "rpm": 8100},
            f"heater_fan e{tool}_nozzle_fan": {"speed": .75, "rpm": 16761},
        }

        result = plugin.print_metrics(status)

        assert result["part_fan"] == status[part_fan]
        assert result["hotend_fan"] == status[f"heater_fan e{tool}_nozzle_fan"]
        status[head]["state"] = "PARKED"
        assert plugin.print_metrics(status)["part_fan"] == {"speed": None, "rpm": None}

    @pytest.mark.parametrize("speed,rpm,expected", [
        pytest.param(.7, 3200, {"speed": .7, "rpm": 3200}, id="running"),
        pytest.param(0, 0, {"speed": 0, "rpm": 0}, id="stopped"),
        pytest.param(None, None, {"speed": None, "rpm": None}, id="missing"),
        pytest.param(True, False, {"speed": None, "rpm": None}, id="booleans"),
        pytest.param(-1, -1, {"speed": None, "rpm": None}, id="negative"),
        pytest.param(1.1, float("nan"), {"speed": None, "rpm": None}, id="out-of-range"),
    ])
    def test_aux_fan_reports_only_valid_readings(self, speed, rpm, expected):
        status = {"fan_generic cavity_fan": {"speed": speed, "rpm": rpm}}

        assert plugin.print_metrics(status)["aux_fan"] == expected

    @pytest.mark.parametrize("power,exhaust,circulation", [
        pytest.param(True, {"speed": .6, "rpm": None}, {"speed": 0, "rpm": 0}, id="connected"),
        pytest.param(False, {"speed": None, "rpm": None}, {"speed": None, "rpm": None}, id="disconnected"),
        pytest.param(None, {"speed": None, "rpm": None}, {"speed": None, "rpm": None}, id="unknown"),
        pytest.param(1, {"speed": None, "rpm": None}, {"speed": None, "rpm": None}, id="invalid"),
    ])
    def test_cover_fans_require_detected_power(self, power, exhaust, circulation):
        status = {"purifier": {"power_detected": power, "exhaust_fan": {"speed": .6},
                               "inner_fan": {"speed": 0}, "inner_fan_rpm": 0}}

        result = plugin.print_metrics(status)

        assert result["exhaust_fan"] == exhaust
        assert result["circulation_fan"] == circulation
        assert result["hotend_fan"] == {"speed": None, "rpm": None}

    def test_psu_fan_reports_only_its_current_reading(self):
        reading = {"speed": .6, "rpm": None}

        assert plugin.print_metrics({"heater_fan power_fan": reading})["psu_fan"] == reading
        assert plugin.print_metrics({})["psu_fan"] == {"speed": None, "rpm": None}
