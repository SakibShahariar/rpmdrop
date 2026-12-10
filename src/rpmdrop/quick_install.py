"""Minimal one-shot installer used by the GNOME Files context menu.

This deliberately avoids constructing the full RpmDrop package-details window.
It verifies the selected RPM, resolves the DNF5 transaction, and asks for one
compact confirmation. Unsafe or ambiguous transactions are handed to the full
review application.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk

from rpmdrop.dnf5 import (
    TransactionExecutionError,
    TransactionPreview,
    TransactionResolutionError,
    cancel_transaction,
    classify_transaction_error,
    close_session,
    execute_transaction,
    install_result_presentation,
    resolve_local_rpm,
)
from rpmdrop.history import HistoryStore
from rpmdrop.package import (
    BLOCKED_SIGNATURE_STATUSES,
    PackageInspectionError,
    SignatureInfo,
    file_fingerprint,
    inspect_signature,
)


_REMOVAL_ACTIONS = {"remove", "erase", "obsolete", "obsoleted", "replaced"}


def _inspect_identity(path: Path) -> tuple[SignatureInfo, str]:
    """Perform only the checks needed for installation; skip display metadata."""
    path = path.expanduser().resolve()
    if path.suffix.lower() != ".rpm" or not path.is_file():
        raise PackageInspectionError("Choose an existing local .rpm file.")
    initial_fingerprint = file_fingerprint(path)
    signature = inspect_signature(path)
    final_fingerprint = file_fingerprint(path)
    if initial_fingerprint != final_fingerprint:
        raise PackageInspectionError(
            "The RPM file changed while it was being verified. Try again."
        )
    if signature.status in BLOCKED_SIGNATURE_STATUSES:
        raise PackageInspectionError(signature.explanation)
    return signature, final_fingerprint


def _transaction_is_safe(preview: TransactionPreview) -> bool:
    """Allow the compact path only for a complete, warning-free, non-erasing goal."""
    return (
        bool(preview.items)
        and not preview.warnings
        and all(item.action.lower() not in _REMOVAL_ACTIONS for item in preview.items)
        and preview.signature is not None
        and preview.signature.status not in BLOCKED_SIGNATURE_STATUSES
    )


class QuickInstallWindow(Adw.ApplicationWindow):
    """Small progress surface for the one-shot Nautilus installation flow."""

    def __init__(self, application: "QuickInstallApplication"):
        super().__init__(application=application)
        self.set_title("Install with RpmDrop")
        self.set_default_size(380, 132)
        self.set_resizable(False)
        self.set_deletable(False)

        self.preview: TransactionPreview | None = None
        self.transaction_state: dict[str, bool] = {}
        self.cancel_confirmed = False
        self.installing = False
        self.history = HistoryStore()
        self.dialog: Adw.AlertDialog | None = None

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_top=20,
            margin_bottom=20,
            margin_start=22,
            margin_end=22,
        )
        self.set_content(box)
        self.heading = Gtk.Label(label="Preparing installation…")
        self.heading.add_css_class("title-3")
        self.heading.set_xalign(0)
        self.heading.set_wrap(True)
        box.append(self.heading)
        self.status = Gtk.Label(label="Verifying the selected RPM")
        self.status.add_css_class("dim-label")
        self.status.set_xalign(0)
        self.status.set_wrap(True)
        box.append(self.status)
        self.spinner = Adw.Spinner()
        self.spinner.set_halign(Gtk.Align.START)
        box.append(self.spinner)
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_visible(False)
        box.append(self.progress)
        self.cancel_button = Gtk.Button(label="Cancel installation")
        self.cancel_button.set_halign(Gtk.Align.END)
        self.cancel_button.set_visible(False)
        self.cancel_button.connect("clicked", self._on_cancel_clicked)
        box.append(self.cancel_button)

    def start(self, path: str) -> None:
        rpm_path = Path(path).expanduser()
        self.heading.set_text(rpm_path.name)
        self.status.set_text("Verifying package and resolving dependencies…")
        self.present()
        threading.Thread(
            target=self._prepare_in_background,
            args=(rpm_path,),
            daemon=True,
        ).start()

    def _prepare_in_background(self, path: Path) -> None:
        preview: TransactionPreview | None = None
        error: str | None = None
        try:
            signature, fingerprint = _inspect_identity(path)
            preview = resolve_local_rpm(
                path,
                expected_signature=signature,
                expected_fingerprint=fingerprint,
            )
        except (PackageInspectionError, TransactionResolutionError, OSError) as caught:
            error = str(caught)
        except Exception as caught:  # noqa: BLE001 - report unexpected backend failures
            error = f"Unexpected installation preparation error: {caught}"
        GLib.idle_add(self._preparation_finished, preview, error)

    def _preparation_finished(
        self,
        preview: TransactionPreview | None,
        error: str | None,
    ) -> bool:
        if error:
            _category, title, summary = classify_transaction_error(error)
            self._show_result(title, f"{summary}\n\n{error}", True)
            return GLib.SOURCE_REMOVE
        if preview is None:
            self._show_result("Could not prepare installation", "DNF5 returned no transaction.", True)
            return GLib.SOURCE_REMOVE
        if not _transaction_is_safe(preview):
            self._handoff_to_review(preview)
            return GLib.SOURCE_REMOVE

        self.preview = preview
        self.spinner.set_visible(False)
        self.heading.set_text("Ready to install")
        self.status.set_text(
            f"{preview.package_path.name}\n"
            f"{len(preview.items)} package action(s). No packages will be removed."
        )
        self._show_confirmation(preview)
        return GLib.SOURCE_REMOVE

    def _handoff_to_review(self, preview: TransactionPreview) -> None:
        try:
            close_session(preview)
        except Exception:
            pass
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop",
            "RpmDrop Review",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch([Gio.File.new_for_path(str(preview.package_path))], None)
        self.close()

    def _show_confirmation(self, preview: TransactionPreview) -> None:
        signature = preview.signature
        if signature is None:
            self._handoff_to_review(preview)
            return
        dialog = Adw.AlertDialog.new(
            "Install this package?",
            f"Install {preview.package_path.name} and its "
            f"{len(preview.items)} DNF5 package action(s)? No packages will be removed.",
        )
        dialog.set_content_width(420)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("install", "Install")
        dialog.set_close_response("cancel")
        dialog.set_default_response("install")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        trust = Gtk.Label(label=signature.explanation)
        trust.set_xalign(0)
        trust.set_wrap(True)
        trust.add_css_class(
            "warning" if signature.status in {"unsigned", "unknown-key"} else "dim-label"
        )
        content.append(trust)

        if signature.status in {"unsigned", "unknown-key"}:
            acknowledgement = Gtk.CheckButton(
                label="I understand the signature warning and still want to install."
            )
            content.append(acknowledgement)
            dialog.set_response_enabled("install", False)
            acknowledgement.connect(
                "toggled",
                lambda check: dialog.set_response_enabled("install", check.get_active()),
            )
        dialog.set_extra_child(content)
        dialog.connect("response", self._on_confirmation_response, preview)
        self.dialog = dialog
        dialog.present(self)

    def _on_confirmation_response(
        self,
        dialog: Adw.AlertDialog,
        response: str,
        preview: TransactionPreview,
    ) -> None:
        self.dialog = None
        if response == "install":
            self._start_installation(preview)
        else:
            threading.Thread(
                target=self._close_session_in_background,
                args=(preview,),
                daemon=True,
            ).start()
            self.close()

    @staticmethod
    def _close_session_in_background(preview: TransactionPreview) -> None:
        try:
            close_session(preview)
        except Exception:
            pass

    def _start_installation(self, preview: TransactionPreview) -> None:
        self.installing = True
        self.transaction_state = {}
        self.heading.set_text("Installing package…")
        self.status.set_text("Requesting authorization from DNF5")
        self.spinner.set_visible(True)
        self.progress.set_visible(True)
        self.cancel_button.set_visible(True)
        threading.Thread(
            target=self._install_in_background,
            args=(preview,),
            daemon=True,
        ).start()

    def _install_in_background(self, preview: TransactionPreview) -> None:
        error: str | None = None
        try:
            execute_transaction(
                preview,
                progress_callback=lambda message, fraction: GLib.idle_add(
                    self._update_progress, message, fraction
                ),
                state=self.transaction_state,
            )
        except (TransactionExecutionError, TransactionResolutionError) as caught:
            error = str(caught)
        except Exception as caught:  # noqa: BLE001 - report unexpected backend failures
            error = f"Unexpected installation error: {caught}"
        finally:
            try:
                close_session(preview)
            except Exception:
                pass
        GLib.idle_add(self._installation_finished, error)

    def _update_progress(self, message: str, fraction: float | None = None) -> bool:
        self.status.set_text(message)
        if fraction is not None:
            self.progress.set_fraction(fraction)
            self.progress.set_text(f"{fraction:.0%}")
        return GLib.SOURCE_REMOVE

    def _on_cancel_clicked(self, _button: Gtk.Button) -> None:
        if self.preview is None or not self.installing:
            return
        self.cancel_button.set_sensitive(False)
        self.status.set_text("Requesting cancellation…")
        threading.Thread(
            target=self._cancel_in_background,
            args=(self.preview,),
            daemon=True,
        ).start()

    def _cancel_in_background(self, preview: TransactionPreview) -> None:
        try:
            success, message = cancel_transaction(preview)
            if success:
                self.cancel_confirmed = True
                status = "Cancellation requested. Waiting for DNF5…"
            else:
                status = f"DNF5 could not cancel: {message}"
                GLib.idle_add(self.cancel_button.set_sensitive, True)
        except Exception as error:  # noqa: BLE001
            status = str(error)
            GLib.idle_add(self.cancel_button.set_sensitive, True)
        GLib.idle_add(self.status.set_text, status)

    def _installation_finished(self, error: str | None) -> bool:
        preview = self.preview
        state = self.transaction_state
        rpm_started = bool(state.get("rpm_transaction_started"))
        cancelled = self.cancel_confirmed and error is not None and not rpm_started
        history_error = None
        if preview is not None:
            packages = tuple(
                f"{item.action} {item.name}-{item.version}-{item.release}.{item.architecture}"
                for item in preview.items
            )
            try:
                operation_status = (
                    "success" if error is None
                    else "cancelled" if cancelled
                    else "unknown" if state.get("outcome_unknown")
                    else "failed"
                )
                self.history.record(operation_status, packages, error or "")
            except Exception as caught:
                history_error = str(caught)

        title, message, is_error = install_result_presentation(
            error,
            cancelled=cancelled,
            cancel_after_rpm_started=self.cancel_confirmed and rpm_started,
            history_error=history_error,
        )
        self.installing = False
        self.spinner.set_visible(False)
        self.progress.set_visible(False)
        self.cancel_button.set_visible(False)
        self._show_result(title, message, is_error)
        return GLib.SOURCE_REMOVE

    def _show_result(self, title: str, message: str, is_error: bool) -> None:
        self.spinner.set_visible(False)
        self.heading.set_text(title)
        self.status.set_text(message)
        self.status.remove_css_class("dim-label")
        self.status.add_css_class("error" if is_error else "success")
        self.progress.set_visible(False)
        self.cancel_button.set_visible(False)
        close = Gtk.Button(label="Close")
        close.set_halign(Gtk.Align.END)
        close.connect("clicked", lambda _button: self.close())
        child = self.get_content()
        child.append(close)


class QuickInstallApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="io.github.sakibshahariar.RpmDrop.Install",
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )
        self.window: QuickInstallWindow | None = None

    def do_open(self, files: list[Gio.File], _n_files: int, _hint: str) -> None:
        paths = [file.get_path() for file in files if file.get_path()]
        if len(paths) != 1:
            self.activate()
            if self.window:
                self.window._show_result(
                    "Select one RPM",
                    "Install with RpmDrop accepts exactly one local RPM file.",
                    True,
                )
            return
        if self.window is None:
            self.window = QuickInstallWindow(self)
        self.window.start(paths[0])

    def do_activate(self) -> None:
        if self.window is None:
            self.window = QuickInstallWindow(self)
        self.window.present()


def main() -> int:
    if os.geteuid() == 0:
        print(
            "RpmDrop must run as an unprivileged user; DNF5 handles authorization.",
            file=sys.stderr,
        )
        return 1
    try:
        from dbus.mainloop.glib import DBusGMainLoop

        DBusGMainLoop(set_as_default=True)
    except ImportError as error:
        print(
            f"Warning: D-Bus main loop integration unavailable ({error}). "
            "DNF5 completion signals may not be reported.",
            file=sys.stderr,
        )
    Adw.init()
    return QuickInstallApplication().run([sys.argv[0], *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
