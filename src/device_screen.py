"""Lease, snapshot polling, and touch input for the printer screen."""

import base64
from collections import deque
from dataclasses import dataclass
import threading
import time

from http_client import HttpClient


@dataclass
class PendingFrame:
    frame_id: int
    image: str
    retry_at: float | None

    def update(self):
        return {"frame_id": self.frame_id, "image": self.image}


class DeviceScreenMonitor:
    """Poll the touchscreen independently of printer status and camera playback."""

    def __init__(self, condition, publish):
        self.condition = condition
        self.publish = publish
        self.target = None
        self.client = None
        self.generation = 0
        self.expires = 0
        self.closed = False
        self.view_revision = 0
        self.frame_id = 0
        self.pending_frame = None
        self.touches = deque()
        self.touch_size = None
        self.touch_client = None
        self.thread = threading.Thread(target=self.run_touches, name="U1 printer touch", daemon=True)
        self.thread.start()
        threading.Thread(target=self.run_frames, name="U1 printer screen", daemon=True).start()

    def select(self, target, expires=0):
        changed = target != self.target or (target is not None and not self.current(self.generation))
        self.expires = expires
        if not changed:
            return False
        self.cancel_touch()
        if self.client is not None:
            self.client.close()
        self.generation += 1
        self.target = target
        self.client = HttpClient(*target) if target else None
        self.visible = False
        self.view_revision = 0
        self.pending_frame = None
        self.supported = False
        self.snapshot = None
        self.failure = None
        self.next_at = 0
        self.condition.notify_all()
        return True

    def current(self, generation):
        return (not self.closed and self.target is not None
                and generation == self.generation and time.monotonic() < self.expires)

    def emit(self, update):
        self.publish({"type": "device_screen", "screen_generation": self.generation,
                      "screen_view": self.view_revision, "device_screen": update})

    def close(self):
        self.closed = True
        self.select(None)
        self.condition.notify_all()

    def set_visible(self, visible, screen_view):
        if type(visible) is not bool or type(screen_view) is not int or screen_view <= self.view_revision:
            return
        self.cancel_touch()
        self.client.close()
        self.client = HttpClient(*self.target)
        self.visible = visible
        self.view_revision = screen_view
        self.snapshot = None
        self.pending_frame = None
        self.next_at = 0
        if self.failure is not None:
            self.emit({"error": self.failure})
        self.condition.notify_all()

    def settle_frame(self, screen_view, frame_id, loaded):
        if (not self.visible or type(screen_view) is not int or screen_view != self.view_revision
                or type(frame_id) is not int or self.pending_frame is None
                or frame_id != self.pending_frame.frame_id or type(loaded) is not bool):
            return
        self.pending_frame = None
        if not loaded:
            self.snapshot = None
            self.next_at = time.monotonic() + 3
        self.condition.notify_all()

    def queue_touch(self, phase, x, y, screen_view):
        if (not self.current(self.generation) or not self.visible or phase not in ("down", "move", "up")
                or type(screen_view) is not int or screen_view != self.view_revision
                or not all(type(value) in (int, float) and 0 <= value < 1 for value in (x, y))):
            return
        if phase == "down":
            if self.touch_size is not None or not self.snapshot or len(self.touches) >= 24:
                return
            self.touch_size = self.snapshot.width, self.snapshot.height
        elif self.touch_size is None:
            return
        width, height = self.touch_size
        touch = phase, min(width - 1, int(x * width + .5)), min(height - 1, int(y * height + .5))
        if phase == "move" and self.touches and self.touches[-1][0] == "move":
            self.touches[-1] = touch
        else:
            self.touches.append(touch)
        if phase == "up":
            self.touch_size = None
        self.condition.notify_all()

    def cancel_touch(self):
        self.touches.clear()
        self.touch_size = None
        if self.touch_client is not None:
            self.touch_client.close()
            self.touch_client = None

    @staticmethod
    def release_touch(target, point):
        client = HttpClient(*target)
        try:
            client.touch_device_screen("up", *point)
        except (OSError, RuntimeError):
            pass
        finally:
            client.close()

    def run_touches(self):
        client = target = point = None
        while True:
            with self.condition:
                active = self.current(self.generation) and self.visible
                if not active:
                    self.cancel_touch()
                release = client is not None and client is not self.touch_client
                if not release:
                    if self.closed:
                        return
                    if not self.touches:
                        self.condition.wait(timeout=max(0, self.expires - time.monotonic()) if active else None)
                        continue
                    phase, x, y = self.touches.popleft()
                    deadline = self.expires
                    if phase == "down":
                        target = self.target
                        client = self.touch_client = HttpClient(*target)
                    point = x, y
            if release:
                # Keep the release and the next contact in order through a fast reopen.
                self.release_touch(target, point)
                client = None
                continue
            try:
                client.touch_device_screen(phase, *point, deadline=deadline)
            except Exception:
                with self.condition:
                    if client is self.touch_client and self.current(self.generation):
                        self.client.close()
                        self.client = HttpClient(*self.target)
                        self.screen_failed("Printer screen touch failed. Check the printer connection.")
            else:
                if phase == "up":
                    with self.condition:
                        client.close()
                        self.touch_client = client = None

    def screen_failed(self, error):
        self.cancel_touch()
        self.pending_frame = None
        if self.supported and self.failure is None:
            self.failure = error
            self.emit({"error": error})
        self.snapshot = None
        self.next_at = time.monotonic() + 3
        self.condition.notify_all()

    def run_frames(self):
        while True:
            with self.condition:
                if self.closed:
                    return
                if not self.current(self.generation):
                    self.condition.wait()
                    continue
                discover = not self.supported or self.failure is not None
                pending = self.pending_frame
                next_at = pending.retry_at if pending else self.next_at
                if next_at is None or (not self.visible and not discover):
                    self.condition.wait()
                    continue
                now = time.monotonic()
                if next_at > now:
                    self.condition.wait(timeout=max(0, min(next_at, self.expires) - now))
                    continue
                if pending:
                    pending.retry_at = None
                    self.emit(pending.update())
                    continue
                client, snapshot = self.client, self.snapshot
            if not discover or self.discover_screen(client):
                self.fetch_frame(client, snapshot)

    def frame_client_current(self, client):
        # Printer and view changes replace the frame client.
        return client is self.client and self.current(self.generation)

    def frame_request_failed(self, client):
        with self.condition:
            if self.frame_client_current(client):
                self.screen_failed("Printer screen unavailable. Check that Remote Screen is enabled on the printer.")

    def discover_screen(self, client):
        try:
            supported = client.supports_device_screen()
        except Exception:
            self.frame_request_failed(client)
            return False
        with self.condition:
            if not self.frame_client_current(client):
                return False
            previously_supported = self.supported
            self.supported = supported
            if supported and self.visible:
                return True
            self.failure = None
            self.next_at = time.monotonic() + (.1 if supported else 30)
            if supported:
                self.emit({"available": True})
            elif previously_supported:
                self.emit(None)
            return False

    def fetch_frame(self, client, snapshot):
        try:
            updated = client.device_screen_snapshot(snapshot.etag if snapshot else None)
            changed = updated is not None and (snapshot is None or updated.data != snapshot.data)
            image = "data:image/png;base64," + base64.b64encode(updated.data).decode() if changed else None
        except Exception:
            self.frame_request_failed(client)
            return
        with self.condition:
            if not self.frame_client_current(client):
                return
            now = time.monotonic()
            self.snapshot = updated or snapshot
            self.failure = None
            self.next_at = now + .1
            if image is not None:
                self.frame_id += 1
                self.pending_frame = PendingFrame(self.frame_id, image, now + 3)
                self.emit(self.pending_frame.update())
