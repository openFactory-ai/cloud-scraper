#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

# Share an offline payload across OBS targets. Use the distribution's Python
# bindings and native libraries so this package works across architectures.
if [[ ${1:-} == --package ]]; then
    dest=${2:?missing package root}
    [[ $dest == /* && $dest != / ]] || exit 2
    app="$dest/opt/openfactory/cloud-scraper"
    for dir in data_scraper data_scraper/{providers,utils,widgets}; do
        install -Dm644 -t "$app/$dir" "$dir"/*.py
    done
    install -Dm755 data_scraper/iso_helper.sh "$app/data_scraper/iso_helper.sh"
    install -Dm644 -t "$app/resources/icons" resources/icons/cloud-scraper.svg
    install -Dm644 -t "$dest/usr/share/applications" cloud-scraper.desktop
    install -Dm755 cloud-scraper.sh "$dest/usr/bin/cloud-scraper"

    # Only the pure-Python provider SDKs and their Python dependencies.
    # The app and Composio also work when no SDK wheels are available.
    shopt -s nullglob
    for wheel in vendor/{google_*,googleapis_common_protos,httplib2,msal,oauthlib,proto_plus,pyasn1,pyasn1_modules,pyjwt,pyparsing,requests_oauthlib,rsa,uritemplate}-*-none-any.whl; do
        python3 -m zipfile -e "$wheel" "$app/sdk"
    done
    # Drop unrelated Google service descriptions (over 90 MiB).
    for doc in "$app"/sdk/googleapiclient/discovery_cache/documents/*.json; do
        case ${doc##*/} in
            oauth2.*|gmail.*|people.*|calendar.*|drive.*|photoslibrary.*) ;;
            *) rm "$doc" ;;
        esac
    done
    exit 0
fi

# From-source developer setup.
if command -v dnf &>/dev/null; then
    sudo dnf install -y gtk4 libadwaita python3-gobject python3-pip
elif command -v apt-get &>/dev/null; then
    sudo apt-get update
    sudo apt-get install -y python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 python3-venv
elif command -v pacman &>/dev/null; then
    sudo pacman -S --needed python python-gobject gtk4 libadwaita
elif command -v zypper &>/dev/null; then
    sudo zypper install python3-gobject python3-pip typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1
else
    echo "Install GTK4, libadwaita and PyGObject with your distribution's package manager."
    exit 1
fi

python3 -m venv --system-site-packages venv
venv/bin/python -m pip install -r requirements.txt
echo "Run with: $PWD/venv/bin/python -m data_scraper"
