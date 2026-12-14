"""Review prepared print states in an isolated Chrome session, without a server."""

import argparse
import base64
import errno
from contextlib import contextmanager
import html
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.request

import websocket

from prepare_screenshots import PREVIEW_LABELS, ROOT, find_browser


# Cold Linux startup can spend more than ten seconds waiting on I/O.
BROWSER_STARTUP_TIMEOUT = 30


class DevTools:
    def __init__(self, connection):
        self.connection = connection
        self.request_id = 0

    def call(self, method, params=None):
        self.request_id += 1
        self.connection.send(json.dumps({"id": self.request_id, "method": method, "params": params or {}}))
        while True:
            reply = json.loads(self.connection.recv())
            if reply.get("id") == self.request_id:
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply.get("result", {})

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if result.get("exceptionDetails"):
            raise RuntimeError(result["exceptionDetails"])
        return result["result"].get("value")

    def wait_for(self, expression):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.evaluate(expression):
                return
            time.sleep(.05)
        raise RuntimeError("Preview did not become ready: " + expression)

    def screenshot(self, path, full=False):
        if full:
            data = self.call("Page.captureScreenshot", {"format": "png"})["data"]
            Path(path).write_bytes(base64.b64decode(data))
            return
        clip = self.evaluate("""(() => {
          const stats = document.querySelector('#stats');
          const r = (stats.getClientRects().length ? stats : document.querySelector('.viewer')).getBoundingClientRect();
          const islands = document.querySelector('.fan-islands')?.getBoundingClientRect();
          const top = islands ? Math.min(r.top, islands.top) : r.top;
          return {x:r.x, y:top, width:r.width, height:r.bottom-top, scale:1};
        })()""")
        data = self.call("Page.captureScreenshot", {"format": "png", "clip": clip})["data"]
        Path(path).write_bytes(base64.b64decode(data))


def _signal_browser(process, *, kill=False):
    try:
        if os.name == "posix":
            # Popen creates this session; never signal a shared browser process group.
            os.killpg(process.pid, signal.SIGKILL if kill else signal.SIGTERM)
        elif process.poll() is None:
            process.kill() if kill else process.terminate()
    except ProcessLookupError:
        pass


def _stop_browser(process, connection):
    if connection is not None:
        try:
            connection.settimeout(1)
            # Browser.close can disconnect without replying. Wait for exit, not a CDP response.
            connection.send(json.dumps({"id": 0, "method": "Browser.close"}))
        except (OSError, websocket.WebSocketException):
            pass  # A lost transport still needs the bounded process shutdown below.
        finally:
            try:
                connection.close()
            except (OSError, websocket.WebSocketException):
                pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _signal_browser(process)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _signal_browser(process, kill=True)
            process.wait(timeout=5)
    if os.name == "posix":
        # The parent can exit before its profile-writing children. Drain our own group too.
        _signal_browser(process)
        deadline = time.monotonic() + 1
        while True:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            if time.monotonic() >= deadline:
                _signal_browser(process, kill=True)
                break  # Killed children can remain zombies briefly, but cannot write files.
            time.sleep(.05)


def _remove_profile(profile):
    deadline = time.monotonic() + 5
    while True:
        try:
            shutil.rmtree(profile)
            return
        except FileNotFoundError:
            if not Path(profile).exists():
                return
            raise
        except OSError as error:
            if error.errno not in {errno.ENOTEMPTY, errno.EBUSY} or time.monotonic() >= deadline:
                raise
            time.sleep(.05)


@contextmanager
def browser():
    profile = tempfile.mkdtemp(prefix="u1-preview-browser-")
    process = connection = failure = None
    try:
        with tempfile.TemporaryFile() as log:
            executable = find_browser()
            process = subprocess.Popen([
                executable, "--headless", "--enable-logging=stderr", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-sync", "--hide-scrollbars",
                "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank",
            ], stdout=log, stderr=log, start_new_session=os.name == "posix")
            port_file = Path(profile) / "DevToolsActivePort"
            deadline = time.monotonic() + BROWSER_STARTUP_TIMEOUT
            while True:
                try:
                    port, separator, _ = port_file.read_text().partition("\n")
                    if separator and port.isdecimal():
                        break
                except FileNotFoundError:
                    pass
                exit_code = process.poll()
                if exit_code is not None or time.monotonic() >= deadline:
                    log.seek(0)
                    reason = f"exit code {exit_code}" if exit_code is not None else f"DevTools startup timed out after {BROWSER_STARTUP_TIMEOUT}s"
                    raise RuntimeError(f"Chrome failed to start ({executable}; {reason}): " +
                                       log.read().decode(errors="replace")[-2000:])
                time.sleep(.05)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=10) as response:
                tabs = json.load(response)
            target = next(tab for tab in tabs if tab["type"] == "page" and tab["url"] == "about:blank")
            connection = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=10,
                                                     suppress_origin=True, http_no_proxy=["*"])
            yield DevTools(connection)
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            if process is not None:
                _stop_browser(process, connection)
            _remove_profile(profile)
        except Exception as error:
            note = f"Browser cleanup failed for {profile}: {error!r}"
            if failure is not None:
                failure.add_note(note)
            else:
                error.add_note(note)
                raise


def seek(client, milliseconds):
    client.evaluate(f"document.getAnimations().filter(a => a instanceof CSSAnimation).forEach(a => {{a.pause(); a.currentTime={milliseconds}}})")


def motion_style(client):
    return client.evaluate("""(() => {
      const fill = document.querySelector('#progress-fill');
      const s = getComputedStyle(fill, '::after');
      return {animation:s.animationName, transform:s.transform, duration:parseFloat(s.animationDuration)*1000,
        gradient:s.backgroundImage, clipped:getComputedStyle(fill).overflow === 'hidden'};
    })()""")


def check_alignment(rows):
    for field, axes in (("bar", ("x", "y", "width")), ("estimate", ("y", "height")), ("status", ("y",))):
        visible = [
            row for row in rows
            if row.get(field)
            and (field != "bar" or not row.get("completeBeside"))
            and (field != "status" or row["bar"])
        ]
        for axis in axes:
            coordinates = {
                round(row[field][axis] - (row.get("footerBottom", 0) if axis == "y" else 0), 1)
                for row in visible
            }
            if len(coordinates) > 1:
                raise ValueError(f"{field} {axis} differs between states")


def check_toolheads(client):
    result = client.evaluate("""(async () => {
      const wait = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const errors = [];
      const root = document.querySelector('#hardware-stat');
      const tabs = root.querySelectorAll('.index-tab');
      if (tabs.length !== 4) errors.push('Four toolhead tabs are required');
      const fixture = window.previewDriver.sample;
      await window.previewDriver.withSamples(async update => {
      const checkTemperatures = () => {
        const bed = root.querySelector('.bed-temperature').getBoundingClientRect();
        const nozzleValue = root.querySelector('.current-temperature .temperature-current').getBoundingClientRect();
        if (bed.right >= nozzleValue.left) errors.push('Bed and nozzle temperatures are not in separate columns');
        const bedLabel = root.querySelector('#bed-label').getBoundingClientRect();
        const bedValue = root.querySelector('.bed-temperature .temperature-current').getBoundingClientRect();
        const bedTarget = root.querySelector('.bed-temperature .temperature-target > :not(sub)')?.getBoundingClientRect();
        if (Math.abs((bedTarget?.top ?? bedValue.top) - bedLabel.bottom) > 1) errors.push('Bed label is not adjacent to temperature');
        for (const heater of root.querySelectorAll('.heater-temperature')) {
          const current = heater.querySelector('.temperature-current').getBoundingClientRect();
          const heating = heater.querySelector('sup')?.getBoundingClientRect();
          const cooling = heater.querySelector('sub')?.getBoundingClientRect();
          if (heating && heating.bottom > current.top + 1) errors.push('Heating target is not above current temperature');
          if (cooling && cooling.top < current.bottom - 1) errors.push('Cooling target is not below current temperature');
        }
      };
      for (const id of [0, 1, 2, 3]) {
        const stats = structuredClone(fixture);
        stats.tools.forEach((tool, i) => { tool.state = i === id ? 'connected' : 'parked'; });
        stats.tools[id].heater = {temperature:157, target:210};
        stats.bed = {temperature:45, target:60};
        await update(stats);
        checkTemperatures();
        const cavity = root.querySelector('#cavity-value')?.parentElement.getBoundingClientRect();
        const bedDivider = root.querySelector('.bed-temperature').getBoundingClientRect();
        const toolTemperature = root.querySelector('.current-temperature .temperature-current').getBoundingClientRect();
        if (!cavity || cavity.left <= bedDivider.right + 5 || cavity.right >= toolTemperature.left ||
            Math.abs(id < 2 ? cavity.bottom - bedDivider.bottom : cavity.top - bedDivider.top) > 1) {
          errors.push('Cavity temperature does not align with the divider for toolhead ' + (id + 1));
        }
        if (root.querySelector('.chosen .index-tab')?.dataset.tool !== String(id)) errors.push('Wrong active tab');
        for (const dot of root.querySelectorAll('.head-state.dot')) {
          const bounds = dot.getBoundingClientRect();
          const circle = getComputedStyle(dot, '::after');
          const style = getComputedStyle(dot);
          if (style.backgroundColor !== 'rgba(0, 0, 0, 0)' || style.boxShadow !== 'none') errors.push('Status circle has an opaque surround');
          const border = circle.boxSizing === 'border-box' ? 0 : 2 * parseFloat(circle.borderWidth);
          const width = parseFloat(circle.width) + border;
          const height = parseFloat(circle.height) + border;
          if (Math.abs(width - height) > 0.1 || Math.abs(width - bounds.width) > 0.1 ||
              Math.abs(height - bounds.height) > 0.1) errors.push('Status circle is distorted or off-center');
        }
        const trace = root.querySelector('.trace-draw');
        if (!trace || getComputedStyle(trace).animationName === 'none') errors.push('Tool change did not draw a path');
        const temperature = root.querySelector('.current-temperature .temperature-current').getBoundingClientRect();
        const origin = root.getBoundingClientRect();
        const end = trace.getPointAtLength(trace.getTotalLength() - 3);
        const bed = root.querySelector('.bed-temperature').getBoundingClientRect();
        const bedLine = bed.right + 5;
        if (Math.abs(end.x - (bedLine - origin.x)) > 1 ||
            Math.abs(end.y - (temperature.y + temperature.height/2 - origin.y)) > 1) errors.push('Trace does not meet bed surface');
        const nozzle = root.querySelector('.chosen .index-tab').getBoundingClientRect();
        if (Math.abs(nozzle.y + nozzle.height/2 - temperature.y - temperature.height/2) > 1 ||
            Math.abs(trace.getBBox().height - 6) > 0.1) errors.push('Nozzle temperature connector is not horizontal');
        if (Math.abs(nozzle.left - 4 - temperature.right - 15) > 1) errors.push('Nozzle temperature clearance is not constant');
        stats.tools[id].heater = {temperature:240, target:210};
        stats.bed = {temperature:70, target:60};
        await update(stats);
        checkTemperatures();
        const before = root.querySelector('.current-temperature .temperature-current').getBoundingClientRect();
        stats.tools[id].heater = {temperature:9, target:0};
        await update(stats);
        const after = root.querySelector('.current-temperature .temperature-current').getBoundingClientRect();
        if (Math.abs(before.right - after.right) > 1) errors.push('Temperature width changed nozzle clearance');
        if (id === 1) {
          const tab = root.querySelector('.chosen .index-tab');
          tab.focus(); await wait();
          if (getComputedStyle(root.querySelector('[data-tool="0"] + .filament')).visibility !== 'visible') errors.push('Focus did not reveal parked filament');
          for (const temperature of root.querySelectorAll('.parked-temperature')) {
            const bounds = temperature.getBoundingClientRect();
            const tabBounds = temperature.parentElement.querySelector('.index-tab').getBoundingClientRect();
            if (getComputedStyle(temperature).visibility !== 'visible') errors.push('Focus did not reveal parked temperature');
            if (Math.abs(tabBounds.left - bounds.right - 8.25) > 1 || Math.abs(bounds.y + bounds.height/2 - tabBounds.y - tabBounds.height/2) > 1) errors.push('Parked temperature is not aligned with its toolhead');
          }
          tab.click(); await wait();
          if (tab.getAttribute('aria-expanded') !== 'true') errors.push('Tap did not open tool details');
          tab.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true})); await wait();
          if (getComputedStyle(root.querySelector('.chosen .tool-tooltip')).visibility !== 'hidden') errors.push('Escape did not dismiss tool details');
          tab.blur();
        }
        stats.tools[id].state = 'changing';
        await update(stats);
        if (!root.querySelector('.chosen .head-state')?.textContent.includes('↻')) errors.push('Missing change indicator');
        if (root.querySelector('.trace-shimmer')) errors.push('Changing head is shown as connected');
      }
      await update({state:'unavailable'});
      if (root.getClientRects().length) errors.push('Offline hardware information is visible');
      });
      return errors;
    })()""")
    if result:
        raise ValueError('; '.join(result))


def check_hover_escape(client):
    client.evaluate("document.activeElement?.blur()")
    client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", "x":0, "y":0})
    client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
    if not client.evaluate("Array.from(document.querySelectorAll('.parked-temperature')).every(node => getComputedStyle(node).visibility === (node.classList.contains('changing') ? 'visible' : 'hidden'))"):
        raise ValueError("Only changing inactive temperatures should remain visible without hover")
    tab = client.evaluate("(() => { const r=document.querySelector('.chosen .index-tab').getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()")
    client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", **tab})
    client.wait_for("getComputedStyle(document.querySelector('.chosen .tool-tooltip')).visibility === 'visible'")
    client.call("Input.dispatchKeyEvent", {"type":"keyDown", "key":"Escape", "code":"Escape"})
    client.call("Input.dispatchKeyEvent", {"type":"keyUp", "key":"Escape", "code":"Escape"})
    client.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    hidden = client.evaluate("getComputedStyle(document.querySelector('.chosen .tool-tooltip')).visibility === 'hidden'")
    client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", "x":0, "y":0})
    client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
    if not hidden:
        raise ValueError("Escape does not dismiss a hover-only tooltip")


def check_tooltip_hover(client):
    client.evaluate("document.activeElement?.blur()")
    client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", "x":0, "y":0})
    client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
    tab = client.evaluate("(() => { const r=document.querySelector('.chosen .index-tab').getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()")
    client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", **tab})
    client.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    position = client.evaluate("""(() => {
      const tooltip=document.querySelector('.chosen .tool-tooltip');
      const r=tooltip.getBoundingClientRect(), stats=document.querySelector('#stats').getBoundingClientRect();
      const viewer = document.querySelector('.viewer').getBoundingClientRect();
      return {top:r.top, bottom:r.bottom, x:r.left+12, y:r.top+15,
        minTop:viewer.top + 4, expectedBottom:Math.max(stats.top - 4, viewer.top + 4 + r.height),
        cursor:getComputedStyle(document.querySelector('.chosen .index-tab')).cursor};
    })()""")
    if position["top"] < position["minTop"] - 1 or abs(position["bottom"] - position["expectedBottom"]) > 1:
        raise ValueError("Tooltip position does not fit the camera view")
    if position["cursor"] == "pointer":
        raise ValueError("Toolhead advertises a clickable action")
    for step in range(1, 13):
        fraction = step / 12
        client.call("Input.dispatchMouseEvent", {"type":"mouseMoved",
            "x":tab["x"] + (position["x"] - tab["x"]) * fraction,
            "y":tab["y"] + (position["y"] - tab["y"]) * fraction})
        client.evaluate("new Promise(resolve => setTimeout(resolve, 50))")
    client.evaluate("new Promise(resolve => setTimeout(resolve, 300))")
    if not client.evaluate("getComputedStyle(document.querySelector('.chosen .tool-tooltip')).visibility === 'visible'"):
        raise ValueError("Tooltip closes while moving the pointer into it")
    client.call("Input.dispatchMouseEvent", {"type":"mousePressed", "button":"left", "clickCount":1, "x":position["x"], "y":position["y"]})
    for step in range(1, 6):
        client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", "button":"left", "buttons":1, "x":position["x"]+step*20, "y":position["y"]})
        client.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
    client.call("Input.dispatchMouseEvent", {"type":"mouseReleased", "button":"left", "clickCount":1, "x":position["x"]+100, "y":position["y"]})
    if not client.evaluate("Boolean(getSelection().toString().trim())"):
        raise ValueError("Tooltip text cannot be selected")
    client.evaluate("getSelection().removeAllRanges()")
    client.call("Input.dispatchMouseEvent", {"type":"mouseMoved", "x":0, "y":0})
    client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")


def export_gif(client, destination, duration, ffmpeg):
    with tempfile.TemporaryDirectory(prefix="u1-preview-frames-") as directory:
        for frame in range(16):
            seek(client, frame * duration / 16)
            client.screenshot(Path(directory) / f"{frame:02d}.png")
        subprocess.run([
            ffmpeg, "-v", "error", "-y", "-framerate", str(16000 / duration),
            "-i", str(Path(directory) / "%02d.png"), "-filter_complex",
            "[0:v]split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse",
            "-loop", "0", str(destination),
        ], check=True, capture_output=True)


def scroll_to(client, selector):
    client.evaluate("""(async () => {
      document.querySelector(%s)?.scrollIntoView({block:'nearest'});
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    })()""" % json.dumps(selector))


def check_stats_hover(client):
    client.evaluate("document.activeElement.blur()")
    points = client.evaluate("""(() => {
      const panel=document.querySelector('#stats').getBoundingClientRect();
      const fans=document.querySelector('#stats .fan-islands')?.getBoundingClientRect();
      const points = [
        {x:panel.left-6, y:panel.top+panel.height/2},
        {x:panel.right+6, y:panel.top+panel.height/2},
        {x:panel.left+panel.width/2, y:panel.bottom+6}
      ];
      if (fans) {
        points.push(
          {x:fans.left+fans.width/2, y:fans.top-6},
          {x:fans.left-6, y:fans.top+fans.height/2},
          {x:fans.right+6, y:fans.top+fans.height/2},
          {x:fans.left+fans.width/2, y:(fans.bottom+panel.top)/2}
        );
      }
      const viewer = document.querySelector('.viewer').getBoundingClientRect();
      return points.filter(point => point.y >= viewer.top && point.y < viewer.bottom);
    })()""")
    for point in points:
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        if not client.evaluate("document.querySelector('#stats').matches(':hover')"):
            raise ValueError("Info hover surface breaks at an edge or between the fan islands and panel")
    client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})


def check_fan_hover(client):
    readings = "[...document.querySelectorAll('.fan-speed:has(.fan-tooltip)')]"
    visible = readings + ".map(e => getComputedStyle(e.querySelector('.fan-tooltip')).visibility === 'visible')"
    client.evaluate("document.activeElement.blur()")
    client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
    client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
    if any(client.evaluate(visible)):
        raise ValueError("Fan RPM is visible before hover")
    count = client.evaluate(readings + ".length")
    for index in range(count):
        target = readings + f"[{index}]"
        client.evaluate(target + ".scrollIntoView({block:'nearest'})")
        bounds = client.evaluate("(() => { const r=(" + target + ").getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+2}; })()")
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **bounds})
        expected = [index == fan for fan in range(count)]
        if client.evaluate(visible) != expected:
            raise ValueError("Hover must reveal only the specific fan's RPM")
        positioned = client.evaluate("""(() => {
          const tip=(%s).querySelector('.fan-tooltip').getBoundingClientRect();
          const panel=document.querySelector('#stats').getBoundingClientRect();
          const islands=document.querySelector('.fan-islands')?.getBoundingClientRect();
          if (tip.left < 0 || tip.right > innerWidth || tip.top < 0) return false;
          const island=document.querySelector('.fan-island')?.getBoundingClientRect();
          if (island && Math.abs(tip.height-island.height) > 1) return false;
          const islandGroup = document.querySelector('.fan-islands');
          if (islandGroup?.classList.contains('header-fans')) {
            const viewer = document.querySelector('.viewer').getBoundingClientRect();
            const top = islandGroup.contains(%s) ? islands.bottom + 8 : panel.top - tip.height - 8;
            return Math.abs(tip.top - Math.max(viewer.top + 4, top)) <= 1;
          }
          if (islands && islands.left - tip.width - 8 >= 8)
            return Math.abs(tip.right-islands.left+8) <= 1 && Math.abs(tip.top+tip.height/2-islands.top-islands.height/2) <= 1;
          return tip.bottom <= (islands ?? panel).top - 7 && Math.abs(tip.left-panel.left-16) <= 1;
        })()""" % (target, target))
        if not positioned:
            raise ValueError("Fan tooltip does not fit beside its associated overlay")
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
        client.evaluate(target + ".focus({preventScroll: true})")
        if client.evaluate(visible) != expected:
            raise ValueError("Keyboard focus must reveal only the specific fan's RPM")
        client.evaluate(target + ".blur()")
    client.evaluate(readings + "[0].focus()")
    for index in (1, 0):
        bounds = client.evaluate("(() => { const r=(" + readings + f"[{index}]" + ").getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+2}; })()")
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **bounds})
        if client.evaluate(visible) != [index == fan for fan in range(count)]:
            raise ValueError("Switching fans must replace the RPM tooltip immediately")
    client.evaluate("document.activeElement.blur()")
    client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})


def check_screen_touch(client):
    def point(selector, fraction=.5):
        return client.evaluate(f"""(() => {{
          const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
          return {{x: r.left + r.width * {fraction}, y: r.top + r.height / 2}};
        }})()""")

    def mouse(event, position):
        client.call("Input.dispatchMouseEvent", {"type": event, "button": "left", "clickCount": 1, **position})

    lock = point('#device-screen .lock')
    mouse("mousePressed", lock)
    mouse("mouseReleased", lock)
    unlocked = """document.querySelector('[aria-label="Printer touchscreen"]').getAttribute('aria-disabled') === 'false'"""
    if client.evaluate(unlocked):
        raise ValueError("A click must not unlock the printer screen")
    mouse("mousePressed", lock)
    client.wait_for(unlocked)
    mouse("mouseReleased", lock)

    image = client.evaluate("document.querySelector('#device-screen img').src")
    start = point('#device-screen .screen', .3)
    end = point('#device-screen .screen', .7)
    mouse("mousePressed", start)
    client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "buttons": 1, **end})
    mouse("mouseReleased", end)
    client.wait_for("document.querySelector('#device-screen img').src !== " + json.dumps(image))


def check_device_screen(client, state):
    client.evaluate("""(async () => {
      const card = document.querySelector('#device-screen');
      const collapse = card?.querySelector('[aria-label="Collapse printer screen"]');
      if (!collapse) return;
      collapse.click();
      await new Promise(resolve => requestAnimationFrame(resolve));
      const animations = card.querySelector('.screen-motion').getAnimations();
      await Promise.allSettled(animations.map(animation => animation.finished));
    })()""")
    if client.evaluate("innerWidth > 1080 && innerHeight > 550"):
        problem = client.evaluate("""(async () => {
          const header = document.querySelector('header');
          const summary = header.firstElementChild;
          const light = document.querySelector('#light');
          const card = document.querySelector('#device-screen');
          const layout = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const besideLight = () => {
            const pill = card.getBoundingClientRect();
            const lamp = light.getBoundingClientRect();
            return Math.abs(pill.top - lamp.top) <= 1 && pill.right <= lamp.left;
          };
          if (!besideLight()) return 'The desktop pill must start beside the Light control';
          summary.style.minWidth = (light.getBoundingClientRect().left - summary.getBoundingClientRect().left - 40) + 'px';
          await layout();
          const pill = card.getBoundingClientRect();
          const fellBelow = pill.top >= header.getBoundingClientRect().bottom &&
            Math.abs(pill.right - light.getBoundingClientRect().right) <= 1;
          summary.style.removeProperty('min-width');
          await layout();
          return fellBelow && besideLight() ? '' : 'The pill must follow available header space as the title grows and shrinks';
        })()""")
        if problem:
            raise ValueError(problem)
    client.evaluate("""document.querySelector('#device-screen [aria-label="Show printer screen"]')?.click()""")
    if state == "device-screen":
        client.wait_for("document.querySelector('#device-screen img')?.naturalWidth > 0")
        client.evaluate("""Promise.allSettled(document.querySelector('.screen-motion')
          .getAnimations({subtree:true}).map(animation => animation.finished))""")
        check_screen_touch(client)
    else:
        client.wait_for("Boolean(document.querySelector('#device-screen [role=status]'))")
    problem = client.evaluate("""(async () => {
      const card = document.querySelector('#device-screen');
      const viewer = document.querySelector('.viewer').getBoundingClientRect();
      const fits = () => {
        const {left, top, right, bottom} = card.getBoundingClientRect();
        return left >= viewer.left && top >= viewer.top &&
          right <= viewer.right && bottom <= Math.min(viewer.bottom, innerHeight);
      };
      if (!card || !fits()) return 'Printer screen does not fit in the camera view';
      const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
      const settleSize = async () => {
        await nextFrame();
        const animations = card.querySelector('.screen-motion')?.getAnimations() ?? [];
        await Promise.allSettled(animations.map(animation => animation.finished));
        return animations.length > 0;
      };
      await settleSize();
      const image = card.querySelector('img');
      if (image) {
        const center = element => {
          const rect = element.getBoundingClientRect();
          return (rect.top + rect.bottom) / 2;
        };
        const lockAligned = () =>
          Math.abs(center(card.querySelector('.lock .chip')) - center(card.querySelector('.status > span'))) <= 1;
        if (!lockAligned()) return 'Printer screen lock is misaligned with the help text';
        const width = image.getBoundingClientRect().width;
        const focus = card.querySelector('button[aria-label="Focus printer screen"]');
        focus.click();
        const animated = await settleSize();
        const rect = card.getBoundingClientRect();
        const centered = Math.abs((rect.left + rect.right) / 2 - innerWidth / 2) <= 1 &&
          Math.abs((rect.top + rect.bottom) / 2 - (viewer.top + innerHeight) / 2) <= 1;
        const scale = image.getBoundingClientRect().width / width;
        const hasGrip = card.querySelector('button[aria-label="Move printer screen"]');
        const focused = document.querySelector('#device-screen-scrim') && fits() && centered &&
          Math.abs(scale - 1.5) <= .01 && !hasGrip && lockAligned();
        focus.click();
        await settleSize();
        if (!focused) return 'Focused screen must be centered at 1.5× with its lock aligned and no drag grip';
        if (!matchMedia('(prefers-reduced-motion: reduce)').matches && !animated) return 'The screen size change must animate';
      } else if (!card.querySelector('[role=status]')?.textContent.trim()) {
        return 'Printer screen recovery hint is missing';
      }
      const grip = () => card.querySelector('button[aria-label="Move printer screen"]');
      const checkMinimizeMotion = image && !matchMedia('(prefers-reduced-motion: reduce)').matches;
      const surface = card.querySelector('.screen-motion');
      if (checkMinimizeMotion) {
        grip().dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowLeft', bubbles:true}));
        await nextFrame();
      }
      const beforeMinimize = surface.getBoundingClientRect();
      const screen = () => card.querySelector('button[aria-label="Printer touchscreen"]');
      card.querySelector('button[aria-label="Collapse printer screen"]').click();
      if (checkMinimizeMotion) {
        await nextFrame();
        const dock = card.getBoundingClientRect();
        const label = card.querySelector('.restore-label');
        let shrank = false;
        let traveled = false;
        const deadline = performance.now() + 1000;
        do {
          await nextFrame();
          const rect = surface.getBoundingClientRect();
          const moved = Math.abs(rect.right - beforeMinimize.right) > 1 ||
            Math.abs(rect.top - beforeMinimize.top) > 1;
          const atDock = Math.abs(rect.right - dock.right) <= 1 && Math.abs(rect.top - dock.top) <= 1;
          if (!moved && rect.height < beforeMinimize.height && rect.height > dock.height) shrank = true;
          if (moved && !atDock && Math.abs(rect.height - dock.height) <= 1) traveled = true;
          if (getComputedStyle(label).opacity !== '0') {
            if (!atDock || !shrank || !traveled) {
              return 'The screen must shrink in place, then travel before revealing the dock label';
            }
            break;
          }
        } while (performance.now() < deadline);
        if (getComputedStyle(label).opacity !== '1') return 'The minimized label never appeared';
      }
      await settleSize();
      const restore = card.querySelector('button[aria-label="Show printer screen"]');
      const pill = card.getBoundingClientRect();
      const light = document.querySelector('#light').getBoundingClientRect();
      const beside = Math.abs(pill.top - light.top) <= 1 && pill.right <= light.left;
      const below = pill.top >= document.querySelector('header').getBoundingClientRect().bottom &&
        Math.abs(pill.right - light.right) <= 1;
      const collapsed = fits() && Math.abs(pill.height - light.height) <= 1 &&
        (beside || (innerWidth <= 1080 && below)) &&
        grip().getBoundingClientRect().top === restore.getBoundingClientRect().top;
      restore.click();
      await settleSize();
      if (!collapsed) return 'Collapsed screen pill must match the Light control and dock beside it or below the header';
      if (image && screen()?.getAttribute('aria-disabled') !== 'true') {
        return 'Reopening a minimized printer screen must require unlocking touch again';
      }
      const restored = card.getBoundingClientRect();
      const anchored = Math.abs(restored.right - pill.right) <= 1 ||
        Math.abs(restored.left - pill.left) <= 1 || restored.left <= 9;
      return fits() && anchored && Math.abs(restored.top - pill.top) <= 1
        ? '' : 'The screen must open from the collapsed pill and stay in the viewport';
    })()""")
    if problem:
        raise ValueError(problem)


def review(directory, output, states, widths, gifs=False, height=900):
    entry = Path(directory).resolve() / "index.html"
    if not entry.is_file():
        raise ValueError("Prepare the preview first with scripts/prepare_screenshots.py")
    ffmpeg = shutil.which("ffmpeg") if gifs else None
    if gifs and not ffmpeg:
        raise ValueError("Install ffmpeg to export GIFs, or omit --gifs")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    results, errors = [], []
    with browser() as client:
        client.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        client.call("Page.navigate", {"url": entry.as_uri()})
        client.wait_for("Boolean(document.querySelector('#preview-state') && document.querySelector('#stats'))")
        client.evaluate("document.querySelector('#preview-controls').hidden = true")
        for width in widths:
            client.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                                                               "deviceScaleFactor": 1, "mobile": False})
            rows = []
            for state in states:
                camera_preview = state in {"camera-webrtc", "camera-snapshots", "camera-busy"}
                screen_preview = state in {"device-screen", "device-screen-unavailable"}
                client.evaluate("""(async () => {
                  window.previewDriver.selectState(%s);
                  document.querySelector('.viewer').scrollTop = 0;
                  await new Promise(resolve => requestAnimationFrame(resolve));
                  for (const counter of document.querySelectorAll('.counter')) {
                    counter.getAnimations({subtree:true}).forEach(animation => animation.finish());
                  }
                  await new Promise(resolve => requestAnimationFrame(resolve));
                })()""" % json.dumps(state))
                if state == "camera-webrtc":
                    client.wait_for("""(() => {
                      const video = document.querySelector('video');
                      return video?.currentTime > 0 && getComputedStyle(video).opacity === '1' &&
                        /[0-9]+[.][0-9] FPS/.test(document.querySelector('#camera').textContent);
                    })()""")
                elif state not in {"connecting", "printer-unavailable", "permission-denied", "config-missing"}:
                    client.wait_for("""(() => {
                      const image = document.querySelector('#image');
                      return !image.hidden && image.complete && image.naturalWidth > 0;
                    })()""")
                if screen_preview:
                    try:
                        check_device_screen(client, state)
                    except ValueError as error:
                        errors.append(f"{state} at {width}px: {error}")
                if camera_preview or state == "preparing":
                    scroll_to(client, ".stream-controls")
                    if not camera_preview:
                        client.evaluate("document.querySelector('#stream-trigger').click()")
                    client.wait_for("getComputedStyle(document.querySelector('#stream-panel')).opacity === '1'")
                    panel = client.evaluate("""(() => {
                      const card = document.querySelector('#stream-panel');
                      const rect = card.getBoundingClientRect();
                      const fps = document.querySelector('#camera').getBoundingClientRect();
                      const details = card.querySelector('.stream-modes, p').getBoundingClientRect();
                      return {mode: card.querySelector('button[aria-pressed=true]')?.getAttribute('aria-label'),
                        fits: rect.left >= 0 && rect.top >= document.querySelector('.viewer').getBoundingClientRect().top &&
                          rect.right <= innerWidth &&
                          rect.left <= fps.left && rect.right >= fps.right &&
                          rect.top <= fps.top && rect.bottom >= fps.bottom && rect.bottom <= innerHeight &&
                          details.bottom <= fps.top};
                    })()""")
                    if not panel["fits"]:
                        errors.append(f"{state} at {width}px: Stream details overlap the FPS or leave the camera view")
                    if camera_preview:
                        mode = "WebRTC video" if state == "camera-webrtc" else "JPEG snapshots"
                        if panel.get("mode") != mode:
                            errors.append(f"{state} at {width}px: Stream card does not show the selected mode")
                    else:
                        client.evaluate("document.querySelector('#stream-trigger').click()")
                if state == "printing":
                    scroll_to(client, "#stats")
                    for check in (check_toolheads, check_hover_escape, check_tooltip_hover, check_stats_hover, check_fan_hover):
                        try:
                            check(client)
                        except ValueError as error:
                            errors.append(f"Toolheads at {width}px: {error}")
                client.evaluate("document.querySelector('.viewer').scrollTop = 0")
                row = client.evaluate("""(() => {
                  const rect = e => {
                    if (!e || !e.getClientRects().length) return null;
                    const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,width:r.width,height:r.height};
                  };
                  return {footerBottom:document.querySelector('footer').getBoundingClientRect().bottom,
                    bar:rect(document.querySelector('#progress-bar')),
                    completeBeside:matchMedia('(max-width: 850px)').matches &&
                      document.querySelector('#stats').dataset.state === 'complete' &&
                      getComputedStyle(document.querySelector('#hardware-stat')).gridColumnStart === '2',
                    status:rect(document.querySelector('#stats-state')),
                    estimate:rect([...document.querySelectorAll('#remaining-value,#plan-value')]
                      .find(e => e.getClientRects().length)),
                    active:['printing','paused'].includes(window.previewDriver.sample.state),
                    fpsWrapped:document.querySelector('#camera').dataset.state === 'live' &&
                      document.querySelector('#camera > span').getBoundingClientRect().height >
                        parseFloat(getComputedStyle(document.querySelector('#camera')).lineHeight) + 1,
                    pill:rect(document.querySelector('#camera')),
                    dot:rect(document.querySelector('.stream-dot')),
                    headerStatus:rect(document.querySelector('#printer')),
                    address:rect(document.querySelector('#target')),
                    heading:rect(document.querySelector('h1')),
                    labelsMatch:!document.querySelector('#stats-state').getClientRects().length ||
                      document.querySelector('#printer').textContent === document.querySelector('#stats-state').textContent,
                    headerOverlap:(() => {
                      const target=document.querySelector('#target');
                      const text=target.firstChild;
                      const original=text.nodeValue;
                      const fits=() => {
                        const title=document.querySelector('h1').getBoundingClientRect();
                        const delivery=document.querySelector('#status-delivery');
                        const freshness=delivery.getBoundingClientRect();
                        const address=target.getBoundingClientRect();
                        const phase=document.querySelector('#printer').getBoundingClientRect();
                        const age=document.querySelector('#status-age');
                        const timer=age.getBoundingClientRect();
                        const waiting=delivery.dataset.state === 'waiting';
                        const light=document.querySelector('.light-area').getBoundingClientRect();
                        return Math.max(title.right, waiting ? freshness.right : 0, address.right, phase.right, age.hidden ? 0 : timer.right) < light.left &&
                          address.right <= phase.left && (!waiting || title.right <= freshness.left) &&
                          (age.hidden || (phase.right <= timer.left && Math.abs(phase.y+phase.height/2-timer.y-timer.height/2) <= 1)) &&
                          (waiting || getComputedStyle(delivery).position === 'absolute');
                      };
                      try {
                        if (!fits()) return true;
                        text.nodeValue='Workshop printer with a deliberately long address and preset name '.repeat(10);
                        return !fits() || target.scrollWidth <= target.clientWidth;
                      } finally { text.nodeValue=original; }
                    })(),
                    connecting:!document.querySelector('#empty').hidden,
                    lightError:document.querySelector('.light-area').dataset.error === 'true',
                    warning:!document.querySelector('#warning').hidden,
                    layout:(() => {
                      const stats=rect(document.querySelector('#stats'));
                      const fps=rect(document.querySelector('#camera'));
                      const stop=rect(document.querySelector('#stop'));
                      const islands=rect(document.querySelector('.fan-islands'));
                      const viewer=document.querySelector('.viewer');
                      const footer=document.querySelector('footer').getBoundingClientRect();
                      const header=document.querySelector('header').getBoundingClientRect();
                      const compact=matchMedia('(max-width: 1080px), (max-height: 550px)').matches;
                      if (fps && stop && (fps.y+fps.height > stop.y ||
                          Math.abs(fps.x+fps.width-stop.x-stop.width) > 1 ||
                          Math.abs(stop.y+stop.height-footer.bottom+(compact ? 12 : 24)) > 1))
                        return 'FPS and Stop are not stacked at the bottom right';
                      if (!compact) {
                        return islands && Math.abs(islands.x+islands.width-stats.x-stats.width) > 1
                          ? 'Fan islands are not aligned with the panel right edge' : '';
                      }
                      if (rect(document.querySelector('#stats-state'))) return 'Duplicate printer state is visible';
                      if (stats && fps && Math.abs(stats.y+stats.height-footer.bottom+12) > 1)
                        return 'Statistics are not pinned to the bottom of the footer';
                      if (viewer.scrollHeight <= viewer.clientHeight &&
                          Math.abs(footer.bottom-viewer.getBoundingClientRect().bottom) > 1)
                        return 'Footer is not pinned to the bottom of the camera view';
                      if (stats && stats.y < document.querySelector('.printer-meta').getBoundingClientRect().bottom)
                        return 'Statistics overlap the printer header';
                      if (islands && (Math.abs(islands.x+islands.width/2-innerWidth/2) > 1 ||
                          islands.y < header.top || islands.y+islands.height > header.bottom ||
                          (stats && islands.y+islands.height > stats.y)))
                        return 'Fan islands are not centered at the top';
                      return '';
                    })(),
                    islandsOutside:[...document.querySelectorAll('.fan-islands,.fan-island')].some(e => {
                      const r=e.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth || r.top < 0;
                    }),
                    // The stats hover surface extends eight pixels beyond its border.
                    overflow:[...document.querySelectorAll('#stats,#plan-stat,#remaining-stat,#finish-value,#camera,.light-area,#warning-label,.printer-meta')]
                      .filter(e => e.getClientRects().length && e.scrollWidth > e.clientWidth+(e.id === 'stats' ? 9 : 1)).map(e => e.id)};
                })()""")
                if state in {"unavailable", "printer-unavailable", "status-waiting", "status-retrying", "status-no-success", "status-expired"} and client.evaluate("Boolean(document.querySelector('#hardware-stat')?.getClientRects().length)"):
                    errors.append(f"{state} at {width}px: Hardware information is visible without status")
                if state == "standby" and not client.evaluate("""(() => {
                  const tab = document.querySelector('.index-tab[data-active="true"]')?.getBoundingClientRect();
                  const temperature = document.querySelector('.current-temperature .temperature-current')?.getBoundingClientRect();
                  return tab?.width > 0 && temperature?.width > 0 &&
                    Math.abs((tab.top + tab.bottom) - (temperature.top + temperature.bottom)) <= 2;
                })()"""):
                    errors.append(f"{state} at {width}px: The nozzle temperature does not align with its toolhead tab")
                if state == "standby" and client.evaluate("Boolean(document.querySelector('.filament-traces'))"):
                    errors.append(f"{state} at {width}px: Filament traces are visible in standby")
                if state in {"complete", "standby-no-nozzle"} and client.evaluate("Boolean(document.querySelector('.index-stack')?.getClientRects().length || document.querySelector('.filament-traces')?.getClientRects().length)"):
                    errors.append(f"{state} at {width}px: Toolhead tabs are visible in the idle filament view")
                if state in {"complete", "standby", "standby-no-nozzle"} and client.evaluate("getComputedStyle(document.querySelector('.bed-temperature'), '::after').content !== 'none'"):
                    errors.append(f"{state} at {width}px: The bed divider is visible in an idle state")
                flow = client.evaluate("Boolean(document.querySelector('.trace-shimmer'))")
                expected_flow = client.evaluate("window.previewDriver.sample.state === 'printing' && window.previewDriver.sample.phase === 'printing' && Boolean(document.querySelector('.chosen')?.getClientRects().length)")
                if flow != expected_flow:
                    errors.append(f"{state} at {width}px: Filament animation does not match confirmed printing")
                dashed = client.evaluate("""(() => {
                  const line = document.querySelector('.trace-base[data-active="true"]');
                  return line ? getComputedStyle(line).strokeDasharray !== 'none' : null;
                })()""")
                if dashed is not None and dashed == expected_flow:
                    errors.append(f"{state} at {width}px: Connector dash style does not match printing state")
                row.update(state=state, width=width, screenshot=f"{state}-{width}.png")
                rows.append(row)
                results.append(row)
                try:
                    if row["headerOverlap"]:
                        raise ValueError("Printer title, freshness, address, job state, or light overlap")
                    if row["fpsWrapped"]:
                        raise ValueError("Camera FPS label wraps")
                    if row["layout"]:
                        raise ValueError(row["layout"])
                    if row["islandsOutside"]:
                        raise ValueError("Fan islands overflow the viewport")
                    if row["overflow"]:
                        raise ValueError("Overflow: " + ", ".join(row["overflow"]))
                    header, address, heading = row["headerStatus"], row["address"], row["heading"]
                    if header and address:
                        if abs(header["y"] + header["height"] / 2 - address["y"] - address["height"] / 2) > 1:
                            raise ValueError("Header status is not beside the address")
                        if header["y"] < heading["y"] + heading["height"]:
                            raise ValueError("Header status is not below the title")
                    if not row["labelsMatch"]:
                        raise ValueError("Header and statistics status labels differ")
                    if row["connecting"]:
                        sweep = "getComputedStyle(document.querySelector('.connection-sweep'))"
                        if client.evaluate(sweep + ".animationName") == "none":
                            raise ValueError("Connecting lens does not animate")
                        seek(client, 0)
                        before = client.evaluate(sweep + ".transform")
                        seek(client, 700)
                        if before == client.evaluate(sweep + ".transform"):
                            raise ValueError("Connecting lens does not move")
                        client.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
                        if client.evaluate(sweep + ".animationName") != "none":
                            raise ValueError("Reduced motion still animates the connecting lens")
                        client.call("Emulation.setEmulatedMedia", {"features": []})
                    if row["pill"] and row["dot"]:
                        pill, dot = row["pill"], row["dot"]
                        if abs(pill["y"] + pill["height"] / 2 - dot["y"] - dot["height"] / 2) > 1:
                            raise ValueError("Stream dot is not vertically centered")
                        if pill["x"] + pill["width"] - dot["x"] - dot["width"] > 12:
                            raise ValueError("Stream dot is not on the right")
                    if row["warning"] != (state in {"permission-denied", "config-missing"}):
                        raise ValueError("Configuration warning visibility is incorrect")
                    style = motion_style(client)
                    if row["active"]:
                        if style["animation"] == "none" or not style["clipped"]:
                            raise ValueError("Active shimmer is missing or unclipped")
                        poses = []
                        for fraction in (0, .25, .5, .75):
                            seek(client, style["duration"] * fraction)
                            poses.append(motion_style(client)["transform"])
                        if len(set(poses)) < 3:
                            raise ValueError("Active shimmer does not move")
                        client.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
                        if motion_style(client)["animation"] != "none":
                            raise ValueError("Reduced motion still animates")
                    elif style["animation"] != "none":
                        raise ValueError("Inactive print still animates")
                    row["motion"] = "moving; reduced motion static" if row["active"] else "static"
                except ValueError as error:
                    errors.append(f"{state} at {width}px: {error}")
                finally:
                    client.call("Emulation.setEmulatedMedia", {"features": []})
                style = motion_style(client)
                if row["active"] and style["duration"]:
                    seek(client, style["duration"] / 2)
                    if gifs and width == widths[0]:
                        row["gif"] = f"{state}.gif"
                        export_gif(client, output / row["gif"], style["duration"], ffmpeg)
                tab = "document.querySelector('.chosen .index-tab')"
                if client.evaluate(f"Boolean({tab}?.getClientRects().length)"):
                    scroll_to(client, "#stats")
                    client.evaluate(f"{tab}.focus({{preventScroll: true}})")
                    client.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
                    shown = client.evaluate("getComputedStyle(document.querySelector('.chosen .tool-tooltip')).visibility === 'visible'")
                    if not shown:
                        errors.append(f"{state} at {width}px: Toolhead details are not visible on focus")
                    tooltip = client.evaluate("(() => { const r=document.querySelector('.chosen .tool-tooltip').getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,viewerTop:document.querySelector('.viewer').getBoundingClientRect().top}; })()")
                    if tooltip["left"] < 0 or tooltip["right"] > width or tooltip["top"] < tooltip["viewerTop"] or tooltip["bottom"] > height:
                        errors.append(f"{state} at {width}px: Toolhead details overflow the viewport")
                    row["profile"] = f"{state}-{width}-profile.png"
                    data = client.call("Page.captureScreenshot", {"format": "png"})["data"]
                    (output / row["profile"]).write_bytes(base64.b64decode(data))
                    client.evaluate(f"{tab}.blur()")
                    client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
                client.screenshot(output / row["screenshot"], full=camera_preview or screen_preview)
                client.evaluate("document.querySelector('.viewer').scrollTop = 0")
                row["header"] = f"{state}-{width}-header.png"
                clip = client.evaluate("(() => { const r=document.querySelector('header').getBoundingClientRect(); return {x:r.x,y:r.y,width:r.width,height:r.height,scale:1}; })()")
                data = client.call("Page.captureScreenshot", {"format":"png", "clip":clip})["data"]
                (output / row["header"]).write_bytes(base64.b64decode(data))
                client.evaluate("document.querySelector('#stop').scrollIntoView({block:'nearest'})")
                stop = client.evaluate("(() => { const r=document.querySelector('#stop').getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()")
                client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **stop})
                client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
                row["viewport"] = f"{state}-{width}-viewport.png"
                data = client.call("Page.captureScreenshot", {"format": "png"})["data"]
                (output / row["viewport"]).write_bytes(base64.b64decode(data))
            try:
                check_alignment(rows)
            except ValueError as error:
                errors.append(f"{width}px: {error}")
    report = {"states": states, "widths": widths, "height": height, "results": results, "errors": errors}
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    images = "".join(f'<figure><figcaption>{html.escape(row["state"])} · {row["width"]}px '
                     + (f'<a href="{row["gif"]}">Animation</a>' if "gif" in row else '') + '</figcaption>'
                     f'<a href="{row["viewport"]}"><img src="{row["header"]}" alt="{html.escape(row["state"])} header"><br><img src="{row["screenshot"]}" alt="{html.escape(row["state"])}"></a></figure>' for row in results)
    (output / "index.html").write_text('<!doctype html><meta charset="utf-8"><title>Print state review</title>'
        '<style>body{background:#10151b;color:#edf3f9;font:16px system-ui}figure{margin:24px}img{max-width:100%}</style>'
        '<h1>Print state review</h1><p>Offline sample data. Geometry and motion results: <a href="report.json">report.json</a>.</p>' + images)
    if errors:
        raise ValueError("Preview review failed:\n" + "\n".join(errors))
    return report


def positive_width(value):
    width = int(value)
    if width < 1:
        raise argparse.ArgumentTypeError("Width must be positive")
    return width


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", type=Path, default=ROOT / "dist/screenshots")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/preview-review")
    parser.add_argument("--states", nargs="+", choices=PREVIEW_LABELS, default=list(PREVIEW_LABELS))
    parser.add_argument("--widths", nargs="+", type=positive_width, default=[1100, 1051, 390])
    parser.add_argument("--height", type=positive_width, default=900)
    parser.add_argument("--gifs", action="store_true", help="Export active-state GIFs at the first width; requires ffmpeg")
    args = parser.parse_args()
    try:
        report = review(args.preview, args.output, args.states, args.widths, args.gifs, args.height)
    except (ValueError, RuntimeError, OSError, websocket.WebSocketException, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
    print(f"Reviewed {len(report['states'])} states at {report['widths']}; alignment, overflow, and motion passed.")
    print(f"Review: {(args.output / 'index.html').resolve()}")
