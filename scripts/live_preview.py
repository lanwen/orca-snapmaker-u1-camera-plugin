"""Serve the built Orca page and connect it to one printer from a local browser."""

import argparse
from collections import OrderedDict
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Empty
import re
import sys
import threading
import tomllib
from types import ModuleType, SimpleNamespace

from prepare_screenshots import authorize_preview_scripts


ROOT = Path(__file__).resolve().parents[1]
MAX_PENDING_MESSAGES = 32
BRIDGE = """
<script>
(() => {
  const session = crypto.randomUUID();
  const stream = new EventSource('/events/' + session);
  let connected = false;
  let receive;
  let pending = Promise.resolve();
  let waiting;
  function send(message) {
    pending = pending.then(() => fetch('/messages/' + session, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(message)
    })).catch(() => {});
  }
  window.orca = {
    onMessage(callback) { receive = callback; },
    postMessage(message) {
      if (stream.readyState === EventSource.OPEN) send(message);
      else if (!connected) waiting = message;
    }
  };
  stream.onmessage = ({ data }) => receive?.(JSON.parse(data));
  stream.onopen = () => {
    if (connected) receive?.({ type: 'selection_changed' });
    else if (waiting) send(waiting);
    waiting = undefined;
    connected = true;
  };
})();
</script>
"""


def load_plugin():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    path = ROOT / "dist" / (project["name"] + "_any.py")
    if not path.is_file():
        raise SystemExit("Build the plugin before starting the live preview.")
    orca = ModuleType("orca")
    orca.pages = SimpleNamespace(PagesPluginCapabilityBase=object)
    orca.base = object
    orca.plugin = lambda cls: cls
    sys.modules["orca"] = orca
    spec = importlib.util.spec_from_file_location("u1_preview_plugin", path)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


class PreviewMessages:
    def __init__(self):
        self.pending = OrderedDict()
        self.ready = threading.Condition()
        self.closed = False

    def put(self, message):
        screen = message.get("device_screen")
        if "image" in message:
            key = "camera"
        elif isinstance(screen, dict) and "image" in screen:
            key = "device_screen"
        else:
            key = object()

        with self.ready:
            if self.closed:
                return
            self.pending.pop(key, None)
            if len(self.pending) == MAX_PENDING_MESSAGES:
                # Ending the stream lets the browser rebuild its session on reconnect.
                self.closed = True
                self.pending.clear()
            else:
                self.pending[key] = message
            self.ready.notify()

    def get(self, timeout):
        with self.ready:
            if not self.ready.wait_for(lambda: self.pending or self.closed, timeout):
                raise Empty
            return None if self.closed else self.pending.popitem(last=False)[1]


class PreviewSession:
    def __init__(self, plugin, config):
        self.messages = PreviewMessages()
        self.lock = threading.Lock()
        self.page = plugin.U1Page()
        self.page.get_config = lambda: config
        self.page.post_message = self.messages.put
        self.page.get_ui()

    def send(self, message):
        with self.lock:
            if self.page is not None:
                self.page.on_message(message)

    def close(self):
        with self.lock:
            self.page.on_unload()
            self.page = None


class PreviewServer(ThreadingHTTPServer):
    def __init__(self, port, plugin, config):
        super().__init__(("127.0.0.1", port), PreviewHandler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.plugin = plugin
        self.config = json.dumps(config)
        self.sessions = {}
        self.lock = threading.Lock()
        html = plugin.PAGE.replace("</head>", BRIDGE + "</head>", 1)
        html = html.replace("default-src 'none';", "default-src 'none'; connect-src 'self';", 1)
        self.html = authorize_preview_scripts(html).encode()


class PreviewHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_request(self, *args):
        pass

    def reply(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority:
            self.send_error(403)
        elif self.path == "/":
            self.reply(self.server.html, "text/html; charset=utf-8")
        elif match := re.fullmatch(r"/events/([0-9a-f-]{36})", self.path):
            self.events(match[1])
        else:
            self.send_error(404)

    def events(self, token):
        with self.server.lock:
            if token in self.server.sessions:
                self.send_error(409)
                return
            session = PreviewSession(self.server.plugin, self.server.config)
            self.server.sessions[token] = session
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            while True:
                try:
                    message = session.messages.get(timeout=2)
                    if message is None:
                        break
                    line = "data: " + json.dumps(message) + "\n\n"
                except Empty:
                    line = ": keepalive\n\n"
                self.wfile.write(line.encode())
        except OSError:
            pass
        finally:
            with self.server.lock:
                del self.server.sessions[token]
            session.close()

    def do_POST(self):
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != "http://" + self.server.authority):
            self.send_error(403)
            return
        match = re.fullmatch(r"/messages/([0-9a-f-]{36})", self.path)
        with self.server.lock:
            session = self.server.sessions.get(match[1]) if match else None
        if session is None:
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 65_536:
                raise ValueError
            message = json.loads(self.rfile.read(length))
            if not isinstance(message, dict):
                raise ValueError
        except (ValueError, OSError):
            self.send_error(400)
            return
        session.send(message)
        self.reply(b"", "text/plain")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--printer", required=True, help="Printer address or URL")
    parser.add_argument("--device-screen", action="store_true", help="Enable the extended firmware screen")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default: 8765)")
    args = parser.parse_args()
    plugin = load_plugin()
    try:
        address = plugin.printer_url(args.printer)
    except plugin.ConnectionSettingsError as error:
        parser.error(str(error))
    config = {"host": address, "device_screen": args.device_screen}
    with PreviewServer(args.port, plugin, config) as server:
        print(f"Live printer preview: http://{server.authority}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
