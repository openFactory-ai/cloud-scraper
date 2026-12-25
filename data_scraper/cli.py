"""The command line. Without a command, it opens the window."""

import argparse
import getpass
import json
import pathlib
import shutil
import sys
import time
import webbrowser

import data_scraper
import data_scraper.export
import data_scraper.providers.apple
import data_scraper.providers.base
import data_scraper.remote
import data_scraper.utils.storage

try:
    import data_scraper.app
    import data_scraper.widgets.apple_sign_in
    HAS_DESKTOP = True
except (ImportError, ValueError):
    HAS_DESKTOP = False

ExportError = data_scraper.providers.base.ExportError

_DEFAULT_FOLDER = pathlib.Path.home() / "Downloads" / "cloud-export"
_SETUP_HELP = "https://github.com/openFactory-ai/cloud-scraper#provider-setup"
_LOG_SECONDS = 60
_NOTICES = {
    "composio": "Approve Cloud Scraper with your OpenFactory account. During the export, Composio and OpenFactory process "
                "your message text, headers and attachment names.",
    "iphone": "Messages are read from a backup of your iPhone. The export first copies the whole phone, which can take an "
              "hour and needs as much free space as the phone uses. That copy is deleted afterwards.",
}
_EXAMPLES = """\
examples:
  cloud-scraper                                         open the window
  cloud-scraper connect icloud-photos                   sign in once
  cloud-scraper export icloud-photos google:email,drive
  cloud-scraper export --remote server:/data/export     every connected account, on a server
  cloud-scraper status --remote server --follow         watch it, also after a restart of this computer
"""


def _say(text: str) -> None:
    """Print for the person. Names from the accounts must not control the terminal."""
    print("".join(letter if letter.isprintable() else " " for letter in text), file=sys.stderr)


class _Progress:
    """Show progress on one line of a terminal, or once a minute in a log."""

    def __init__(self):
        self._terminal = sys.stderr.isatty()
        self._shown = None

    def __call__(self, fraction, message):
        line = message if fraction is None else f"{fraction:4.0%}  {message}"
        if self._terminal:
            line = "".join(letter if letter.isprintable() else " " for letter in line)
            print(f"\r\x1b[K{line[:shutil.get_terminal_size().columns - 1]}", end="", file=sys.stderr, flush=True)
        elif self._shown is None or time.monotonic() - self._shown >= _LOG_SECONDS:
            _say(line)
        else:
            return
        self._shown = time.monotonic()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._terminal and self._shown is not None:
            print(file=sys.stderr)


def _known() -> dict:
    return {provider.key: provider for provider in data_scraper.export.providers()}


def _provider(key: str):
    try:
        return _known()[key]
    except KeyError:
        raise ExportError(f"There is no account called {key}. Choose from: {', '.join(_known())}.") from None


def _place(options, needs_folder: bool = False):
    return data_scraper.remote.Remote.parse(options.remote, needs_folder) if options.remote else data_scraper.remote.Remote()


# -- Sign-in --

def _ask_apple(provider) -> bool:
    page = data_scraper.providers.apple.PASSWORD_PAGE
    _say(f"Sign in at {page} and create a password under Sign-In and Security, App-Specific Passwords.")
    webbrowser.open(page)
    return provider.set_credentials(input("Apple Account email: ").strip(), getpass.getpass("App-specific password: ").strip(),
                                    input("iCloud Mail address, if different: ").strip())


def _can_open_windows() -> bool:
    return HAS_DESKTOP and data_scraper.app.has_display()


def _ask_icloud(provider) -> bool:
    if not _can_open_windows():
        provider.last_error = "Apple's sign-in page needs a desktop with GTK 4 and WebKitGTK 6.0."
        return False
    _say("Sign in on Apple's page in the window that opens.")
    return data_scraper.widgets.apple_sign_in.run(provider)


_ASK = {"apple": _ask_apple, "icloud-photos": _ask_icloud}


def _connect(provider, backup: pathlib.Path | None = None) -> None:
    """Continue the saved sign-in, or ask the person at the terminal."""
    provider.unattended = not sys.stdin.isatty()
    if provider.needs_setup:
        raise ExportError(f"{provider.name} needs a one-time setup. Follow {_SETUP_HELP}, then run "
                          f"`cloud-scraper connect {provider.key} --client {provider.client_hint}`.")
    if provider.key in _NOTICES and not provider.unattended:
        _say(_NOTICES[provider.key])
    if provider.key == "iphone":
        provider.choose(backup, "" if provider.unattended else getpass.getpass("Backup password, if you set one: "))
    connected = provider.authenticate(_say)
    if not connected and not provider.unattended and provider.key in _ASK:
        connected = _ASK[provider.key](provider)
    if not connected:
        reason = provider.last_error or "The sign-in has ended or was never made."
        again = f" Run `cloud-scraper connect {provider.key}` in a terminal." if provider.unattended and provider.saves_sign_in else ""
        raise ExportError(f"{provider.name}: {reason}{again}")
    _say(f"{provider.name}: connected{f' as {provider.user_email}' if provider.user_email else ''}")


def _run_accounts(options) -> int:
    rows = [{"account": provider.key, "name": provider.name, "connected": bool(provider.hand_over()),
             "types": [kind.value for kind in provider.supported_data_types]} for provider in _known().values()]
    if options.json:
        print(json.dumps(rows, indent=2))
        return 0
    for provider, row in zip(_known().values(), rows):
        state = "connected" if row["connected"] else "not connected" if provider.saves_sign_in else "asks at every export"
        print(f"{row['account']:<15}{state:<22}{', '.join(row['types'])}")
    return 0


def _run_connect(options) -> int:
    provider = _provider(options.account)
    if not provider.saves_sign_in:
        raise ExportError(f"{provider.name} asks at every export. Run `cloud-scraper export {provider.key}`.")
    if options.client:
        if not provider.client_hint:
            raise ExportError(f"{provider.name} needs no --client.")
        provider.save_client(options.client)
    _connect(provider)
    if not data_scraper.utils.storage.is_kept(provider.key):
        raise ExportError("There is no desktop keyring to keep this sign-in. Sign in during the export instead: "
                          f"`cloud-scraper export {provider.key}`.")
    return 0


def _run_disconnect(options) -> int:
    provider = _provider(options.account)
    if not provider.hand_over():
        raise ExportError(f"{provider.name} is not connected.")
    provider.disconnect()
    _say(f"{provider.name}: disconnected")
    return 0


# -- Exports --

def _plan(names: list[str]) -> list:
    """Read ACCOUNT[:TYPE,…] into pairs of a provider and its data types."""
    known = _known()
    names = names or [key for key, provider in known.items() if provider.hand_over()]
    if not names:
        raise ExportError("No account is connected. Run `cloud-scraper connect ACCOUNT`, or name an account to export.")
    plan = {}
    for name in names:
        key, _, kinds = name.partition(":")
        if key not in known:
            _provider(key)
        provider = known[key]
        supported = {kind.value: kind for kind in provider.supported_data_types}
        unknown = [kind for kind in kinds.split(",") if kinds and kind not in supported]
        if unknown:
            raise ExportError(f"{key} has no {', '.join(unknown)}. Choose from: {', '.join(supported)}.")
        chosen = plan.setdefault(key, (provider, []))[1]
        if kinds:
            wanted = [supported[kind] for kind in kinds.split(",")]
        else:
            wanted = [kind for kind in supported.values() if kind not in provider.local_data_types]
            for kind in supported.values():
                if wanted and kind not in wanted:
                    _say(f"{provider.name}: {kind.value} need your choice each time. Add {key}:{kind.value} to include them.")
            wanted = wanted or list(supported.values())
        chosen += [kind for kind in wanted if kind not in chosen]
    return list(plan.values())


def _finish(result: dict, place: str) -> int:
    failures = result["failures"]
    _say(f"Saved {result['saved']} of {result['saved'] + len(failures)} data types to {place}")
    for line in (*failures, *result["notes"]):
        _say(f"  {line}")
    return 1 if failures else 0


def _follow(remote, place: str) -> int:
    where = f" --remote {remote.host}" if remote.host else ""
    try:
        with _Progress() as progress:
            result = remote.follow(progress)
    except KeyboardInterrupt:
        _say(f"The export continues. To see it again: cloud-scraper status{where} --follow. To end it: cloud-scraper stop{where}")
        return 130
    return _finish(result, place)


def _run_export(options) -> int:
    if options.remote and options.to:
        raise ExportError("Use either --to or --remote.")
    folder = pathlib.Path(options.to).expanduser().absolute() if options.to else _DEFAULT_FOLDER
    remote = _place(options, needs_folder=True) if options.remote else data_scraper.remote.Remote("", str(folder))
    elsewhere = options.remote or options.background
    plan = _plan(options.accounts)
    for provider, data_types in plan:
        if elsewhere:
            remote.check(provider, data_types)
        _connect(provider, options.iphone_backup)
    if elsewhere:
        remote.start(plan)
        if options.background:
            where = f" --remote {remote.host}" if remote.host else ""
            _say(f"The export is running on {remote.name}. To see it: cloud-scraper status{where}")
            return 0
        return _follow(remote, remote.address)
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise ExportError(f"Could not open {folder}: {exc.strerror}") from None
    with _Progress() as progress:
        result = data_scraper.export.run(plan, folder, progress)
    return _finish(result, str(folder))


def _run_status(options) -> int:
    remote = _place(options)
    status = remote.status()
    if options.json:
        print(json.dumps(status, indent=2))
    elif not status:
        _say(f"No export has run on {remote.name}." if remote.host else "No export has run in the background of this computer.")
    elif options.follow and (status["running"] or status.get("result")):
        return _follow(remote, status["folder"])
    elif status.get("result"):
        return _finish(status["result"], status["folder"])
    elif status["running"]:
        share = "" if status["fraction"] is None else f", {status['fraction']:.0%} done"
        since = f" since {status['started']}" if status.get("started") else ""
        _say(f"Running on {remote.name}{since}{share}")
        _say(status["message"])
        _say(f"Folder: {status['folder']}")
    else:
        _say(f"The export on {remote.name} stopped before the end. Export again to continue.")
    return 0 if status and (status["running"] or not (status.get("result") or {"failures": True})["failures"]) else 1


def _run_stop(options) -> int:
    remote = _place(options)
    _say(f"Stopped the export on {remote.name}. Export again to continue." if remote.stop()
         else f"No export is running on {remote.name}.")
    return 0


def _run_window(options) -> int:
    if not _can_open_windows():
        raise ExportError("The window needs a desktop with GTK 4 and libadwaita. See `cloud-scraper --help` for commands without it.")
    remote = _place(options, needs_folder=True) if options.remote else None
    return data_scraper.app.DataScraperApp(remote).run(["cloud-scraper"])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cloud-scraper", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=_EXAMPLES,
        description="Export your own data from cloud accounts. Without a command, the window opens.")
    parser.add_argument("--version", action="version", version=f"cloud-scraper {data_scraper.VERSION}")
    parser.add_argument("--remote", metavar="HOST:FOLDER", help="export on another computer over SSH, with the sign-ins made here")
    parser.set_defaults(run=_run_window)
    commands = parser.add_subparsers(title="commands", metavar="COMMAND")

    def command(name, run, text):
        added = commands.add_parser(name, help=text, description=f"{text[0].upper()}{text[1:]}.")
        added.set_defaults(run=run)
        return added

    def remote(added, metavar, text):
        # Keep a value given before the command.
        added.add_argument("--remote", metavar=metavar, help=text, default=argparse.SUPPRESS)

    accounts = command("accounts", _run_accounts, "list the accounts and whether you are signed in")
    accounts.add_argument("--json", action="store_true", help="print JSON")
    connect = command("connect", _run_connect, "sign in to an account and remember it")
    connect.add_argument("account", metavar="ACCOUNT")
    connect.add_argument("--client", metavar="FILE|ID", help="one-time setup: the Google client file, or the Microsoft application ID")
    command("disconnect", _run_disconnect, "sign out of an account").add_argument("account", metavar="ACCOUNT")
    export = command("export", _run_export, "export accounts and wait until it is done")
    export.add_argument("accounts", nargs="*", metavar="ACCOUNT[:TYPE,…]", help="what to export. Default: every connected account")
    export.add_argument("--to", metavar="FOLDER", help=f"folder on this computer. Default: {_DEFAULT_FOLDER}")
    remote(export, "HOST:FOLDER", "export on another computer over SSH. It continues without this one")
    export.add_argument("--background", action="store_true", help="return once the export is running")
    export.add_argument("--iphone-backup", metavar="FOLDER", type=pathlib.Path, help="read this backup instead of a connected iPhone")
    status = command("status", _run_status, "show the last export on another computer or in the background")
    remote(status, "HOST", "computer that runs the export")
    status.add_argument("--follow", action="store_true", help="keep showing the progress until the end")
    status.add_argument("--json", action="store_true", help="print JSON")
    remote(command("stop", _run_stop, "end the export on another computer or in the background"), "HOST", "computer that runs the export")
    return parser


def main(arguments: list[str]) -> int:
    options = _parser().parse_args(arguments)
    try:
        return options.run(options)
    except ExportError as exc:
        _say(f"cloud-scraper: {exc}")
        return 1
    except EOFError:
        _say("cloud-scraper: No answer was given.")
        return 1
    except KeyboardInterrupt:
        _say("Stopped. Run the same command again to continue.")
        return 130
