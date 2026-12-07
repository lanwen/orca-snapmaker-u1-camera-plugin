"""Screen input ordering against a local printer endpoint."""

import base64
from http.server import ThreadingHTTPServer
from queue import Empty, Queue
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from test_plugin import DeviceScreenEndpoint, plugin


class TouchEndpoint(DeviceScreenEndpoint):
    def do_GET(self):
        if self.headers.get("If-None-Match") and self.server.hold_frames:
            self.server.frame_waiting.set()
            self.server.release_requests.wait(3)
            return
        super().do_GET()

    def do_POST(self):
        values = parse_qs(urlsplit(self.path).query)
        touch = tuple(values[name][0] for name in ("a", "x", "y"))
        self.server.touches.put(touch)
        if self.server.hold_touch and touch == ("down", "0", "0"):
            if self.rfile.read(1) == b"":
                self.server.down_cancelled.set()
            return
        if self.server.hold_touch and touch == ("up", "0", "0"):
            self.server.release_requests.wait(3)
        self.send_response(204)
        self.end_headers()


@pytest.fixture
def touchscreen():
    with ThreadingHTTPServer(("127.0.0.1", 0), TouchEndpoint) as server:
        server.requests, server.touches = Queue(), Queue()
        server.frame_waiting, server.release_requests = threading.Event(), threading.Event()
        server.down_cancelled = threading.Event()
        server.hold_frames = server.hold_touch = False
        server.advertised = server.available = True
        server.snapshot = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAAAAgAB"
            "48xhrQAAAABJRU5ErkJggg=="
        )
        worker = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01))
        worker.start()
        messages = Queue()
        condition = threading.Condition()
        monitor = plugin.DeviceScreenMonitor(condition, messages.put)
        target = f"http://127.0.0.1:{server.server_port}", ""
        try:
            with condition:
                monitor.select(target, time.monotonic() + 10)
            assert messages.get(timeout=2)["device_screen"] == {"available": True}
            yield server, monitor, messages, target
        finally:
            server.release_requests.set()
            with condition:
                monitor.close()
            monitor.thread.join(3)
            server.shutdown()
            worker.join(2)


def show_screen(monitor, messages, screen_view):
    with monitor.condition:
        monitor.set_visible(True, screen_view)
    deadline = time.monotonic() + 2
    while True:
        message = messages.get(timeout=max(0, deadline - time.monotonic()))
        update = message["device_screen"]
        if message.get("screen_view") == screen_view and update and "image" in update:
            with monitor.condition:
                monitor.settle_frame(screen_view, update["frame_id"], True)
            return


def test_touch_input_is_independent_of_a_pending_snapshot(touchscreen):
    server, monitor, messages, _ = touchscreen
    server.hold_frames = True
    screen_view = 1
    show_screen(monitor, messages, screen_view)
    assert server.frame_waiting.wait(2)
    with monitor.condition:
        monitor.queue_touch("down", 0, 0, screen_view)
        monitor.queue_touch("up", 0, 0, screen_view)
    assert server.touches.get(timeout=.8) == ("down", "0", "0")
    assert server.touches.get(timeout=.8) == ("up", "0", "0")


def test_lease_expiry_cancels_pending_touch_and_releases_contact(touchscreen):
    server, monitor, messages, target = touchscreen
    server.hold_touch = True
    screen_view = 1
    show_screen(monitor, messages, screen_view)
    with monitor.condition:
        monitor.select(target, time.monotonic() + .6)
        monitor.queue_touch("down", 0, 0, screen_view)
        monitor.queue_touch("move", 0, 0, screen_view)
    assert server.touches.get(timeout=.6) == ("down", "0", "0")
    assert server.down_cancelled.wait(1)
    assert server.touches.get(timeout=.8) == ("up", "0", "0")


@pytest.mark.parametrize("revoke", ["minimize", "selection"])
def test_revocation_cancels_pending_touch_and_releases_before_reopening(touchscreen, revoke):
    server, monitor, messages, target = touchscreen
    server.hold_touch = True
    screen_view = 1
    show_screen(monitor, messages, screen_view)
    with monitor.condition:
        monitor.queue_touch("down", 0, 0, screen_view)
    assert server.touches.get(timeout=2) == ("down", "0", "0")
    with monitor.condition:
        monitor.queue_touch("move", 0, 0, screen_view)
        if revoke == "minimize":
            monitor.set_visible(False, 2)
            screen_view = 3
        else:
            monitor.select(None)
            monitor.select(target, time.monotonic() + 10)
    assert server.down_cancelled.wait(.8)
    assert server.touches.get(timeout=.8) == ("up", "0", "0")

    show_screen(monitor, messages, screen_view)
    with monitor.condition:
        monitor.queue_touch("down", 0, 0, screen_view)
        monitor.queue_touch("up", 0, 0, screen_view)
    with pytest.raises(Empty):
        server.touches.get(timeout=.15)
    server.hold_touch = False
    server.release_requests.set()
    assert server.touches.get(timeout=.8) == ("down", "0", "0")
    assert server.touches.get(timeout=.8) == ("up", "0", "0")
