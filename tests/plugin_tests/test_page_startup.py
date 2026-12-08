import json
import types
from pathlib import Path
from unittest.mock import Mock, patch

from .support import ROOT, plugin


class TestPageIcon:
    def test_native_tab_icon_is_available_before_loading_page_html(self, tmp_path):
        directory = str(tmp_path)
        with patch.object(plugin, "__file__", str(Path(directory) / "camera.py")):
            page = plugin.U1Page()
            icon = Path(page.get_icon())
            assert icon.is_absolute()
            assert icon.suffix == '.svg'
            assert icon.parent == Path(directory)
            expected = (ROOT / "docs/branding/u1-logo.svg").read_text().replace("#249b7c", "#FEFEFE")
            assert icon.read_text() == expected
            assert page.get_icon() == str(icon)


def test_page_diagnostics_distinguish_missing_activity_and_blocked_connection(capsys):
    page = plugin.U1Page()
    page.get_config = lambda: json.dumps({"host": "http://user:private-key@printer.local"})
    page.post_message = Mock()
    page.get_ui()
    startup = capsys.readouterr().err
    assert "[Snapmaker U1 Tab] Page capability created" in startup
    assert "[Snapmaker U1 Tab] Orca requested camera HTML" in startup
    assert "Camera page sent activity" not in startup

    activity = {"type": "activity", "active": True}
    page.on_message(activity)
    page.on_message(activity)
    lines = capsys.readouterr().err.splitlines()
    assert lines.count("[Snapmaker U1 Tab] Camera page sent activity") == 1
    assert len(lines) == 2
    assert "Printer connection blocked" in lines[1]
    assert "private-key" not in lines[1]
    assert "printer.local" not in lines[1]


def test_page_failure_logs_are_rate_limited_when_the_reason_changes(capsys, monkeypatch):
    page = plugin.U1Page()
    now = 100
    monkeypatch.setattr(plugin, "time", types.SimpleNamespace(monotonic=lambda: now))
    config = {"host": ""}
    page.get_config = lambda: json.dumps(config)
    page.post_message = Mock()
    page.selected_target = Mock(side_effect=[
        ValueError("first failure"), PermissionError("second failure"), PermissionError("still failing"),
    ])
    activity = {"type": "activity", "active": True}
    page.get_ui()
    capsys.readouterr()

    page.on_message(activity)
    assert "Printer connection blocked: ValueError" in capsys.readouterr().err
    now += 3
    page.on_message(activity)
    assert capsys.readouterr().err == ""
    now += 60
    page.on_message(activity)
    assert "Printer connection blocked: PermissionError" in capsys.readouterr().err
