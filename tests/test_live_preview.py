from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from live_preview import PreviewSession, load_plugin


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setitem(sys.modules, "orca", None)
    preview = PreviewSession(load_plugin(), "{}")
    try:
        yield preview
    finally:
        preview.close()


def test_slow_subscriber_gets_latest_images_in_message_order(session):
    publish = session.page.post_message
    target = {"type": "target", "generation": 2}
    camera = {"image": "camera after selection", "generation": 2}
    screen_error = {"type": "device_screen", "device_screen": {"error": "unavailable"}, "generation": 2}
    screen = {"type": "device_screen", "device_screen": {"image": "latest"}, "generation": 2}

    publish({"image": "previous camera", "generation": 1})
    publish({"type": "device_screen", "device_screen": {"image": "previous screen"}, "generation": 1})
    publish(target)
    publish(camera)
    publish(screen_error)
    publish(screen)

    expected = [target, camera, screen_error, screen]
    assert [session.messages.get(timeout=1) for _ in expected] == expected


def test_control_backlog_ends_stream_without_waiting_for_subscriber(session):
    def publish_controls():
        for generation in range(1000):
            session.page.post_message({"type": "target", "generation": generation})

    publisher = threading.Thread(target=publish_controls, daemon=True)
    publisher.start()
    publisher.join(timeout=2)

    assert not publisher.is_alive()
    assert session.messages.get(timeout=1) is None
