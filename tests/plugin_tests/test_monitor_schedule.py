import pytest
import threading
import types
from unittest.mock import Mock, patch

from .support import plugin


class TestWorkerSchedule:
    def test_idle_worker_waits_for_a_local_recheck(self, scheduled_worker):
        state = scheduled_worker
        state.monitor.run()
        assert state.waits == [300]
        state.factory.assert_not_called()

    def test_idle_timeouts_recheck_without_work_and_update_wakes_immediately(self, scheduled_worker):
        state = scheduled_worker
        created_at = []
        def create(*target):
            created_at.append(state.now)
            return state.client
        state.factory.side_effect = create
        def wait(timeout):
            state.waits.append(timeout)
            if len(state.waits) == 1:
                state.now += timeout
            elif len(state.waits) == 2:
                state.now += .1
                state.monitor.update(("printer", ""), playing=False)
            else:
                state.monitor.closed = True
        state.monitor.condition.wait = wait
        state.monitor.run()
        assert state.waits == [300, 300, 3]
        assert created_at == [400.1]
        state.factory.assert_called_once_with("printer", "")
        state.client.status.assert_called_once()

    @pytest.mark.parametrize("duration,command_duration,expected", [
        pytest.param(0, 0, 3, id="next-status"),
        pytest.param(1, 0, 2, id="status-after-work"),
        pytest.param(0, 1, 2.5, id="lease-before-forced-readback"),
    ])
    def test_stopped_camera_waits_for_status_or_lease(self, scheduled_worker, duration, command_duration, expected):
        state = scheduled_worker
        def status():
            state.now += duration
            return {"stats": {"state": "standby"}}
        state.client.status.side_effect = status
        def command(enabled):
            state.now += command_duration
        state.client.set_light.side_effect = command
        state.monitor.update(("printer", ""), True if command_duration else None, playing=False)
        state.monitor.run()
        assert state.waits == [expected]
        state.client.start_monitor.assert_not_called()
        state.client.snapshot.assert_not_called()
        state.client.close.assert_called_once()

    def test_factory_retry_expires_into_a_bounded_idle_wait(self, scheduled_worker, capsys):
        state = scheduled_worker
        attempts = []
        def fail(*target):
            attempts.append(state.now)
            if len(attempts) > 1:
                raise TimeoutError("timed out")
            raise OSError("unavailable")
        state.factory.side_effect = fail
        def wait(timeout=None):
            state.waits.append(timeout)
            if len(state.waits) >= 3:
                state.monitor.closed = True
            else:
                state.now += timeout
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert state.waits == [3, .5, 300]
        assert attempts == [100, 103]
        failures = [message for message in state.messages if message.get("failed")]
        assert len(failures) == 2
        first = failures[0]
        assert capsys.readouterr().err.splitlines() == [
            f"[Snapmaker U1 Tab] Camera failure {first['camera_code']}: {first['camera']}"
        ]

    def test_generation_change_does_not_inherit_a_failed_factory_retry(self, scheduled_worker):
        state = scheduled_worker
        attempts = []
        def create(*target):
            attempts.append((target, state.now))
            if len(attempts) == 1:
                raise OSError("unavailable")
            return state.client
        state.factory.side_effect = create
        def wait(timeout):
            state.waits.append(timeout)
            if len(state.waits) == 1:
                state.now += .25
                state.monitor.update(("second", ""), playing=False)
            else:
                state.monitor.closed = True
        state.monitor.condition.wait = wait
        state.monitor.update(("first", ""), playing=False)
        state.monitor.run()
        assert attempts == [(("first", ""), 100), (("second", ""), 100.25)]
        assert state.waits == [3, 3]
        assert not any(message.get("generation") == 1 and "stats" in message
                       for message in state.messages)

    def test_camera_retry_keeps_independent_status_deadlines(self, scheduled_worker):
        state = scheduled_worker
        status_times, camera_times = [], []
        def status():
            status_times.append(state.now)
            return {}
        def snapshot():
            camera_times.append(state.now)
            if len(camera_times) == 2:
                raise OSError("camera unavailable")
            return {"image": "frame"}
        state.client.status.side_effect = status
        state.client.snapshot.side_effect = snapshot
        def wait(timeout):
            state.waits.append(timeout)
            if len(state.waits) == 1:
                state.now = 101
                state.monitor.frame_loaded(generation)
            elif len(state.waits) <= 3:
                state.now += timeout
                state.monitor.update(("printer", ""), playing=True)
            else:
                state.monitor.closed = True
        state.monitor.condition.wait = wait
        generation = state.monitor.update(("printer", ""), playing=True)
        state.monitor.run()
        assert state.waits == [3, 2, 1, 2]
        assert status_times == [100, 103]
        assert camera_times == [100, 101, 104]
        assert state.client.start_monitor.call_count == 2

    def test_camera_renews_while_the_previous_frame_awaits_acknowledgement(self, scheduled_worker):
        state = scheduled_worker
        renewals = []
        def renew():
            renewals.append(state.now)
            if len(renewals) == 2:
                state.monitor.closed = True
        def snapshot():
            for deadline in range(101, 160):
                state.now = deadline
                assert state.monitor.renew(("printer", ""), state.monitor.generation, playing=True)
            state.now = 159.5
            assert state.monitor.renew(("printer", ""), state.monitor.generation, playing=True)
            return {"image": "frame"}
        state.client.start_monitor.side_effect = renew
        state.client.snapshot.side_effect = snapshot
        def wait(timeout):
            state.waits.append(timeout)
            if len(state.waits) > 2:
                state.monitor.closed = True
                return
            state.now += timeout
            state.monitor.update(("printer", ""), playing=True)
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=True)
        state.monitor.run()
        assert state.waits == [.5]
        assert renewals == [100, 160]
        state.client.snapshot.assert_called_once()

    def test_metadata_failure_preserves_the_next_status_phase(self, scheduled_worker):
        state = scheduled_worker
        def metadata():
            state.now += 1
            state.monitor.update(("printer", ""), playing=True)
            if state.client.refresh_metadata.call_count > 1:
                state.monitor.closed = True
            raise RuntimeError("metadata unavailable")
        state.client.refresh_metadata.side_effect = metadata
        state.monitor.update(("printer", ""), playing=True)
        state.monitor.run()
        assert state.waits == [2]
        state.client.status.assert_called_once()
        state.client.start_monitor.assert_not_called()
        state.client.snapshot.assert_not_called()
        kinds = ["status" if message.get("stats") is not None else "failure"
                 for message in state.messages if "stats" in message or "failed" in message]
        assert kinds == ["status", "failure"]

    def test_light_arriving_during_status_is_reconsidered_before_sleep(self, scheduled_worker):
        state = scheduled_worker
        def status():
            if state.client.status.call_count == 1:
                state.monitor.update(("printer", ""), True, playing=False)
            return {}
        state.client.status.side_effect = status
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        state.client.set_light.assert_called_once_with(True)
        assert state.client.status.call_count == 2
        assert state.waits == [3]

    @pytest.mark.parametrize('failure', [
        pytest.param('activation', id='activation'),
        pytest.param('snapshot', id='snapshot'),
    ])
    def test_camera_failures_preserve_status_cadence_and_recover(self, failure):
        now = [100.0]
        messages, status_times, camera_times = [], [], []
        client = Mock()

        def status():
            assert not client.close.called
            status_times.append(now[0])
            return {"stats": {"state": "standby"}}

        def camera():
            camera_times.append(now[0])
            if len(camera_times) <= 3:
                raise OSError("http://printer?token=secret")
            return {"image": "frame"}

        client.status.side_effect = status
        if failure == "activation":
            client.start_monitor.side_effect = camera
            client.snapshot.return_value = {"image": "frame"}
        else:
            client.snapshot.side_effect = camera

        def wait(timeout):
            now[0] += .25
            monitor.update(("printer", ""), playing=True)
            if now[0] >= 110:
                monitor.closed = True

        with patch.object(plugin.threading.Thread, "start"), \
                patch.object(plugin.time, "monotonic", side_effect=lambda: now[0]):
            factory = Mock(return_value=client)
            monitor = plugin.Monitor(messages.append, factory)
            monitor.condition.wait = wait
            monitor.update(("printer", ""), playing=True)
            monitor.run()
        assert status_times == [100, 103, 106, 109]
        assert sum(((m.get('stats') or {}).get('state') == 'standby' for m in messages)) == 4
        assert camera_times == [100, 103, 106, 109]
        assert any((m.get('image') == 'frame' for m in messages))
        assert sum((m.get('failed', False) for m in messages)) == 3
        assert 'secret' not in str(messages)
        factory.assert_called_once()
        client.close.assert_called_once()

    def test_camera_activates_immediately_and_renews_after_sixty_seconds(self):
        now = [100]
        client = Mock()
        client.status.return_value = {}
        activations = []

        def snapshot():
            activations.append(client.start_monitor.call_count)
            if len(activations) == 3:
                monitor.closed = True
            else:
                deadline = 159 if len(activations) == 1 else 160
                while now[0] < deadline:
                    now[0] += 1
                    assert monitor.renew(("printer", ""), monitor.generation, playing=True)
                monitor.frame_ready = True
            return {"image": "frame"}

        client.snapshot.side_effect = snapshot
        with patch.object(plugin.threading.Thread, "start"), \
                patch.object(plugin.time, "monotonic", side_effect=lambda: now[0]):
            monitor = plugin.Monitor(Mock(), lambda *target: client)
            monitor.update(("printer", ""), playing=True)
            monitor.run()
        assert activations == [1, 1, 2]
        client.close.assert_called_once()


class TestWorkerPolling:
    def advance(self, state, seconds):
        end = state.now + seconds
        while state.now < end:
            state.now = min(state.now + 1, end)
            assert state.monitor.renew(state.monitor.target, state.monitor.generation,
                                       playing=state.monitor.playing)

    def test_short_status_durations_do_not_accumulate_phase_drift(self, scheduled_worker):
        state = scheduled_worker
        starts, durations = [], [.25, .5, .75, .1]
        def status():
            starts.append(state.now)
            self.advance(state, durations[len(starts) - 1])
            return {}
        def wait(timeout):
            state.waits.append(timeout)
            if len(starts) == len(durations):
                state.monitor.closed = True
            else:
                self.advance(state, timeout)
        state.client.status.side_effect = status
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 103, 106, 109]
        assert state.waits == pytest.approx([2.75, 2.5, 2.25, 2.9])
        state.client.snapshot.assert_not_called()

    def test_long_status_skips_missed_ticks_without_a_catchup_burst(self, scheduled_worker):
        state = scheduled_worker
        starts, ends = [], []
        running = False
        def status():
            nonlocal running
            assert not running
            running = True
            starts.append(state.now)
            self.advance(state, 7 if len(starts) == 1 else .25)
            ends.append(state.now)
            running = False
            return {}
        def wait(timeout):
            state.waits.append(timeout)
            if len(starts) == 2:
                state.monitor.closed = True
            else:
                self.advance(state, timeout)
        state.client.status.side_effect = status
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 107]
        assert ends == [107, 107.25]
        assert state.waits == [1.75]

    @pytest.mark.parametrize("duration", [1, 7], ids=["short", "missed-ticks"])
    @pytest.mark.parametrize("fails", [False, True], ids=["metadata-success", "metadata-failure"])
    def test_metadata_cannot_hide_live_status_or_accumulate_poll_drift(self, scheduled_worker, duration, fails):
        state = scheduled_worker
        starts, events = [], []
        def status():
            starts.append(state.now)
            self.advance(state, .25)
            return {"stats": {"state": "standby"}}
        def publish(data):
            state.messages.append(data)
            if "stats" in data:
                events.append("live-status")
        def metadata():
            events.append("metadata")
            if state.client.refresh_metadata.call_count == 1:
                self.advance(state, duration)
                if fails:
                    raise RuntimeError("metadata unavailable")
        def wait(timeout):
            state.waits.append(timeout)
            if len(starts) == 2:
                state.monitor.closed = True
            else:
                self.advance(state, timeout)
        state.monitor.publish = publish
        state.client.status.side_effect = status
        state.client.refresh_metadata.side_effect = metadata
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 103 if duration == 1 else 107.25]
        assert state.waits == ([1.75, 2.75] if duration == 1 else [1.5])
        assert events == ["live-status", "metadata", "live-status", "metadata"]
        assert sum(message.get("failed", False) for message in state.messages) == int(fails)
        state.client.start_monitor.assert_not_called()

    @pytest.mark.parametrize("operation", ["start_monitor", "snapshot"], ids=["activation", "snapshot"])
    def test_camera_overrun_allows_one_current_status_then_a_future_slot(self, scheduled_worker, operation):
        state = scheduled_worker
        starts = []
        def status():
            starts.append(state.now)
            self.advance(state, .25)
            return {}
        def camera():
            self.advance(state, 7)
            return {"image": "frame"}
        state.client.status.side_effect = status
        getattr(state.client, operation).side_effect = camera
        state.monitor.update(("printer", ""), playing=True)
        state.monitor.run()
        assert starts == [100, 107.25]
        assert state.waits == [1.5]
        state.client.start_monitor.assert_called_once()
        state.client.snapshot.assert_called_once()

    def test_status_errors_advance_the_same_phase_without_metadata_or_overlap(self, scheduled_worker):
        state = scheduled_worker
        starts = []
        def status():
            starts.append(state.now)
            self.advance(state, .75)
            raise TimeoutError("request expired")
        def wait(timeout):
            state.waits.append(timeout)
            if len(starts) == 3:
                state.monitor.closed = True
            else:
                self.advance(state, timeout)
        state.client.status.side_effect = status
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 103, 106]
        assert state.waits == [2.25] * 3
        assert [message["status_error"] for message in state.messages if "status_error" in message] == ["timeout"] * 3
        state.client.refresh_metadata.assert_not_called()

    def test_light_readback_resets_phase_after_the_command(self, scheduled_worker):
        state = scheduled_worker
        starts = []
        def status():
            starts.append(state.now)
            self.advance(state, .5)
            return {}
        def wait(timeout):
            state.waits.append(timeout)
            if len(starts) == 1:
                self.advance(state, 1)
                assert state.monitor.renew(("printer", ""), state.monitor.generation, True, playing=False)
            elif len(starts) == 2:
                self.advance(state, timeout)
            else:
                state.monitor.closed = True
        state.client.status.side_effect = status
        state.client.set_light.side_effect = lambda enabled: self.advance(state, .25)
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 101.75, 104.75]
        assert state.waits == [2.5] * 3
        state.client.set_light.assert_called_once_with(True)
        state.factory.assert_called_once()

    @pytest.mark.parametrize("change", ["target", "playback"])
    def test_new_session_resets_phase_instead_of_inheriting_the_previous_target(self, scheduled_worker, change):
        state = scheduled_worker
        starts = []
        def status():
            starts.append(state.now)
            self.advance(state, .25)
            return {}
        def wait(timeout):
            state.waits.append(timeout)
            if len(starts) == 1:
                self.advance(state, 1)
                target = ("second", "") if change == "target" else ("printer", "")
                state.monitor.update(target, playing=change == "playback")
            else:
                state.monitor.closed = True
        state.client.status.side_effect = status
        state.monitor.condition.wait = wait
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 101.25]
        assert state.waits == [2.75, 2.75]
        assert state.factory.call_count == 2
        assert state.monitor.generation == 2

    def test_lease_expiry_during_status_does_not_publish_or_start_a_new_poll(self, scheduled_worker):
        state = scheduled_worker
        def status():
            state.now += 4
            return {"stats": {"state": "standby"}}
        state.client.status.side_effect = status
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert state.waits == [300]
        state.client.status.assert_called_once()
        state.client.refresh_metadata.assert_not_called()
        state.client.close.assert_called_once()
        assert not any("stats" in message for message in state.messages)

    @pytest.mark.parametrize("duration", [3, 6], ids=["one-tick", "two-ticks"])
    def test_completion_on_a_tick_allows_one_current_poll_without_a_burst(self, scheduled_worker, duration):
        state = scheduled_worker
        starts = []
        def status():
            starts.append(state.now)
            if len(starts) == 1:
                self.advance(state, duration)
            elif len(starts) > 2:
                state.monitor.closed = True
            return {}
        state.client.status.side_effect = status
        state.monitor.update(("printer", ""), playing=False)
        state.monitor.run()
        assert starts == [100, 100 + duration]
        assert state.waits == [3]

    def test_overdue_poll_start_always_advances_to_a_strictly_future_phase_slot(self, scheduled_worker):
        state = scheduled_worker
        state.now = 2 ** 20 - 3.1
        phase = state.now
        starts = []
        def status():
            starts.append(state.now)
            if len(starts) > 2:
                state.monitor.closed = True
            return {}
        state.client.status.side_effect = status
        state.client.start_monitor.side_effect = lambda: self.advance(state, 6)
        state.monitor.update(("printer", ""), playing=True)
        state.monitor.run()
        assert starts == [phase, phase + 6]
        assert state.waits == pytest.approx([3])
        state.client.start_monitor.assert_called_once()
        state.client.snapshot.assert_called_once()


@pytest.fixture
def scheduled_worker(monkeypatch):
    state = types.SimpleNamespace(now=100.0, waits=[], messages=[])
    state.client = Mock()
    state.client.status.return_value = {"stats": {"state": "standby"}}
    state.client.snapshot.return_value = {"image": "frame"}
    state.factory = Mock(return_value=state.client)
    monkeypatch.setattr(plugin, "time", types.SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(plugin, "threading", types.SimpleNamespace(
        Condition=threading.Condition, Thread=lambda **kwargs: Mock()))
    state.monitor = plugin.Monitor(state.messages.append, state.factory)
    def wait(timeout=None):
        state.waits.append(timeout)
        state.monitor.closed = True
    state.monitor.condition.wait = wait
    return state
