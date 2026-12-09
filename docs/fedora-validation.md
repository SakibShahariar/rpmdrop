# Fedora validation checklist

The GitHub workflow builds the RPM from a tarball archived from the checked-out source, checks its file manifest, installs/removes it in an isolated Fedora 44 or 45 container, runs unit tests, and smoke-tests GTK startup as an unprivileged user. It also starts a live `dnf5daemon-server` and executes a real local-RPM transaction as an unprivileged user with a Polkit rule that authorizes the test account. It does not exercise an interactive desktop Polkit authentication agent.

Before calling RpmDrop ready for normal use, validate these paths on a disposable Fedora 44 or 45 system or VM.

`tests/manual-validation.sh` is a guided runner for this checklist. Run it as a normal user; it verifies the non-interactive prerequisites, then prompts for each interactive check and writes a report to `rpmdrop-validation-report.txt` (override with `RPMDROP_VALIDATION_REPORT`). It never installs or removes packages for you.

## Prerequisites

Install the runtime integration packages:

```sh
fedora_release=$(rpm -E %fedora)
sudo dnf install "./rpmdrop-0.2.0-1.fc${fedora_release}.noarch.rpm" "./rpmdrop-nautilus-0.2.0-1.fc${fedora_release}.noarch.rpm"
```

Confirm that the DNF5 daemon service is available:

```sh
busctl --system list | grep org.rpm.dnf.v0
```

The daemon may be D-Bus activated on first use, so an empty result before activation is not conclusive.

## Manual test cases

- [ ] Launch RpmDrop from the application grid.
- [ ] Open a valid local RPM with **Open RPM**.
- [ ] Drag a local RPM onto the welcome area.
- [ ] Open an RPM through GNOME Files **Open With**.
- [ ] Restart Files after installation (`nautilus -q`), then select multiple RPM files and use **Inspect with RpmDrop**.
- [ ] Remove `rpmdrop-nautilus` while keeping `rpmdrop` installed; verify both context actions disappear. Reinstall it and verify they return.
- [ ] Right-click a trusted RPM in Files and use **Install RPM…**; verify the in-Files confirmation names the package, states that no preview is shown, requires the checkbox, and installs via `pkexec dnf` (Polkit prompt) without opening the RpmDrop window.
- [ ] Verify **Install RPM…** refuses unsigned, unknown-key, and failed-signature packages with a "Cannot install RPM" dialog and no install attempt.
- [ ] Confirm package metadata, declared requirements, and signature classification.
- [ ] Resolve a local RPM and verify that the transaction preview includes all dependencies, actions, architectures, versions, and reported sizes.
- [ ] Close the preview and confirm that no package was installed or removed.
- [x] Re-open the preview and confirm installation; verify the Polkit authentication prompt appears when required.
- [ ] Confirm a changed transaction or changed warning aborts execution and requires a fresh preview.
- [ ] Confirm an unsigned or unknown-key RPM requires explicit acknowledgement.
- [ ] Confirm digest/signature failures and unavailable/indeterminate verification block installation.
- [ ] Observe download and RPM transaction progress.
- [ ] Cancel during package downloads and verify the cancellation result is reported.
- [ ] Verify the UI explains that cancellation is unavailable after the RPM transaction begins.
- [ ] Verify success and failure dialogs reflect the DNF5 daemon result.
- [ ] Confirm the GUI process runs as the logged-in user, never as root.

## Validation record

- **2026-12-09, Fedora 45 (GNOME desktop):** interactive Polkit authorization verified. An RPM signed with a throwaway key absent from the RPM keyring was classified `unknown-key`, accepted through the explicit signature-warning acknowledgement in the preview, and installed through DNF5. The GNOME Shell Polkit password prompt appeared, authentication succeeded, the success dialog was shown, and `rpm -q rpmdrop-polkit-test` confirmed the installation. This exercises `org.rpm.dnf.v0.rpm.execute_transaction` (`auth_admin_keep`), which is the path that requires interactive authorization; trusted packages use `execute_trusted_transaction`, which a system rule may auto-authorize for active users in `wheel`.
- **2026-12-09, Fedora 45 (GNOME Files):** the **Install RPM…** context action was verified end-to-end with the auto-authorize `wheel` rule temporarily suspended. It showed immediate resolving feedback, a transaction confirmation requiring the checkbox, progress in an anchored dialog, and the GNOME Shell Polkit password prompt; after authentication the install succeeded and `rpm -q xterm` confirmed it. The rule was restored afterwards. Nautilus does not expose an embedded progress API, so the progress surface is a dialog anchored to the Files window.

To reproduce the unknown-key fixture:

```sh
gpghome=$(mktemp -d)
chmod 700 "$gpghome"
GNUPGHOME="$gpghome" gpg --batch --passphrase '' \
  --quick-generate-key "RpmDrop Test <test@example.invalid>" rsa2048 sign 0
fpr=$(GNUPGHOME="$gpghome" gpg --list-secret-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')
rpm --addsign --define "_gpg_name $fpr" --define "_gpg_path $gpghome" package.rpm
```

This requires `rpm-sign`; the key must not be imported into the system RPM keyring. Do not import it — the fixture is intentionally untrusted.

## Security notes

Use a disposable VM for installation tests. Prefer a small, known RPM from a trusted source. Do not test failed-signature or unknown-key behavior with important system packages. The installer must never silently treat a digest-only result as a trusted signature.
