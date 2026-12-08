import pytest
import socket
import threading
import time
from queue import Queue
from unittest.mock import Mock, patch

from .support import acknowledge_frame, eventually, plugin, send_activity, send_light


class TestMonitorLifecycle:
    @pytest.mark.parametrize("unload", [False, True], ids=["target-change", "unload"])
    @pytest.mark.parametrize("operation", ["status", "start_monitor", "snapshot"])
    def test_target_change_and_unload_interrupt_active_http(self, operation, unload, http_endpoint):
        local, peer = socket.socketpair()
        entered = threading.Event()
        http = plugin.HttpClient("http://printer")
        first, second = Mock(), Mock()
        first.close.side_effect = http.close
        first.status.return_value = {}
        getattr(first, operation).side_effect = lambda: http.request("/")
        second.status.return_value = {}
        clients = iter((first, second))
        monitor = plugin.Monitor(Mock(), lambda *args: next(clients))
        original_connect = plugin.NetworkOperation.connect

        def connect(operation, *args):
            if threading.current_thread() is not monitor.thread:
                return original_connect(operation, *args)
            entered.set()
            return operation.track(local)
        try:
            with patch.object(plugin.NetworkOperation, "connect", connect):
                send_activity(monitor, (http_endpoint, ""), playing=True)
                assert entered.wait(1)
                started = time.monotonic()
                if unload:
                    monitor.close()
                    assert not monitor.thread.is_alive()
                else:
                    send_activity(monitor, (http_endpoint, "second"), playing=True)
                    eventually(lambda: second.status.called)
                assert time.monotonic() - started < 0.7
        finally:
            monitor.close()
            peer.close()
        first.close.assert_called_once()

    @pytest.mark.parametrize("action", ["light", "frame", "target", "close"])
    def test_waiting_worker_rechecks_notifications_before_its_deadline(self, worker, action):
        monitor = worker.monitor
        waits = Queue()
        with monitor.condition:
            wait = monitor.condition.wait
            def observe(timeout=None):
                if threading.current_thread() is monitor.thread:
                    waits.put(timeout)
                return wait(timeout)
            monitor.condition.wait = observe
            generation = send_activity(monitor, worker.target, playing=True)
        timeout = waits.get(timeout=1)
        assert timeout > 1, "The next status deadline, rather than a polling tick, blocks the worker"
        first = worker.clients[0]
        assert first.snapshot.call_count == 1
        if action == "close":
            monitor.close()
            assert not monitor.thread.is_alive()
        else:
            if action == "light":
                send_light(monitor, True)
            elif action == "frame":
                acknowledge_frame(monitor, generation)
            else:
                send_activity(monitor, worker.second_target, playing=True)
            assert waits.get(timeout=1) > 0
            if action == "light":
                first.set_light.assert_called_once_with(True)
                assert first.snapshot.call_count == 1
            elif action == "frame":
                assert first.snapshot.call_count == 2
            else:
                first.close.assert_called_once()
                assert len(worker.clients) == 2
                assert worker.clients[1].target == worker.second_target

    def test_pause_resume_target_change_and_unload(self, worker):
        send_activity(worker.monitor, worker.target, playing=True)
        eventually(lambda: any("image" in message for message in worker.messages))
        first = worker.clients[0]
        worker.monitor.invalidate()
        eventually(lambda: first.close.called)
        count = len(worker.messages)
        time.sleep(0.05)
        assert len(worker.messages) == count
        with worker.monitor.condition:
            generation = send_activity(worker.monitor, worker.second_target, playing=True)
            send_light(worker.monitor, True)
        eventually(lambda: len(worker.clients) == 2 and worker.clients[1].snapshot.called)
        assert worker.clients[1].target == worker.second_target
        worker.clients[1].set_light.assert_called_once_with(True)
        assert worker.messages[-1]['generation'] == generation
        worker.monitor.close()
        assert not worker.monitor.thread.is_alive()

    def test_expired_lease_stops_client(self, worker):
        send_activity(worker.monitor, worker.target, playing=True)
        eventually(lambda: bool(worker.clients))
        with worker.monitor.condition:
            worker.monitor.expires = 0
            worker.monitor.condition.notify()
        eventually(lambda: worker.clients[0].close.called)

    def test_errors_are_visible_and_secret_urls_are_not(self, worker):
        def fail(*target):
            raise OSError("http://printer?token=secret")
        worker.monitor.client_factory = fail
        send_activity(worker.monitor, worker.target, playing=False)
        eventually(lambda: any(m.get("failed") for m in worker.messages))
        assert worker.messages[-1]['failed']
        assert 'secret' not in str(worker.messages)


class TestAtomicSessionThreads:
    def test_invalidation_before_atomic_apply_rejects_the_command_and_cancels_old_client(self, worker):
        monitor = worker.monitor
        generation = send_activity(monitor, worker.target, playing=True)
        eventually(lambda: worker.clients and worker.clients[0].snapshot.called)
        token = monitor.session("light", generation)
        captured, proceed = threading.Event(), threading.Event()
        applied = []
        def command():
            captured.set()
            assert proceed.wait(1)
            applied.append(monitor.apply(token, worker.target, enabled=True))
        thread = threading.Thread(target=command)
        thread.start()
        try:
            assert captured.wait(1)
            monitor.invalidate()
        finally:
            proceed.set()
            thread.join(1)
        assert not thread.is_alive()
        assert applied == [False]
        assert monitor.target is None
        assert monitor.light is None
        worker.clients[0].set_light.assert_not_called()
        worker.clients[0].close.assert_called_once()
