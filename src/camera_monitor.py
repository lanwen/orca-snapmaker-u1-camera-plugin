"""Camera and printer screen workers for the active page session."""

from collections import namedtuple
from dataclasses import dataclass
from enum import Enum
import math
import sys
import threading
import time

from device_screen import DeviceScreenMonitor
from http_client import AccessDenied, CameraOperation, InvalidResponse, VideoClientLimit, camera_failure
from printer import Printer


def log_diagnostic(message):
    try:
        sys.stderr.write(f"[Snapmaker U1 Tab] {message}\n")
    except (AttributeError, OSError, ValueError):
        pass


class DiagnosticThrottle:
    def __init__(self):
        self.next_log_at = -math.inf

    def report(self, message):
        now = time.monotonic()
        if now < self.next_log_at:
            return False
        self.next_log_at = now + 60
        log_diagnostic(message)
        return True


def status_failure(error):
    if isinstance(error, TimeoutError):
        return "timeout"  # The live status operation exceeded its deadline.
    if isinstance(error, AccessDenied):
        return "access_denied"  # HTTP authentication or LAN access was denied.
    if isinstance(error, (InvalidResponse, ValueError, TypeError, KeyError, AttributeError)):
        return "invalid_response"  # Parsing or expected status data was invalid.
    return "unreachable"  # Network and unexpected failures use safe generic guidance.


SessionToken = namedtuple("SessionToken", "monitor generation incoming kind active expires")


class StreamPhase(Enum):
    SNAPSHOTS = "snapshots"  # Poll JPEGs after selection or video fallback.
    DISCOVER_VIDEO = "discover_video"  # Look for a WebRTC offer for the current generation.
    VIDEO = "video"  # The printer accepted the answer and sends video directly.


@dataclass(frozen=True)
class PendingVideo:
    offer_id: str
    answer: str | None = None


STREAM_COMMANDS = ("stream_mode", "video_answer", "video_failed")
DEVICE_SCREEN_COMMANDS = ("device_screen_view", "device_screen_frame", "device_screen_touch")


class Monitor:
    """One worker; short page leases prevent abandoned views from keeping cameras awake."""

    def __init__(self, publish, client_factory=Printer):
        self.publish = publish
        self.client_factory = client_factory
        self.condition = threading.Condition()
        self.target = None
        self.generation = 0
        self.expires = 0
        self.light = None
        self.playing = False
        self.frame_ready = True
        self.stream: StreamPhase | PendingVideo = StreamPhase.SNAPSHOTS
        self.closed = False
        self.client = None
        self.device_screen = None
        self.thread = threading.Thread(target=self.run, name="U1 camera", daemon=True)
        self.thread.start()

    def _update(self, target, enabled=None, playing=None, invalidate=False, mode=None, switch=False):
        if self.closed:
            return self.generation
        target_changed = (invalidate or target != self.target
                          or bool(target) and time.monotonic() >= self.expires)
        playback_changed = type(playing) is bool and playing != self.playing
        if target_changed or playback_changed or switch:
            if self.client is not None:
                self.close_client(self.client)
            self.generation += 1
            self.frame_ready = True
            self.stream = StreamPhase.DISCOVER_VIDEO if mode == "webrtc" else StreamPhase.SNAPSHOTS
        if target_changed:
            self.light = None
        self.target = target
        if type(playing) is bool:
            self.playing = playing
        if target is None:
            self.playing = False
        self.expires = time.monotonic() + 3.5 if target else 0
        if type(enabled) is bool and target:
            self.light = enabled
        screen = self.device_screen
        screen_changed = screen is not None and screen.select(target, self.expires)
        # Announce the generation before the worker can publish a frame for it.
        if target and (target_changed or playback_changed or switch or screen_changed):
            message = {"type": "target", "target": target[0], "generation": self.generation}
            if self.playing:
                message["mode"] = "webrtc" if self.stream is StreamPhase.DISCOVER_VIDEO else "snapshots"
            if switch:
                message["stream_switch"] = True
            if screen is not None:
                message["screen_generation"] = screen.generation if screen.target else None
            self.publish(message)
        self.condition.notify_all()
        return self.generation

    def update(self, target, enabled=None, playing=None):
        with self.condition:
            return self._update(target, enabled, playing)

    def session(self, kind, generation):
        with self.condition:
            lease = self.device_screen if kind in DEVICE_SCREEN_COMMANDS else self
            if self.closed or lease is None or (generation is not None and
                                                (type(generation) is not int or generation != lease.generation)):
                return None
            active = lease.current(lease.generation)
            if (kind == "frame" or kind in (*STREAM_COMMANDS, *DEVICE_SCREEN_COMMANDS)) and (
                    generation is None or not active):
                return None
            if (kind == "frame" or kind in STREAM_COMMANDS) and not self.playing:
                return None
            if kind == "light" and generation is not None and not active:
                return None
            return SessionToken(self, lease.generation, generation, kind, active, lease.expires)

    def _matches(self, token):
        lease = self.device_screen if token.kind in DEVICE_SCREEN_COMMANDS else self
        return (token.monitor is self and not self.closed and lease is not None
                and token.generation == lease.generation
                and token.active == lease.current(lease.generation)
                and (not token.active or time.monotonic() < token.expires))

    def invalidate(self, token=None):
        with self.condition:
            if self.closed or token is not None and not self._matches(token):
                return None
            self._update(None, invalidate=True)
            return SessionToken(self, self.generation, None,
                                token.kind if token else "activity", False, 0)

    def apply(self, token, target, enabled=None, playing=None, mode=None, *,
              screen_generation=None, screen_view=None, screen_visible=None, screen_frame=None):
        with self.condition:
            if not self._matches(token):
                return False
            if token.kind == "frame":
                if target != self.target:
                    self._update(target)
                self.frame_loaded(token.incoming)
            else:
                if token.incoming is None and self.target is not None:
                    self._update(None)  # A fresh page needs its own target handshake.
                if token.kind == "activity" and self.device_screen is None:
                    self.device_screen = DeviceScreenMonitor(self.condition, self.publish)
                self._update(target, enabled, playing, mode=mode)
                screen = self.device_screen
                if screen is not None and type(screen_generation) is int and screen.current(screen_generation):
                    screen.set_visible(screen_visible, screen_view)
                    if isinstance(screen_frame, dict):
                        screen.settle_frame(screen_view, screen_frame.get("frame_id"), screen_frame.get("loaded"))
            return True

    def apply_device_screen_command(self, token, target, data):
        with self.condition:
            screen = self.device_screen
            if not self._matches(token) or not token.active or screen.target != target:
                return
            screen_view = data.get("screen_view")
            if token.kind == "device_screen_view":
                screen.set_visible(data.get("visible"), screen_view)
            elif token.kind == "device_screen_frame":
                screen.settle_frame(screen_view, data.get("frame_id"), data.get("loaded"))
            else:
                screen.queue_touch(data.get("phase"), data.get("x"), data.get("y"), screen_view)

    def apply_stream_command(self, token, target, value):
        with self.condition:
            if not (token.active and token.incoming == self.generation and self._matches(token)
                    and self.playing and target == self.target):
                return
            stream = self.stream
            match token.kind:
                case "stream_mode":
                    if value in ("webrtc", "snapshots"):
                        self._update(target, mode=value, switch=True)
                case "video_answer":
                    if (isinstance(stream, PendingVideo) and stream.answer is None
                            and isinstance(value, str) and len(value) <= 32_768 and value.startswith("v=0")):
                        self.stream = PendingVideo(stream.offer_id, value)
                        self.condition.notify_all()
                case "video_failed":
                    self._fall_back_to_snapshots()

    def _fall_back_to_snapshots(self, *, video_busy=False):
        if self.stream is not StreamPhase.SNAPSHOTS:
            self.stream = StreamPhase.SNAPSHOTS
            message = {"type": "stream_mode", "mode": "snapshots"}
            if video_busy:
                message["video_busy"] = True
            self.emit(self.generation, message)
            self.condition.notify_all()

    def _advance_video(self, client, generation, stream):
        offer = None
        video_busy = False
        try:
            if stream is StreamPhase.DISCOVER_VIDEO:
                offer = client.video_offer()
                next_stream = PendingVideo(offer["id"]) if offer else StreamPhase.SNAPSHOTS
            elif isinstance(stream, PendingVideo) and stream.answer is not None:
                client.video_answer(stream.offer_id, stream.answer)
                next_stream = StreamPhase.VIDEO
            else:
                return
        except VideoClientLimit:
            next_stream = StreamPhase.SNAPSHOTS
            video_busy = True
        except (OSError, RuntimeError):
            next_stream = StreamPhase.SNAPSHOTS
        with self.condition:
            if not self.current(generation) or self.stream is not stream:
                return
            if next_stream is StreamPhase.SNAPSHOTS:
                self._fall_back_to_snapshots(video_busy=video_busy)
                return
            self.stream = next_stream
            if offer:
                self.emit(generation, {"type": "video_offer", "sdp": offer["sdp"]})

    def renew(self, target, generation, enabled=None, playing=None):
        with self.condition:
            if (not self.current(generation) or target != self.target
                    or type(playing) is bool and playing != self.playing):
                return False
            self.expires = time.monotonic() + 3.5
            if type(enabled) is bool:
                self.light = enabled
            self.condition.notify_all()
            return True

    def frame_loaded(self, generation):
        with self.condition:
            if self.current(generation) and self.playing:
                self.frame_ready = True
                self.expires = time.monotonic() + 3.5
                self.condition.notify_all()

    def current(self, generation):
        with self.condition:
            return (not self.closed and self.target is not None
                    and generation == self.generation and time.monotonic() < self.expires)

    def emit(self, generation, data):
        if self.current(generation):
            self.publish(dict(data, generation=generation))

    def run(self):
        client, generation = None, -1
        keepalive_at = status_at = retry_at = 0
        last_camera_failure = None
        camera_diagnostics = DiagnosticThrottle()
        try:
            while True:
                with self.condition:
                    if self.closed:
                        return
                    now = time.monotonic()
                    target = self.target if now < self.expires else None
                    selected_generation = self.generation
                    playing = self.playing
                    if generation != selected_generation:
                        retry_at = 0
                    if client is not None and (not target or generation != selected_generation):
                        self.close_client(client)
                        client = None
                        retry_at = 0
                    if not target:
                        self.condition.wait(timeout=300)
                        continue
                    if client is None:
                        if now < retry_at:
                            self.condition.wait(timeout=min(self.expires, retry_at) - now)
                            continue
                    else:
                        stream = self.stream
                        snapshots = stream is StreamPhase.SNAPSHOTS
                        camera_due = playing and now >= retry_at and (
                            (now >= keepalive_at or self.frame_ready) if snapshots else
                            stream is StreamPhase.DISCOVER_VIDEO
                            or isinstance(stream, PendingVideo) and stream.answer is not None
                        )
                        if self.light is None and now < status_at and not camera_due:
                            deadlines = [self.expires, status_at]
                            if playing and now < retry_at:
                                deadlines.append(retry_at)
                            elif playing and snapshots:
                                deadlines.append(keepalive_at)
                            self.condition.wait(timeout=min(deadlines) - now)
                            continue
                camera_operation = CameraOperation.SETUP
                try:
                    if client is None:
                        generation = selected_generation
                        client = self.client_factory(*target)
                        with self.condition:
                            self.client = client
                            if self.closed or generation != self.generation:
                                self.close_client(client)
                        keepalive_at = 0
                        status_at = time.monotonic()
                    if not self.current(generation):
                        continue
                    with self.condition:
                        if generation != self.generation:
                            continue
                        light, self.light = self.light, None
                    if light is not None:
                        try:
                            client.set_light(light)
                        except Exception:
                            self.emit(generation, {"light_error": "Could not change light — try again"})
                        status_at = time.monotonic()
                    if not self.current(generation):
                        continue
                    now = time.monotonic()
                    if now >= status_at:
                        # Skip missed ticks before I/O; never replay a backlog of polls.
                        status_at += (int((now - status_at) // 3) + 1) * 3
                        if status_at <= now:
                            status_at += 3
                        try:
                            self.emit(generation, client.status())
                        except Exception as error:
                            self.emit(generation, {"light": None, "stats": None,
                                                   "status_error": status_failure(error)})
                        else:
                            if self.current(generation):
                                client.refresh_metadata()
                    if not self.current(generation):
                        continue
                    if not playing or time.monotonic() < retry_at:
                        continue
                    with self.condition:
                        if generation != self.generation:
                            continue
                        stream = self.stream
                    if stream is not StreamPhase.SNAPSHOTS:
                        self._advance_video(client, generation, stream)
                        continue
                    if time.monotonic() >= keepalive_at:
                        camera_operation = CameraOperation.START
                        client.start_monitor()
                        keepalive_at = time.monotonic() + 60
                    if not self.current(generation):
                        continue
                    with self.condition:
                        fetch_frame = (generation == self.generation
                                       and self.playing and self.frame_ready)
                        if fetch_frame:
                            self.frame_ready = False
                    if fetch_frame:
                        camera_operation = CameraOperation.JPEG
                        self.emit(generation, client.snapshot())
                        last_camera_failure = None
                except Exception as error:
                    message, code = camera_failure(camera_operation, error)
                    failure = (generation, code, message)
                    if failure != last_camera_failure and self.current(generation):
                        if camera_diagnostics.report(f"Camera failure {code}: {message}"):
                            last_camera_failure = failure
                    self.emit(generation, {"camera": message, "camera_code": code, "failed": True})
                    keepalive_at = 0
                    with self.condition:
                        self.frame_ready = True
                    retry_at = time.monotonic() + 3 if self.current(generation) else 0
        finally:
            if client is not None:
                self.close_client(client)

    def close_client(self, client):
        with self.condition:
            if self.client is client:
                self.client = None
                client.close()

    def close(self):
        with self.condition:
            self.closed = True
            if self.client is not None:
                self.close_client(self.client)
            if self.device_screen:
                self.device_screen.close()
            self.condition.notify_all()
        self.thread.join(timeout=3)
        if self.device_screen:
            self.device_screen.thread.join(timeout=3)
