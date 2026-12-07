"""Typed Moonraker operations with bounded HTTP and WebSocket transport."""

# Load hostname codecs during plugin import, before audited camera callbacks.
import encodings.idna
import email.utils
from dataclasses import dataclass
from enum import Enum
import http.client
import json
import socket
import ssl
import threading
from contextlib import contextmanager
import time
from urllib.parse import quote, urlsplit

import websocket
from websocket._abnf import frame_buffer


class AccessDenied(RuntimeError):
    """The printer rejected HTTP authentication or LAN access."""


class InvalidResponse(RuntimeError):
    """The printer returned data that the plugin cannot read."""


class ConnectionSettingsError(ValueError):
    """A connection setup error with a fixed message safe to log."""


class HttpStatusError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"Printer returned HTTP {status}")
        self.status = status


class CameraMonitorRejected(RuntimeError):
    """The printer returned a JSON-RPC error for camera.start_monitor."""


class VideoClientLimit(RuntimeError):
    """The printer has no free WebRTC sessions."""


class CameraOperation(Enum):
    SETUP = "Camera setup"  # Create the printer client.
    START = "Monitor"  # Authenticate and start or renew snapshot monitoring.
    JPEG = "JPEG"  # Fetch and validate a JPEG snapshot.


def camera_failure(operation, error):
    if isinstance(error, HttpStatusError):
        status = error.status
    elif isinstance(error, websocket.WebSocketBadStatusException):
        status = error.status_code
    else:
        status = None

    if isinstance(error, (AccessDenied, PermissionError)) or status in (401, 403):
        code, detail = "C0004", "access denied"
    elif type(status) is int and 100 <= status <= 599:
        code = "C0009" if status == 404 and operation is CameraOperation.JPEG else "C0008"
        detail = f"HTTP {status}"
    elif isinstance(error, (TimeoutError, websocket.WebSocketTimeoutException)):
        code = "C0003" if operation is CameraOperation.JPEG else "C0002"
        detail = "timed out"
    elif isinstance(error, CameraMonitorRejected):
        code, detail = "C0005", "rejected by printer"
    elif isinstance(error, (InvalidResponse, ValueError, websocket.WebSocketProtocolException)):
        code, detail = "C0006", "invalid response"
    elif isinstance(error, (OSError, websocket.WebSocketException)):
        code, detail = "C0007", "connection failed"
    else:
        code, detail = "C0001", "unknown error"
    return f"{operation.value} · {detail}", code


@dataclass(frozen=True)
class ObjectQuery:
    name: str
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class LightCommand:
    enabled: bool


@dataclass(frozen=True)
class CameraSnapshot:
    data: bytes
    modified_at: float | None


@dataclass(frozen=True)
class DeviceScreenSnapshot:
    data: bytes
    etag: str | None
    width: int
    height: int


def printer_url(value):
    value = str(value or "").strip().strip('"')
    if not value:
        raise ConnectionSettingsError('Printer address missing. Set "host" in plugin Config or add an address to the selected U1 preset.')
    if "://" not in value:
        value = "http://" + value
    try:
        parts = urlsplit(value)
        parts.port
    except ValueError as error:
        raise ConnectionSettingsError("The printer address contains an invalid host or port.") from error
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment
            or parts.path not in ("", "/") or any(c.isspace() for c in value)):
        raise ConnectionSettingsError("Use an HTTP or HTTPS printer address without a path or credentials.")
    return value.rstrip("/")


NETWORK_TIMEOUT = 2


class NetworkOperation:
    """An elapsed deadline that interrupts socket I/O, including buffered reads."""

    def __init__(self, timeout, deadline=None):
        self.deadline = time.monotonic() + timeout
        if deadline is not None:
            self.deadline = min(self.deadline, deadline)
        self.lock = threading.Lock()
        self.sockets = []
        self.stopped = False
        self.timer = threading.Timer(max(0, self.deadline - time.monotonic()), self.cancel)
        self.timer.daemon = True
        self.timer.start()

    def remaining(self):
        with self.lock:
            remaining = self.deadline - time.monotonic()
            if self.stopped or remaining <= 0:
                raise TimeoutError("Printer operation expired or was cancelled")
            return remaining

    def track(self, sock):
        if sock is None:
            raise OSError("Printer socket is closed")
        with self.lock:
            self.sockets.append(sock)
            stopped = self.stopped
        if stopped:
            self.interrupt(sock)
            sock.close()
        self.remaining()
        return sock

    @staticmethod
    def interrupt(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def cancel(self):
        with self.lock:
            self.stopped = True
            sockets = list(self.sockets)
        for sock in sockets:
            self.interrupt(sock)

    def finish(self):
        self.timer.cancel()
        self.timer.join()
        if self.stopped:
            for sock in self.sockets:
                sock.close()

    def connect(self, host, port, secure=False):
        # The OS resolver is synchronous and cannot be interrupted portably. Check
        # the deadline immediately after it returns; never open a late connection.
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        self.remaining()
        error = OSError("Printer address did not resolve")
        for family, kind, protocol, _, address in addresses:
            sock = self.track(socket.socket(family, kind, protocol))
            try:
                sock.settimeout(self.remaining())
                sock.connect(address)
                if secure:
                    # Register the SSLSocket before the handshake. wrap_socket
                    # transfers ownership of the raw descriptor to this socket.
                    sock = self.track(ssl.create_default_context().wrap_socket(
                        sock, server_hostname=host, do_handshake_on_connect=False))
                    sock.settimeout(self.remaining())
                    sock.do_handshake()
                self.remaining()
                return sock
            except OSError as failure:
                sock.close()
                error = failure
                self.remaining()
        raise error


class _CameraResponseTooLarge(InvalidResponse):
    def __init__(self):
        super().__init__("Camera response is too large.")


class _CameraFrameBuffer(frame_buffer):
    """Reject oversized frames before reading their payloads.

    Uses private frame-buffer internals; recheck read order when upgrading
    websocket-client. recv() checks happen after frame and message buffering.
    """

    RESPONSE_LIMIT = 512_000
    DATA_OPCODES = (websocket.ABNF.OPCODE_TEXT, websocket.ABNF.OPCODE_BINARY,
                    websocket.ABNF.OPCODE_CONT)

    def __init__(self, recv_fn, skip_utf8_validation):
        super().__init__(recv_fn, skip_utf8_validation)
        self.message_bytes = 0

    def recv_length(self):
        super().recv_length()
        # recv_frame calls this before reading either the mask or payload.
        if (self.length > self.RESPONSE_LIMIT
                or (self.header[4] in self.DATA_OPCODES
                    and self.message_bytes + self.length > self.RESPONSE_LIMIT)):
            raise _CameraResponseTooLarge()

    def recv_frame(self):
        frame = super().recv_frame()
        if frame.opcode in self.DATA_OPCODES:
            self.message_bytes = 0 if frame.fin else self.message_bytes + len(frame.data)
        return frame


class CameraWebSocket(websocket.WebSocket):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.frame_buffer = _CameraFrameBuffer(
            self._recv, kwargs.get("skip_utf8_validation", False))

    def recv_frame(self):
        try:
            return super().recv_frame()
        except _CameraResponseTooLarge:
            # An unread oversized payload cannot be reused as another header.
            self.shutdown()
            raise


class HttpClient:
    def __init__(self, address, api_key=""):
        self.address = printer_url(address)
        self.parts = urlsplit(self.address)
        self.api_key = api_key
        self.ws = None
        self.request_id = 0
        self.operation_lock = threading.Lock()
        self.operations = set()
        self.closed = False

    @contextmanager
    def operation(self, *, deadline=None):
        with self.operation_lock:
            deadlines = [active.deadline for active in self.operations]
            if deadline is not None:
                deadlines.append(deadline)
            operation = NetworkOperation(NETWORK_TIMEOUT, min(deadlines, default=None))
            if self.closed:
                operation.cancel()
            self.operations.add(operation)
        try:
            operation.remaining()
            yield operation
            operation.remaining()
        except Exception:
            operation.remaining()
            raise
        finally:
            operation.finish()
            with self.operation_lock:
                self.operations.discard(operation)
            self.close_websocket_if_idle()

    def start_monitor(self) -> None:
        try:
            with self.operation() as operation:
                if self.ws is None:
                    url = self.websocket_url()
                    sock = operation.connect(self.parts.hostname,
                                             self.parts.port or (443 if self.parts.scheme == "https" else 80),
                                             self.parts.scheme == "https")
                    try:
                        self.ws = websocket.create_connection(
                            url, socket=sock, timeout=operation.remaining(),
                            suppress_origin=True, http_no_proxy=["*"], redirect_limit=0,
                            class_=CameraWebSocket,
                        )
                    except BaseException:
                        sock.close()
                        raise
                operation.track(self.ws.sock)
                self.request_id += 1
                request_id = self.request_id
                self.ws.settimeout(operation.remaining())
                self.ws.send(json.dumps({"jsonrpc": "2.0", "id": request_id,
                                         "method": "camera.start_monitor",
                                         "params": {"domain": "lan", "interval": 0}}))
                while True:
                    self.ws.settimeout(operation.remaining())
                    raw = self.ws.recv()
                    operation.remaining()
                    if len(raw) > 512_000:
                        raise _CameraResponseTooLarge()
                    reply = json.loads(raw)
                    if not isinstance(reply, dict):
                        raise InvalidResponse("The camera monitor returned an invalid response.")
                    if reply.get("id") == request_id:
                        if "error" in reply:
                            raise CameraMonitorRejected("Printer rejected camera monitoring.")
                        return
        except Exception:
            # Receive has left its selector; discard the failed socket before retrying.
            with self.operation_lock:
                ws, self.ws = self.ws, None
            if ws is not None:
                ws.close(timeout=0)
            raise

    def close(self) -> None:
        with self.operation_lock:
            self.closed = True
            operations = list(self.operations)
        for operation in operations:
            operation.cancel()
        self.close_websocket_if_idle()

    def close_websocket_if_idle(self):
        # Keep descriptors open until recv leaves its selector. Closing one from
        # another thread can silently remove its event on macOS and strand recv.
        with self.operation_lock:
            ws = self.ws if self.closed and not self.operations else None
            if ws is not None:
                self.ws = None
        if ws is not None:
            ws.close(timeout=0)

    def query_objects(self, *objects: ObjectQuery) -> dict:
        query = "&".join(quote(obj.name, safe="") +
                         ("=" + quote(",".join(obj.fields), safe=",") if obj.fields else "")
                         for obj in objects)
        result = self._query("/printer/objects/query?" + query)
        status = result.get("status") if isinstance(result, dict) else None
        if not isinstance(status, dict) or any(value is not None and not isinstance(value, dict)
                                               for value in status.values()):
            raise InvalidResponse("Printer returned invalid status objects.")
        return status

    def file_metadata(self, filename: str) -> dict:
        return self._query("/server/files/metadata?filename=" + quote(filename, safe=""))

    def set_light(self, command: LightCommand) -> None:
        if type(command.enabled) is not bool:
            raise ValueError("Light state must be on or off.")
        self._query("/printer/gcode/script", {
            "script": "SET_LED LED=cavity_led WHITE=%d SYNC=0" % command.enabled,
        })

    def camera_video_offer(self):
        result = self._query("/server/webcams/list")
        webcams = result.get("webcams") if isinstance(result, dict) else None
        if not isinstance(webcams, list) or not any(
            isinstance(camera, dict) and camera.get("enabled") is True
            and camera.get("name") == "case" and camera.get("service") == "webrtc-camerastreamer"
            and camera.get("stream_url") == "/webcam/webrtc"
            for camera in webcams
        ):
            return None
        offer = self.json("/webcam/webrtc", {"type": "request", "keepAlive": True})
        if isinstance(offer, dict) and offer.get("error") == "max clients reached":
            raise VideoClientLimit()
        if (not isinstance(offer, dict) or offer.get("type") != "offer"
                or not isinstance(offer.get("id"), str) or not 0 < len(offer["id"]) <= 128
                or not isinstance(offer.get("sdp"), str) or not offer["sdp"].startswith("v=0")
                or len(offer["sdp"]) > 32_768):
            return None
        return {"id": offer["id"], "sdp": offer["sdp"]}

    def camera_video_answer(self, session, sdp):
        result = self.json("/webcam/webrtc", {"type": "answer", "id": session, "sdp": sdp})
        if not isinstance(result, dict) or result.get("type") != "ok":
            raise InvalidResponse("The camera rejected the video connection.")

    def camera_snapshot(self) -> CameraSnapshot:
        data, modified = self.request("/server/files/camera/monitor.jpg?cacheBust=" + str(time.time_ns()),
                                      limit=4_000_000)
        if not data.startswith(b"\xff\xd8"):
            raise InvalidResponse("The camera did not return a JPEG image.")
        modified_at = None
        if modified:
            try:
                modified_at = email.utils.parsedate_to_datetime(modified).timestamp()
            except (TypeError, ValueError, OverflowError):
                raise InvalidResponse("Camera returned an invalid image timestamp.")
        return CameraSnapshot(data, modified_at)

    def supports_device_screen(self) -> bool:
        try:
            result = self._query("/server/webcams/list")
        except HttpStatusError as error:
            if error.status == 404:
                return False
            raise
        webcams = result.get("webcams") if isinstance(result, dict) else None
        if not isinstance(webcams, list):
            raise InvalidResponse("Printer returned an invalid webcam list.")
        return any(isinstance(camera, dict) and camera.get("name") == "gui"
                   and camera.get("enabled") is True and camera.get("service") == "iframe"
                   and camera.get("stream_url") == "/screen/"
                   and camera.get("snapshot_url") == "/screen/snapshot" for camera in webcams)

    def device_screen_snapshot(self, etag=None) -> DeviceScreenSnapshot | None:
        data, next_etag, status = self._request(
            "/screen/snapshot?ts=" + str(time.time_ns()), limit=1_000_000,
            request_headers={"If-None-Match": etag} if etag else None,
            response_header="ETag", success_statuses=(200, 304),
        )
        if status == 304 and etag:
            return None
        if (len(data) < 45 or not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
                or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")):
            raise InvalidResponse("The printer screen did not return a PNG image.")
        width, height = (int.from_bytes(data[offset:offset + 4], "big") for offset in (16, 20))
        if not (0 < width <= 1920 and 0 < height <= 1080):
            raise InvalidResponse("The printer screen returned invalid dimensions.")
        if next_etag and (len(next_etag) > 256 or not next_etag.isascii() or not next_etag.isprintable()):
            next_etag = None
        return DeviceScreenSnapshot(data, next_etag, width, height)

    def touch_device_screen(self, phase, x, y, *, deadline=None):
        self._request(f"/screen/touch?a={phase}&x={x}&y={y}", method="POST",
                      success_statuses=(200, 204), deadline=deadline)

    def websocket_url(self) -> str:
        suffix = ""
        if self.api_key:
            token = self._query("/access/oneshot_token")
            suffix = "?token=" + quote(token, safe="")
        scheme = "wss" if self.parts.scheme == "https" else "ws"
        return scheme + "://" + self.parts.netloc + "/websocket" + suffix

    def _query(self, path, payload=None):
        result = self.json(path, payload)
        if not isinstance(result, dict):
            raise InvalidResponse("Printer returned an invalid response.")
        if "error" in result:
            raise RuntimeError("Printer rejected the request.")
        if "result" not in result:
            raise InvalidResponse("Printer returned an invalid response.")
        return result["result"]

    def request(self, path, payload=None, limit=512_000):
        data, modified, _ = self._request(path, payload, limit)
        return data, modified

    def _request(self, path, payload=None, limit=512_000, *, method=None,
                 request_headers=None, response_header="Last-Modified", success_statuses=(200,), deadline=None):
        connection_type = (http.client.HTTPSConnection if self.parts.scheme == "https"
                           else http.client.HTTPConnection)
        conn = connection_type(self.parts.hostname, self.parts.port, timeout=2)
        headers = {"Cache-Control": "no-cache"}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if request_headers:
            headers.update(request_headers)
        try:
            with self.operation(deadline=deadline) as operation:
                def connect():
                    conn.sock = operation.connect(self.parts.hostname,
                                                  self.parts.port or conn.default_port,
                                                  self.parts.scheme == "https")
                conn.connect = connect
                conn.request(method or ("POST" if body is not None else "GET"), path, body, headers)
                response = conn.getresponse()
                try:
                    if response.status in (401, 403):
                        raise AccessDenied("The printer denied access. Check its connection settings.")
                    if response.status not in success_statuses:
                        raise HttpStatusError(response.status)
                    data = response.read(limit + 1)
                    operation.remaining()
                    if len(data) > limit:
                        raise InvalidResponse("Printer response is too large.")
                    return data, response.getheader(response_header), response.status
                finally:
                    response.close()
        except http.client.HTTPException:
            raise InvalidResponse("Printer returned an invalid HTTP response.") from None
        finally:
            conn.close()

    def json(self, path, payload=None):
        data, _ = self.request(path, payload)
        try:
            return json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise InvalidResponse("Printer returned invalid JSON.") from None
