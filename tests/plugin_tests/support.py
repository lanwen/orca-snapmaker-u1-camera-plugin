import importlib.util
import json
import sys
import time
import types
from http.server import BaseHTTPRequestHandler
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
orca = types.ModuleType("orca")
orca.pages = types.SimpleNamespace(PagesPluginCapabilityBase=object)
orca.base = object
orca.plugin = lambda cls: cls
orca.LifecycleEvent = types.SimpleNamespace(DeviceSelected="device", PresetSelected="preset", PresetSaved="saved")
sys.modules["orca"] = orca
spec = importlib.util.spec_from_file_location("plugin", ROOT / "dist" / "orca-snapmaker-u1-camera-plugin_any.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


class Endpoint(BaseHTTPRequestHandler):
    modified = "Thu, 01 Jan 1970 00:00:00 GMT"
    requests = []
    payloads = []
    status_code = 200
    status_body = None
    webcams = []

    def do_GET(self):
        self.requests.append((self.path, self.headers.get("X-Api-Key")))
        self.send_response(self.status_code if self.path.startswith("/printer/objects/query?") else
                           302 if self.path == "/redirect" else 401 if self.path == "/denied" else 200)
        if self.path == "/redirect":
            self.send_header("Location", "http://example.com")
        self.send_header("Last-Modified", self.modified)
        self.end_headers()
        if self.path.startswith("/server/files"):
            self.wfile.write(b"\xff\xd8test-jpeg")
        elif self.path == "/large":
            self.wfile.write(b"123456")
        elif self.path == "/server/webcams/list":
            self.wfile.write(json.dumps({"result": {"webcams": self.webcams}}).encode())
        elif self.path.startswith("/printer/objects/query?") and self.status_body is not None:
            self.wfile.write(self.status_body)
        elif self.path.startswith("/printer/objects/query?"):
            self.wfile.write(json.dumps({"result": {"status": {
                "print_stats": {"state": "standby"},
                "led cavity_led": {"color_data": [[0, 0, 0, 1]]},
            }}}).encode())
        else:
            self.wfile.write(b'{"result":"token"}')

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.payloads.append(payload)
        self.requests.append((self.path, self.headers.get("X-Api-Key"), self.headers.get("Content-Type")))
        self.send_response(200)
        self.end_headers()
        if self.path == "/webcam/webrtc":
            result = ({"type": "offer", "id": "session", "sdp": "v=0\r\n"}
                      if payload["type"] == "request" else {"type": "ok"})
            self.wfile.write(json.dumps(result).encode())
            return
        self.wfile.write(json.dumps({"result": payload}).encode())

    def log_message(self, *args):
        pass


def eventually(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert predicate(), 'Worker did not reach expected state'


def estimate_status():
    return {"print_stats": {"state": "printing", "filename": "part.gcode",
                            "print_duration": 3000, "total_duration": 3100,
                            "info": {"current_layer": 30, "total_layer": 100}},
            "display_status": {"progress": .36},
            "virtual_sdcard": {"progress": .30966, "file_position": 300, "file_size": 1000},
            "gcode_move": {"speed_factor": 1}}
