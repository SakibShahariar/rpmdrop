# Architecture

RpmDrop separates its GTK interface from system-tool adapters.

- **Full application/UI** (`rpmdrop.application`): file selection, descriptive package metadata, declared requirements and capabilities, full DNF5 transaction review, explicit installation acknowledgement, progress, cancellation, and result states. It never runs as root.
- **Compact Files installer** (`rpmdrop.quick_install`, executable `rpmdrop-install`): a small one-shot GTK frontend. It does not construct the full application window or query descriptive RPM metadata and dependency lists. It checks the selected file's signature and SHA-256 identity, resolves the DNF5 goal, and normally presents a concise confirmation. The Nautilus **Quick Install** action adds a `--yes` mode that skips that confirmation only when signature verification is trusted and the transaction is warning-free with no removals. Any ambiguous or destructive transaction is handed to the full review application.
- **Optional Nautilus integration** (`data/nautilus-rpmdrop.py` and `data/rpmdrop_nautilus/`, packaged as `rpmdrop-nautilus`): adds two context actions: **Quick Install** for one RPM and **Install with RpmDrop** for one or more selected RPMs. The embedded page is created only after **Install with RpmDrop** is selected and shows only the RPMs selected in Nautilus; its Install action hands a single RPM to the normal compact installer and multiple RPMs to the full application. It has no permanent sidebar entry or Downloads browser. Quick Install requests confirmation-free installation only for trusted, warning-free transactions.
- **Package inspection** (`rpmdrop.package`): read-only metadata and signature inspection through RPM tooling. It never installs or modifies packages.
- **Transaction backend** (`rpmdrop.dnf5`): DNF5 daemon D-Bus integration for local RPM goal creation, dependency resolution, structured preview, revalidation, execution, progress signals, and cancellation.

## Installation safety requirements

1. Inspecting a file must never install it or execute code from it.
2. Signature status must distinguish trusted, unsigned, unknown-key, digest-failed, signature-failed, unavailable, and indeterminate results. Unknown trust must never be displayed as verified.
3. Unsigned and unknown-key packages require a separate explicit warning acknowledgement before installation. Failed digest or signature checks are blocked. Unavailable or indeterminate verification is also blocked.
4. Resolve dependencies with DNF5. The full-review path shows the complete proposed transaction, including removals, before confirmation. The compact Files path may omit detailed rows only when the resolved transaction has no warnings or removals. Quick Install may skip the ordinary confirmation only for a trusted signature; unsigned and unknown-key packages still require explicit warning acknowledgement. Any warning or removal forces full review.
5. Re-resolve the same DNF5 goal immediately before execution. If package actions, metadata, or warnings differ from the preview, abort and require a new review.
6. Require an explicit user action before starting a transaction. DNF5 handles privileged execution and Polkit authorization; both frontends remain unprivileged.
7. Never construct shell command strings from package metadata or file names. Use D-Bus methods and argument arrays.
8. Never use sudo or run a graphical application as root.
9. Report authorization failure, repository/network errors, package-manager failures, and cancellation distinctly.
10. DNF5 cancellation is supported during package downloads. Once the RPM transaction begins, DNF5 does not allow cancellation; the UI must communicate this limitation.
11. Every entry point, including GNOME Files, must use the same signature verification, file-identity checks, DNF5 resolution, confirmation, and revalidation path. The compact frontend is a separate presentation, not a separate privileged installation path.

## Current milestones

1. Local RPM inspection and signature reporting — implemented.
2. DNF5 transaction resolution and structured preview — implemented; requires real-system validation.
3. Explicitly confirmed installation, transaction revalidation, progress, and download-phase cancellation — implemented; requires real-system validation.
4. Desktop file association and optional Nautilus integration — Quick Install, the on-demand embedded page, and full Review actions are implemented. GNOME Files runtime validation remains outstanding.
5. Private local operation history (last 100 results) — implemented for the full application; compact installer records its own outcomes in the same store.

The application and RPM package build in Fedora 44 and 45 CI from a tarball archived from the checkout, so the packaged RPM contains exactly the code under test. Automated tests cover package metadata, signature classifications, file-identity revalidation, DNF5 goal resolution/revalidation, transaction execution boundaries, progress conversion, cancellation requests, and package installation/removal. Fedora CI also starts the real DNF5 daemon, resolves a minimal local RPM with real `rpmkeys` inspection, executes the transaction as an unprivileged user with a Polkit rule that authorizes the test account, verifies the package, and removes it. This exercises the real progress signals and completion boundary too. Manual validation of a normal-user installation with the interactive desktop Polkit authentication agent is still required before calling the installer production-ready.
