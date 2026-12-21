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
- **Google** — Gmail, Contacts, Calendar, Drive, experimental Photos
- **Microsoft** — Outlook Mail, Contacts, Calendar, OneDrive
- **Apple** *(experimental)* — Contacts, Calendar, iCloud Drive

Connect to a provider, select the data types you want and choose a local destination. For Gmail via Composio, the messages pass through Composio and OpenFactory. The direct providers use their own APIs.

## Install

### Option A — Debian or Ubuntu package

```bash
sudo apt install cloud-scraper
```

Available from the [OpenFactory package repository](https://openfactory.tech). Installs to `/opt/openfactory/cloud-scraper/` with a desktop entry and `/usr/bin/cloud-scraper` launcher.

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

For direct Google access, place your desktop OAuth credentials at one of these paths.

- `~/.config/data-scraper/google-credentials.json`
- `/opt/openfactory/cloud-scraper/credentials/google.json` (administrator setup)

Create credentials at [Google Cloud Console](https://console.cloud.google.com/apis/credentials) (Desktop app type).

### Microsoft

For direct Microsoft access, create `~/.config/data-scraper/microsoft.json` with your client ID.

```json
{"client_id": "your-azure-app-client-id"}
```

Register an app at [Azure Portal](https://portal.azure.com) with the "Mobile and desktop applications" platform.

### Apple (experimental)

Uses Apple ID + app-specific password (no OAuth). Generate an app-specific password at [appleid.apple.com](https://appleid.apple.com/account/manage) under Sign-In and Security.

## Export Formats

| Data Type | Format |
|-----------|--------|
| Gmail via Composio | A JSON array of messages |
| Direct email | `.eml` files (one per message) |
| Contacts | `.vcf` (vCard 3.0) |
| Calendar | `.ics` (iCalendar) |
| Drive / OneDrive | Original files |
| Photos | Original files |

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

Run the Composio integration tests without signing in or accessing a mailbox.

```bash
python3 -m unittest discover -s tests
```

## License

[AGPL-3.0](LICENSE)
