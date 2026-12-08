import pytest
from unittest.mock import Mock, patch

from .support import Endpoint, eventually, plugin


class TestVideoSignaling:
    @pytest.mark.parametrize("service,path,enabled,available", [
        ("webrtc-camerastreamer", "/webcam/webrtc", True, True),
        ("webrtc-camerastreamer", "/webcam/webrtc", False, False),
        ("webrtc-camerastreamer", "http://other.local/webcam/webrtc", True, False),
        ("mjpegstreamer-adaptive", "/webcam/webrtc", True, False),
    ])
    def test_internal_video_signaling_uses_only_the_advertised_printer_endpoint(
            self, http_endpoint, service, path, enabled, available):
        listing = [{"name": "case", "service": service, "stream_url": path, "enabled": enabled}]
        client = plugin.HttpClient(http_endpoint, "printer-key")
        with patch.object(Endpoint, "webcams", listing):
            offer = client.camera_video_offer()
        assert Endpoint.requests[0] == ("/server/webcams/list", "printer-key")
        if not available:
            assert offer is None
            assert len(Endpoint.requests) == 1
            return
        answer = "v=0\r\na=candidate:1"
        client.camera_video_answer(offer["id"], answer)
        assert Endpoint.requests[1:] == [("/webcam/webrtc", "printer-key", "application/json")] * 2
        assert Endpoint.payloads[-2:] == [
            {"type": "request", "keepAlive": True},
            {"type": "answer", "id": offer["id"], "sdp": answer},
        ]


class TestVideoFallback:
    def test_video_client_limit_is_reported_with_snapshot_fallback(self, make_page, worker, monkeypatch):
        http = plugin.HttpClient("http://printer.local")
        monkeypatch.setattr(http, "_query", lambda _: {"webcams": [
            {"name": "case", "enabled": True, "service": "webrtc-camerastreamer", "stream_url": "/webcam/webrtc"},
        ]})
        monkeypatch.setattr(http, "json", lambda *_: {"error": "max clients reached"})
        client = Mock()
        client.status.return_value = {}
        client.video_offer.side_effect = http.camera_video_offer
        client.snapshot.return_value = {"image": "frame"}
        worker.monitor.client_factory = lambda *target: client
        page = make_page({}, {"host": "printer.local"})
        page.monitor = worker.monitor

        page.on_message({"type": "activity", "active": True, "playing": True, "mode": "webrtc"})
        generation = worker.monitor.generation
        eventually(lambda: any("image" in message for message in worker.messages))

        assert [message for message in worker.messages if message.get("type") == "stream_mode"] == [
            {"type": "stream_mode", "generation": generation, "mode": "snapshots", "video_busy": True},
        ]

    @pytest.mark.parametrize("has_offer", [True, False])
    def test_video_announces_fallback_before_the_first_snapshot(self, make_page, worker, has_offer):
        client = Mock()
        client.status.return_value = {}
        offer = {"id": "printer-session", "sdp": "v=0\r\n"}
        client.video_offer.return_value = offer if has_offer else None
        client.video_answer.side_effect = plugin.InvalidResponse("Rejected")
        client.snapshot.return_value = {"image": "frame"}
        monitor = worker.monitor
        monitor.client_factory = lambda *target: client
        page = make_page({}, {"host": "printer.local"})
        page.monitor = monitor
        page.on_message({"type": "activity", "active": True, "playing": True, "mode": "webrtc"})
        generation = monitor.generation
        expected = []
        if has_offer:
            eventually(lambda: any(message.get("type") == "video_offer" for message in worker.messages))
            answer = "v=0\r\ns=Browser answer\r\n"
            message = {"type": "video_answer", "generation": generation, "sdp": answer}
            page.on_message(message)
            page.on_message(message)
            expected.append({"type": "video_offer", "generation": generation, "sdp": offer["sdp"]})
        eventually(lambda: any("image" in message for message in worker.messages))
        if has_offer:
            client.video_answer.assert_called_once_with(offer["id"], answer)
        else:
            client.video_answer.assert_not_called()
        client.video_offer.assert_called_once_with()
        media = [message for message in worker.messages
                 if message.get("type") in ("video_offer", "stream_mode") or "image" in message]
        assert media == expected + [
            {"type": "stream_mode", "generation": generation, "mode": "snapshots"},
            {"generation": generation, "image": "frame"},
        ]


class TestVideoSession:
    @pytest.mark.parametrize("change", ["expired", "host"])
    def test_delayed_video_answer_cannot_start_playback(self, make_page, worker, change):
        config = {"host": "printer.local"}
        page = make_page({}, config)
        monitor = page.monitor = worker.monitor
        client = Mock()
        client.status.return_value = {}
        client.video_offer.return_value = {"id": "printer-session", "sdp": "v=0\r\n"}
        monitor.client_factory = lambda *target: client
        page.on_message({"type": "activity", "active": True, "playing": True, "mode": "webrtc"})
        eventually(lambda: any(message.get("type") == "video_offer" for message in worker.messages))
        generation = monitor.generation
        page.selected_target = Mock(wraps=page.selected_target)
        if change == "expired":
            with monitor.condition:
                monitor.expires = 0
        else:
            config["host"] = "different.local"
        page.on_message({"type": "video_answer", "generation": generation, "sdp": "v=0\r\n"})
        assert [message["generation"] for message in worker.messages if message.get("type") == "target"] == [generation]
        assert not monitor.current(monitor.generation)
        client.video_answer.assert_not_called()
        page.selected_target.assert_not_called()
