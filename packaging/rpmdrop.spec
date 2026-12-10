%global forgeurl https://github.com/SakibShahariar/rpmdrop

Name:           rpmdrop
Version:        0.2.0
Release:        1%{?dist}
Summary:        Native GNOME application for inspecting local RPM packages
License:        GPL-3.0-or-later
URL:            %{forgeurl}
Source0:        %{forgeurl}/archive/refs/tags/v%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-setuptools
BuildRequires:  pyproject-rpm-macros
BuildRequires:  desktop-file-utils

Requires:       gtk4
Requires:       libadwaita
Requires:       python3-gobject
Requires:       python3-dbus
Requires:       rpm
Requires:       dnf5daemon-server
Suggests:       rpmdrop-nautilus
Requires(post): desktop-file-utils
Requires(postun): desktop-file-utils

%description
RpmDrop is a lightweight GTK 4 and libadwaita application for inspecting
local RPM packages and previewing DNF5 dependency transactions before
installation. GNOME Files also has a dedicated compact installation frontend.

%package nautilus
Summary:        On-demand RpmDrop installation and context actions for GNOME Files
Requires:       %{name} = %{version}-%{release}
Requires:       nautilus-python

%description nautilus
Adds Quick Install, Install with RpmDrop, and Review with RpmDrop context-menu
actions to GNOME Files. Install with RpmDrop opens a small embedded page only
when requested and shows only the selected RPM. Quick Install skips the normal
confirmation only for trusted, warning-free transactions without removals.
Signature warnings and unsafe transactions still require acknowledgement or
full review. The Nautilus process never performs package operations.

%prep
%autosetup -n %{name}-%{version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files rpmdrop
install -Dpm0644 data/nautilus-rpmdrop.py \
    %{buildroot}%{_datadir}/nautilus-python/extensions/nautilus-rpmdrop.py
install -d %{buildroot}%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus
install -pm0644 data/rpmdrop_nautilus/*.py \
    %{buildroot}%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus/

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.sakibshahariar.RpmDrop.desktop
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.sakibshahariar.RpmDrop.Install.desktop

%post
update-desktop-database %{_datadir}/applications >/dev/null 2>&1 || :

%postun
update-desktop-database %{_datadir}/applications >/dev/null 2>&1 || :

%files -f %{pyproject_files}
%{_bindir}/rpmdrop
%{_bindir}/rpmdrop-install
%license LICENSE
%doc README.md
%{_datadir}/applications/io.github.sakibshahariar.RpmDrop.desktop
%{_datadir}/applications/io.github.sakibshahariar.RpmDrop.Install.desktop
%{_datadir}/icons/hicolor/512x512/apps/io.github.sakibshahariar.RpmDrop.png
%{_datadir}/icons/hicolor/scalable/apps/io.github.sakibshahariar.RpmDrop.svg
%{_datadir}/icons/hicolor/symbolic/apps/io.github.sakibshahariar.RpmDrop-symbolic.svg

%files nautilus
%{_datadir}/nautilus-python/extensions/nautilus-rpmdrop.py
%dir %{_datadir}/nautilus-python/extensions/rpmdrop_nautilus
%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus/__init__.py
%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus/common.py
%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus/main.py
%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus/sidebar.py
%{_datadir}/nautilus-python/extensions/rpmdrop_nautilus/view.py

%changelog
* Thu Dec 10 2026 Sakib Shahariar Shimanto <sakibshahariar@users.noreply.github.com> - 0.2.0-1
- Add an on-demand GNOME Files install page and a confirmation-free trusted-package quick path.
- Send GNOME notifications when background installations finish.
- Keep the full RpmDrop application for explicit package and transaction review.
- Use RPM signature and file-identity checks with DNF5 revalidation.
- Retain unprivileged installation, Polkit authorization, progress, and cancellation.
- Fix install-failure reporting, signature classification precedence,
  and transaction outcome-unknown handling.
* Mon Nov 16 2026 Sakib Shahariar Shimanto <sakibshahariar@users.noreply.github.com> - 0.1.0-1
- Initial Fedora package.
