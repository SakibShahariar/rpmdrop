# Fedora validation checklist

The GitHub workflow builds the RPM from a tarball archived from the checked-out source, checks its file manifest, installs/removes it in an isolated Fedora 44 or 45 container, runs unit tests, and smoke-tests GTK startup as an unprivileged user. It also starts a live `dnf5daemon-server` and executes a real local-RPM transaction as an unprivileged user with a Polkit rule that authorizes the test account. It does not exercise an interactive desktop Polkit authentication agent or a live Nautilus process.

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
- [ ] Restart Files after installation (`nautilus -q`), then select one local RPM and choose **Review with RpmDrop**; confirm the application opens with that file.
- [ ] Select multiple local RPMs and choose **Review with RpmDrop**; confirm RpmDrop queues and inspects them one at a time.
- [ ] Confirm remote files, directories, and non-RPM files do not expose the context action.
- [ ] Choose **Install with RpmDrop** for one local RPM; confirm the compact installer opens without launching the full application.
- [ ] Use a transaction with DNF5 warnings or package removals; confirm the compact installer explains why full review is required and opens RpmDrop only after **Review transaction** is selected.
- [ ] Cancel the review-required prompt; confirm the full application does not open and no package is installed.
- [ ] Confirm the Files action never launches `pkexec dnf` or a root GUI.
- [ ] Remove `rpmdrop-nautilus` while keeping `rpmdrop` installed; verify the context action disappears. Reinstall it and verify the action returns.
- [ ] Confirm package metadata, declared requirements, and signature classification are correct.
- [ ] Resolve a local RPM and verify that the transaction preview includes all dependencies, actions, architectures, versions, and reported sizes.
- [ ] Close the preview and confirm that no package was installed or removed.
- [ ] Re-open the preview and confirm installation; verify the Polkit authentication prompt appears when required.
- [ ] Confirm a changed transaction or changed warning aborts execution and requires a fresh preview.
- [ ] Confirm an unsigned or unknown-key RPM requires explicit acknowledgement.
- [ ] Confirm digest/signature failures and unavailable/indeterminate verification block installation.
- [ ] Observe download and RPM transaction progress.
- [ ] Complete an installation while another window is active; verify GNOME Shell shows a RpmDrop completion notification, and verify no duplicate notification appears while the installer window is active.
- [ ] Confirm the installer notification uses the RpmDrop application identity and icon.
- [ ] Cancel during package downloads and verify the cancellation result is reported.
- [ ] Verify the UI explains that cancellation is unavailable after the RPM transaction begins.
- [ ] Verify success and failure dialogs reflect the DNF5 daemon result.
- [ ] Confirm the GUI process runs as the logged-in user, never as root.

## Validation record

- **2026-12-09, Fedora 45 (GNOME desktop):** interactive Polkit authorization was verified through the main RpmDrop preview flow. An RPM signed with a throwaway key absent from the RPM keyring was classified `unknown-key`, accepted through the explicit signature-warning acknowledgement in the preview, and installed through DNF5. The GNOME Shell Polkit password prompt appeared, authentication succeeded, the success dialog was shown, and `rpm -q rpmdrop-polkit-test` confirmed the installation. This exercises `org.rpm.dnf.v0.rpm.execute_transaction` (`auth_admin_keep`), which is the path that requires interactive authorization; trusted packages use `execute_trusted_transaction`, which a system rule may auto-authorize for active users in `wheel`.
- **2026-12-09, Fedora 45 (GNOME Files):** the former **Install RPM…** direct-install fast path was tested end-to-end. That path has since been intentionally removed because it bypassed the normal transaction preview and file revalidation. The replacement **Review with RpmDrop** action delegates to the main application and must be validated using the checklist above.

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


## GNOME Files embedded view validation

The optional `rpmdrop-nautilus` package now adds a RpmDrop sidebar destination and a custom page in each Nautilus tab. The page lists local `.rpm` files from Downloads, supports refresh, file chooser and drag-and-drop, and launches the existing compact installer or full review application. It does not inspect packages or perform DNF5 work in Nautilus.

Manual validation on Fedora 45 / GNOME Files 51 is still required:

- [ ] Install both `rpmdrop-nautilus` and My Computer, then restart Files.
- [ ] Verify the RpmDrop row appears alongside My Computer without replacing or reordering native places.
- [ ] Test both extension load orders (RpmDrop first and My Computer first).
- [ ] Open RpmDrop from the sidebar; verify the path bar shows RpmDrop and the page lists Downloads RPMs.
- [ ] Navigate to a normal folder, then use Back/Forward to return to RpmDrop.
- [ ] Open two tabs; verify each tab retains independent view state and the sidebar selection follows the active tab.
- [ ] Add, rename, and remove RPM files in Downloads; verify the list refreshes without manual intervention.
- [ ] Test an absent, empty, and unreadable Downloads directory.
- [ ] Test file chooser, single-file Install, multi-file Review, and drag-and-drop of local RPMs.
- [ ] Close tabs/windows while refresh is pending; verify no warnings, stale callbacks, or Nautilus crashes.
- [ ] Verify context-menu Install and Review remain unchanged.
