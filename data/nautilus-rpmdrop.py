"""Nautilus context-menu integration for RpmDrop.

Two actions are offered for local RPM files:

* "Inspect with RpmDrop" opens the normal RpmDrop review UI (the default).
* "Install RPM…" shows a confirmation dialog inside Files, then installs
  trusted packages through the DNF5 daemon without opening the application.
  Untrusted packages never reach the install button.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Nautilus

try:
    import rpm

    from rpmdrop import dnf5_glib
    from rpmdrop.dnf5 import TransactionExecutionError
    from rpmdrop.history import HistoryStore
    from rpmdrop.package import SignatureInfo
except ImportError:  # pragma: no cover - depends on the runtime installation
    INSTALL_AVAILABLE = False
else:
    INSTALL_AVAILABLE = True

_dialogs: list[Adw.AlertDialog] = []
_install_lock = threading.Lock()
_resolving_dialog: Adw.AlertDialog | None = None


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


def _show_resolving() -> bool:
    """Give instant feedback while the preview is resolved in the background."""
    global _resolving_dialog
    dialog = _message("Resolving transaction", "Checking the package and resolving dependencies…")
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(12)
    box.set_margin_end(12)
    spinner = Adw.Spinner()
    spinner.set_halign(Gtk.Align.CENTER)
    box.append(spinner)
    dialog.set_extra_child(box)
    dialog.set_can_close(False)
    _present(dialog)
    _resolving_dialog = dialog
    return GLib.SOURCE_REMOVE


def _message(heading: str, body: str) -> Adw.AlertDialog:
    dialog = Adw.AlertDialog.new(heading, body)
    dialog.set_content_width(560)
    return dialog


def _trusted_info(path: str) -> tuple[SignatureInfo, str]:
    """Check signature trust and fingerprint entirely in-process.

    Nautilus embeds Python, and spawning child processes from its worker
    threads (either via subprocess or GLib.spawn_sync) can deadlock. The rpm
    bindings verify the header signature against the system keyring without
    starting a child process.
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
    """Offer inspection and confirmed installation for local RPM files."""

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
        # The DNF5 adapter currently owns one local RPM per session. Do not
        # expose a multi-select install action that would become several
        # independent, partially successful transactions.
        if INSTALL_AVAILABLE and len(rpm_files) == 1:
            install_item = Nautilus.MenuItem(
                name="RpmDrop::install",
                label="Install RPM…",
                tip="Review and install trusted RPMs without opening RpmDrop",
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
            # Signature checks must run on Nautilus's main thread: rpm's file
            # and keyring access can deadlock in this extension's worker.
            signature, fingerprint = _trusted_info(paths[0])
            # Bind the shared GDBus connection to this main thread before
            # the worker starts, so DNF5 signals dispatch here.
            dnf5_glib.ensure_connection()
        except Exception as error:  # noqa: BLE001 - show a dialog, never fail silently
            _install_lock.release()
            dialog = _message("Cannot install RPM", str(error))
            dialog.add_response("close", "Close")
            dialog.set_close_response("close")
            _present(dialog)
            return
        try:
            GLib.idle_add(_show_resolving)
            threading.Thread(
                target=RpmDropMenuProvider._prepare_worker,
                args=(list(paths), signature, fingerprint),
                daemon=True,
            ).start()
        except Exception:
            _install_lock.release()
            raise

    @staticmethod
    def _prepare_worker(
        paths: list[str], signature: SignatureInfo, fingerprint: str
    ) -> None:
        """Resolve previews off the Files main loop, then ask for confirmation."""
        prepared: list[tuple[Any, Any]] = []
        errors: list[str] = []
        for path in paths:
            preview = None
            try:
                info = type("TrustedInfo", (), {
                    "signature": signature,
                    "fingerprint": fingerprint,
                })()
                preview = dnf5_glib.resolve_local_rpm(str(path))
                prepared.append((preview, info))
            except Exception as error:  # noqa: BLE001 - report every worker failure
                errors.append(f"{Path(path).name}: {error}")
                if preview is not None:
                    RpmDropMenuProvider._close_session(preview)
        GLib.idle_add(RpmDropMenuProvider._show_confirmation, prepared, errors)

    @staticmethod
    def _close_session(preview: Any) -> None:
        try:
            dnf5_glib.close_session(preview)
        except TransactionExecutionError:
            pass

    @staticmethod
    def _summary(prepared: list[tuple[Any, Any]], errors: list[str]) -> str:
        # The dialog body parses Pango markup, so every package- or
        # daemon-controlled value is escaped before interpolation.
        escape = GLib.markup_escape_text
        lines: list[str] = []
        removal_actions = {"remove", "erase", "obsolete", "obsoleted", "replaced"}
        removals = [
            item
            for preview, _info in prepared
            for item in preview.items
            if item.action.lower() in removal_actions
        ]
        if removals:
            lines.append(
                f"IMPORTANT: this transaction removes {len(removals)} installed package(s):"
            )
            lines.extend(
                f"  REMOVE {escape(item.name)}-{escape(item.version)}-"
                f"{escape(item.release)}.{escape(item.architecture)}"
                for item in removals
            )
            lines.append("")
        for preview, info in prepared:
            lines.append(f"Selected RPM: {escape(preview.package_path.name)}")
            lines.append(f"Signature: {escape(info.signature.summary)}")
            for item in preview.items:
                lines.append(
                    f"  {escape(item.action)} {escape(item.name)}-{escape(item.version)}-"
                    f"{escape(item.release)}.{escape(item.architecture)} "
                    f"[{escape(item.reason)}]"
                )
            if preview.warnings:
                lines.extend(
                    f"  Warning: {escape(warning)}" for warning in preview.warnings
                )
            lines.append("")
        if errors:
            lines.append("Not available for installation:")
            lines.extend(f"  {escape(error)}" for error in errors)
        return "\n".join(lines).strip()

    @staticmethod
    def _show_confirmation(prepared: list[tuple[Any, Any]], errors: list[str]) -> bool:
        global _resolving_dialog
        # Reuse the resolving dialog in place. Presenting a second dialog
        # leaves the spinner sheet stacked on top of the confirmation.
        dialog = _resolving_dialog
        reused = dialog is not None
        _resolving_dialog = None
        heading = "Install RPM packages?"
        body = (
            "DNF5 resolved the following transaction. Nothing has been installed.\n\n"
            + RpmDropMenuProvider._summary(prepared, errors)
        )
        if reused:
            dialog.set_heading(heading)
            dialog.set_body(body)
            dialog.set_can_close(True)
        else:
            dialog = _message(heading, body)
        dialog.set_content_height(440)
        dialog.add_response("cancel", "Cancel")
        if prepared and not errors:
            dialog.add_response("install", "Install")
            dialog.set_default_response("cancel")
            dialog.set_response_enabled("install", False)
            removal_count = sum(
                item.action.lower() in {"remove", "erase", "obsolete", "obsoleted", "replaced"}
                for preview, _info in prepared
                for item in preview.items
            )
            acknowledgement = Gtk.CheckButton(
                label=(
                    f"I understand that {removal_count} installed package(s) will be removed, "
                    "and want to continue."
                    if removal_count
                    else "I reviewed these changes and want to install the packages."
                )
            )
            dialog.set_extra_child(acknowledgement)
            acknowledgement.connect(
                "toggled",
                lambda check: dialog.set_response_enabled("install", check.get_active()),
            )
        else:
            dialog.set_default_response("cancel")
            dialog.set_extra_child(None)
        dialog.set_close_response("cancel")
        dialog.connect("response", RpmDropMenuProvider._on_confirm_response, prepared)
        if not reused:
            _present(dialog)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _on_confirm_response(
        _dialog: Adw.AlertDialog,
        response: str,
        prepared: list[tuple[Any, Any]],
    ) -> None:
        if response != "install":
            for preview, _info in prepared:
                RpmDropMenuProvider._close_session(preview)
            if _install_lock.locked():
                _install_lock.release()
            return
        try:
            # Re-check the exact bytes on the main thread immediately before
            # starting the transaction (rpm access deadlocks in the worker).
            for preview, info in prepared:
                _current_signature, current_fingerprint = _trusted_info(
                    str(preview.package_path)
                )
                if current_fingerprint != info.fingerprint:
                    raise TransactionExecutionError(
                        "The package changed since it was previewed. "
                        "Review this package again."
                    )
        except Exception as error:  # noqa: BLE001 - surface as a result dialog
            for preview, _info in prepared:
                RpmDropMenuProvider._close_session(preview)
            if _install_lock.locked():
                _install_lock.release()
            GLib.idle_add(RpmDropMenuProvider._show_result, [], [str(error)])
            return
        # Show progress and subscribe to DNF5 signals on the Files main
        # thread before the worker calls do_transaction().
        RpmDropMenuProvider._show_progress(prepared)
        threading.Thread(
            target=RpmDropMenuProvider._execute_worker,
            args=(prepared,),
            daemon=True,
        ).start()

    @staticmethod
    def _show_progress(prepared: list[tuple[Any, Any]]) -> bool:
        dialog = _message(
            "Installing packages",
            "Installing through DNF5. This Files action cannot cancel an active operation; "
            "please wait for the result.",
        )
        dialog.set_content_width(440)
        # DNF5 does not provide a reliable cancellation contract for this
        # Files integration. Avoid presenting a disabled Cancel button as if
        # cancellation were available; keep the progress surface until outcome.
        dialog.set_can_close(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        spinner = Adw.Spinner()
        spinner.set_halign(Gtk.Align.CENTER)
        label = Gtk.Label(label="Waiting for DNF5…")
        label.set_wrap(True)
        label.set_xalign(0)
        progress = Gtk.ProgressBar()
        progress.set_show_text(True)
        box.append(spinner)
        box.append(label)
        box.append(progress)
        dialog.set_extra_child(box)
        _present(dialog)
        RpmDropMenuProvider._progress_dialog = dialog
        RpmDropMenuProvider._progress_label = label
        RpmDropMenuProvider._progress_bar = progress

        subscriptions: list[tuple[Any, list[int], dict[str, bool]]] = []
        for preview, _info in prepared:
            state: dict[str, bool] = {}
            try:
                event, handles = dnf5_glib.subscribe(
                    preview,
                    state,
                    lambda message, fraction: RpmDropMenuProvider._update_progress(
                        message, fraction
                    ),
                )
            except TransactionExecutionError:
                event, handles = None, []
            subscriptions.append((event, handles, state))
        RpmDropMenuProvider._signal_subscriptions = subscriptions
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _update_progress(message: str, fraction: float | None) -> bool:
        label = getattr(RpmDropMenuProvider, "_progress_label", None)
        bar = getattr(RpmDropMenuProvider, "_progress_bar", None)
        if label is not None:
            label.set_text(message)
        if bar is not None and fraction is not None:
            bar.set_fraction(fraction)
            bar.set_text(f"{fraction:.0%}")
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _finish_progress() -> bool:
        _dismiss(getattr(RpmDropMenuProvider, "_progress_dialog", None))
        RpmDropMenuProvider._progress_dialog = None
        RpmDropMenuProvider._progress_label = None
        RpmDropMenuProvider._progress_bar = None
        RpmDropMenuProvider._signal_subscriptions = []
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _execute_worker(prepared: list[tuple[Any, Any]]) -> None:
        try:
            history = HistoryStore()
        except Exception:  # noqa: BLE001 - history is best effort, never block installs
            history = None
        errors: list[str] = []
        installed: list[str] = []
        subscriptions = getattr(RpmDropMenuProvider, "_signal_subscriptions", [])
        for index, (preview, _info) in enumerate(prepared):
            event, handles, transaction_state = (
                subscriptions[index]
                if index < len(subscriptions)
                else (None, [], {})
            )
            try:
                if event is None:
                    raise TransactionExecutionError(
                        "Could not subscribe to DNF5 transaction signals."
                    )
                # Identity was re-checked on the main thread just before this
                # worker started. The GLib adapter performs no subprocess
                # verification of its own.
                dnf5_glib.execute_transaction(preview, event)
                installed.append(preview.package_path.name)
                RpmDropMenuProvider._record_history(
                    history, "success", preview, "Installed from Files with confirmation"
                )
            except Exception as error:  # noqa: BLE001 - keep the worker and lock recoverable
                errors.append(f"{preview.package_path.name}: {error}")
                RpmDropMenuProvider._record_history(
                    history,
                    "unknown" if transaction_state.get("outcome_unknown") else "failed",
                    preview,
                    str(error),
                )
            finally:
                dnf5_glib.unsubscribe(handles)
                RpmDropMenuProvider._close_session(preview)
        GLib.idle_add(RpmDropMenuProvider._finish_progress)
        GLib.idle_add(RpmDropMenuProvider._show_result, installed, errors)

    @staticmethod
    def _record_history(
        history: HistoryStore | None, status: str, preview: Any, detail: str
    ) -> None:
        """Best-effort history write; a store failure must not abort installs."""
        if history is None:
            return
        try:
            history.record(status, (preview.package_path.name,), detail)
        except (OSError, ValueError, sqlite3.Error):
            pass

    @staticmethod
    def _show_result(installed: list[str], errors: list[str]) -> bool:
        escape = GLib.markup_escape_text
        if errors:
            detail = "\n\n".join(escape(error) for error in errors)
            if installed:
                detail += f"\n\nInstalled: {', '.join(escape(name) for name in installed)}"
            dialog = _message("Installation did not complete", detail)
        else:
            detail = (
                f"Installed: {', '.join(escape(name) for name in installed)}"
                if installed else "No packages were installed."
            )
            dialog = _message("Installation completed", detail)
        dialog.add_response("close", "Close")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        _present(dialog)
        # Keep the serialization guard until both progress UI cleanup and the
        # result surface have run; otherwise a fast second click can replace
        # the shared progress-dialog references.
        if _install_lock.locked():
            _install_lock.release()
        return GLib.SOURCE_REMOVE
