"""Adw.Application subclass for Data Scraper."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio

from data_scraper import APP_ID
from data_scraper.window import DataScraperWindow


def has_display() -> bool:
    """Whether a window can open, which is not the case on most servers."""
    return Gdk.Display.get_default() is not None


class DataScraperApp(Adw.Application):
    def __init__(self, remote=None):
        super().__init__(
            application_id=APP_ID,
            # A window for another computer opens next to one that exports to this computer.
            flags=Gio.ApplicationFlags.NON_UNIQUE if remote else Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._remote = remote

    def do_activate(self):
        win = self.props.active_window
        if not win:
            win = DataScraperWindow(remote=self._remote, application=self)
        win.present()
