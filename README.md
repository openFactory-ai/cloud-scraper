<p align="center">
  <img src="resources/icons/cloud-scraper.svg" alt="Cloud Scraper" width="120">
</p>

<h1 align="center">Cloud Scraper</h1>

<p align="center">
  Cloud data export GUI — download your personal data from Google, Microsoft, and Apple.<br>
  Built by <a href="https://openfactory.tech">OpenFactory</a>
</p>

![Cloud Scraper screenshot](docs/screenshot.png)

## Features

- **Gmail via Composio** — use your OpenFactory account to export Gmail as JSON
- **Google** — Gmail, Contacts, Calendar, Drive and the photos you pick
- **Microsoft** — Outlook Mail, Contacts, Calendar, OneDrive
- **Apple** *(beta)* — iCloud Mail, Contacts, Calendar

If an export is interrupted, export again to the same folder and it continues. Anything that could not be saved is listed in a `not-saved.txt` file next to the data, and the app says that the export is incomplete.

Connect to a provider, select the data types you want and choose a local destination. For Gmail via Composio, the messages pass through Composio and OpenFactory. The direct providers use their own APIs.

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
2. Under **Authentication**, turn on public client flows.
3. Select **Connect** on the Microsoft card and paste the application (client) ID. No client secret is needed.

An administrator can provide the ID in `/opt/openfactory/cloud-scraper/credentials/microsoft.json` as `{"client_id": "…"}` instead. OneNote notebooks and shared shortcuts in OneDrive are listed in `not-saved.txt`.

### Apple (beta)

1. Turn on two-factor authentication for your Apple Account.
2. Create an app-specific password at [account.apple.com](https://account.apple.com/account/manage) under **Sign-In and Security**. Your normal password doesn't work and should never be entered in another app.
3. Select **Connect** on the Apple card. If your Apple Account email is not an iCloud address, also enter your iCloud Mail address.

The app keeps the password in your desktop keyring. **Disconnect** deletes it there, and you can revoke it at Apple at any time.

Apple doesn't let other apps read iCloud Drive or iCloud Photos. Request a copy of both at [privacy.apple.com](https://privacy.apple.com/).

## Export Formats

| Data Type | Format |
|-----------|--------|
| Gmail via Composio | A JSON array of messages |
| Direct email | `.eml` files (one per message) |
| Contacts | `.vcf` (vCard 3.0) |
| Calendar | `.ics` (iCalendar) |
| Drive / OneDrive | Original files |
| Picked Google photos | Image and video files |

## Requirements

- Python 3.11+
- GTK 4.8+ and libadwaita 1.2+
- PyGObject and requests

### System packages

**Debian/Ubuntu:**
```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 python3-venv python3-requests
```

**Fedora:**
```bash
sudo dnf install gtk4-devel libadwaita-devel python3-gobject python3-requests
```

## Offline tests

The tests replace the network, so they need no account.

```bash
venv/bin/python -m unittest discover -s tests -t .
```

## License

[AGPL-3.0](LICENSE)
