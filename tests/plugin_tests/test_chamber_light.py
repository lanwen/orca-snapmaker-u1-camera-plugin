import pytest

from .support import Endpoint, eventually, plugin


class TestLightCommand:
    def test_light_only_sends_fixed_led_command(self, http_endpoint):
        printer = plugin.Printer(http_endpoint)
        printer.set_light(True)
        assert Endpoint.requests[-1][0] == '/printer/gcode/script'
        assert Endpoint.payloads[-1] == {'script': 'SET_LED LED=cavity_led WHITE=1 SYNC=0'}
        printer.set_light(False)
        assert Endpoint.payloads[-1] == {'script': 'SET_LED LED=cavity_led WHITE=0 SYNC=0'}
        request_count = len(Endpoint.requests)
        with pytest.raises(ValueError):
            printer.set_light("M112")
        assert len(Endpoint.requests) == request_count


class TestLightReadback:
    def test_light_works_without_camera_playback(self, worker):
        worker.monitor.update(("printer", ""), True, playing=False)
        eventually(lambda: any("light" in m for m in worker.messages))
        client = worker.clients[0]
        client.set_light.assert_called_once_with(True)
        client.start_monitor.assert_not_called()
        client.snapshot.assert_not_called()

    def test_light_failure_does_not_interrupt_camera_or_expose_exception_details(self, worker):
        generation = worker.monitor.update(("printer", ""), playing=True)
        eventually(lambda: any("image" in m for m in worker.messages))
        client = worker.clients[0]
        client.set_light.side_effect = OSError("http://printer?token=secret")
        worker.monitor.update(("printer", ""), True, playing=True)
        eventually(lambda: any("light_error" in m for m in worker.messages))
        worker.monitor.frame_loaded(generation)
        eventually(lambda: client.snapshot.call_count == 2)
        assert not any((m.get('failed') for m in worker.messages))
        assert 'secret' not in str(worker.messages)
        assert not client.close.called
