from types import ModuleType, SimpleNamespace
from unittest.mock import Mock
import sys

import pytest

from desktop import file_dialog


class Panel:
    def __init__(self):
        self.settings = {}
        self.parent = None
        self.completion = None
        self.calls = []
        self.selected = ["file:///reference.json"]

    def setCanChooseFiles_(self, value):
        self.settings["files"] = value

    def setCanChooseDirectories_(self, value):
        self.settings["directories"] = value

    def setAllowsMultipleSelection_(self, value):
        self.settings["multiple"] = value

    def setAllowedFileTypes_(self, value):
        self.settings["types"] = value

    def setAllowsOtherFileTypes_(self, value):
        self.settings["other_types"] = value

    def beginSheetModalForWindow_completionHandler_(self, parent, completion):
        self.parent = parent
        self.completion = completion
        self.calls.append("begin")

    def URLs(self):
        self.calls.append("urls")
        return self.selected

    def orderOut_(self, sender):
        assert sender is None
        self.calls.append("dismiss")


@pytest.fixture
def native(monkeypatch):
    panel = Panel()

    class OriginalDelegate:
        def existing_navigation_handler(self):
            return "original"

    cocoa = SimpleNamespace(
        BrowserView=SimpleNamespace(BrowserDelegate=OriginalDelegate),
        AppKit=SimpleNamespace(NSOpenPanel=SimpleNamespace(openPanel=lambda: panel),
                               NSFileHandlingPanelOKButton=1),
    )
    platforms = ModuleType("webview.platforms")
    platforms.cocoa = cocoa
    monkeypatch.setitem(sys.modules, "webview.platforms", platforms)
    file_dialog.configure_file_dialog()
    yield cocoa, panel
    assert not file_dialog._active_panels


def invoke(native, handler, *, multiple=False, parent=None):
    cocoa, _ = native
    parent = object() if parent is None else parent
    webview = SimpleNamespace(window=lambda: parent)
    parameters = SimpleNamespace(allowsMultipleSelection=lambda: multiple)
    delegate = cocoa.BrowserView.BrowserDelegate()
    delegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
        webview, parameters, None, handler,
    )
    return parent


def test_cancel_finishes_once_dismisses_sheet_and_releases_retention(native):
    _, panel = native
    handler = Mock(side_effect=lambda _: panel.calls.append("complete"))
    parent = invoke(native, handler)
    assert panel.parent is parent
    assert panel.calls == ["begin"]
    assert handler.call_count == 0
    assert id(panel) in file_dialog._active_panels
    panel.completion(0)
    panel.completion(0)
    handler.assert_called_once_with(None)
    assert panel.calls == ["begin", "dismiss", "complete"]
    assert not file_dialog._active_panels


@pytest.mark.parametrize("multiple", [False, True])
def test_success_passes_urls_with_json_filter_and_actual_window(native, multiple):
    _, panel = native
    handler = Mock(side_effect=lambda _: panel.calls.append("complete"))
    invoke(native, handler, multiple=multiple)
    assert panel.settings == {"files": True, "directories": False, "multiple": multiple,
                              "types": ["json"], "other_types": False}
    panel.completion(1)
    handler.assert_called_once_with(panel.selected)
    assert panel.calls == ["begin", "urls", "dismiss", "complete"]


def test_repeat_configuration_keeps_delegate_and_other_handlers(native):
    cocoa, _ = native
    first = cocoa.BrowserView.BrowserDelegate
    file_dialog.configure_file_dialog()
    assert cocoa.BrowserView.BrowserDelegate is first
    assert first().existing_navigation_handler() == "original"


def test_sheet_start_failure_completes_cancel_and_cleans_retention(native):
    _, panel = native
    panel.beginSheetModalForWindow_completionHandler_ = Mock(side_effect=RuntimeError("native error"))
    handler = Mock()
    invoke(native, handler)
    handler.assert_called_once_with(None)
    assert panel.calls == ["dismiss"]


def test_selected_urls_failure_does_not_escape_native_callback(native):
    _, panel = native
    panel.URLs = Mock(side_effect=RuntimeError("invalid selection"))
    handler = Mock()
    invoke(native, handler)
    panel.completion(1)
    handler.assert_called_once_with(None)
    assert panel.calls == ["begin", "dismiss"]


def test_webkit_completion_failure_is_not_retried_or_leaked(native):
    _, panel = native
    handler = Mock(side_effect=RuntimeError("closed webview"))
    invoke(native, handler)
    panel.completion(0)
    panel.completion(1)
    handler.assert_called_once_with(None)


def test_missing_native_parent_finishes_without_opening_panel(native):
    cocoa, panel = native
    handler = Mock()
    delegate = cocoa.BrowserView.BrowserDelegate()
    delegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
        SimpleNamespace(window=lambda: None), SimpleNamespace(allowsMultipleSelection=lambda: False), None, handler,
    )
    handler.assert_called_once_with(None)
    assert panel.calls == []
