import json
import threading
import types
import pytest
from unittest.mock import Mock
from http.server import ThreadingHTTPServer

from .support import Endpoint, orca, plugin


@pytest.fixture(scope="module")
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01))
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(1)
        assert not thread.is_alive()


@pytest.fixture
def http_endpoint(http_server, monkeypatch):
    monkeypatch.setattr(Endpoint, "requests", [])
    monkeypatch.setattr(Endpoint, "payloads", [])
    monkeypatch.setattr(Endpoint, "status_code", 200)
    monkeypatch.setattr(Endpoint, "status_body", None)
    sockets = []
    connect = plugin.NetworkOperation.connect

    def track_socket(operation, *args):
        sock = connect(operation, *args)
        sockets.append(sock)
        return sock

    monkeypatch.setattr(plugin.NetworkOperation, "connect", track_socket)
    try:
        yield "http://127.0.0.1:%d" % http_server.server_port
    finally:
        # Mock WebSockets do not own the real connection passed into their fake handshake.
        for sock in sockets:
            sock.close()


@pytest.fixture
def stall_http_response(http_endpoint, monkeypatch):
    release = threading.Event()

    def stall(path):
        started = threading.Event()
        monkeypatch.setattr(Endpoint, "stalled_response",
                            types.SimpleNamespace(path=path, started=started, release=release))
        return started

    yield stall
    release.set()


@pytest.fixture
def worker(http_endpoint):
    clients, messages = [], []

    def factory(*target):
        client = Mock()
        client.target = target
        client.status.return_value = {"stats": {"state": "standby"}, "light": False}
        client.snapshot.return_value = {"image": "frame"}
        clients.append(client)
        return client

    monitor = plugin.Monitor(messages.append, factory)
    try:
        yield types.SimpleNamespace(monitor=monitor, clients=clients, messages=messages,
                                    target=(http_endpoint, ""), second_target=(http_endpoint, "second"))
    finally:
        monitor.close()
        assert not monitor.thread.is_alive()


@pytest.fixture
def make_page(monkeypatch):
    def create(values, config=None, file=""):
        preset = Mock()
        preset.name = "Custom printer"
        preset.file = file
        preset.config_value.side_effect = values.get
        bundle = Mock()
        bundle.current_printer_preset.return_value = preset
        bundle.full_config_value.return_value = None
        page = plugin.U1Page()
        if config is None:
            config = {"allow_preset_connection": True}
        page.get_config = lambda: json.dumps(config)

        def save_config(value):
            config.clear()
            config.update(json.loads(value))
            return True

        page.save_config = Mock(side_effect=save_config)
        page.post_message = Mock()
        monkeypatch.setattr(orca, "host", types.SimpleNamespace(preset_bundle=lambda: bundle,
                            ui=types.SimpleNamespace(message=Mock(return_value="no"))), raising=False)
        return page

    return create
