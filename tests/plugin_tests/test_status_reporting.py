import json
import pytest
import socket
import threading
from unittest.mock import Mock, patch

from .support import Endpoint, eventually, plugin, send_activity


class TestPrinterStatus:
    def status_message(self, printer, http_endpoint):
        messages, arrived = [], threading.Event()

        def publish(message):
            if "stats" in message:
                messages.append(message)
                arrived.set()

        monitor = plugin.Monitor(publish, lambda *target: printer)
        try:
            send_activity(monitor, (http_endpoint, "secret"), playing=False)
            assert arrived.wait(1)
            return messages[0]
        finally:
            monitor.close()

    @pytest.mark.parametrize('code,body,category', [
        pytest.param(401, b'private-response-secret', 'access_denied', id='unauthorized'),
        pytest.param(403, b'private-response-secret', 'access_denied', id='forbidden'),
        pytest.param(500, b'private-response-secret', 'unreachable', id='server-error'),
        pytest.param(200, b'{"secret":', 'invalid_response', id='truncated-json'),
        pytest.param(200, b'\xffsecret', 'invalid_response', id='invalid-encoding'),
        pytest.param(200, b'[]', 'invalid_response', id='json-array'),
        pytest.param(200, b'{}', 'invalid_response', id='missing-result'),
        pytest.param(200, b'{"result":[]}', 'invalid_response', id='invalid-result'),
        pytest.param(200, b'{"result":{"status":[]}}', 'invalid_response', id='invalid-status'),
        pytest.param(200, b'{"result":{"status":{"print_stats":"secret"}}}', 'invalid_response', id='invalid-print-stats'),
        pytest.param(200, b'{"result":{"status":{"print_stats":{"info":["secret"]}}}}', 'invalid_response', id='invalid-layer-info'),
        pytest.param(200, b'x' * 512001, 'invalid_response', id='oversized-response'),
    ])
    def test_status_response_failures_use_safe_categories(self, http_endpoint, code, body, category):
        with patch.object(Endpoint, 'status_code', code), patch.object(Endpoint, 'status_body', body):
            message = self.status_message(plugin.Printer(http_endpoint, "secret"), http_endpoint)
            assert message.get('status_error') == category
            assert message['stats'] is None
            assert message['light'] is None
            assert 'secret' not in str(message)
            assert http_endpoint not in str(message)

    def test_status_deadline_uses_timeout_category(self, http_endpoint):
        local, peer = socket.socketpair()
        printer = plugin.Printer("http://printer")

        original_connect = plugin.NetworkOperation.connect

        def connect(operation, host, port, secure):
            if host != "printer":
                return original_connect(operation, host, port, secure)
            return operation.track(local)

        try:
            with patch.object(plugin.NetworkOperation, "connect", connect), \
                    patch.object(plugin, "NETWORK_TIMEOUT", .1):
                message = self.status_message(printer, http_endpoint)
            assert message['status_error'] == 'timeout'
        finally:
            printer.close()
            peer.close()

    @pytest.mark.parametrize('error,category', [
        pytest.param(TimeoutError('url?token=secret'), 'timeout', id='deadline'),
        pytest.param(OSError('Authorization: secret'), 'unreachable', id='network'),
        pytest.param(RuntimeError('http://user:secret@printer'), 'unreachable', id='runtime-fallback'),
        pytest.param(Exception('private-response-secret'), 'unreachable', id='unexpected-fallback'),
    ])
    def test_status_timeout_network_and_unexpected_failures_are_safe(self, http_endpoint, error, category):
        printer = plugin.Printer(http_endpoint)
        printer.http.query_objects = Mock(side_effect=error)
        message = self.status_message(printer, http_endpoint)
        assert message.get('status_error') == category
        assert 'secret' not in str(message)

    def test_object_queries_encode_names_and_fields_and_unwrap_status(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint, "secret")
        status = client.query_objects(plugin.ObjectQuery("print_stats", ("state", "filename")),
                                      plugin.ObjectQuery("led cavity_led&other"))
        assert status['print_stats']['state'] == 'standby'
        assert Endpoint.requests[-1] == ('/printer/objects/query?print_stats=state,filename&led%20cavity_led%26other', 'secret')
        result = plugin.Printer(http_endpoint).status()
        assert result['stats']['state'] == 'standby'
        assert result['light']
        assert result['stats']['progress'] is None

    @pytest.mark.parametrize("reading,expected", [
        pytest.param({"temperature": 31.6}, 31.6, id="positive"),
        pytest.param({"temperature": -2.5}, -2.5, id="negative"),
        pytest.param({"temperature": True}, None, id="boolean"),
        pytest.param({"temperature": "31.6"}, None, id="string"),
        pytest.param({"temperature": None}, None, id="null"),
        pytest.param(None, None, id="sensor-absent"),
    ])
    def test_cavity_temperature_uses_the_current_sensor_reading(self, http_endpoint, monkeypatch, reading, expected):
        sensor = "temperature_sensor cavity"
        status = {"print_stats": {"state": "standby"}, "heater_bed": {"temperature": 24}}
        printer = plugin.Printer(http_endpoint)
        initial = {**status, sensor: {"temperature": 27.5}}
        monkeypatch.setattr(Endpoint, "status_body", json.dumps({"result": {"status": initial}}).encode())
        assert printer.status()["stats"]["cavity_temperature"] == 27.5

        if reading is not None:
            status[sensor] = reading
        response = json.dumps({"result": {"status": status}}).encode()
        monkeypatch.setattr(Endpoint, "status_body", response)

        stats = printer.status()["stats"]

        assert "temperature_sensor%20cavity=temperature" in Endpoint.requests[-1][0].split("?")[1].split("&")
        assert stats["cavity_temperature"] == expected
        assert stats["bed"] == status["heater_bed"]


class TestStatusIsolation:
    def test_status_failure_does_not_interrupt_camera(self, worker):
        client = Mock()
        client.status.side_effect = TimeoutError("token=secret")
        client.snapshot.return_value = {"image": "frame"}
        worker.monitor.client_factory = lambda *target: client
        send_activity(worker.monitor, worker.target, playing=True)
        eventually(lambda: any("image" in m for m in worker.messages))
        assert any((m.get('status_error') == 'timeout' for m in worker.messages))
        assert not any((m.get('failed') for m in worker.messages))
        assert 'secret' not in str(worker.messages)
        client.refresh_metadata.assert_not_called()
