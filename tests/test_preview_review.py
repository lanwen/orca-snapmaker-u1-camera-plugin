"""Exercise the browser review's result checks and DevTools protocol handling."""

from contextlib import contextmanager
import errno
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from types import SimpleNamespace
import pytest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import review_preview
from review_preview import DevTools, check_alignment, browser, _remove_profile, _stop_browser


class TestPreviewReview:
    def test_missing_estimates_do_not_hide_a_shifted_bar(self):
        rows = [
            {"bar": {"x": 10, "y": 20, "width": 300}, "estimate": None},
            {"bar": {"x": 10, "y": 21, "width": 300}, "estimate": None},
        ]
        with pytest.raises(ValueError, match='bar y'):
            check_alignment(rows)

    def test_plan_and_remaining_values_use_the_same_height(self):
        rows = [
            {"bar": None, "estimate": {"y": 10, "height": 26}},
            {"bar": None, "estimate": {"y": 10, "height": 31}},
        ]
        with pytest.raises(ValueError, match='estimate height'):
            check_alignment(rows)

    def test_devtools_ignores_events_and_reports_javascript_errors(self):
        connection = Mock()
        failure = {"text": "Injected JavaScript failure"}
        connection.recv.side_effect = [json.dumps(message) for message in [
            {"method": "Page.loadEventFired"},
            {"id": 1, "result": {"result": {"value": 42}}},
            {"id": 2, "result": {"exceptionDetails": failure}},
        ]]
        client = DevTools(connection)
        assert client.evaluate('40+2') == 42
        with pytest.raises(RuntimeError) as raised:
            client.evaluate("broken()")
        assert raised.value.args == (failure,)


class TestPreviewDriver:
    @pytest.fixture
    def client(self, tmp_path):
        from prepare_screenshots import prepare, find_browser
        try:
            find_browser()
        except RuntimeError:
            pytest.skip('Chrome/Chromium is not installed')
        entry = prepare(tmp_path)
        with browser() as client:
            client.call("Emulation.setDeviceMetricsOverride", {"width": 1100, "height": 900,
                                                               "deviceScaleFactor": 1, "mobile": False})
            client.call("Page.navigate", {"url": entry.as_uri()})
            client.wait_for("Boolean(window.previewDriver && document.querySelector('#stats'))")
            client.evaluate("window.previewDriver.selectState('printing')")
            client.wait_for("Boolean(document.querySelector('.chosen .index-tab'))")
            yield client

    def test_progress_rolls_only_between_known_different_percentages(self, client):
        client.call("Animation.enable")
        client.call("Animation.setPlaybackRate", {"playbackRate": 0})
        sample = """window.previewDriver.withSamples(async update => {
          const stats = window.previewDriver.sample;
          const field = document.querySelector('#progress-value');
          const moving = () => field.getAnimations({subtree:true}).length > 0;
          await update({...stats, progress:undefined});
          await update({...stats, progress:0.49});
          const first = moving();
          await update({...stats, progress:0.499});
          const unchanged = moving();
          await update({...stats, progress:0.50});
          const changed = moving();
          await update({...stats, progress:0.51});
          const latest = field.textContent;
          await update({...stats, progress:undefined});
          return {first, unchanged, changed, latest, hidden:!field.getClientRects().length};
        })"""
        for preference in ('no-preference', 'reduce'):
            client.call("Emulation.setEmulatedMedia", {
                "features": [{"name": "prefers-reduced-motion", "value": preference}],
            })
            assert client.evaluate(sample) == {
                "first": False, "unchanged": False, "changed": preference == 'no-preference',
                "latest": "51%", "hidden": True,
            }

    def test_counter_timing_follows_the_reading(self, client):
        client.call("Animation.enable")
        client.call("Animation.setPlaybackRate", {"playbackRate": 0})
        timings = client.evaluate("""window.previewDriver.withSamples(async update => {
          const stats = window.previewDriver.sample;
          await update({...stats, elapsed:stats.elapsed + 1, remaining:stats.remaining - 60,
            progress:stats.progress + 0.1, current_layer:stats.current_layer + 1,
            bed:{...stats.bed, temperature:stats.bed.temperature + 1}});
          const readings = ['elapsed', 'remaining', 'progress', 'layers', 'bed'];
          return Object.fromEntries(readings.map(name => {
            const field = document.getElementById(name + '-value');
            const rolls = field.getAnimations({subtree:true});
            return [name, rolls.map(({effect}) => [effect.getTiming().duration, effect.getKeyframes()[0].easing])];
          }));
        })""")
        for name, rolls in timings.items():
            easing = 'linear' if name in ('elapsed', 'remaining') else 'ease-out'
            assert rolls and all(roll == [100, easing] for roll in rolls), (name, rolls)

    def test_remaining_time_smoothly_fits_the_displayed_digits(self, client):
        client.call("Animation.enable")
        client.call("Animation.setPlaybackRate", {"playbackRate": 0})
        changes = client.evaluate("""window.previewDriver.withSamples(async update => {
          const stats = window.previewDriver.sample;
          const field = document.querySelector('#remaining-value');
          const width = () => field.getBoundingClientRect().width;
          const change = async minutes => {
            const start = width();
            await update({...stats, remaining:minutes * 60});
            const rolls = field.getAnimations({subtree:true});
            const during = width();
            for (const roll of rolls) roll.currentTime = roll.effect.getTiming().duration / 2;
            const middle = width();
            for (const roll of rolls) roll.finish();
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            return {start, during, middle, end:width()};
          };
          const results = [];
          for (const [wide, narrow] of [[17, 8], [73, 63], [60, 59]]) {
            await change(wide);
            results.push([await change(narrow), await change(wide)]);
          }
          return results;
        })""")
        for shrink, grow in changes:
            assert shrink['start'] == shrink['during'] > shrink['middle'] > shrink['end']
            assert grow['start'] == grow['during'] < grow['middle'] < grow['end']
            assert grow['end'] == shrink['start']

    def test_short_view_keeps_header_clear_and_scrolls_to_statistics(self, client):
        client.call("Emulation.setDeviceMetricsOverride", {"width": 430, "height": 255,
                                                           "deviceScaleFactor": 1, "mobile": False})
        client.evaluate("window.previewDriver.selectState('finishing')")
        client.wait_for("document.querySelector('.header-fans') && document.querySelector('#printer').textContent === 'Finishing'")
        layout = client.evaluate("""(() => {
          const viewer = document.querySelector('.viewer');
          const bounds = selector => document.querySelector(selector).getBoundingClientRect();
          const before = {
            pickerClear: bounds('#preview-controls').bottom <= bounds('.viewer').top + 1,
            headerClear: Math.max(bounds('header').bottom, bounds('.fan-islands').bottom) <= bounds('#stats').top,
            scrollable: viewer.scrollHeight > viewer.clientHeight,
          };
          viewer.scrollTop = viewer.scrollHeight;
          const viewport = bounds('.viewer');
          const stats = bounds('#stats');
          const stop = bounds('#stop');
          return {
            ...before,
            statsVisible: stats.top >= viewport.top && stats.bottom <= viewport.bottom,
            stopVisible: stop.top >= viewport.top && stop.bottom <= viewport.bottom,
          };
        })()""")
        assert all(layout.values()), layout

    def test_short_view_keeps_printer_screen_dock_visible_below_controls(self, client):
        client.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 160,
                                                           "deviceScaleFactor": 1, "mobile": False})
        client.evaluate("window.previewDriver.selectState('device-screen')")
        client.wait_for("""Boolean(document.querySelector('[aria-label="Show printer screen"]'))""")
        layout = client.evaluate("""(async () => {
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const button = document.querySelector('[aria-label="Show printer screen"]');
          const pill = button.closest('#device-screen').getBoundingClientRect();
          const viewer = document.querySelector('.viewer').getBoundingClientRect();
          const fans = document.querySelector('.header-fans').getBoundingClientRect();
          const light = document.querySelector('#light').getBoundingClientRect();
          const bounds = button.getBoundingClientRect();
          const hit = document.elementFromPoint((bounds.left + bounds.right) / 2,
            (bounds.top + bounds.bottom) / 2);
          return {
            visible: pill.top >= viewer.top && pill.bottom <= viewer.bottom,
            clear: pill.top >= Math.max(fans.bottom, light.bottom),
            clickable: button.contains(hit),
          };
        })()""")
        assert all(layout.values()), layout

    def test_completed_print_uses_available_width_before_stacking_hardware(self, client):
        client.evaluate("window.previewDriver.selectState('complete')")
        client.wait_for("document.querySelector('#stats').dataset.state === 'complete'")
        for width, beside in ((560, True), (390, False)):
            client.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900,
                                                               "deviceScaleFactor": 1, "mobile": False})
            layout = client.evaluate("""(() => {
              const bar = document.querySelector('#progress-bar').getBoundingClientRect();
              const hardware = document.querySelector('#hardware-stat').getBoundingClientRect();
              return {
                beside: hardware.left > bar.right && hardware.top < bar.bottom,
                below: hardware.top > bar.bottom,
                barWidth: bar.width,
              };
            })()""")
            assert layout['beside' if beside else 'below'], layout
            assert layout['barWidth'] >= 150, layout

    @pytest.mark.parametrize('width', [754, 390], ids=['short', 'narrow'])
    def test_playback_keeps_standby_card_below_play_and_at_footer_edge(self, client, width):
        client.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 448,
                                                           "deviceScaleFactor": 1, "mobile": False})
        client.evaluate("window.previewDriver.selectState('standby')")
        client.wait_for("document.querySelector('#stats').dataset.state === 'standby'")
        client.evaluate("document.querySelector('#stop').click()")
        client.wait_for("!document.querySelector('#play').hidden")
        before = client.evaluate("""(() => {
          const stats = document.querySelector('#stats').getBoundingClientRect();
          const play = document.querySelector('#play-label').getBoundingClientRect();
          return {top:stats.top, bottom:stats.bottom, playBottom:play.bottom};
        })()""")
        assert before['playBottom'] < before['top']
        client.evaluate("document.querySelector('#play').click()")
        client.wait_for("!document.querySelector('.stream-controls').hidden")
        after = client.evaluate("""(() => {
          const stats = document.querySelector('#stats').getBoundingClientRect();
          const controls = document.querySelector('.stream-controls').getBoundingClientRect();
          return {bottom:stats.bottom, separated:stats.right <= controls.left || controls.bottom <= stats.top};
        })()""")
        assert after['bottom'] == before['bottom']
        assert after['separated']

    def test_elapsed_clock_keeps_ticks_apart_after_browser_stall(self, client):
        tick_interval = client.evaluate("""window.previewDriver.withSamples(async update => {
          await update({...window.previewDriver.sample, state:'printing', elapsed:4200, job_id:100});
          const field = document.querySelector('#elapsed-value');
          const start = performance.now();
          await new Promise(resolve => setTimeout(resolve, 750));
          while (performance.now() - start < 1850) {}
          return new Promise((resolve, reject) => {
            let previous = field.textContent;
            const readings = [];
            const observer = new MutationObserver(() => {
              if (previous === field.textContent) return;
              previous = field.textContent;
              readings.push(performance.now());
              if (readings.length === 2) {
                clearTimeout(deadline);
                observer.disconnect();
                resolve(readings[1] - readings[0]);
              }
            });
            observer.observe(field, {subtree:true, childList:true, characterData:true});
            const deadline = setTimeout(() => {
              observer.disconnect();
              reject(new Error('Elapsed clock did not tick twice after the stall'));
            }, 3500);
          });
        })""")
        assert tick_interval >= 900

    @pytest.mark.parametrize('fail', [False, True], ids=['success', 'assertion-failure'])
    def test_controlled_sample_survives_activity_and_restores_after_scope(self, client, fail):
        previous = client.evaluate("window.previewDriver.sample")
        expression = """window.previewDriver.withSamples(async update => {
          const sample = window.previewDriver.sample;
          sample.tools.forEach((tool, index) => { tool.state = index === 0 ? 'connected' : 'parked'; });
          await update(sample);
          window.dispatchEvent(new Event('pageshow'));
          document.querySelector('[role="switch"]').click();
          await new Promise(resolve => setTimeout(resolve, 1100));
          if (document.querySelector('.chosen .index-tab').dataset.tool !== '0')
            throw new Error('Activity replaced the controlled sample');
          await update({state:'unavailable'});
          if (document.querySelector('#hardware-stat').getClientRects().length)
            throw new Error('Hardware is visible without a sample');
          %s
        })""" % ("throw new Error('Injected assertion failure');" if fail else "return 'completed';")
        if fail:
            with pytest.raises(RuntimeError, match='Injected assertion failure'):
                client.evaluate(expression)
        else:
            assert client.evaluate(expression) == 'completed'
        assert client.evaluate("window.previewDriver.sample") == previous
        assert client.evaluate("document.querySelector('.chosen .index-tab').dataset.tool") == str(previous['tool'])
        # Observe delivery after checking the real UI, so heartbeat restoration cannot hide behind a stale DOM.
        client.evaluate("window.deliveries = []; window.orca.onMessage(message => window.deliveries.push(message))")
        client.evaluate("window.dispatchEvent(new Event('pageshow'))")
        delivered = client.evaluate("window.deliveries.find(message => message.stats)?.stats")
        assert delivered.pop("elapsed") >= previous["elapsed"]
        assert delivered == {key: value for key, value in previous.items() if key != "elapsed"}

    def test_nested_scope_restores_previous_sample_and_suspended_heartbeat(self, client):
        assert client.evaluate("""(async () => {
          const fixture = window.previewDriver.sample;
          const deliveries = [];
          window.orca.onMessage(message => deliveries.push(message));
          await window.previewDriver.withSamples(async update => {
            const outer = {...fixture, progress:.123};
            await update(outer);
            try {
              await window.previewDriver.withSamples(async update => {
                window.previewDriver.selectState('paused');
                await update({state:'unavailable'});
                throw new Error('inner assertion');
              });
            } catch (error) {
              if (error.message !== 'inner assertion') throw error;
            }
            if (JSON.stringify(window.previewDriver.sample) !== JSON.stringify(outer)) throw new Error('Previous sample lost');
            if (deliveries.filter(message => message.stats).at(-1).stats.progress !== outer.progress) throw new Error('Previous sample was not delivered');
            deliveries.length = 0;
            window.dispatchEvent(new Event('pageshow'));
            if (deliveries.length) throw new Error('Outer heartbeat resumed too early');
          });
          deliveries.length = 0;
          window.dispatchEvent(new Event('pageshow'));
          const {elapsed, ...restored} = deliveries.find(message => message.stats).stats;
          const {elapsed: initialElapsed, ...expected} = fixture;
          return elapsed >= initialElapsed && JSON.stringify(restored) === JSON.stringify(expected);
        })()""")

    @pytest.mark.parametrize('width', [1100, 390], ids=['desktop', 'narrow'])
    def test_idle_filament_colors_reveal_on_hover_and_focus_using_current_presence(self, client, width):
        client.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900,
                                                           "deviceScaleFactor": 1, "mobile": False})
        for state in ('complete', 'standby-no-nozzle'):
            client.evaluate("window.previewDriver.selectState(" + json.dumps(state) + ")")
            client.evaluate("document.activeElement?.blur()")
            client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
            client.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            result = client.evaluate("""window.previewDriver.withSamples(async update => {
              const sample = window.previewDriver.sample;
              sample.tools = [
                {state:'parked', filament_present:true, color:'#12AB34', material:'PETG'},
                {state:'parked', filament_present:false, color:'#FE1234', material:'old material'},
                {state:'unknown', color:'#1234FE', material:'unconfirmed material'},
                {state:'parked', filament_present:true, color:null}
              ];
              await update(sample);
              const palette = document.querySelector('.idle-filaments');
              if (!palette) throw new Error('Idle filament reveal is missing');
              const card = document.querySelector('#stats');
              const snapshot = () => ({
                visible:getComputedStyle(palette).visibility === 'visible',
                labels:[...palette.querySelectorAll('.idle-filament')].map(e => e.getAttribute('aria-label')),
                colors:[...palette.querySelectorAll('.swatch')].map(e => e.style.backgroundColor),
                card:JSON.stringify(card.getBoundingClientRect().toJSON()),
                heating:palette.querySelector('.heating,.temperature-arrow,.trace-shimmer') !== null
              });
              const before = snapshot();
              card.focus();
              await new Promise(resolve => requestAnimationFrame(resolve));
              const focused = snapshot();
              card.blur();
              await new Promise(resolve => setTimeout(resolve, 280));
              const after = snapshot();
              await update({...sample, tools:[]});
              const missing = [...document.querySelectorAll('.idle-filaments .swatch')].every(e => !e.style.backgroundColor);
              await update(sample);
              const now = Date.now;
              try {
                Date.now = () => now() + 11000;
                window.dispatchEvent(new Event('pageshow'));
                await new Promise(resolve => requestAnimationFrame(resolve));
              } finally { Date.now = now; }
              const stale = document.querySelector('.idle-filaments') === null;
              return {before, focused, after, missing, stale};
            })""")
            assert not result['before']['visible']
            assert result['focused']['visible']
            assert not result['after']['visible']
            assert result['before']['card'] == result['focused']['card'] == result['after']['card']
            assert not result['focused']['heating']
            assert result['missing'] and result['stale']
            labels = result['focused']['labels']
            assert len(labels) == 4
            assert '#12AB34' in labels[0] and 'PETG' in labels[0]
            assert 'No filament' in labels[1] and '#FE1234' not in labels[1]
            assert 'not reported' in labels[2] and '#1234FE' not in labels[2]
            assert 'Color not reported' in labels[3]
            assert 'rgb(18, 171, 52)' in result['focused']['colors']
            assert 'rgb(254, 18, 52)' not in result['focused']['colors']
            assert 'rgb(18, 52, 254)' not in result['focused']['colors']
            client.evaluate("document.querySelector('#stats').scrollIntoView({block:'nearest'})")
            point = client.evaluate("(() => {const r=document.querySelector('#stats').getBoundingClientRect();return {x:r.x+8,y:r.y+8}})()")
            client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
            assert client.evaluate("getComputedStyle(document.querySelector('.idle-filaments')).visibility === 'visible'")
            assert client.evaluate("(() => {const r=document.querySelector('.idle-filaments').getBoundingClientRect();return r.left>=0 && r.right<=innerWidth && r.top>=0})()")
            client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
            client.evaluate("new Promise(resolve => setTimeout(resolve, 280))")
            assert not client.evaluate("getComputedStyle(document.querySelector('.idle-filaments')).visibility === 'visible'")

    @pytest.mark.parametrize('width', [1100, 390], ids=['desktop', 'narrow'])
    def test_idle_column_places_inspectable_rows_beside_temperatures(self, client, width):
        client.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900,
                                                           "deviceScaleFactor": 1, "mobile": False})
        for state in ('complete', 'standby-no-nozzle'):
            client.evaluate("window.previewDriver.selectState(" + json.dumps(state) + ")")
            client.evaluate("document.activeElement?.blur()")
            client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
            result = client.evaluate("""window.previewDriver.withSamples(async update => {
              const sample = window.previewDriver.sample;
              sample.tools = [
                {state:'parked', filament_present:true, color:'#12AB34', material:'PETG', material_subtype:'HF', material_vendor:'Reported vendor', material_profile:'Old slice'},
                {state:'parked', filament_present:false, color:'#FE1234', material:'Old material', material_vendor:'Old vendor'},
                {state:'unknown', color:'#1234FE', material:'Unconfirmed material'},
                {state:'parked', filament_present:true}
              ];
              await update(sample);
              document.querySelector('#stats').focus();
              await new Promise(resolve => requestAnimationFrame(resolve));
              const palette = document.querySelector('.idle-filaments');
              const rows = [...palette.querySelectorAll('.idle-filament')];
              const bounds = rows.map(e => e.getBoundingClientRect().toJSON());
              const temperatures = document.querySelector('#hardware-stat .sheet').getBoundingClientRect();
              const hardware = document.querySelector('#hardware-stat').getBoundingClientRect();
              const details = [];
              for (const row of rows) {
                row.focus();
                await new Promise(resolve => requestAnimationFrame(resolve));
                const tooltip = document.getElementById(row.getAttribute('aria-describedby'));
                details.push({focused:document.activeElement === row,
                  text:tooltip?.textContent, bounds:tooltip?.getBoundingClientRect().toJSON(), visible:tooltip && getComputedStyle(tooltip).visibility === 'visible'});
              }
              return {bounds, temperatures:temperatures.toJSON(), hardware:hardware.toJSON(), card:document.querySelector('#stats').getBoundingClientRect().toJSON(), details,
                copy:rows.map(e => e.textContent.trim()), viewport:innerWidth};
            })""")
            rows = result['bounds']
            assert len(rows) == 4
            assert all(abs(row['left'] - rows[0]['left']) < 1 for row in rows), 'Colors must form one vertical column'
            assert all(rows[i + 1]['top'] >= rows[i]['bottom'] for i in range(3))
            assert 36 <= rows[0]['left'] - result['temperatures']['right'] <= 42, 'Keep the gap between the temperatures and filament column'
            assert 0 <= result['hardware']['right'] - rows[0]['right'] <= 1, 'Fit hardware to its content'
            assert 12 <= result['card']['right'] - rows[0]['right'] <= 24, 'Keep normal outer padding after the colors'
            assert rows[0]['top'] >= result['hardware']['top']
            assert rows[-1]['bottom'] <= result['hardware']['bottom'] + 1
            assert all(0 <= row['left'] < row['right'] <= result['viewport'] for row in rows)
            assert [''.join(text.split()) for text in result['copy']] == ['1', '2×', '3', '4']
            details = result['details']
            assert all(detail['focused'] and detail['visible'] for detail in details), details
            assert all(0 <= detail['bounds']['left'] < detail['bounds']['right'] <= result['viewport'] for detail in details), details
            assert all(value in details[0]['text'] for value in ('PETG', 'HF', 'Reported vendor', '#12AB34'))
            assert 'Old slice' not in details[0]['text']
            assert 'No filament' in details[1]['text'] and 'Old' not in details[1]['text'] and '#FE1234' not in details[1]['text']
            assert 'not reported' in details[2]['text'] and 'Unconfirmed' not in details[2]['text']
            assert 'Not reported' in details[3]['text'] and 'Color not reported' in details[3]['text']
            client.evaluate("document.activeElement?.blur()")
            client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
            client.evaluate("document.querySelector('#stats').scrollIntoView({block:'nearest'})")
            client.evaluate("document.querySelector('#stats').focus()")
            point = client.evaluate("(() => {const r=document.querySelector('.idle-filament').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()")
            client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
            client.wait_for("getComputedStyle(document.querySelector('.idle-row .tool-tooltip')).visibility === 'visible'")
            client.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape"})
            assert client.evaluate("[...document.querySelectorAll('.idle-filaments .tool-tooltip')].every(e => getComputedStyle(e).visibility === 'hidden')")

    @pytest.mark.parametrize('state', ['complete', 'standby-no-nozzle'])
    def test_idle_palette_escape_survives_refresh_until_new_hover_or_focus(self, client, state):
        client.evaluate("window.previewDriver.selectState(" + json.dumps(state) + ")")
        visible = "getComputedStyle(document.querySelector('.idle-filaments')).visibility === 'visible'"
        refresh = "window.previewDriver.withSamples(async update => { await update(window.previewDriver.sample); })"

        def escape():
            client.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape"})
            client.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape"})

        client.evaluate("document.querySelector('#stats').focus()")
        client.wait_for(visible)
        escape()
        assert not client.evaluate(visible), 'Escape must dismiss the focused idle palette'
        client.evaluate(refresh)
        assert not client.evaluate(visible), 'Live refresh must preserve keyboard dismissal'
        client.evaluate("document.querySelector('#stats').blur(); document.querySelector('#stats').focus()")
        client.wait_for(visible)
        client.evaluate("document.querySelector('#stats').blur()")
        client.wait_for("!(" + visible + ")")
        client.evaluate("document.querySelector('#stats').scrollIntoView({block:'nearest'})")
        point = client.evaluate("(() => {const r=document.querySelector('#stats').getBoundingClientRect();return {x:r.x+8,y:r.y+8}})()")
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        client.wait_for(visible)
        escape()
        assert not client.evaluate(visible), 'Escape must dismiss the hovered idle palette'
        client.evaluate(refresh)
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point['x'] + 1, "y": point['y']})
        assert not client.evaluate(visible), 'Refresh and movement inside the card must not reopen it'
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        client.wait_for(visible)

    def test_real_dom_review_rejects_shifted_layout_and_restores_sample(self, client):
        previous = client.evaluate("window.previewDriver.sample")
        client.evaluate("document.querySelector('.current-temperature').style.transform = 'translateX(20px)'")
        with pytest.raises(ValueError, match='Trace does not meet bed surface|Nozzle temperature clearance'):
            review_preview.check_toolheads(client)
        assert client.evaluate("window.previewDriver.sample") == previous
        assert client.evaluate("document.querySelector('.chosen .index-tab').dataset.tool") == str(previous['tool'])


class TestBrowserCleanup:
    def test_profile_removal_retries_recreated_directory_and_busy_files(self, tmp_path):
        directory = str(tmp_path)
        profile = Path(directory) / "profile"
        profile.mkdir()
        remove = review_preview.shutil.rmtree
        attempts = []

        def delayed_remove(path):
            attempts.append(path)
            if len(attempts) == 1:
                (profile / "late-write").write_text("child flush")
                raise OSError(errno.ENOTEMPTY, "directory was repopulated")
            if len(attempts) == 2:
                raise OSError(errno.EBUSY, "child still releasing profile")
            remove(path)

        with patch.object(review_preview.shutil, "rmtree", side_effect=delayed_remove), \
             patch.object(review_preview.time, "sleep") as pause:
            _remove_profile(profile)
        assert len(attempts) == 3
        assert pause.call_count == 2
        assert not profile.exists()

    def test_profile_removal_reports_exhausted_retry_deadline(self):
        error = OSError(errno.ENOTEMPTY, "persistent writer")
        with patch.object(review_preview.shutil, "rmtree", side_effect=error) as remove, \
             patch.object(review_preview.time, "monotonic", side_effect=[0, 0, 6]), \
             patch.object(review_preview.time, "sleep"):
            with pytest.raises(OSError) as caught:
                _remove_profile("profile")
        assert caught.value is error
        assert remove.call_count == 2

    def test_profile_removal_does_not_retry_permission_errors(self):
        with patch.object(review_preview.shutil, "rmtree", side_effect=PermissionError(errno.EACCES, "denied")) as remove, \
             patch.object(review_preview.time, "sleep") as pause:
            with pytest.raises(PermissionError):
                _remove_profile("profile")
        remove.assert_called_once()
        pause.assert_not_called()

    @pytest.mark.skipif(not (os.name == 'posix'), reason='Process groups require POSIX')
    def test_graceful_close_waits_for_browser_then_delayed_children(self):
        process, connection = Mock(pid=4242), Mock()
        events = Mock()
        events.attach_mock(connection.send, "send")
        events.attach_mock(process.wait, "wait")
        with patch.object(review_preview.os, "killpg", side_effect=[None, None, ProcessLookupError()]) as killpg, \
             patch.object(review_preview.time, "sleep") as pause:
            _stop_browser(process, connection)
        assert json.loads(events.mock_calls[0].args[0])['method'] == 'Browser.close'
        assert events.mock_calls[1] == call.wait(timeout=5)
        assert killpg.call_args_list == [call(4242, signal.SIGTERM), call(4242, 0), call(4242, 0)]
        pause.assert_called_once()
        connection.recv.assert_not_called()  # Closing Chrome need not acknowledge CDP.

    @pytest.mark.skipif(not (os.name == 'posix'), reason='Process groups require POSIX')
    def test_lost_transport_and_hung_browser_force_only_owned_group(self):
        process, connection = Mock(pid=4242), Mock()
        connection.send.side_effect = OSError("connection gone")
        connection.close.side_effect = OSError("already closed")
        process.wait.side_effect = [subprocess.TimeoutExpired("chrome", 5),
                                    subprocess.TimeoutExpired("chrome", 5), 0]
        with patch.object(review_preview.os, "killpg", side_effect=[None, None, ProcessLookupError(), ProcessLookupError()]) as killpg:
            _stop_browser(process, connection)
        assert killpg.call_args_list == [call(4242, signal.SIGTERM), call(4242, signal.SIGKILL), call(4242, signal.SIGTERM), call(4242, 0)]
        assert process.wait.call_args_list == [call(timeout=5)] * 3
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    @pytest.mark.skipif(not (os.name == 'posix'), reason='Process groups require POSIX')
    def test_children_that_outlive_parent_have_bounded_shutdown(self):
        process = Mock(pid=4242)
        with patch.object(review_preview.os, "killpg") as killpg, \
             patch.object(review_preview.time, "monotonic", side_effect=[0, 2]):
            _stop_browser(process, None)
        assert killpg.call_args_list == [call(4242, signal.SIGTERM), call(4242, 0), call(4242, signal.SIGKILL)]

    def run_context(self, profile, failure=None):
        (profile / "DevToolsActivePort").write_text("1234\n/browser/test")
        response = io.BytesIO(json.dumps([{"type": "page", "url": "about:blank",
                                          "webSocketDebuggerUrl": "ws://localhost/page/test"}]).encode())
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=response)
        opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.object(review_preview.tempfile, "mkdtemp", return_value=str(profile)), \
             patch.object(review_preview, "find_browser", return_value="chrome"), \
             patch.object(review_preview.subprocess, "Popen") as launch, \
             patch.object(review_preview.urllib.request, "build_opener", return_value=opener), \
             patch.object(review_preview.websocket, "create_connection"), \
             patch.object(review_preview, "_stop_browser") as stop, \
             patch.object(review_preview, "_remove_profile", side_effect=OSError(errno.ENOTEMPTY, "still busy")):
            with browser():
                assert launch.call_args.kwargs['start_new_session'] == (os.name == 'posix')
                if failure is not None:
                    raise failure
        return stop

    def test_body_failure_stays_primary_when_profile_cleanup_fails(self, tmp_path):
        original = AssertionError("CSP assertion failed")
        directory = str(tmp_path)
        with pytest.raises(AssertionError) as caught:
            self.run_context(Path(directory), original)
        assert caught.value is original
        assert 'Browser cleanup failed' in original.__notes__[0]
        assert 'still busy' in original.__notes__[0]

    def test_cleanup_failure_fails_an_otherwise_successful_context(self, tmp_path):
        directory = str(tmp_path)
        with pytest.raises(OSError, match='still busy') as caught:
            self.run_context(Path(directory))
        assert 'Browser cleanup failed' in caught.value.__notes__[0]

    @contextmanager
    def fake_startup(self, profile, ready_at):
        state = SimpleNamespace(elapsed=0)
        response = io.BytesIO(json.dumps([{"type": "page", "url": "about:blank",
                                          "webSocketDebuggerUrl": "ws://localhost/page/test"}]).encode())
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=response)
        opener.open.return_value.__exit__ = Mock(return_value=False)

        def sleep(seconds):
            state.elapsed += seconds
            if ready_at is not None and state.elapsed >= ready_at:
                (profile / "DevToolsActivePort").write_text("1234\n/browser/test")

        clock = SimpleNamespace(monotonic=lambda: state.elapsed, sleep=sleep)
        with patch.object(review_preview, "time", clock), \
             patch.object(review_preview.tempfile, "mkdtemp", return_value=str(profile)), \
             patch.object(review_preview, "find_browser", return_value="chrome"), \
             patch.object(review_preview.subprocess, "Popen", return_value=Mock(poll=Mock(return_value=None))) as launch, \
             patch.object(review_preview.urllib.request, "build_opener", return_value=opener), \
             patch.object(review_preview.websocket, "create_connection") as connect, \
             patch.object(review_preview, "_stop_browser") as stop:
            state.launch, state.connect, state.stop = launch, connect, stop
            yield state

    def test_cold_browser_becoming_ready_after_ten_seconds_launches_once(self, tmp_path):
        directory = str(tmp_path)
        profile = Path(directory)
        with self.fake_startup(profile, ready_at=12) as state:
            with browser() as client:
                assert isinstance(client, DevTools)
                assert client.connection is state.connect.return_value
            state.launch.assert_called_once()
            state.stop.assert_called_once_with(state.launch.return_value, state.connect.return_value)
            assert state.elapsed >= 12
            assert state.elapsed < 12.1
            assert not profile.exists()

    def test_browser_that_never_becomes_ready_has_bounded_startup_and_cleanup(self, tmp_path):
        directory = str(tmp_path)
        profile = Path(directory)
        with self.fake_startup(profile, ready_at=None) as state:
            with pytest.raises(RuntimeError, match="startup timed out after 30s"):
                with browser():
                    pytest.fail("Browser without a DevTools port cannot become ready")
            assert state.elapsed >= 30
            assert state.elapsed < 30.1
            state.launch.assert_called_once()
            state.connect.assert_not_called()
            state.stop.assert_called_once_with(state.launch.return_value, None)
            assert not profile.exists()

    @pytest.mark.parametrize('initial', ['', '12'], ids=['empty', 'partial'])
    def test_browser_waits_for_a_complete_devtools_port(self, tmp_path, initial):
        (tmp_path / 'DevToolsActivePort').write_text(initial)
        with self.fake_startup(tmp_path, ready_at=.1) as state:
            with browser():
                assert state.elapsed >= .1
                state.connect.assert_called_once()

    def test_browser_exit_reports_executable_return_code_and_output(self, tmp_path):
        directory = str(tmp_path)
        with patch.object(review_preview.tempfile, 'mkdtemp', return_value=directory), patch.object(review_preview, 'find_browser', return_value='/usr/bin/google-chrome'), patch.object(review_preview.subprocess, 'Popen') as launch, patch.object(review_preview, '_stop_browser') as stop, patch.object(review_preview, '_remove_profile') as remove, patch.object(review_preview.time, 'monotonic', return_value=0), patch.object(review_preview.time, 'sleep') as pause:
            def exited(*args, **kwargs):
                kwargs["stderr"].write(b"browser startup diagnostic")
                return Mock(poll=Mock(return_value=23))
            launch.side_effect = exited
            with pytest.raises(RuntimeError, match='/usr/bin/google-chrome.*exit code 23.*browser startup diagnostic'):
                with browser():
                    pytest.fail('Exited browser cannot become ready')
            launch.assert_called_once()
            pause.assert_not_called()
            stop.assert_called_once()
            remove.assert_called_once_with(directory)

    def test_startup_failure_stays_primary_and_cleanup_is_attempted(self, tmp_path):
        original = FileNotFoundError("chrome missing")
        directory = str(tmp_path)
        with patch.object(review_preview.tempfile, 'mkdtemp', return_value=directory), patch.object(review_preview, 'find_browser', side_effect=original), patch.object(review_preview, '_remove_profile', side_effect=OSError(errno.ENOTEMPTY, 'still busy')) as remove:
            with pytest.raises(FileNotFoundError) as caught:
                with browser():
                    pytest.fail('Startup must fail before yielding')
        assert caught.value is original
        remove.assert_called_once_with(directory)
        assert 'Browser cleanup failed' in original.__notes__[0]
