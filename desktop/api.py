"""Native folder picker exposed only by the desktop application's JS bridge."""
from pathlib import Path


class DesktopApi:
    def __init__(self):
        self._window = None

    def choose_output_directory(self, current: str = "") -> str | None:
        import webview

        if self._window is None:
            return None
        directory = current if current and Path(current).is_dir() else ""
        selected = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=directory,
                                                  allow_multiple=False)
        return str(selected[0]) if selected else None
