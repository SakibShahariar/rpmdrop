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
- [ ] Restart Files after installation (`nautilus -q`), then select one local RPM and choose **Install with RpmDrop**; confirm the embedded page appears in the current tab and shows only the selected RPM.
- [ ] Choose **Back to Files**; confirm the normal folder view returns.
- [ ] Choose **Install with RpmDrop** again and press **Install**; confirm the normal compact installer opens and asks for its concise confirmation on a safe transaction.
- [ ] Select multiple local RPMs and choose **Install with RpmDrop**; confirm the embedded page lists the selected files and its Install action opens the full application.
- [ ] Choose **Quick Install** for a trusted, warning-free single-RPM transaction; confirm installation begins without the ordinary confirmation dialog. Polkit authorization may still appear.
- [ ] Choose **Quick Install** for an unsigned or unknown-key package; confirm the signature warning still requires explicit acknowledgement.
- [ ] Use a transaction with DNF5 warnings or package removals; confirm Quick Install refuses the automatic path and requires full review.
- [ ] Confirm remote files, directories, and non-RPM files do not expose the context actions.
- [ ] Confirm the Files action never launches `pkexec dnf` or a root GUI.
- [ ] Remove `rpmdrop-nautilus` while keeping `rpmdrop` installed; verify both context actions disappear. Reinstall it and verify they return.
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
- **2026-12-09, Fedora 45 (GNOME Files):** the earlier direct-install fast path was tested end-to-end and then replaced with the current two-path design. The current **Quick Install** mode retains signature checks, file-identity revalidation, DNF5 resolution, and Polkit; it skips only the ordinary confirmation for trusted, warning-free transactions without removals. The current on-demand embedded page and both menu actions require fresh runtime validation.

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


## GNOME Files on-demand installation validation

The optional `rpmdrop-nautilus` package adds two context actions. **Quick Install**
is a direct fast path for one trusted RPM; **Install with RpmDrop** opens a page
inside the current Nautilus tab only after the user selects it. The embedded
page shows the selected RPMs and hands one file to the normal compact installer
or multiple files to the full review application. There is no permanent sidebar
entry, Downloads browser, or drag-and-drop workspace.

Manual validation on Fedora 45 / GNOME Files 51 is still required:

- [ ] Install `rpmdrop-nautilus` and restart Files.
- [ ] Select one RPM and choose **Install with RpmDrop**; verify the page appears only after selection.
- [ ] Verify the page shows the selected RPM and the **Install** button opens the normal compact installer.
- [ ] Verify **Back to Files** restores the native view.
- [ ] Select multiple RPMs and verify the page lists all selected files; **Install** should open the full application.
- [ ] Choose **Quick Install** for a trusted, warning-free transaction; verify it begins without the ordinary confirmation.
- [ ] Verify Polkit authorization still works and signature warnings are never silently accepted.
- [ ] Navigate to another folder while the page is open; verify Nautilus' native view returns.
- [ ] Open multiple tabs and verify each tab's page state is independent.
- [ ] Close tabs/windows while the embedded page is visible; verify no warnings, stale callbacks, or Nautilus crashes.
- [ ] Verify that no permanent RpmDrop sidebar entry or Downloads page appears.
