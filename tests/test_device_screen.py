"""Exercise the built plugin's screen protocol against a loopback printer."""
import base64
from http.server import ThreadingHTTPServer
import json
from queue import Empty, Queue
import struct
import threading
import time
from urllib.parse import parse_qs, urlsplit
import zlib

import pytest

from plugin_tests.support import Endpoint, plugin


def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


PNG = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 6, 4, 8, 2, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(bytes(19 * 4))) + chunk(b"IEND", b""))
IMAGE = "data:image/png;base64," + base64.b64encode(PNG).decode()
ETAG = '"screen"'
AVAILABLE = {"available": True}


def webcams(enabled=True):
    camera = {"name": "gui", "service": "iframe", "enabled": enabled,
              "stream_url": "/screen/", "snapshot_url": "/screen/snapshot"}
    return 200, json.dumps({"result": {"webcams": [camera]}}).encode()


class ScreenEndpoint(Endpoint):
    def do_GET(self):
        path = urlsplit(self.path).path
        printer = self.server
        if path == "/server/webcams/list":
            printer.lookups.put(path)
            try:
                response = printer.discovery.get_nowait()
            except Empty:
                response = printer.capability
            if response is None:
                self.connection.settimeout(4)
                self.rfile.read(1)
                return
            status, body = response
        elif path == "/screen/snapshot":
            etag = self.headers.get("If-None-Match")
            printer.snapshots.put(etag)
            if etag and printer.hold_snapshot:
                printer.pending_snapshot.set()
                printer.release.wait(3)
                return
            status = printer.snapshot_status
            if status == 200 and etag == ETAG:
                status = 304
            body = PNG if status == 200 else b""
        else:
            super().do_GET()
            return
        self.send_response(status)
        if path == "/screen/snapshot" and status in (200, 304):
            self.send_header("Content-Type", "image/png")
            self.send_header("ETag", ETAG)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_POST(self):
        printer = self.server
        values = parse_qs(urlsplit(self.path).query)
        point = int(values["x"][0]), int(values["y"][0])
        phase = values["a"][0]
        printer.touches.put((phase, *point))
        if printer.hold_touch and point == (0, 0):
            if phase == "down":
                if self.rfile.read(1) == b"":
                    printer.cancelled.set()
                return
            if phase == "up":
                printer.release.wait(3)
        self.send_response(204)
        self.end_headers()


class ScreenPage:
    def __init__(self, printer):
        self.page = plugin.U1Page()
        self.page.get_config = lambda: json.dumps({"host": f"http://127.0.0.1:{printer.server_port}"})
        self.page.post_message = self.publish
        self.messages = Queue()
        self.dropped = None
        self.drop_first = False
        self.playing = False
        self.visible = False
        self.revision = 0

    def publish(self, message):
        if self.drop_first and self.dropped is None and "image" in (message.get("device_screen") or {}):
            self.dropped = message["device_screen"]
        else:
            self.messages.put(message)

    def next(self, predicate, timeout=2, renew=False):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if renew:
                self.activity()
            try:
                message = self.messages.get(timeout=min(.25, max(0, deadline - time.monotonic())))
            except Empty:
                continue
            if predicate(message):
                return message
        raise Empty

    def target(self):
        self.selection = self.next(lambda message: message.get("type") == "target")
        return self.selection

    def start(self):
        self.revision = 0
        self.visible = self.playing = False
        self.page.on_message({"type": "activity", "active": True, "playing": False})
        return self.target()

    def activity(self, **fields):
        self.page.on_message({"type": "activity", "active": True, "playing": self.playing,
                              "generation": self.selection["generation"],
                              "screen_visible": self.visible, **self.scope, **fields})

    @property
    def scope(self):
        return {"screen_generation": self.selection["screen_generation"], "screen_view": self.revision}

    def send(self, kind, **fields):
        self.page.on_message({**self.scope, "type": "device_screen_" + kind, **fields})

    def view(self, visible):
        self.visible = visible
        self.revision += 1
        self.send("view", visible=visible)

    def update(self, timeout=2, renew=False):
        return self.next(lambda message: "device_screen" in message and
                         all(message[key] == value for key, value in self.scope.items()),
                         timeout, renew)["device_screen"]

    def show(self):
        self.view(True)
        frame = self.update()
        assert frame["image"] == IMAGE
        self.send("frame", frame_id=frame["frame_id"], loaded=True)


@pytest.fixture
def screen():
    with ThreadingHTTPServer(("127.0.0.1", 0), ScreenEndpoint) as printer:
        printer.lookups, printer.snapshots, printer.touches, printer.discovery = (Queue() for _ in range(4))
        printer.pending_snapshot, printer.cancelled, printer.release = (threading.Event() for _ in range(3))
        printer.capability = webcams()
        printer.snapshot_status = 200
        printer.hold_touch = printer.hold_snapshot = False
        worker = threading.Thread(target=lambda: printer.serve_forever(poll_interval=.01))
        worker.start()
        page = ScreenPage(printer)
        try:
            yield printer, page
        finally:
            printer.release.set()
            page.page.on_unload()
            printer.shutdown()
            worker.join()


@pytest.mark.parametrize("capability", [(404, b""), webcams(False)], ids=["absent", "disabled"])
def test_no_screen_without_an_enabled_service(screen, capability):
    printer, page = screen
    printer.capability = capability
    page.start()
    assert printer.lookups.get(timeout=2) == "/server/webcams/list"
    with pytest.raises(Empty):
        page.update(.25)
    assert printer.snapshots.empty()


@pytest.mark.parametrize("failure", [
    pytest.param((503, b""), id="server-error"),
    pytest.param((200, b'{"result":{"webcams":{}}}'), id="malformed-webcam-list"),
    pytest.param(None, id="timeout"),
])
def test_screen_stays_hidden_until_the_printer_advertises_support(screen, failure):
    printer, page = screen
    printer.discovery.put(failure)
    page.start()
    assert page.update(timeout=8, renew=True) == AVAILABLE


@pytest.mark.parametrize("withdrawal", [webcams(False), (404, b"")], ids=["disabled", "absent"])
def test_screen_recovers_from_frame_failure_then_hides_when_support_is_withdrawn(screen, withdrawal):
    printer, page = screen
    printer.snapshot_status = 503
    page.start()
    assert page.update() == AVAILABLE
    page.view(True)
    hint = page.update()
    assert "Remote Screen" in hint["error"]
    printer.discovery.put((503, b""))
    page.view(False)
    page.view(True)
    assert page.update() == hint
    printer.snapshot_status = 200
    recovered = page.update(timeout=8, renew=True)
    assert recovered["image"] == IMAGE

    printer.snapshot_status = 503
    printer.discovery.put(withdrawal)
    page.send("frame", frame_id=recovered["frame_id"], loaded=True)
    assert "Remote Screen" in page.update(timeout=8, renew=True)["error"]
    assert page.update(timeout=8, renew=True) is None


def test_frames_wait_for_settlement_and_stop_when_minimized(screen):
    printer, page = screen
    page.drop_first = True
    page.start()
    assert page.update() == AVAILABLE
    with pytest.raises(Empty):
        printer.snapshots.get(timeout=.25)
    page.view(True)
    assert printer.snapshots.get(timeout=2) is None
    with pytest.raises(Empty):
        printer.snapshots.get(timeout=.25)
    frame = page.update(timeout=4, renew=True)
    assert frame == page.dropped
    assert frame["image"] == IMAGE
    assert printer.snapshots.empty()
    page.activity(screen_frame={"frame_id": frame["frame_id"], "loaded": True})
    assert printer.snapshots.get(timeout=2) == ETAG

    page.view(False)
    while not printer.snapshots.empty():
        printer.snapshots.get_nowait()
    with pytest.raises(Empty):
        printer.snapshots.get(timeout=.25)
    page.view(True)
    reopened = page.update()
    assert reopened["image"] == IMAGE
    assert reopened["frame_id"] > frame["frame_id"]
    assert printer.snapshots.get(timeout=2) is None
    page.send("frame", frame_id=reopened["frame_id"], loaded=True, screen_view=1)
    page.send("frame", frame_id=frame["frame_id"], loaded=True)
    page.activity(screen_frame={"frame_id": frame["frame_id"], "loaded": True})
    page.page.on_message({**page.scope, "type": "activity", "active": True, "playing": False,
                          "generation": page.selection["generation"], "screen_view": 2, "screen_visible": False})
    with pytest.raises(Empty):
        printer.snapshots.get(timeout=.25)
    page.send("frame", frame_id=reopened["frame_id"], loaded=False)
    assert page.update(timeout=4, renew=True)["frame_id"] > reopened["frame_id"]
    assert printer.snapshots.get(timeout=2) is None


def test_camera_playback_changes_preserve_active_touch(screen):
    printer, page = screen
    original = page.start()
    page.show()
    page.send("touch", phase="down", x=.25, y=.5)
    assert printer.touches.get(timeout=2) == ("down", 2, 2)
    page.playing = True
    page.activity()
    playing = page.target()
    page.page.on_message({"type": "stream_mode", "mode": "webrtc", "generation": playing["generation"]})
    switched = page.target()
    assert original["generation"] < playing["generation"] < switched["generation"]
    assert original["screen_generation"] == playing["screen_generation"] == switched["screen_generation"]
    page.send("touch", phase="move", x=.5, y=.25)
    page.send("touch", phase="up", x=.75, y=.25)
    assert printer.touches.get(timeout=2) == ("move", 3, 1)
    assert printer.touches.get(timeout=2) == ("up", 5, 1)


def test_touch_input_is_independent_of_a_pending_snapshot(screen):
    printer, page = screen
    printer.hold_snapshot = True
    page.start()
    page.show()
    assert printer.pending_snapshot.wait(2)
    page.send("touch", phase="down", x=0, y=0)
    page.send("touch", phase="up", x=0, y=0)
    assert printer.touches.get(timeout=.8) == ("down", 0, 0)
    assert printer.touches.get(timeout=.8) == ("up", 0, 0)


@pytest.mark.parametrize("revoke", ["minimize", "selection", "expiry"])
def test_revocation_cancels_pending_touch_and_releases_before_reopening(screen, revoke):
    printer, page = screen
    printer.hold_touch = True
    started = time.monotonic()
    page.start()
    page.show()
    if revoke == "expiry":
        time.sleep(max(0, started + 3 - time.monotonic()))
    page.send("touch", phase="down", x=0, y=0)
    assert printer.touches.get(timeout=.8) == ("down", 0, 0)
    page.send("touch", phase="move", x=.5, y=.5)
    if revoke == "minimize":
        page.view(False)
    elif revoke == "selection":
        page.page.on_lifecycle_event(plugin.orca.LifecycleEvent.DeviceSelected, None)
    assert printer.cancelled.wait(1)
    assert printer.touches.get(timeout=.8) == ("up", 0, 0)

    if revoke != "minimize":
        page.start()
    page.show()
    page.send("touch", phase="down", x=0, y=0)
    page.send("touch", phase="up", x=0, y=0)
    with pytest.raises(Empty):
        printer.touches.get(timeout=.15)
    printer.hold_touch = False
    printer.release.set()
    assert printer.touches.get(timeout=.8) == ("down", 0, 0)
    assert printer.touches.get(timeout=.8) == ("up", 0, 0)
