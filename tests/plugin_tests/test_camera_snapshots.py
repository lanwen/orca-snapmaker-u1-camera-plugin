import pytest
from unittest.mock import Mock, patch

from .support import Endpoint, plugin


class TestCameraSnapshots:
    def test_snapshot_marks_old_timestamp_stale(self, http_endpoint):
        printer = plugin.Printer(http_endpoint, "secret")
        frame = printer.snapshot()
        assert frame['frozen']
        assert frame['image'].startswith('data:image/jpeg;base64,')
        first_request = Endpoint.requests[-1][0]
        printer.snapshot()
        assert Endpoint.requests[-1][0] != first_request, 'Repeated snapshots must bypass the HTTP cache'
        assert Endpoint.requests[-1][1] == 'secret'

    def test_fps_counts_new_images_instead_of_downloads(self, http_endpoint):
        printer = plugin.Printer(http_endpoint)
        printer.http.camera_snapshot = Mock(side_effect=[plugin.CameraSnapshot(b'\xff\xd8first', 1_000_000_000),
                                        plugin.CameraSnapshot(b'\xff\xd8first', 1_000_000_000),
                                        plugin.CameraSnapshot(b'\xff\xd8second', 1_000_000_000)])
        with patch.object(plugin.time, "monotonic", side_effect=[10, 10.1, 10.2]), \
                patch.object(plugin.time, "time", return_value=1_000_000_000):
            displayed_rates = [printer.snapshot()["fps"]
                               for _ in range(3)]
            assert displayed_rates == [0, 0, 5], 'Downloading an identical image must not increase the displayed frame rate'

    def test_stream_freshness_uses_timestamp_instead_of_identical_image_content(self, http_endpoint):
        printer = plugin.Printer(http_endpoint)
        printer.http.camera_snapshot = Mock(return_value=plugin.CameraSnapshot(b'\xff\xd8still', 100))
        with patch.object(plugin.time, "time", return_value=105):
            assert not printer.snapshot()['frozen']
        with patch.object(plugin.time, "time", return_value=106):
            assert printer.snapshot()['frozen']
        printer.http.camera_snapshot.return_value = plugin.CameraSnapshot(b'\xff\xd8still', None)
        assert not printer.snapshot()['frozen']

    def test_snapshot_validates_jpeg_and_decodes_optional_timestamp(self, http_endpoint):
        client = plugin.HttpClient(http_endpoint)
        with patch.object(client, "request", return_value=(b'not a jpeg', None)), \
                pytest.raises(RuntimeError, match='JPEG'):
            client.camera_snapshot()
        with patch.object(client, "request", return_value=(b'\xff\xd8image', 'invalid')), \
                pytest.raises(RuntimeError, match='timestamp'):
            client.camera_snapshot()
        with patch.object(client, "request", return_value=(b'\xff\xd8image', None)):
            assert client.camera_snapshot() == plugin.CameraSnapshot(b'\xff\xd8image', None)
