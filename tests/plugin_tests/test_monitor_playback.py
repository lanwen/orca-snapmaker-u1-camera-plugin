import pytest
import threading
import time
from unittest.mock import Mock

from .support import acknowledge_frame, eventually, plugin, send_activity


class TestMonitorPlayback:
    def test_no_old_frame_after_target_change(self, worker):
        entered, release = threading.Event(), threading.Event()

        def factory(*target):
            client = Mock()
            client.status.return_value = {}
            def snapshot():
                if target == worker.target:
                    entered.set()
                    release.wait(timeout=2)
                return {"image": "old" if target == worker.target else "new"}
            client.snapshot.side_effect = snapshot
            return client

        worker.monitor.client_factory = factory
        send_activity(worker.monitor, worker.target, playing=True)
        assert entered.wait(timeout=2)
        send_activity(worker.monitor, worker.second_target, playing=True)
        release.set()
        eventually(lambda: any(m.get("image") == "new" for m in worker.messages))
        assert not any((m.get('image') == 'old' for m in worker.messages))

    def test_frames_wait_for_display_acknowledgement(self, worker):
        generation = send_activity(worker.monitor, worker.target, playing=True)
        eventually(lambda: any("image" in m for m in worker.messages))
        client = worker.clients[0]
        send_activity(worker.monitor, worker.target, playing=True)
        time.sleep(0.05)
        assert client.snapshot.call_count == 1
        acknowledge_frame(worker.monitor, generation - 1)
        time.sleep(0.05)
        assert client.snapshot.call_count == 1
        acknowledge_frame(worker.monitor, generation)
        eventually(lambda: client.snapshot.call_count == 2)

    def test_generation_is_announced_before_frames_on_play_and_target_change(self, worker):
        announced = set()
        displayed = []

        def display(message):
            worker.messages.append(message)
            if message.get("type") == "target":
                announced.add(message["generation"])
            elif "image" in message and message["generation"] in announced:
                displayed.append(message)
                # Model the page: only frames from a known generation are acknowledged.
                if sum(m["generation"] == message["generation"] for m in displayed) == 1:
                    acknowledge_frame(worker.monitor, message["generation"])

        worker.monitor.publish = display
        for target, playing in [(worker.target, False), (worker.target, True),
                                (worker.second_target, True)]:
            generation = send_activity(worker.monitor, target, playing=playing)
            assert generation in announced
            if playing:
                eventually(lambda: sum(m["generation"] == generation for m in displayed) == 2)

    @pytest.mark.parametrize(("method", "error", "code"), [
        ("start_monitor", TimeoutError("token=secret"), "C0002"),
        ("start_monitor", plugin.websocket.WebSocketBadStatusException("token=secret", 403),
         "C0004"),
        ("start_monitor", plugin.websocket.WebSocketBadStatusException("token=secret", 502),
         "C0008"),
        ("snapshot", TimeoutError("token=secret"), "C0003"),
        ("snapshot", plugin.InvalidResponse("token=secret"), "C0006"),
        ("snapshot", plugin.HttpStatusError(404), "C0009"),
        ("snapshot", RuntimeError("token=secret"), "C0001"),
    ])
    def test_camera_failures_report_the_operation_without_exception_details(self, worker, method, error, code):
        client = Mock()
        client.status.return_value = {"stats": {"state": "printing"}}
        getattr(client, method).side_effect = error
        worker.monitor.client_factory = lambda *target: client
        generation = send_activity(worker.monitor, worker.target, playing=True)
        eventually(lambda: any(m.get("failed") for m in worker.messages))

        message = next(m for m in worker.messages if m.get("failed"))
        assert message["generation"] == generation
        assert message["camera_code"] == code
        assert "secret" not in str(message)
        assert any(m.get("stats") == {"state": "printing"} for m in worker.messages)

    def test_explicit_stop_closes_camera_but_keeps_status_available(self, worker):
        generation = send_activity(worker.monitor, worker.target, playing=True)
        eventually(lambda: any("image" in m for m in worker.messages))
        first = worker.clients[0]
        send_activity(worker.monitor, worker.target, playing=False)
        acknowledge_frame(worker.monitor, generation)
        eventually(lambda: len(worker.clients) == 2 and worker.clients[1].status.called)
        first.close.assert_called_once()
        worker.clients[1].start_monitor.assert_not_called()
        worker.clients[1].snapshot.assert_not_called()
