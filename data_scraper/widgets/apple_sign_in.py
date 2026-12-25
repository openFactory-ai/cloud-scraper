"""Apple's own sign-in page, shown until its web session can be used."""

import threading
import urllib.parse
import webbrowser

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk

try:
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit
except (ImportError, ValueError):
    WebKit = None

import data_scraper
import data_scraper.providers.icloud_photos

MISSING = "WebKitGTK 6.0 is missing. Install it to open Apple's sign-in page"
_CHECK_SECONDS = 3
_HINT = ("You are signing in on Apple's own page. Cloud Scraper never sees your password. "
         "This window closes by itself when your photo library opens.")


class AppleSignInWindow(Adw.Window):
    def __init__(self, parent, provider, on_done):
        super().__init__(transient_for=parent, modal=True, default_width=600, default_height=780,
                         title="Sign in to iCloud")
        self._provider = provider
        self._on_done = on_done
        self._checking = self._closed = False

        session = WebKit.NetworkSession.new_ephemeral()
        self._cookies = session.get_cookie_manager()
        self._cookies.set_accept_policy(WebKit.CookieAcceptPolicy.ALWAYS)
        self._view = WebKit.WebView(network_session=session, vexpand=True)
        self._view.connect("notify::uri", self._on_address)
        self._view.connect("decide-policy", self._on_policy)

        self._address = Adw.WindowTitle(title="Sign in to iCloud")
        header = Adw.HeaderBar(title_widget=self._address)
        hint = Gtk.Label(label=_HINT, wrap=True, xalign=0, margin_start=18, margin_end=18, margin_top=10, margin_bottom=10)
        hint.add_css_class("caption")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for part in (header, hint, self._view):
            box.append(part)
        self.set_content(box)

        self.connect("close-request", self._on_close)
        self._timer = GLib.timeout_add_seconds(_CHECK_SECONDS, self._check)
        self._view.load_uri(data_scraper.providers.icloud_photos.SIGN_IN_URL)

    def _on_address(self, view, _):
        self._address.set_subtitle(urllib.parse.urlsplit(view.get_uri() or "").hostname or "")

    @staticmethod
    def _on_policy(_, decision, kind):
        if kind != WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:
            return False
        address = decision.get_navigation_action().get_request().get_uri()
        if address.startswith("https://"):
            webbrowser.open(address)
        decision.ignore()
        return True

    def _check(self):
        if not self._checking:
            self._checking = True
            self._cookies.get_all_cookies(None, self._on_cookies)
        return GLib.SOURCE_CONTINUE

    def _on_cookies(self, manager, result):
        try:
            cookies = [{"name": cookie.get_name(), "value": cookie.get_value(), "domain": cookie.get_domain(),
                        "path": cookie.get_path()} for cookie in manager.get_all_cookies_finish(result)]
        except GLib.Error:
            cookies = []
        cookies = [cookie for cookie in cookies if f".{cookie['domain']}".endswith(".icloud.com")]
        if self._closed or all(cookie["name"] != data_scraper.providers.icloud_photos.SESSION_COOKIE for cookie in cookies):
            self._checking = False
            return
        agent = self._view.get_settings().get_user_agent()

        def try_session():
            GLib.idle_add(self._on_tried, self._provider.sign_in(cookies, agent))
        threading.Thread(target=try_session, daemon=True).start()

    def _on_tried(self, success):
        self._checking = False
        if success and not self._closed:
            self._finish(True)
            self.destroy()
        elif success:
            self._provider.disconnect()
        return GLib.SOURCE_REMOVE

    def _on_close(self, _):
        self._provider.last_error = "Sign-in was cancelled"
        self._finish(False)
        return False

    def _finish(self, success):
        self._closed = True
        GLib.source_remove(self._timer)
        self._on_done(success)


def run(provider) -> bool:
    """Show only the sign-in page, for the command line. Returns whether the person signed in."""
    if WebKit is None:
        provider.last_error = MISSING
        return False

    def show(app):
        window = AppleSignInWindow(None, provider, lambda success: None)
        window.set_application(app)
        window.present()

    app = Adw.Application(application_id=f"{data_scraper.APP_ID}.SignIn", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", show)
    if app.run([]):
        provider.last_error = "Could not open a window for Apple's sign-in page"
    return provider.is_authenticated
