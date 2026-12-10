#!/usr/bin/env bash
# Guided runner for docs/fedora-validation.md.
# Run as a normal user on a disposable Fedora 44 or 45 desktop; never as root.
set -uo pipefail

report="${RPMDROP_VALIDATION_REPORT:-$PWD/rpmdrop-validation-report.txt}"
: > "$report"
passed=0
failed=0
skipped=0

say() { printf '\n== %s ==\n' "$1" | tee -a "$report"; }
note() { printf '%s\n' "$1" | tee -a "$report"; }

record() {
    case "$1" in
        pass) passed=$((passed + 1)) ;;
        fail) failed=$((failed + 1)) ;;
        skip) skipped=$((skipped + 1)) ;;
    esac
    printf 'Result: %s\n' "${1^^}" >> "$report"
}

automated() {
    local description="$1"
    shift
    say "$description"
    note "Command: $*"
    if "$@" >> "$report" 2>&1; then
        note "Automated check passed."
        record pass
    else
        note "Automated check FAILED."
        record fail
    fi
}

ask() {
    local description="$1"
    local answer
    say "$description"
    printf 'Result [y/n/skip]: '
    read -r answer
    case "$answer" in
        y|Y) record pass ;;
        n|N) record fail ;;
        *) record skip ;;
    esac
}

say "RpmDrop manual validation on $(hostname)"
note "Started: $(date -Is)"
note "User: $(id -un) (uid $(id -u))"
note "Checklist: docs/fedora-validation.md"

automated "Refuse to run as root" test "$(id -u)" -ne 0
automated "RpmDrop package installed" rpm -q rpmdrop
automated "DNF5 daemon installed" rpm -q dnf5daemon-server
automated "GUI executable available" command -v rpmdrop

say "Confirm the DNF5 daemon is reachable"
note "Command: busctl --system list | grep org.rpm.dnf.v0"
note "An empty result before first use is not conclusive; the daemon may be D-Bus activated."
ask "System bus exposes org.rpm.dnf.v0"

ask "Launch RpmDrop from the application grid"
ask "Open a valid local RPM with Open RPM"
ask "Drag a local RPM onto the welcome area"
ask "Open an RPM through GNOME Files Open With"
ask "Restart Files, select one local RPM, and choose Review with RpmDrop"
ask "Select multiple local RPMs and confirm they are queued and inspected one at a time"
ask "Remote files, directories, and non-RPM files do not expose the context action"
ask "The Files action opens the main app and does not install directly from Files"
ask "Remove rpmdrop-nautilus while keeping rpmdrop; the context action disappears"
ask "Reinstall rpmdrop-nautilus; the context action returns"
ask "Package metadata, declared requirements, and signature classification are correct"
ask "Transaction preview lists all dependencies, actions, architectures, versions, and sizes"
ask "Closing the preview makes no system changes"
ask "Installing from the preview shows the Polkit prompt when required"
ask "A changed transaction or warning aborts and requires a fresh preview"
ask "Unsigned and unknown-key RPMs require explicit acknowledgement"
ask "Digest/signature failures and unavailable/indeterminate results block installation"
ask "Download and RPM-transaction progress are visible"
ask "Cancel during downloads reports the cancellation result"
ask "The UI explains that the RPM transaction itself cannot be cancelled"
ask "Success and failure dialogs match the DNF5 daemon result"
ask "The GUI process runs as the logged-in user, never as root"

say "Summary"
note "Passed: $passed  Failed: $failed  Skipped: $skipped"
note "Report: $report"
if [ "$failed" -gt 0 ]; then
    note "Validation FAILED. Do not call this installation production-ready."
    exit 1
fi
note "All answered checks passed (skipped items remain unverified)."
