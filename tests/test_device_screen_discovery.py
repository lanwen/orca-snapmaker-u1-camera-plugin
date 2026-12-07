"""Screen capability discovery through the page and a local printer endpoint."""

import base64
from http.server import ThreadingHTTPServer
import json
from queue import Empty, Queue
import threading
import time

import pytest

from test_plugin import Endpoint, plugin


def webcam_list(enabled):
    webcam = {"name": "gui", "service": "iframe", "enabled": enabled,
              "stream_url": "/screen/", "snapshot_url": "/screen/snapshot"}
    return 200, json.dumps({"result": {"webcams": [webcam]}}).encode()


SNAPSHOT = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAAAAgAB48xhrQAAAABJRU5ErkJggg=="
)


class DiscoveryEndpoint(Endpoint):
    requests = []

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/server/webcams/list":
            try:
                response = self.server.discovery.get_nowait()
            except Empty:
                response = 503, b""
            if response is None:
                # Withhold the HTTP response until the client closes its connection.
                self.connection.settimeout(4)
                self.rfile.read(1)
                return
            status, body = response
        elif path == "/screen/snapshot":
            status, body = self.server.frame
        else:
            super().do_GET()
            return
        self.send_response(status)
        if path == "/screen/snapshot":
            self.send_header("Content-Type", "image/png")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def screen_page():
    with ThreadingHTTPServer(("127.0.0.1", 0), DiscoveryEndpoint) as server:
        server.discovery = Queue()
        server.frame = 503, b""
        worker = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01))
        worker.start()
        page = plugin.U1Page()
        messages = Queue()
        page.get_config = lambda: json.dumps(dict(
            page.get_default_config(), host=f"http://127.0.0.1:{server.server_port}", device_screen=True,
        ))
        page.post_message = messages.put
        try:
            yield server, page, messages
        finally:
            page.on_unload()
            server.shutdown()
            worker.join()


def next_screen_update(page, messages, selection, screen_view=0, visible=False):
    activity = {"type": "activity", "active": True, "playing": False,
                "generation": selection["generation"], "screen_generation": selection["screen_generation"],
                "screen_visible": visible, "screen_view": screen_view}
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        page.on_message(activity)
        try:
            update = messages.get(timeout=.25)
        except Empty:
            continue
        if "device_screen" in update and update["screen_view"] == screen_view:
            return update["device_screen"]
    pytest.fail("No screen update from the printer")


@pytest.mark.parametrize("failure", [
    pytest.param((503, b""), id="server-error"),
    pytest.param((200, b'{"result":{"webcams":{}}}'), id="malformed-webcam-list"),
    pytest.param(None, id="timeout"),
])
def test_screen_stays_hidden_until_the_printer_advertises_support(screen_page, failure):
    server, page, messages = screen_page
    server.discovery.put(failure)
    server.discovery.put(webcam_list(True))
    page.on_message({"type": "activity", "active": True, "playing": False})
    selection = messages.get(timeout=2)

    assert next_screen_update(page, messages, selection) == {"available": True}


@pytest.mark.parametrize("withdrawal", [
    pytest.param(webcam_list(False), id="disabled"),
    pytest.param((404, b""), id="absent"),
])
def test_screen_keeps_recovery_hint_until_support_is_withdrawn(screen_page, withdrawal):
    server, page, messages = screen_page
    server.discovery.put(webcam_list(True))
    server.discovery.put((503, b""))
    server.discovery.put(webcam_list(True))
    server.discovery.put(withdrawal)
    page.on_message({"type": "activity", "active": True, "playing": False})
    selection = messages.get(timeout=2)
    assert next_screen_update(page, messages, selection) == {"available": True}

    unavailable = next_screen_update(page, messages, selection, 1, visible=True)
    assert "Remote Screen" in unavailable["error"]
    server.frame = 200, SNAPSHOT
    image = "data:image/png;base64," + base64.b64encode(SNAPSHOT).decode()
    recovered = next_screen_update(page, messages, selection, 1, visible=True)
    assert recovered["image"] == image

    server.frame = 503, b""
    page.on_message({"type": "device_screen_frame", "screen_generation": selection["screen_generation"],
                     "screen_view": 1, "frame_id": recovered["frame_id"], "loaded": True})
    assert "Remote Screen" in next_screen_update(page, messages, selection, 1, visible=True)["error"]
    assert next_screen_update(page, messages, selection, 1, visible=True) is None


def test_screen_repeats_recovery_hint_when_reopened_during_rediscovery(screen_page):
    server, page, messages = screen_page
    server.discovery.put(webcam_list(True))
    page.on_message({"type": "activity", "active": True, "playing": False})
    selection = messages.get(timeout=2)
    assert next_screen_update(page, messages, selection) == {"available": True}

    unavailable = next_screen_update(page, messages, selection, 1, visible=True)
    assert "Remote Screen" in unavailable["error"]
    page.on_message({"type": "device_screen_view", "screen_generation": selection["screen_generation"],
                     "screen_view": 2, "visible": False})

    assert next_screen_update(page, messages, selection, 3, visible=True) == unavailable
