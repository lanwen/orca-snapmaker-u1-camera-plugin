
from .support import plugin


class TestFanStatus:
    def test_fans_follow_connected_tool_and_reject_missing_or_invalid_readings(self):
        status = {"fan_generic cavity_fan": {"speed": .7, "rpm": 3200}}
        for tool, name in enumerate(("fan", "fan_generic e1_fan", "fan_generic e2_fan", "fan_generic e3_fan")):
            head = "extruder" + (str(tool) if tool else "")
            status.update(toolhead={"extruder": head})
            status[head] = {"state": "ACTIVATE"}
            status[name] = {"speed": .5, "rpm": 8100}
            status["heater_fan e%d_nozzle_fan" % tool] = {"speed": .75, "rpm": 16761}
            result = plugin.print_metrics(status)
            assert result['aux_fan'] == {'speed': 0.7, 'rpm': 3200}
            assert result['part_fan'] == {'speed': 0.5, 'rpm': 8100}
            assert result['hotend_fan'] == {'speed': 0.75, 'rpm': 16761}
            status[head]["state"] = "PARKED"
        assert plugin.print_metrics(status)['part_fan'] == {'speed': None, 'rpm': None}
        for speed, rpm in ((None, None), (True, False), (-1, -1), (1.1, float("nan"))):
            status["fan_generic cavity_fan"] = {"speed": speed, "rpm": rpm}
            assert plugin.print_metrics(status)['aux_fan'] == {'speed': None, 'rpm': None}
        status["fan_generic cavity_fan"] = {"speed": 0, "rpm": 0}
        assert plugin.print_metrics(status)['aux_fan'] == {'speed': 0, 'rpm': 0}

    def test_additional_fans_require_current_valid_status_and_connected_cover(self):
        status = {"heater_fan power_fan": {"speed": .6, "rpm": None},
                  "purifier": {"power_detected": True, "exhaust_fan": {"speed": .6},
                               "inner_fan": {"speed": 0}, "inner_fan_rpm": 0}}
        result = plugin.print_metrics(status)
        assert result['psu_fan'] == {'speed': 0.6, 'rpm': None}
        assert result['exhaust_fan'] == {'speed': 0.6, 'rpm': None}
        assert result['circulation_fan'] == {'speed': 0, 'rpm': 0}
        assert result['hotend_fan'] == {'speed': None, 'rpm': None}
        for power in (False, None, 1):
            status["purifier"]["power_detected"] = power
            result = plugin.print_metrics(status)
            for name in ("exhaust_fan", "circulation_fan"):
                assert result[name] == {'speed': None, 'rpm': None}
        assert plugin.print_metrics({})['psu_fan'] == {'speed': None, 'rpm': None}
