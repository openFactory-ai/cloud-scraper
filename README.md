<p align="center">
  <img src="resources/icons/cloud-scraper.svg" alt="Cloud Scraper" width="120">
</p>

<h1 align="center">Cloud Scraper</h1>

<p align="center">
  Download your personal data from Google, Microsoft, Apple and your iPhone, in a window or on the command line.<br>
  Built by <a href="https://openfactory.tech">OpenFactory</a>
</p>

![Cloud Scraper screenshot](docs/screenshot.png)

## Features

- **Gmail via Composio** — use your OpenFactory account to export Gmail as JSON
- **Google** — Gmail, Contacts, Calendar, Drive and the photos you pick
- **Microsoft** — Outlook Mail, Contacts, Calendar, OneDrive
- **iCloud Photos** *(beta)* — the whole photo library in original quality
- **Apple** *(beta)* — iCloud Mail, Contacts, Calendar
- **iPhone Messages** *(beta)* — iMessage and SMS with their attachments

If an export is interrupted, export again to the same folder and it continues. Anything that could not be saved is listed in a `not-saved.txt` file next to the data, and the app says that the export is incomplete.

Connect to a provider, select the data types you want and choose a local destination. For Gmail via Composio, the messages pass through Composio and OpenFactory. The direct providers use their own APIs. Except for iPhone Messages, every account connects on the service's own sign-in page.

## Install

### Option A — In an OpenFactory image

Select **Cloud Scraper** when you build an image at [OpenFactory](https://openfactory.tech). The package installs to `/opt/openfactory/cloud-scraper/` with a desktop entry and the `/usr/bin/cloud-scraper` launcher.

### Option B — From source

```bash
git clone https://github.com/openFactory-ai/cloud-scraper.git
cd cloud-scraper
./setup.sh
```

The setup script installs system dependencies (GTK4, libadwaita, PyGObject) and creates a virtual environment with all Python dependencies.

## Usage

```bash
# If installed via package
cloud-scraper

# If running from source
venv/bin/python -m data_scraper
```

This opens the window. Add a command to work in the terminal instead.

## Command line

```bash
cloud-scraper accounts                                # what you can export, and where you are signed in
cloud-scraper connect icloud-photos                   # sign in once
cloud-scraper export icloud-photos google:email,drive # wait until these are saved
cloud-scraper export --to /data/export                # every connected account
cloud-scraper status --follow                         # watch an export in the background
cloud-scraper disconnect icloud-photos
```

| Account | Data | Sign-in |
|---------|------|---------|
| `composio` | `email` | Approved in your browser at every export |
| `google` | `email`, `contacts`, `calendar`, `drive`, `photos` | Your browser. First run `connect google --client FILE` |
| `microsoft` | `email`, `contacts`, `calendar`, `drive` | Your browser. First run `connect microsoft --client ID` |
| `icloud-photos` | `photos` | Apple's page in a small window |
| `apple` | `email`, `contacts`, `calendar` | App-specific password, asked in the terminal |
| `iphone` | `messages` | A connected iPhone, or `--iphone-backup FOLDER` |

- The window and the command line share the saved sign-ins. [Provider Setup](#provider-setup) explains the one-time setup for Google and Microsoft.
- `--background` returns once the export is running. `status` shows how far it is and `stop` ends it. The next export to the same folder continues.
- Google's photos are left out unless you name `google:photos`, because you pick them each time.
- The exit code is 0 when everything was saved, and 1 when something is missing. `accounts` and `status` can print JSON with `--json`.
- Without a terminal, for example in a timer, the saved sign-ins are used and nobody is asked.

## Provider Setup

### Gmail via Composio

1. Select **Connect** on the **Gmail via Composio** card. Read the disclosure and continue in your browser.
2. Sign in to OpenFactory and approve the code shown on the card. If the browser does not open, visit [device approval](https://build.openfactory.tech/auth/device) and enter the code yourself.
3. If prompted, authorize Gmail in the Composio browser flow. Check the connection name on the card. When you have several Gmail accounts, set your preferred default in the settings menu at [OpenFactory](https://build.openfactory.tech/) before connecting.
4. Select a destination and choose **Start Export**. Each successful export creates a private `gmail-*.json` file with message text, dates, senders, recipients, subjects, labels and attachment names. Attachments themselves are excluded. Use the direct Google provider for individual email files.

The app holds your OpenFactory session in memory. **Disconnect** clears that session locally. To revoke a linked connection, use OpenFactory settings. Protect the export folder and any ISO you create from it, since both can contain personal mail.

### Google direct connection

Google requires a sign-in file of your own. You set it up once.

1. Create a project in [Google Cloud Console](https://console.cloud.google.com/) and enable the Gmail, People, Calendar, Drive and Photos Picker APIs.
2. Set up the consent screen. **Personal** limits the project to your own account and shows no warning. With **External** in testing, Google ends the sign-in after seven days.
3. Create an OAuth client of the type **Desktop app** and download its JSON file.
4. Select **Connect** on the Google card and choose that file.

An administrator can place the file at `/opt/openfactory/cloud-scraper/credentials/google.json` instead.

Google doesn't let apps read a whole photo library. The app opens Google's picker, where you can choose up to 2,000 photos and videos at a time. Google removes the location from picked photos and re-encodes videos. For the complete library in original quality, use [Google Takeout](https://takeout.google.com/). Forms, sites and maps in Drive have no file version and are listed in `not-saved.txt`. Messages in Spam and Trash are not exported.

### Microsoft

Microsoft requires an app registration of your own. You set it up once.

1. Open [App registrations](https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade) and create one that allows any tenant and personal Microsoft accounts.
2. Under **Authentication**, add the platform **Mobile and desktop applications** with the address `http://localhost`.
3. Select **Connect** on the Microsoft card and paste the application (client) ID. No client secret is needed. Your browser opens for the sign-in.

An administrator can provide the ID in `/opt/openfactory/cloud-scraper/credentials/microsoft.json` as `{"client_id": "…"}` instead. OneNote notebooks and shared shortcuts in OneDrive are listed in `not-saved.txt`.

### iCloud Photos (beta)

1. Select **Connect** on the iCloud Photos card. A window opens Apple's own sign-in page.
2. Sign in and confirm the code on your Apple device. With Advanced Data Protection, also approve the web access there. The window closes when your library opens.

Apple has no OAuth sign-in or public interface for photos, so the app continues your icloud.com session. It never sees your password. The session stays in your desktop keyring until you select **Disconnect**, which also ends it at Apple. The service is unofficial, so a change at Apple can stop the export until the app is updated. **iCloud Photos** and **Access iCloud Data on the Web** must be on in your iPhone's iCloud settings.

The export saves originals, Live Photo videos, RAW files and edited versions in folders by year and month. Hidden photos and the shared library have their own folders. Albums, captions, Recently Deleted and older shared albums are not exported. Accounts in mainland China use a separate service and are not supported.

### Apple Mail, Contacts and Calendar (beta)

1. Turn on two-factor authentication for your Apple Account.
2. Select **Connect** on the Apple card. Your browser opens [account.apple.com](https://account.apple.com/account/manage). Create an app-specific password there under **Sign-In and Security**. Your normal password doesn't work and should never be entered in another app.
3. Paste the password in the app. If your Apple Account email is not an iCloud address, also enter your iCloud Mail address.

Apple offers other apps no OAuth sign-in for these. The app keeps the password in your desktop keyring. **Disconnect** deletes it there, and you can revoke it at Apple at any time.

Apple doesn't let other apps read iCloud Drive. Request a copy at [privacy.apple.com](https://privacy.apple.com/).

### iPhone Messages (beta)

Messages isn't on icloud.com and its iCloud copy is end-to-end encrypted, so the app reads an iPhone backup. Nothing leaves your computer.

1. Connect the iPhone with a USB cable and unlock it.
2. Select **Connect** on the iPhone Messages card, then **Use iPhone**. Tap **Trust** on the phone. If you once set a backup password in Finder or iTunes, enter it.
3. Select **Start Export** and enter the passcode on the phone. The app first copies the whole phone, which can take an hour and needs as much free space as the phone uses. It deletes that copy when all messages are saved.

**Choose a Backup** reads an existing Finder, iTunes or `idevicebackup2` backup instead. Each conversation gets a folder with `messages.txt`, `messages.jsonl` and its attachments. `sms.db` is the original database. It can still contain messages you deleted recently. Attachments that are only in iCloud are listed in `not-saved.txt`.

## Export on another computer

Use this for a server with more space or a faster connection. You sign in on the computer in front of you, and the export runs on the other one.

```bash
cloud-scraper --remote server:/data/cloud-export                       # in the window
cloud-scraper export icloud-photos --remote server:/data/cloud-export  # or in the terminal
```

1. `ssh server` must work without asking for a password. The server needs Python 3.11+ with `requests` and `cryptography`. Cloud Scraper copies itself there, so it doesn't have to be installed.
2. Connect each account as usual. The sign-in pages open on the computer in front of you.
3. Start the export. The app sends the sign-ins over SSH and shows the progress. You can then close the window, close the lid or turn this computer off.
4. To see how far it is or how it ended, open the window with the same `--remote` again, or run `cloud-scraper status --remote server --follow`. `cloud-scraper stop --remote server` ends it.

The server keeps the sign-ins in memory only, until the export ends. **Disconnect** can end the sign-in there as well, so wait until the export is done. Incomplete parts are repeated without you. Photos you pick at Google and iPhone Messages need this computer and can't run there.

This takes the place of sign-in with a device code, which Google [doesn't allow](https://developers.google.com/identity/protocols/oauth2/limited-input-device#allowedscopes) for Gmail, contacts, calendars and a whole Drive.

## Export Formats

| Data Type | Format |
|-----------|--------|
| Gmail via Composio | A JSON array of messages |
| Direct email | `.eml` files (one per message) |
| Contacts | `.vcf` (vCard 3.0) |
| Calendar | `.ics` (iCalendar) |
| Drive / OneDrive | Original files |
| Picked Google photos | Image and video files |
| iCloud Photos | Original image and video files. `photos.jsonl` lists when each was taken, in local time |
| iPhone Messages | Text, JSON Lines, attachments and the original database |

## Requirements

- Python 3.11+
- GTK 4.8+ and libadwaita 1.2+
- PyGObject, requests and cryptography
- WebKitGTK 6.0 for the iCloud sign-in page
- libimobiledevice and usbmuxd for a connected iPhone

### System packages

**Debian/Ubuntu:**
```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-webkit-6.0 libimobiledevice-utils usbmuxd python3-venv python3-requests python3-cryptography
```

**Fedora:**
```bash
sudo dnf install gtk4 libadwaita webkitgtk6.0 libimobiledevice-utils usbmuxd python3-gobject python3-requests python3-cryptography
```

## Offline tests

The tests replace the network, so they need no account.

```bash
venv/bin/python -m unittest discover -s tests -t .
```

## License

[AGPL-3.0](LICENSE)
