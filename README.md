# RpmDrop

A lightweight native GNOME application for inspecting and installing local RPM packages.

RpmDrop is a focused local-package installer for Fedora and other DNF5-based RPM systems. Its design prioritizes a clear review step before system changes while keeping the common GNOME Files install action compact.

## Current implementation

- Open local RPM files from the application, drag and drop them into the window, or use desktop **Open With**.
- Optionally install the `rpmdrop-nautilus` subpackage to add two GNOME Files context actions: **Quick Install** for a single RPM and **Install with RpmDrop** for one or more selected RPMs. Install with RpmDrop opens a small embedded page showing only the selected RPM; the page appears on demand and has no permanent sidebar entry or Downloads browser. Its Install button hands one RPM to the normal compact installer, or multiple RPMs to the full review application. Quick Install skips the confirmation dialog for trusted, warning-free transactions. Signature warnings still require acknowledgement, and transactions with warnings or removals are handed to the full review application. The embedded page accepts multiple selected local RPMs; its Install action opens the full application for multi-package transactions. The Files extension never inspects packages, invokes privileged commands, or installs packages itself.
- Inspect package metadata, including version, architecture, vendor, packager, license, summary, and description.
- Review the package's declared RPM requirements and provided capabilities, separately from DNF5's resolved transaction.
- See distinct trusted, unsigned, unknown-key, digest-failure, signature-failure, and unavailable verification states with explanations.
- Preview DNF5-resolved package actions, including dependencies, upgrades, and removals.
- Install a reviewed transaction through the DNF5 daemon after explicit acknowledgement and Polkit authorization.
- View transaction progress and request cancellation during the download phase.
- Review a private local history of the last 100 package operations.
- Keep GTK responsive while package inspection and dependency resolution run in the background.
- Queue multiple files opened together in the full review application.

When the compact installer finishes while its window is in the background, it sends a GNOME desktop notification; when the window is active, the in-app result is used without a duplicate notification. The Files context menu intentionally uses Nautilus' supported text menu items only: Nautilus Python removed the formerly documented menu icon property, and the current extension API does not expose a supported custom progress surface.

The compact Files installer does not build the package-details UI or query RPM's descriptive metadata and dependency lists. It checks the selected file's signature and SHA-256 identity, then lets DNF5 resolve the actual transaction. Normal compact installation asks for one concise confirmation on safe transactions. The **Quick Install** action skips that confirmation only when the package signature is trusted and the transaction is warning-free with no removals. Unsigned and unknown-key packages still require a separate warning acknowledgement; failed, unavailable, or indeterminate verification is blocked. Before installation, DNF5 re-resolves the goal and refuses to proceed if package actions, metadata, or warnings changed. DNF5 handles Polkit authorization. Cancellation is available during package downloads; DNF5 does not permit cancellation once the RPM transaction has begun. Recent operation history is stored in `~/.local/share/rpmdrop/history.sqlite3`, limited to the latest 100 operations, and protected with user-only file and directory permissions. It can be cleared from the History window.

## Initial scope

Fedora 44 and Fedora 45 are the supported and CI-tested targets. Other distributions may work if they provide GTK 4, libadwaita, RPM tooling, `dnf5daemon-server`, Python D-Bus bindings, and (for the Files action) `nautilus-python`, but they are not yet validated. Repository browsing, updates, and general package management are intentionally out of scope.

## Technology

- Python and PyGObject
- GTK 4 and libadwaita
- RPM command-line tooling for read-only signature and digest inspection
- DNF5 daemon D-Bus API for dependency resolution, transaction preview, revalidation, and execution
- Polkit authentication mediated by the DNF5 daemon

## Development

The application requires Python 3, GTK 4, libadwaita, PyGObject, the RPM command-line tools, `dnf5daemon-server`, the system Python D-Bus bindings (`python3-dbus` on Fedora), and optionally `nautilus-python` for the embedded Files view and context-menu extension.

Run the full application from a checkout with:

```sh
python -m rpmdrop
```

Run the compact Files installer directly with:

```sh
rpmdrop-install /path/to/package.rpm

# Skip the normal confirmation for trusted, warning-free transactions
rpmdrop-install --yes /path/to/package.rpm
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for development expectations, [docs/architecture.md](docs/architecture.md) for the security model, [docs/fedora-validation.md](docs/fedora-validation.md) for live-system validation, and [packaging/rpmdrop.spec](packaging/rpmdrop.spec) for Fedora RPM packaging. Fedora 44 and Fedora 45 CI jobs build the RPM from a tarball archived from the checked-out source; the `Source0` tag tarball in the packaging spec is what downstream Fedora builds fetch.

## Status

Early development. Package inspection, transaction preview, file-identity and signature revalidation, and the DNF5 installation flow are implemented. CI exercises a real DNF5 transaction as an unprivileged user with a Polkit rule, but the interactive Polkit prompt on a real Fedora desktop still needs manual validation. See [docs/fedora-validation.md](docs/fedora-validation.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
