Name:           cloud-scraper
Version:        0.6.0
Release:        1%{?dist}
Summary:        Export personal cloud data to local files
License:        AGPL-3.0-only
URL:            https://github.com/openFactory-ai/cloud-scraper
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3
Requires:       python3 >= 3.11
Requires:       python3-gobject
Requires:       python3-requests
Requires:       python3-cryptography
Requires:       python3-keyring
Requires:       usbmuxd
Requires:       openssh-clients
%if 0%{?suse_version}
Requires:       typelib-1_0-Gtk-4_0
Requires:       typelib-1_0-Adw-1
Requires:       typelib-1_0-WebKit-6_0
Requires:       imobiledevice-tools
%else
Requires:       gtk4 >= 4.8
Requires:       libadwaita >= 1.2
Requires:       webkitgtk6.0
Requires:       libimobiledevice-utils
%endif
Recommends:     python3-systemd
Recommends:     squashfs-tools
Recommends:     xorriso
Recommends:     polkit

%description
Cloud Scraper is a GTK4 application for exporting personal data from
Google, Microsoft and Apple accounts and from an iPhone to local files.

%prep
%autosetup

%build

%install
bash setup.sh --package "%{buildroot}"

%files
%license LICENSE
%dir /opt/openfactory
/opt/openfactory/cloud-scraper/
%{_datadir}/applications/cloud-scraper.desktop
%{_bindir}/cloud-scraper

%changelog
* Thu Dec 24 2026 OpenFactory <dev@openfactory.tech> - 0.6.0-1
- Add commands for accounts, sign-in, exports, status and stopping.
- Run exports in the background of this computer as well.

* Thu Dec 24 2026 OpenFactory <dev@openfactory.tech> - 0.5.0-1
- Export on another computer over SSH, with the sign-ins made on this one.
- Stop before the disk is full, and say so.

* Thu Dec 24 2026 OpenFactory <dev@openfactory.tech> - 0.4.0-1
- Export the iCloud photo library after signing in on Apple's own page.
- Export iMessage and SMS from an iPhone over USB or from its backup.
- Sign in to Microsoft in the browser instead of with a code.

* Thu Dec 24 2026 OpenFactory <dev@openfactory.tech> - 0.3.0-1
- Export iCloud Mail, Contacts and Calendar through Apple's supported services.
- Report incomplete exports and continue them instead of starting over.
- Set up Google and Microsoft sign-in inside the app.

* Mon Dec 21 2026 OpenFactory <dev@openfactory.tech> - 0.2.0-1
- Add Composio Gmail export and stage provider SDKs offline.

* Sun Mar 08 2026 OpenFactory <dev@openfactory.tech> - 0.1.0-1
- Initial RPM package
- Cloud data export GUI for Google, Microsoft, and Apple
- GTK4/libadwaita interface with provider cards
