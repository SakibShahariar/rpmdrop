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
- [ ] Right-click a trusted RPM in Files and use **Install RPM…**; verify the in-Files confirmation lists the transaction, requires the checkbox, and installs through Polkit without opening the RpmDrop window.
- [ ] Verify **Install RPM…** refuses unsigned, unknown-key, and failed-signature packages with no install button.
- [ ] Confirm package metadata, declared requirements, and signature classification.
- [ ] Resolve a local RPM and verify that the transaction preview includes all dependencies, actions, architectures, versions, and reported sizes.
- [ ] Close the preview and confirm that no package was installed or removed.
- [ ] Re-open the preview and confirm installation; verify the Polkit authentication prompt appears when required.
- [ ] Confirm a changed transaction or changed warning aborts execution and requires a fresh preview.
- [ ] Confirm an unsigned or unknown-key RPM requires explicit acknowledgement.
- [ ] Confirm digest/signature failures and unavailable/indeterminate verification block installation.
- [ ] Observe download and RPM transaction progress.
- [ ] Cancel during package downloads and verify the cancellation result is reported.
- [ ] Verify the UI explains that cancellation is unavailable after the RPM transaction begins.
- [ ] Verify success and failure dialogs reflect the DNF5 daemon result.
- [ ] Confirm the GUI process runs as the logged-in user, never as root.

## Security notes

Use a disposable VM for installation tests. Prefer a small, known RPM from a trusted source. Do not test failed-signature or unknown-key behavior with important system packages. The installer must never silently treat a digest-only result as a trusted signature.
