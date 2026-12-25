"""Adw.Application subclass for Data Scraper."""

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib

import data_scraper.providers.base
import data_scraper.remote
from data_scraper import APP_ID
from data_scraper.window import DataScraperWindow


class DataScraperApp(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._remote = None
        self.add_main_option("remote", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             "Export on another computer over SSH, with the sign-ins made here", "HOST:FOLDER")

    def do_handle_local_options(self, options):
        address = options.lookup_value("remote")
        if address:
            try:
                self._remote = data_scraper.remote.Remote(address.get_string())
            except data_scraper.providers.base.ExportError as exc:
                print(exc, file=sys.stderr)
                return 2
            # Open a window of its own next to one that exports to this computer.
            self.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        return -1

    def do_activate(self):
        win = self.props.active_window
        if not win:
            win = DataScraperWindow(remote=self._remote, application=self)
        win.present()
