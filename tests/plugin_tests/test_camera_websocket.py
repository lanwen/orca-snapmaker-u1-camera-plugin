import base64
import hashlib
import json
import pytest
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from .support import plugin


class WebSocketServer(ThreadingHTTPServer):
    def get_request(self):
        connection = super().get_request()
        self.connections += 1
        return connection


class WebSocketEndpoint(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        if self.server.redirect_status:
            self.send_response(self.server.redirect_status)
            self.send_header("Location", self.server.redirect_url)
            self.end_headers()
            return
        accept = base64.b64encode(hashlib.sha1(
            (self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
        ).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        reply = json.dumps({"id": 1, "result": {}})
        self.wfile.write(plugin.websocket.ABNF(
            fin=1, opcode=plugin.websocket.ABNF.OPCODE_TEXT, mask_value=0, data=reply).format())
        self.wfile.flush()
        # Keep the upgraded connection open until the client closes it.
        while self.rfile.read(1):
            pass

    def log_message(self, *args):
        pass


class TestWebSocketRedirect:



    @pytest.mark.parametrize('status', [
        pytest.param(301, id='301'),
        pytest.param(302, id='302'),
        pytest.param(303, id='303'),
        pytest.param(307, id='307'),
        pytest.param(308, id='308'),
    ])
    def test_real_client_rejects_every_redirect_without_contacting_target(self, websocket_server, status):
        token = "private-oneshot-token"
        target = websocket_server()
        source = websocket_server(status, "ws://127.0.0.1:%d/redirected?token=%s" % (
            target.server_port, token))
        client = plugin.HttpClient("http://127.0.0.1:%d" % source.server_port, "api-key")
        try:
            with patch.object(client, "_query", return_value=token), \
                    pytest.raises(plugin.websocket.WebSocketException) as raised:
                client.start_monitor()
            assert token not in str(raised.value)
            assert source.requests == ['/websocket?token=' + token]
            assert target.requests == []
            assert target.connections == 0, 'Redirect destinations must never be contacted'
            assert client.ws is None
        finally:
            client.close()

    def test_real_client_still_accepts_normal_handshake(self, websocket_server):
        server = websocket_server()
        client = plugin.HttpClient("http://127.0.0.1:%d" % server.server_port)
        try:
            client.start_monitor()
            assert client.ws.connected
            assert server.requests == ['/websocket']
        finally:
            client.close()


class TestWebSocketLimit:
    def make_socket(self, wire):
        ws = plugin.CameraWebSocket()
        pending = bytearray(wire)
        reads = []

        def receive(size):
            reads.append(size)
            if size > len(pending):
                pytest.fail('Payload read exceeded the supplied frame headers')
            data = bytes(pending[:size])
            del pending[:size]
            return data

        ws.frame_buffer.recv = receive
        ws.pong = Mock()
        ws.shutdown = Mock()
        return ws, reads, pending

    def frame(self, payload, opcode=1, fin=True):
        return bytes([(0x80 if fin else 0) | opcode, len(payload)]) + payload

    @pytest.mark.parametrize('header', [
        pytest.param(b'\x81~' + struct.pack('!H', 513), id='oversized-short-frame'),
        pytest.param(b'\x82\x7f' + struct.pack('!Q', 2 ** 40), id='oversized-long-frame'),
        pytest.param(b'\x81\xff' + struct.pack('!Q', 2 ** 40), id='oversized-masked-frame'),
    ])
    def test_oversized_lengths_are_rejected_before_payload_reads(self, header):
        with patch.object(plugin._CameraFrameBuffer, 'RESPONSE_LIMIT', 512):
            ws, reads, pending = self.make_socket(header)
            with pytest.raises(RuntimeError, match='too large'):
                ws.recv()
            assert reads == [2, len(header) - 2]
            assert not pending
            ws.shutdown.assert_called_once()

    def test_fragment_total_rejected_before_next_payload_even_with_ping(self):
        wire = (self.frame(b'12345', fin=False) + self.frame(b'ping', opcode=9)
                + bytes([0x80, 4]))
        with patch.object(plugin._CameraFrameBuffer, "RESPONSE_LIMIT", 8):
            ws, reads, pending = self.make_socket(wire)
            with pytest.raises(RuntimeError, match='too large'):
                ws.recv()
        assert reads == [2, 5, 2, 4, 2]
        assert not pending
        ws.pong.assert_called_once_with(b'ping')
        ws.shutdown.assert_called_once()
        assert ws.cont_frame.cont_data[1] == b'12345'

    def test_exact_byte_limit_and_next_message_survive_control_frames(self):
        # Four UTF-8 characters occupy eight bytes on the wire.
        data = "éééé".encode()
        wire = (self.frame(data[:4], fin=False) + self.frame(b'ping', opcode=9)
                + self.frame(data[4:], opcode=0) + self.frame(b'12345678'))
        with patch.object(plugin._CameraFrameBuffer, "RESPONSE_LIMIT", 8):
            ws, _, pending = self.make_socket(wire)
            assert ws.recv() == 'éééé'
            assert ws.recv() == '12345678'
        assert not pending
        ws.pong.assert_called_once_with(b'ping')
        ws.shutdown.assert_not_called()

    def test_fragment_limit_counts_utf8_bytes(self):
        wire = self.frame("ééé".encode(), fin=False) + bytes([0x80, 4])
        with patch.object(plugin._CameraFrameBuffer, "RESPONSE_LIMIT", 8):
            ws, reads, _ = self.make_socket(wire)
            with pytest.raises(RuntimeError, match='too large'):
                ws.recv()
        assert reads == [2, 6, 2]


class TestCameraMonitorProtocol:
    def test_keepalive_and_oneshot_authentication(self, http_endpoint):
        ws = Mock()
        ws.recv.side_effect = [json.dumps({"method": "notification"}), json.dumps({"id": 1, "result": {}})]
        with patch.object(plugin.websocket, "create_connection", return_value=ws) as connect:
            plugin.Printer(http_endpoint, "api-key").start_monitor()
        assert json.loads(ws.send.call_args.args[0]) == {'jsonrpc': '2.0', 'id': 1, 'method': 'camera.start_monitor', 'params': {'domain': 'lan', 'interval': 0}}
        assert connect.call_args.args[0].endswith('/websocket?token=token')
        assert connect.call_args.kwargs['http_no_proxy'] == ['*']
        assert connect.call_args.kwargs['redirect_limit'] == 0
        assert connect.call_args.kwargs['class_'] is plugin.CameraWebSocket

    @pytest.mark.parametrize('failure', [
        pytest.param(RuntimeError('rejected'), id='rejected-activation'),
        pytest.param(OSError('disconnected'), id='disconnected-socket'),
    ])
    def test_camera_failure_replaces_socket_and_preserves_status(self, http_endpoint, request, failure):
        printer = plugin.Printer(http_endpoint)
        request.addfinalizer(printer.close)
        failed, recovered = Mock(), Mock()
        if isinstance(failure, RuntimeError):
            failed.recv.return_value = json.dumps({"id": 1, "error": {"message": "denied"}})
        else:
            failed.recv.side_effect = failure
        recovered.recv.return_value = json.dumps({"id": 2, "result": {}})
        sockets = iter((failed, recovered))

        def connect_camera(url, **kwargs):
            ws = next(sockets)
            ws.sock = kwargs["socket"]
            ws.close.side_effect = lambda timeout: ws.sock.close()
            return ws

        with patch.object(plugin.websocket, "create_connection", side_effect=connect_camera) as connect:
            with pytest.raises(type(failure)):
                printer.start_monitor()
            assert printer.http.ws is None
            failed.close.assert_called_once_with(timeout=0)
            assert printer.status()['stats']['state'] == 'standby'
            printer.start_monitor()
        assert connect.call_count == 2
        assert printer.http.ws is recovered

    def test_monitor_reuses_connection_matches_ids_and_closes_once(self, http_endpoint):
        printer = plugin.Printer(http_endpoint)
        ws = Mock()
        ws.recv.side_effect = [json.dumps({"id": 1, "result": {}}),
                               json.dumps({"id": 1, "result": {}}),
                               json.dumps({"id": 2, "result": {}})]
        with patch.object(plugin.websocket, "create_connection", return_value=ws) as connect:
            printer.start_monitor()
            printer.start_monitor()
        connect.assert_called_once()
        assert [json.loads(call.args[0])['id'] for call in ws.send.call_args_list] == [1, 2]
        assert ws.recv.call_count == 3
        printer.close()
        printer.close()
        ws.close.assert_called_once_with(timeout=0)

    def test_monitor_renewal_resets_send_timeout_after_late_ack(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint)
        ws = Mock()
        ws.timeout = 2
        ws.settimeout.side_effect = lambda timeout: setattr(ws, 'timeout', timeout)
        send_timeouts = []
        ws.send.side_effect = lambda _: send_timeouts.append(ws.timeout)
        ws.recv.side_effect = [json.dumps({"id": 1, "result": {}}),
                               json.dumps({"id": 2, "result": {}})]
        with patch.object(plugin.websocket, "create_connection", return_value=ws):
            client.start_monitor()
            ws.settimeout(.001)
            client.start_monitor()
        assert all((1 < timeout <= 2 for timeout in send_timeouts))
        client.close()

    def test_monitor_renewal_reads_ack_after_queued_notifications(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint)
        ws = Mock()
        ws.recv.side_effect = [json.dumps({"id": 1, "result": {}})] + [
            json.dumps({"method": "notify_status_update", "params": [{}, 1]})
        ] * 100 + [json.dumps({"id": 2, "result": {}})]
        with patch.object(plugin.websocket, "create_connection", return_value=ws), \
                patch.object(plugin, "NETWORK_TIMEOUT", 2):
            client.start_monitor()
            client.start_monitor()
        assert ws.recv.call_count == 102
        client.close()

    def test_monitor_limits_responses(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint)
        ws = Mock()
        ws.recv.return_value = 'x' * 512_001
        with patch.object(plugin.websocket, "create_connection", return_value=ws), \
                pytest.raises(RuntimeError, match='too large'):
            client.start_monitor()
        client.close()


@pytest.fixture
def websocket_server():
    servers = []

    def serve(redirect_status=0, redirect_url=""):
        server = WebSocketServer(("127.0.0.1", 0), WebSocketEndpoint)
        server.connections = 0
        server.requests = []
        server.redirect_status = redirect_status
        server.redirect_url = redirect_url
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01))
        thread.start()
        servers.append((server, thread))
        return server

    try:
        yield serve
    finally:
        for server, thread in reversed(servers):
            server.shutdown()
            server.server_close()
            thread.join(1)
            assert not thread.is_alive()
