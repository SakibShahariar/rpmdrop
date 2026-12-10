# Architecture

RpmDrop separates its GTK interface from system-tool adapters.

- **Application/UI** (`rpmdrop.application`): file selection, package details, transaction preview, explicit installation acknowledgement, progress, cancellation, and result states. It never runs as root.
- **Optional Nautilus integration** (`data/nautilus-rpmdrop.py`, packaged as `rpmdrop-nautilus`): a minimal file-manager menu provider. It filters to local RPM files and exposes a one-file **Install with RpmDrop** action plus a **Review with RpmDrop** action for one or multiple files. Both launch the unprivileged application through Gio; the extension never inspects packages, invokes privileged commands, creates DNF5 sessions, or installs packages. The fast path skips only the detailed transaction display: it still requires explicit confirmation, signature verification, DNF5 resolution, Polkit authorization, identity checks, and pre-execution transaction revalidation. Transactions with warnings or package removals fall back to full review. The extension can be removed without removing the main application.
- **Package inspection** (`rpmdrop.package`): read-only metadata and signature inspection through RPM tooling. It never installs or modifies packages.
- **Transaction backend** (`rpmdrop.dnf5`): DNF5 daemon D-Bus integration for local RPM goal creation, dependency resolution, structured preview, revalidation, execution, progress signals, and cancellation.

## Installation safety requirements

1. Inspecting a file must never install it or execute code from it.
2. Signature status must distinguish trusted, unsigned, unknown-key, digest-failed, signature-failed, unavailable, and indeterminate results. Unknown trust must never be displayed as verified.
3. Unsigned and unknown-key packages require a separate explicit warning acknowledgement before installation. Failed digest or signature checks are blocked. Unavailable or indeterminate verification is also blocked.
4. Resolve dependencies with DNF5. The full-review path shows the complete proposed transaction, including removals, before confirmation. The streamlined Nautilus path may omit that detailed screen only when the resolved transaction has no warnings or removals; it still requires an explicit concise confirmation. Any warning or removal forces full review.
5. Re-resolve the same DNF5 goal immediately before execution. If package actions, metadata, or warnings differ from the preview, abort and require a new review.
6. Require an explicit user action before starting a transaction. DNF5 handles privileged execution and Polkit authorization; the GUI must remain unprivileged.
7. Never construct shell command strings from package metadata or file names. Use D-Bus methods and argument arrays.
8. Never use sudo or run the graphical application as root.
9. Report authorization failure, repository/network errors, package-manager failures, and cancellation distinctly.
10. DNF5 cancellation is supported during package downloads. Once the RPM transaction begins, DNF5 does not allow cancellation; the UI must communicate this limitation.
11. Every entry point, including GNOME Files, must use the same inspection, signature verification, DNF5 resolution, confirmation, and revalidation path. The streamlined Files action may omit the detailed preview only for warning-free transactions without removals; it must not implement a separate privileged installation path.

## Current milestones

1. Local RPM inspection and signature reporting — implemented.
2. DNF5 transaction resolution and structured preview — implemented; requires real-system validation.
3. Explicitly confirmed installation, transaction revalidation, progress, and download-phase cancellation — implemented; requires real-system validation.
4. Desktop file association and optional Nautilus context actions — implemented; the Files extension offers streamlined single-file installation and full review, and delegates all package handling to the main application.
5. Private local operation history (last 100 results) — implemented; richer real-system transaction tests remain planned.

The application and RPM package build in Fedora 44 and 45 CI from a tarball archived from the checkout, so the packaged RPM contains exactly the code under test. Automated tests cover package metadata, signature classifications, file-identity revalidation, DNF5 goal resolution/revalidation, transaction execution boundaries, progress conversion, cancellation requests, and package installation/removal. Fedora CI also starts the real DNF5 daemon, resolves a minimal local RPM with a real `rpm`/`rpmkeys` inspection, executes the transaction as an unprivileged user with a Polkit rule that authorizes the test account, verifies the package, and removes it. This exercises the real progress signals and completion boundary too. Manual validation of a normal-user installation with the interactive desktop Polkit authentication agent is still required before calling the installer production-ready.
