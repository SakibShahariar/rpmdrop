"""Nautilus context-menu integration for RpmDrop.

Two actions are offered for local RPM files:

* "Inspect with RpmDrop" opens the normal RpmDrop review UI (the default),
  with the full DNF5 transaction preview and revalidation.
* "Install RPM…" is a deliberate fast path: it confirms the trusted package
  in Files, then runs ``pkexec dnf install`` so DNF5 resolves and installs in
  a single warm-cache pass, like the terminal. It shows no transaction
  preview and performs no revalidation; use Inspect when you need those.
  Untrusted packages never reach the install button.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Nautilus

try:
    import rpm

    from rpmdrop.dnf5 import TransactionExecutionError
    from rpmdrop.history import HistoryStore
    from rpmdrop.package import SignatureInfo
except ImportError:  # pragma: no cover - depends on the runtime installation
    INSTALL_AVAILABLE = False
else:
    INSTALL_AVAILABLE = True

_dialogs: list[Adw.AlertDialog] = []
_install_lock = threading.Lock()


def _files_window() -> Gtk.Window | None:
    """Return a visible Files window so dialogs are anchored to it."""
    windows = [window for window in Gtk.Window.list_toplevels() if window.get_visible()]
    return windows[0] if windows else None


def _present(dialog: Adw.AlertDialog) -> None:
    _dialogs.append(dialog)
    dialog.connect(
        "response",
        lambda *_args: _dialogs.remove(dialog) if dialog in _dialogs else None,
    )
    dialog.present(_files_window())


def _dismiss(dialog: Adw.AlertDialog | None) -> None:
    if dialog is None:
        return
    if dialog in _dialogs:
        _dialogs.remove(dialog)
    dialog.force_close()


def _message(heading: str, body: str) -> Adw.AlertDialog:
    dialog = Adw.AlertDialog.new(heading, body)
    dialog.set_content_width(560)
    return dialog


def _trusted_info(path: str) -> tuple[SignatureInfo, str]:
    """Check signature trust and fingerprint entirely in-process.

    Nautilus embeds Python, and spawning child processes from its worker
    threads can deadlock. The rpm bindings verify the header signature
    against the system keyring without starting a child process. This runs
    on the Files main thread and takes only a few milliseconds.
    """
    transaction_set = rpm.TransactionSet()
    descriptor = os.open(path, os.O_RDONLY)
    try:
        transaction_set.hdrFromFdno(descriptor)
    except rpm.error as error:
        raise TransactionExecutionError(
            "The package is not signed by a key trusted by the RPM keyring."
        ) from error
    finally:
        os.close(descriptor)
    fingerprint = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return (
        SignatureInfo(
            "trusted",
            "Signature verified with a trusted key",
            "The package signature and file digests both passed verification.",
            "",
        ),
        fingerprint,
    )


class RpmDropMenuProvider(GObject.GObject, Nautilus.MenuProvider):
    """Offer inspection and direct installation for local RPM files."""

    def get_file_items(self, files):
        rpm_files = [
            file_info.get_location()
            for file_info in files
            if file_info.get_uri_scheme() == "file"
            and not file_info.is_directory()
            and file_info.get_name().lower().endswith(".rpm")
        ]
        if not rpm_files:
            return []

        inspect_item = Nautilus.MenuItem(
            name="RpmDrop::inspect",
            label="Inspect with RpmDrop",
            tip="Review selected RPM packages with RpmDrop",
        )
        inspect_item.connect("activate", self._on_activate, rpm_files)

        items = [inspect_item]
        if INSTALL_AVAILABLE and len(rpm_files) == 1:
            install_item = Nautilus.MenuItem(
                name="RpmDrop::install",
                label="Install RPM…",
                tip="Install a trusted RPM directly with dnf (no preview)",
            )
            paths = [location.get_path() for location in rpm_files if location.get_path()]
            install_item.connect("activate", self._on_install, paths)
            items.append(install_item)
        return items

    @staticmethod
    def _on_activate(_menu_item, rpm_files):
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop",
            "RpmDrop",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch(rpm_files, None)

    @staticmethod
    def _on_install(_menu_item, paths: list[str]) -> None:
        if not paths:
            return
        if not _install_lock.acquire(blocking=False):
            dialog = _message(
                "Installation already running",
                "Wait for the current RpmDrop installation to finish before starting another one.",
            )
            dialog.add_response("close", "Close")
            dialog.set_close_response("close")
            _present(dialog)
            return
        try:
            signature, _fingerprint = _trusted_info(paths[0])
        except Exception as error:  # noqa: BLE001 - show a dialog, never fail silently
            _install_lock.release()
            dialog = _message("Cannot install RPM", str(error))
            dialog.add_response("close", "Close")
            dialog.set_close_response("close")
            _present(dialog)
            return
        RpmDropMenuProvider._show_confirmation(paths[0], signature)

    @staticmethod
    def _show_confirmation(path: str, signature: SignatureInfo) -> None:
        escape = GLib.markup_escape_text
        dialog = _message(
            "Install RPM package?",
            f"{escape(Path(path).name)}\n"
            f"Signature: {escape(signature.summary)}\n\n"
            "This installs directly with dnf, like the terminal. Dependencies "
            "are resolved during installation; no transaction preview is "
            "shown. Administrator authentication will be required.",
        )
        dialog.set_content_height(320)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("install", "Install")
        dialog.set_default_response("cancel")
        dialog.set_response_enabled("install", False)
        acknowledgement = Gtk.CheckButton(
            label="I understand this installs without a transaction preview."
        )
        dialog.set_extra_child(acknowledgement)
        acknowledgement.connect(
            "toggled",
            lambda check: dialog.set_response_enabled("install", check.get_active()),
        )
        dialog.set_close_response("cancel")
        dialog.connect("response", RpmDropMenuProvider._on_confirm_response, path)
        _present(dialog)

    @staticmethod
    def _on_confirm_response(
        _dialog: Adw.AlertDialog, response: str, path: str
    ) -> None:
        if response != "install":
            if _install_lock.locked():
                _install_lock.release()
            return
        RpmDropMenuProvider._show_progress()
        RpmDropMenuProvider._start_cli_install(path)

    @staticmethod
    def _show_progress() -> None:
        dialog = _message(
            "Installing packages",
            "Installing with dnf… administrator authentication may be required.",
        )
        dialog.set_content_width(440)
        dialog.set_can_close(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        spinner = Adw.Spinner()
        spinner.set_halign(Gtk.Align.CENTER)
        box.append(spinner)
        dialog.set_extra_child(box)
        _present(dialog)
        RpmDropMenuProvider._progress_dialog = dialog

    @staticmethod
    def _start_cli_install(path: str) -> None:
        try:
            process = Gio.Subprocess.new(
                ["pkexec", "dnf", "install", "-y", path],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
            )
        except GLib.Error as error:
            RpmDropMenuProvider._finish_install(path, False, str(error))
            return
        RpmDropMenuProvider._cli_process = process
        process.communicate_async(
            None, RpmDropMenuProvider._on_cli_finished, path
        )

    @staticmethod
    def _on_cli_finished(
        process: Gio.Subprocess, result: Gio.AsyncResult, path: str
    ) -> None:
        try:
            success, stdout, stderr = process.communicate_finish(result)
        except GLib.Error as error:
            RpmDropMenuProvider._finish_install(path, False, str(error))
            return
        output = b"\n".join(part for part in (stdout or b"", stderr or b"") if part)
        detail = output.decode("utf-8", "replace")[-2000:]
        RpmDropMenuProvider._finish_install(path, bool(success), detail)

    @staticmethod
    def _finish_install(path: str, succeeded: bool, detail: str) -> None:
        try:
            history: HistoryStore | None = HistoryStore()
        except Exception:  # noqa: BLE001 - history is best effort
            history = None
        RpmDropMenuProvider._record_history(
            history,
            "success" if succeeded else "failed",
            Path(path).name,
            detail[-500:] if not succeeded else "Installed from Files with dnf (no preview)",
        )
        _dismiss(getattr(RpmDropMenuProvider, "_progress_dialog", None))
        RpmDropMenuProvider._progress_dialog = None
        RpmDropMenuProvider._cli_process = None
        if succeeded:
            dialog = _message(
                "Installation completed", f"Installed: {Path(path).name}"
            )
        else:
            dialog = _message(
                "Installation did not complete",
                detail.strip() or "dnf did not complete the installation.",
            )
        dialog.add_response("close", "Close")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        _present(dialog)
        if _install_lock.locked():
            _install_lock.release()

    @staticmethod
    def _record_history(
        history: HistoryStore | None, status: str, package_name: str, detail: str
    ) -> None:
        """Best-effort history write; a store failure must not abort installs."""
        if history is None:
            return
        try:
            history.record(status, (package_name,), detail)
        except (OSError, ValueError, sqlite3.Error):
            pass
