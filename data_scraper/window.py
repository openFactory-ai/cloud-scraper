"""Main application window with provider cards and progress panel."""

import logging
import tempfile
import threading
import webbrowser
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gtk, Adw, GLib, Gdk

from data_scraper.providers.base import BaseProvider, DataType, ExportError
from data_scraper.providers.composio import ComposioGmailProvider
from data_scraper.providers.google import GoogleProvider
from data_scraper.providers.apple import AppleProvider
from data_scraper.iso_builder import IsoBuilder
from data_scraper.widgets.provider_card import ProviderCard
from data_scraper.widgets.progress_panel import ProgressPanel
from data_scraper.widgets.iso_dialog import IsoDialog, choose_path
import data_scraper.export
import data_scraper.providers.apple
import data_scraper.providers.icloud_photos
import data_scraper.providers.iphone
import data_scraper.widgets.apple_sign_in

log = logging.getLogger(__name__)


_CSS = """
.cloud-scraper-window {
    background: @window_bg_color;
}
.export-btn {
    padding: 12px 48px;
    font-size: 15px;
    font-weight: 600;
    border-radius: 12px;
}
.dest-row {
    border-radius: 12px;
    padding: 4px 0;
}
.section-label {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1.2px;
    text-transform: uppercase;
    opacity: 0.7;
}
.flash-btn {
    padding: 10px 36px;
    font-size: 14px;
    font-weight: 600;
    border-radius: 12px;
}
"""


class DataScraperWindow(Adw.ApplicationWindow):
    def __init__(self, remote=None, **kwargs):
        """`remote` is the other computer to export on, as a data_scraper.remote.Remote."""
        super().__init__(
            default_width=720,
            default_height=780,
            title="Cloud Scraper",
            **kwargs,
        )

        self._dest_dir = Path.home() / "Downloads" / "cloud-export"
        self._remote = remote
        self._exporting = False
        self._flashing = False

        # Providers
        self._providers = data_scraper.export.providers()
        self._cards: list[ProviderCard] = []

        self._load_css()
        self._build_ui()
        if remote:
            self._follow_remote()

    def _load_css(self):
        css = Gtk.CssProvider()
        css.load_from_data(_CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self):
        # Toast overlay wraps everything
        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        toolbar_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._toast_overlay.set_child(toolbar_view)

        # Header bar with icon + title
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label())
        toolbar_view.append(header)

        # Scrollable content
        scroll = Gtk.ScrolledWindow(vexpand=True)
        toolbar_view.append(scroll)

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
            margin_start=28,
            margin_end=28,
            margin_top=12,
            margin_bottom=32,
        )
        scroll.set_child(content)

        # -- App header: logo in corner + title + subtitle --
        app_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        app_header.set_valign(Gtk.Align.CENTER)
        content.append(app_header)

        icon_path = Path("/opt/openfactory/cloud-scraper/resources/icons/cloud-scraper.svg")
        if not icon_path.exists():
            icon_path = Path(__file__).parent.parent / "resources" / "icons" / "cloud-scraper.svg"
        if icon_path.exists():
            icon = Gtk.Image.new_from_file(str(icon_path))
            icon.set_pixel_size(48)
            app_header.append(icon)

        header_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        header_text.set_valign(Gtk.Align.CENTER)
        app_header.append(header_text)

        title_label = Gtk.Label(label="Cloud Scraper", xalign=0)
        title_label.add_css_class("title-3")
        header_text.append(title_label)

        subtitle_label = Gtk.Label(label="Export your data from cloud services", xalign=0)
        subtitle_label.add_css_class("dim-label")
        subtitle_label.add_css_class("caption")
        header_text.append(subtitle_label)

        # -- Providers section --
        providers_label = Gtk.Label(label="ACCOUNTS")
        providers_label.add_css_class("section-label")
        providers_label.set_xalign(0)
        providers_label.set_margin_top(0)
        content.append(providers_label)

        self._providers_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
        )
        content.append(self._providers_box)

        for provider in self._providers:
            card = ProviderCard(provider)
            card.connect("connect-clicked", self._on_provider_connect, provider, card)
            card.connect("disconnect-clicked", self._on_provider_disconnect, provider, card)
            self._cards.append(card)
            self._providers_box.append(card)

        # -- Export destination --
        dest_label = Gtk.Label(label="DESTINATION")
        dest_label.add_css_class("section-label")
        dest_label.set_xalign(0)
        content.append(dest_label)

        dest_group = Adw.PreferencesGroup()
        content.append(dest_group)

        dest_row = Adw.ActionRow(
            title="Save to",
            subtitle=self._destination,
        )
        dest_row.add_css_class("dest-row")
        self._dest_subtitle = dest_row

        choose_btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER)
        choose_btn.add_css_class("flat")
        choose_btn.connect("clicked", self._on_choose_folder)
        choose_btn.set_visible(not self._remote)
        dest_row.add_suffix(choose_btn)
        dest_group.add(dest_row)

        # -- Progress panel (hidden until export starts) --
        self._progress = ProgressPanel()
        content.append(self._progress)

        # -- Export button --
        btn_box = Gtk.Box()
        btn_box.set_halign(Gtk.Align.CENTER)
        btn_box.set_margin_top(4)
        content.append(btn_box)

        self._export_btn = Gtk.Button(label="Start Export")
        self._export_btn.add_css_class("suggested-action")
        self._export_btn.add_css_class("pill")
        self._export_btn.add_css_class("export-btn")
        self._export_btn.connect("clicked", self._on_start_export)
        btn_box.append(self._export_btn)

        # -- Flash to ISO button --
        flash_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        flash_box.set_halign(Gtk.Align.CENTER)
        flash_box.set_margin_top(8)
        flash_box.set_visible(not self._remote)
        content.append(flash_box)

        self._flash_btn = Gtk.Button(label="Flash to ISO")
        self._flash_btn.add_css_class("pill")
        self._flash_btn.add_css_class("flash-btn")
        self._flash_btn.connect("clicked", self._on_flash_to_iso)
        flash_box.append(self._flash_btn)

        flash_hint = Gtk.Label(label="Bake exported data into a bootable ISO")
        flash_hint.add_css_class("dim-label")
        flash_hint.add_css_class("caption")
        flash_box.append(flash_hint)

    @property
    def _destination(self) -> str:
        return self._remote.address if self._remote else str(self._dest_dir)

    def _on_choose_folder(self, button):
        choose_path(self, "Choose Export Folder", Gtk.FileChooserAction.SELECT_FOLDER,
                    self._on_folder_selected, self._dest_dir)

    def _on_folder_selected(self, path):
        self._dest_dir = path
        self._dest_subtitle.set_subtitle(str(path))

    def _on_provider_connect(self, card_widget, provider: BaseProvider, card: ProviderCard):
        """Handle provider authentication in a background thread."""
        if isinstance(provider, AppleProvider):
            if provider.has_saved_sign_in:
                self._authenticate(provider, card)
            else:
                self._show_apple_auth_dialog(provider, card)
            return
        if isinstance(provider, data_scraper.providers.icloud_photos.ICloudPhotosProvider):
            if provider.has_saved_sign_in:
                self._authenticate(provider, card, lambda: self._show_icloud_page(provider, card))
            else:
                self._show_icloud_page(provider, card)
            return
        if isinstance(provider, data_scraper.providers.iphone.IPhoneProvider):
            self._show_iphone_dialog(provider, card)
            return
        if isinstance(provider, ComposioGmailProvider):
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="Connect Gmail via Composio?",
                body=(
                    "Approve Cloud Scraper in your browser using your OpenFactory account. "
                    "If you have several Gmail connections, the app uses your default. "
                    "Check the account shown before starting the export.\n\n"
                    "During export, Composio and OpenFactory process your message text, "
                    "headers and attachment names. Cloud Scraper saves them locally as JSON. "
                    "Disconnect ends this session. Manage Google access in OpenFactory settings."
                ),
            )
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("connect", "Continue in Browser")
            dialog.set_response_appearance("connect", Adw.ResponseAppearance.SUGGESTED)
            dialog.connect("response", lambda _, choice: self._authenticate(provider, card)
                           if choice == "connect" else None)
            dialog.present()
            return
        if provider.needs_setup:
            self._show_setup_dialog(provider, card)
            return
        self._authenticate(provider, card)

    def _show_setup_dialog(self, provider: BaseProvider, card: ProviderCard):
        """Collect the app registration that Google or Microsoft requires."""
        google = isinstance(provider, GoogleProvider)
        if google:
            steps = (
                "Google asks for your own free sign-in file. You need to do this once.\n\n"
                "1. Create a project in Google Cloud Console and enable the Gmail, People, Calendar, "
                "Drive and Photos Picker APIs.\n"
                "2. Set up the consent screen. Choose Personal if it is offered.\n"
                "3. Create an OAuth client of the type Desktop app and download its JSON file.\n"
                "4. Choose that file here."
            )
            address = "https://console.cloud.google.com/auth/clients"
        else:
            steps = (
                "Microsoft asks for your own free app registration. You need to do this once.\n\n"
                "1. Open App registrations and create one that allows any tenant and personal accounts.\n"
                "2. Under Authentication, add the platform Mobile and desktop applications with the "
                "address http://localhost.\n"
                "3. Paste the application (client) ID here. No client secret is needed."
            )
            address = "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"
        dialog = Adw.MessageDialog(transient_for=self, heading=f"Set up {provider.name} sign-in", body=steps)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        site = Gtk.Button(label="Open Google Cloud Console" if google else "Open App Registrations")
        site.connect("clicked", lambda _: webbrowser.open(address))
        box.append(site)
        entry = Gtk.Entry(placeholder_text="Application (client) ID", activates_default=True)
        if not google:
            box.append(entry)
        dialog.set_extra_child(box)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("save", "Choose File" if google else "Save and Connect")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")

        def save(value):
            try:
                provider.save_client(value)
            except (ExportError, OSError) as exc:
                self._toast_overlay.add_toast(Adw.Toast(title=str(exc)))
                return
            self._authenticate(provider, card)

        def on_response(_, choice):
            if choice != "save":
                return
            if google:
                choose_path(self, "Choose the Google Client File", Gtk.FileChooserAction.OPEN, save,
                            pattern="*.json", kind="Google client files")
            else:
                save(entry.get_text())

        dialog.connect("response", on_response)
        dialog.present()

    def _authenticate(self, provider, card, otherwise=None):
        """Sign in on a background thread. `otherwise` runs instead of reporting a failure."""
        card.set_sensitive(False)
        card.set_status("Connecting…")

        def auth_thread():
            try:
                success = provider.authenticate(lambda text: GLib.idle_add(card.set_status, text))
            except Exception as e:
                log.error("Sign-in for %s failed (%s)", provider.name, type(e).__name__)
                provider.last_error = "Sign-in failed. Please reconnect."
                success = False
            GLib.idle_add(self._on_auth_done if success or not otherwise else lambda *_: otherwise(),
                          provider, card, success)

        threading.Thread(target=auth_thread, daemon=True).start()

    def _show_icloud_page(self, provider, card):
        """Open Apple's sign-in page in a window of the app."""
        if data_scraper.widgets.apple_sign_in.WebKit is None:
            provider.last_error = data_scraper.widgets.apple_sign_in.MISSING
            self._on_auth_done(provider, card, False)
            return
        card.set_sensitive(False)
        card.set_status("Sign in on Apple's page")
        data_scraper.widgets.apple_sign_in.AppleSignInWindow(
            self, provider, lambda success: self._on_auth_done(provider, card, success)).present()

    def _show_iphone_dialog(self, provider, card):
        """Ask whether to back up the connected iPhone or to read an existing backup."""
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Connect iPhone Messages",
            body=(
                "Messages isn't on icloud.com, so Cloud Scraper reads iMessage and SMS from a backup of "
                "your iPhone. Everything stays on this computer.\n\n"
                "Connect the iPhone with a USB cable and unlock it. The export first copies the whole phone, "
                "which can take an hour and needs as much free space as the phone uses. That copy is deleted "
                "when your messages are saved."
            ),
        )
        password = Gtk.PasswordEntry(placeholder_text="Backup password, if you set one", show_peek_icon=True)
        dialog.set_extra_child(password)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("folder", "Choose a Backup")
        dialog.add_response("phone", "Use iPhone")
        dialog.set_response_appearance("phone", Adw.ResponseAppearance.SUGGESTED)

        def connect(folder=None):
            provider.choose(folder, password.get_text())
            self._authenticate(provider, card)

        def on_response(_, choice):
            if choice == "phone":
                connect()
            elif choice == "folder":
                choose_path(self, "Choose the iPhone Backup Folder", Gtk.FileChooserAction.SELECT_FOLDER, connect)

        dialog.connect("response", on_response)
        dialog.present()

    def _show_apple_auth_dialog(self, provider: AppleProvider, card: ProviderCard):
        """Show a dialog to collect Apple ID credentials."""
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Connect iCloud",
            body=(
                "Your browser opens Apple's account page. Sign in there and create a password under "
                "Sign-In and Security, App-Specific Passwords. Then paste it here.\n\n"
                "Apple has no other sign-in for iCloud Mail, Contacts and Calendar. Your normal password "
                "won't work here. The app-specific password is kept in your desktop keyring, and you can "
                "revoke it at Apple at any time."
            ),
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(24)
        box.set_margin_end(24)

        email_entry = Gtk.Entry(placeholder_text="Apple Account email")
        box.append(email_entry)

        password_entry = Gtk.PasswordEntry(placeholder_text="App-specific password", show_peek_icon=True)
        box.append(password_entry)

        mail_entry = Gtk.Entry(placeholder_text="iCloud Mail address, if different")
        box.append(mail_entry)

        site = Gtk.Button(label="Open Apple's Page Again")
        site.connect("clicked", lambda _: webbrowser.open(data_scraper.providers.apple.PASSWORD_PAGE))
        box.append(site)

        dialog.set_extra_child(box)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("signin", "Sign In")
        dialog.set_response_appearance("signin", Adw.ResponseAppearance.SUGGESTED)

        def on_response(d, response):
            if response == "signin":
                apple_id = email_entry.get_text().strip()
                password = password_entry.get_text().strip()
                mail_address = mail_entry.get_text().strip()
                if apple_id and password:
                    card.set_sensitive(False)
                    card.set_status("Connecting…")

                    def auth():
                        success = provider.set_credentials(apple_id, password, mail_address)
                        GLib.idle_add(self._on_auth_done, provider, card, success)
                    threading.Thread(target=auth, daemon=True).start()

        dialog.connect("response", on_response)
        dialog.present()
        webbrowser.open(data_scraper.providers.apple.PASSWORD_PAGE)

    def _on_auth_done(self, provider: BaseProvider, card: ProviderCard, success: bool):
        card.refresh()
        card.set_sensitive(True)
        if not success:
            reason = getattr(provider, "last_error", None) or "Unknown error"
            toast = Adw.Toast(title=f"{provider.name}: {reason}")
            toast.set_timeout(5)
            self._toast_overlay.add_toast(toast)
        return False

    def _on_provider_disconnect(self, card_widget, provider: BaseProvider, card: ProviderCard):
        provider.disconnect()
        card.refresh()

    def _on_flash_to_iso(self, button):
        """Handle Flash to ISO button click."""
        if self._flashing or self._exporting:
            return

        # Check that export dir has files
        if not self._dest_dir.is_dir() or not any(self._dest_dir.iterdir()):
            self._toast_overlay.add_toast(
                Adw.Toast(title="Export some data first before flashing to ISO")
            )
            return

        builder = IsoBuilder(self._dest_dir, self._flash_progress_cb)
        env = builder.detect_live_environment()

        if env.is_live and env.mount_point:
            # Live CD mode — use the source medium, ask for output path
            self._start_flash_save_dialog(builder, env)
        else:
            # Not a live CD — show ISO picker dialog
            iso_dialog = IsoDialog(self)

            def on_iso_selected(path):
                if path:
                    self._start_flash_save_dialog(builder, env, source_iso=path)

            iso_dialog.present(on_iso_selected)

    def _start_flash_save_dialog(self, builder, env, source_iso=None):
        """Show a save dialog for the output ISO, then start the build."""
        choose_path(self, "Save ISO As", Gtk.FileChooserAction.SAVE,
                    lambda path: self._run_flash_build(builder, env, source_iso, path))

    def _run_flash_build(self, builder, env, source_iso, output_path):
        """Start the ISO build in a background thread."""
        self._flashing = True
        self._flash_btn.set_sensitive(False)
        self._flash_btn.set_label("Building ISO...")
        self._export_btn.set_sensitive(False)
        self._progress.show_progress()

        def build_thread():
            try:
                if source_iso:
                    # User-provided ISO
                    actual_source = source_iso
                else:
                    # Live CD — copy from medium
                    work = Path(tempfile.mkdtemp(prefix="cloud-iso-live-"))
                    actual_source = builder.copy_live_iso(env, work)

                builder.build_iso(actual_source, output_path)
                GLib.idle_add(self._on_flash_done, True, output_path, None)
            except Exception as e:
                log.error("Flash to ISO failed: %s", e)
                GLib.idle_add(self._on_flash_done, False, output_path, str(e))

        threading.Thread(target=build_thread, daemon=True).start()

    def _flash_progress_cb(self, fraction, message):
        """Progress callback for IsoBuilder — thread-safe."""
        self._progress.update(fraction, message)

    def _on_flash_done(self, success, output_path, error):
        """Called on main thread when ISO build completes."""
        self._flashing = False
        self._flash_btn.set_sensitive(True)
        self._flash_btn.set_label("Flash to ISO")
        self._export_btn.set_sensitive(True)

        if success:
            self._progress.finish(f"ISO created: {output_path}")
            self._toast_overlay.add_toast(
                Adw.Toast(title=f"ISO saved to {output_path.name}")
            )
        else:
            self._progress.finish(f"Failed: {error}")
            self._toast_overlay.add_toast(
                Adw.Toast(title=f"ISO build failed: {error}")
            )
        return False

    def _on_start_export(self, button):
        if self._exporting or self._flashing:
            return

        export_plan: list[tuple[BaseProvider, list[DataType]]] = []
        for card in self._cards:
            if card.provider.is_authenticated:
                types = card.get_selected_data_types()
                if types:
                    export_plan.append((card.provider, types))

        if not export_plan:
            self._toast_overlay.add_toast(
                Adw.Toast(title="Connect to a provider and select data types first")
            )
            return

        if self._remote:
            def work():
                self._remote.start(export_plan)
                return self._remote.follow(self._show_remote)
        else:
            def work():
                self._dest_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                return data_scraper.export.run(export_plan, self._dest_dir, self._progress.update)
        self._run_export(work)

    def _follow_remote(self):
        """Show the export that is running on the other computer, or how the last one ended."""
        def look():
            try:
                status = self._remote.status()
            except ExportError as exc:
                GLib.idle_add(self._show_toast, str(exc))
                return
            if status:
                GLib.idle_add(self._run_export, lambda: self._remote.follow(self._show_remote))
        threading.Thread(target=look, daemon=True).start()

    def _show_remote(self, fraction, message):
        self._progress.update(fraction, f"{message}\nThis runs on {self._remote.name}. You can close this window.")

    def _run_export(self, work):
        """Run `work` on a background thread. It returns what was saved and what was not."""
        self._exporting = True
        self._providers_box.set_sensitive(False)
        self._dest_subtitle.set_sensitive(False)
        self._export_btn.set_sensitive(False)
        self._export_btn.set_label("Exporting...")
        self._flash_btn.set_sensitive(False)
        self._progress.show_progress()

        def export_thread():
            try:
                result = work()
            except ExportError as exc:
                result = {"saved": 0, "failures": [str(exc)], "notes": []}
            except OSError:
                result = {"saved": 0, "failures": ["Unable to open the destination folder"], "notes": []}
            GLib.idle_add(self._on_export_done, result["saved"], result["failures"], result["notes"])

        threading.Thread(target=export_thread, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _show_toast(self, message):
        self._toast_overlay.add_toast(Adw.Toast(title=message))
        return GLib.SOURCE_REMOVE

    def _on_export_done(self, saved: int, failures: list[str], notes: list[str]):
        self._exporting = False
        self._providers_box.set_sensitive(True)
        self._dest_subtitle.set_sensitive(True)
        for card in self._cards:
            card.refresh()
        self._export_btn.set_sensitive(True)
        self._export_btn.set_label("Start Export")
        self._flash_btn.set_sensitive(True)
        message = f"Saved {saved} data type(s) to {self._destination}"
        if failures:
            message += "\nNot complete: " + "\n".join(failures)
        if notes:
            message += "\n" + "\n".join(notes)
        self._progress.finish(message, failed=bool(failures))
        title = "Export incomplete" if failures else f"Export complete — {saved} data types saved"
        self._toast_overlay.add_toast(Adw.Toast(title=title))
        return False
