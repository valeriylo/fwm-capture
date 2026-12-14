"""Keep Cocoa HTML uploads asynchronous and restrict CSBS uploads to JSON."""
from __future__ import annotations

import logging


_active_panels: dict[int, tuple] = {}


def _show_json_upload_panel(cocoa, webview, parameters, handler) -> None:
    panel = None
    completed = False

    def done(response) -> None:
        nonlocal completed
        if completed:
            return
        completed = True
        urls = None
        try:
            if panel is not None and response == cocoa.AppKit.NSFileHandlingPanelOKButton:
                urls = list(panel.URLs()) or None
        except Exception:
            logging.exception("Cannot read selected JSON upload")
        if panel is not None:
            try:
                # AppKit can invoke completion while the sheet is still visible.
                panel.orderOut_(None)
            except Exception:
                logging.exception("Cannot dismiss JSON upload panel")
        try:
            handler(urls)
        except Exception:
            logging.exception("Cannot complete WebKit JSON upload")
        finally:
            if panel is not None:
                _active_panels.pop(id(panel), None)

    try:
        parent = webview.window()
        if parent is None:
            done(None)
            return
        panel = cocoa.AppKit.NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(parameters.allowsMultipleSelection())
        panel.setAllowedFileTypes_(["json"])
        panel.setAllowsOtherFileTypes_(False)
        # Keep Python's panel and WebKit block alive until either completion path.
        _active_panels[id(panel)] = (panel, handler, done)
        panel.beginSheetModalForWindow_completionHandler_(parent, done)
    except Exception:
        logging.exception("Cannot open JSON upload panel")
        done(None)


def configure_file_dialog() -> None:
    from webview.platforms import cocoa

    original = cocoa.BrowserView.BrowserDelegate
    if getattr(original, "_csbs_async_json_upload", False):
        return

    # pywebview 6.1's HTML upload handler enters a nested runModal() and
    # hardcodes a JPEG filter for every accepted MIME type. Override only that
    # selector; navigation, downloads and the other dialogs retain their handlers.
    class CSBSBrowserDelegate(original):
        _csbs_async_json_upload = True

        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
            self, webview, parameters, frame, handler,
        ):
            _show_json_upload_panel(cocoa, webview, parameters, handler)

    cocoa.BrowserView.BrowserDelegate = CSBSBrowserDelegate
