import pytest
import socket
import threading
import time
from unittest.mock import Mock, patch

from .support import estimate_status, plugin, send_activity


class TestMetadataCache:
    def test_metadata_cache_tracks_run_resets_and_refreshes_with_bounded_retry(self):
        printer = plugin.Printer("http://printer.local")
        status = estimate_status()
        printer.http.query_objects = Mock(return_value=status)
        printer.http.file_metadata = Mock(return_value={"slicer": "OrcaSlicer", "estimated_time": 2081,
                                                        "modified": 1})
        with patch.object(plugin.time, "monotonic", return_value=100) as clock:
            assert printer.status()['stats']['planned_total'] is None
            printer.refresh_metadata()
            assert printer.status()['stats']['remaining'] == pytest.approx(1331.84, abs=0.5 * 10 ** (-7), rel=0)
            queries = printer.http.query_objects.call_args.args
            for name in ("fan_generic cavity_fan", "fan", "fan_generic e1_fan", "fan_generic e2_fan", "fan_generic e3_fan", "heater_fan power_fan", *("heater_fan e%d_nozzle_fan" % tool for tool in range(4))):
                assert plugin.ObjectQuery(name, ('speed', 'rpm')) in queries
            assert plugin.ObjectQuery('purifier', ('power_detected', 'exhaust_fan', 'inner_fan', 'inner_fan_rpm')) in queries
            assert plugin.ObjectQuery('gcode_move', ('speed_factor',)) in queries
            assert plugin.ObjectQuery('virtual_sdcard', ('progress', 'file_position', 'file_size')) in queries
            for state in ("paused", "printing"):
                status["print_stats"]["state"] = state
                assert printer.status()['stats']['planned_total'] == 2081
                printer.refresh_metadata()
            assert printer.http.file_metadata.call_count == 1
            clock.return_value = 130
            printer.http.file_metadata.return_value = {"slicer": "OrcaSlicer", "estimated_time": 3000,
                                                        "modified": 2}
            assert printer.status()['stats']['planned_total'] is None
            printer.refresh_metadata()
            assert printer.status()['stats']['planned_total'] == 3000
            printer.http.file_metadata.side_effect = RuntimeError("Unavailable")
            clock.return_value = 160
            assert printer.status()['stats']['planned_total'] is None
            printer.refresh_metadata()
            assert printer.status()['stats']['planned_total'] is None
            before = printer.http.file_metadata.call_count
            printer.status()
            printer.refresh_metadata()
            assert printer.http.file_metadata.call_count == before
            for section, field, value in [("print_stats", "filename", "second.gcode"),
                                          ("print_stats", "total_duration", 1),
                                          ("virtual_sdcard", "file_position", 1),
                                          ("virtual_sdcard", "file_size", 2000)]:
                before = printer.http.file_metadata.call_count
                status[section][field] = value
                assert printer.status()['stats']['planned_total'] is None
                printer.refresh_metadata()
                assert printer.http.file_metadata.call_count == before + 1
                printer.status()
                printer.refresh_metadata()
                assert printer.http.file_metadata.call_count == before + 1
            # Same-name reprint after completion fetches immediately, even after failure.
            status["print_stats"]["state"] = "complete"
            printer.status()
            status["print_stats"]["state"] = "printing"
            before = printer.http.file_metadata.call_count
            printer.status()
            printer.refresh_metadata()
            assert printer.http.file_metadata.call_count == before + 1
            clock.return_value = 190
            printer.http.file_metadata.side_effect = None
            printer.http.file_metadata.return_value = []
            printer.status()
            printer.refresh_metadata()
            assert printer.status()['stats']['planned_total'] is None
            before = printer.http.file_metadata.call_count
            printer.status()
            printer.refresh_metadata()
            assert printer.http.file_metadata.call_count == before
            clock.return_value = 220
            printer.http.file_metadata.return_value = {"slicer": "OrcaSlicer", "estimated_time": 2081}
            printer.status()
            printer.refresh_metadata()
            assert printer.status()['stats']['planned_total'] == 2081

    def test_metadata_size_must_match_the_active_reader_when_available(self):
        printer = plugin.Printer("http://printer.local")
        printer.http.query_objects = Mock(return_value=estimate_status())
        printer.http.file_metadata = Mock(return_value={"slicer": "OrcaSlicer", "estimated_time": 2081,
                                                        "size": 2000})
        printer.status()
        printer.refresh_metadata()
        assert printer.status()['stats']['planned_total'] is None
        printer.metadata_retry_at = 0
        printer.http.file_metadata.return_value["size"] = 1000
        printer.status()
        printer.refresh_metadata()
        assert printer.status()['stats']['remaining'] == pytest.approx(1331.84, abs=0.5 * 10 ** (-7), rel=0)

    @pytest.mark.parametrize('section,field,value', [
        pytest.param('print_stats', 'filename', 'next.gcode', id='filename'),
        pytest.param('print_stats', 'total_duration', 1, id='total_duration'),
        pytest.param('virtual_sdcard', 'file_position', 1, id='file_position'),
        pytest.param('virtual_sdcard', 'file_size', 2000, id='file_size'),
        pytest.param('print_stats', 'state', 'complete', id='state'),
    ])
    def test_cached_metadata_is_revalidated_before_enriching_a_fresh_run(self, section, field, value):
        changes = [("print_stats", "filename", "next.gcode"),
                   ("print_stats", "total_duration", 1),
                   ("virtual_sdcard", "file_position", 1),
                   ("virtual_sdcard", "file_size", 2000),
                   ("print_stats", "state", "complete")]
        printer = plugin.Printer("http://printer")
        status = estimate_status()
        printer.http.query_objects = Mock(return_value=status)
        def metadata(filename):
            status[section][field] = value
            return {"estimated_time": 2081, "size": 1000}

        printer.http.file_metadata = Mock(side_effect=metadata)
        assert printer.status()['stats']['planned_total'] is None
        printer.refresh_metadata()
        assert printer.status()['stats']['planned_total'] is None
        if field == "state":
            status[section][field] = "printing"
            assert printer.status()['stats']['planned_total'] is None
        assert printer.http.file_metadata.call_count == 1

    def test_file_metadata_encodes_filename_and_uses_authenticated_transport(self):
        client = plugin.HttpClient("http://printer.local", "secret")
        with patch.object(client, "json", return_value={"result": {"estimated_time": 2081}}) as request:
            assert client.file_metadata('folder/a & b.gcode') == {'estimated_time': 2081}
            request.assert_called_once_with("/server/files/metadata?filename=folder%2Fa%20%26%20b.gcode", None)


class TestWorkerMetadata:
    @pytest.mark.parametrize('failure', [
        pytest.param(False, id='metadata-available'),
        pytest.param(True, id='metadata-failure'),
    ])
    def test_metadata_enriches_only_the_next_fresh_status(self, failure):
        now, messages, queries = [100.0], [], []
        printer = plugin.Printer("http://printer")

        def query(*objects):
            queries.append(now[0])
            status = estimate_status()
            status["heater_bed"] = {"temperature": 60 + len(queries)}
            return status

        def publish(message):
            if "stats" in message:
                messages.append(message)
                if len(messages) == 2:
                    monitor.closed = True

        def wait(timeout):
            now[0] += .25
            send_activity(monitor, ("printer", ""), playing=False)

        printer.http.query_objects = Mock(side_effect=query)
        printer.http.file_metadata = Mock(return_value={"estimated_time": 2081})
        if failure:
            printer.http.file_metadata.side_effect = OSError("http://printer?token=secret")
        with patch.object(plugin.threading.Thread, "start"), \
                patch.object(plugin.time, "monotonic", side_effect=lambda: now[0]):
            monitor = plugin.Monitor(publish, lambda *target: printer)
            monitor.condition.wait = wait
            send_activity(monitor, ("printer", ""), playing=False)
            monitor.run()
        assert queries == [100, 103]
        assert [m['stats']['bed']['temperature'] for m in messages] == [61, 62]
        assert [m['stats']['planned_total'] for m in messages] == [None, None if failure else 2081]
        assert 'secret' not in str(messages)
        assert all(('status_error' not in m for m in messages))
        printer.http.file_metadata.assert_called_once_with("part.gcode")

    @pytest.mark.parametrize('unload', [
        pytest.param(False, id='target-change'),
        pytest.param(True, id='unload'),
    ])
    def test_target_change_and_unload_cancel_blocked_metadata(self, unload, http_endpoint):
        local, peer = socket.socketpair()
        entered, next_status = threading.Event(), threading.Event()
        messages = []
        printer = plugin.Printer("http://first")
        printer.http.query_objects = Mock(return_value=estimate_status())
        printer.http.file_metadata = lambda filename: printer.http.json("/metadata")
        second = Mock()

        def status():
            next_status.set()
            return {"stats": {"state": "standby", "planned_total": None}}

        second.status.side_effect = status
        clients = iter((printer, second))
        monitor = plugin.Monitor(messages.append, lambda *target: next(clients))

        original_connect = plugin.NetworkOperation.connect

        def connect(operation, *args):
            if threading.current_thread() is not monitor.thread:
                return original_connect(operation, *args)
            entered.set()
            return operation.track(local)

        try:
            with patch.object(plugin.NetworkOperation, "connect", connect):
                send_activity(monitor, (http_endpoint, ""), playing=False)
                assert entered.wait(1)
                assert any(('stats' in m for m in messages))
                started = time.monotonic()
                if unload:
                    monitor.close()
                    assert not monitor.thread.is_alive()
                else:
                    send_activity(monitor, (http_endpoint, "second"), playing=False)
                    assert next_status.wait(0.5)
                assert time.monotonic() - started < 0.7
                assert printer.http.closed
                assert printer.metadata is None
                assert not any((m.get('failed') for m in messages))
        finally:
            monitor.close()
            peer.close()

    def test_late_metadata_cannot_enrich_a_changed_target(self, http_endpoint):
        entered, release, published = threading.Event(), threading.Event(), threading.Event()
        first, second = plugin.Printer("http://first"), plugin.Printer("http://second")
        for printer in (first, second):
            printer.http.query_objects = Mock(return_value=estimate_status())
        second.http.file_metadata = Mock(return_value={})

        def metadata(filename):
            entered.set()
            release.wait()
            return {"estimated_time": 2081}

        first.http.file_metadata = Mock(side_effect=metadata)
        messages = []

        def publish(message):
            messages.append(message)
            if message.get("generation") == 2 and "stats" in message:
                published.set()

        clients = iter((first, second))
        monitor = plugin.Monitor(publish, lambda *target: next(clients))
        try:
            send_activity(monitor, (http_endpoint, ""), playing=False)
            assert entered.wait(1)
            send_activity(monitor, (http_endpoint, "second"), playing=False)
            release.set()
            assert published.wait(1)
            live = [m for m in messages if "stats" in m]
            assert [m['generation'] for m in live] == [1, 2]
            assert all((m['stats']['planned_total'] is None for m in live))
        finally:
            release.set()
            monitor.close()

    @pytest.mark.parametrize('failure', [
        pytest.param(False, id='metadata-available'),
        pytest.param(True, id='metadata-failure'),
    ])
    def test_live_status_is_published_before_blocked_metadata(self, failure, http_endpoint):
        entered, release = threading.Event(), threading.Event()
        messages = []
        printer = plugin.Printer("http://printer")
        status = estimate_status()
        status.update({"heater_bed": {"temperature": 60},
                       "fan_generic cavity_fan": {"speed": .5},
                       "led cavity_led": {"color_data": [[0, 0, 0, 1]]}})
        printer.http.query_objects = Mock(return_value=status)

        def metadata(filename):
            entered.set()
            release.wait()
            if failure:
                raise OSError("metadata unavailable")
            return {"estimated_time": 2081, "slicer": "OrcaSlicer"}

        printer.http.file_metadata = Mock(side_effect=metadata)
        monitor = plugin.Monitor(messages.append, lambda *target: printer)
        try:
            send_activity(monitor, (http_endpoint, ""), playing=False)
            assert entered.wait(1)
            live = [message for message in messages if "stats" in message]
            assert len(live) == 1, 'Live status must arrive while metadata is still blocked'
            assert live[0]['stats']['bed']['temperature'] == 60
            assert live[0]['stats']['progress'] == 0.36
            assert live[0]['stats']['current_layer'] == 30
            assert live[0]['stats']['aux_fan']['speed'] == 0.5
            assert live[0]['light']
            assert live[0]['stats']['planned_total'] is None
        finally:
            release.set()
            monitor.close()
