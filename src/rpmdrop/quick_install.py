"""Minimal one-shot installer used by the GNOME Files context menu.

This deliberately avoids constructing the full RpmDrop package-details window.
It verifies the selected RPM, resolves the DNF5 transaction, and asks for one
compact confirmation. Unsafe or ambiguous transactions are handed to the full
review application.
"""

from __future__ import annotations

import os
import sqlite3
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
    transaction_is_safe_for_compact_install,
)
from rpmdrop.history import HistoryStore
from rpmdrop.package import BLOCKED_SIGNATURE_STATUSES, PackageInspectionError


class QuickInstallWindow(Adw.ApplicationWindow):
    """Small progress surface for the one-shot Nautilus installation flow."""

    def __init__(self, application: QuickInstallApplication):
        super().__init__(application=application)
        self.set_title(
            "Quick Install" if application.skip_confirmation else "Install with RpmDrop"
        )
        self.set_default_size(440, 220)
        self.set_resizable(False)
        self.set_deletable(False)

        self.preview: TransactionPreview | None = None
        self.transaction_state: dict[str, bool] = {}
        self.cancel_confirmed = False
        self.installing = False
        self.history = HistoryStore()
        self.dialog: Adw.AlertDialog | None = None

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label(label="RpmDrop"))
        toolbar.add_top_bar(header)
        self.set_content(toolbar)

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_top=22,
            margin_bottom=20,
            margin_start=24,
            margin_end=24,
        )
        toolbar.set_content(content)

        summary = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=16,
            valign=Gtk.Align.CENTER,
        )
        content.append(summary)
        self.package_icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        self.package_icon.set_pixel_size(44)
        self.package_icon.add_css_class("dim-label")
        summary.append(self.package_icon)

        text_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        text_column.set_hexpand(True)
        summary.append(text_column)
        self.heading = Gtk.Label(label="Preparing installation…")
        self.heading.add_css_class("title-2")
        self.heading.set_xalign(0)
        self.heading.set_wrap(True)
        text_column.append(self.heading)
        self.status = Gtk.Label(label="Verifying the selected RPM")
        self.status.add_css_class("dim-label")
        self.status.set_xalign(0)
        self.status.set_wrap(True)
        self.status.set_max_width_chars(48)
        text_column.append(self.status)

        self.activity = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.activity.add_css_class("card")
        self.activity.set_margin_top(2)
        content.append(self.activity)
        activity_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
            margin_top=14,
            margin_bottom=14,
            margin_start=16,
            margin_end=16,
        )
        self.activity.append(activity_row)
        self.spinner = Adw.Spinner()
        self.spinner.set_size_request(24, 24)
        activity_row.append(self.spinner)
        self.activity_hint = Gtk.Label(label="Checking package and dependencies")
        self.activity_hint.set_xalign(0)
        self.activity_hint.set_hexpand(True)
        self.activity_hint.set_wrap(True)
        activity_row.append(self.activity_hint)

        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_margin_start(16)
        self.progress.set_margin_end(16)
        self.progress.set_margin_bottom(14)
        self.progress.set_visible(False)
        self.activity.append(self.progress)

        actions = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            halign=Gtk.Align.END,
        )
        content.append(actions)
        self.cancel_button = Gtk.Button(label="Cancel")
        self.cancel_button.add_css_class("destructive-action")
        self.cancel_button.set_visible(False)
        self.cancel_button.connect("clicked", self._on_cancel_clicked)
        actions.append(self.cancel_button)
        self.close_button = Gtk.Button(label="Close")
        self.close_button.set_visible(False)
        self.close_button.connect("clicked", lambda _button: self.close())
        actions.append(self.close_button)

    def start(self, path: str) -> None:
        rpm_path = Path(path).expanduser()
        self.heading.set_text(rpm_path.name)
        self.package_icon.set_from_icon_name("package-x-generic-symbolic")
        self.status.set_text("Verifying package and resolving dependencies")
        self.activity_hint.set_text("Checking package signature and DNF5 dependencies")
        self.spinner.set_visible(True)
        self.progress.set_visible(False)
        self.cancel_button.set_visible(False)
        self.close_button.set_visible(False)
        self.activity.set_visible(True)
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
            preview = resolve_local_rpm(path, capture_identity=True)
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
            message = f"{summary}\n\n{error}"
            self._show_result(title, message, True)
            self.get_application().notify_if_background(title, summary, error=True)
            return GLib.SOURCE_REMOVE
        if preview is None:
            self._show_result("Could not prepare installation", "DNF5 returned no transaction.", True)
            return GLib.SOURCE_REMOVE
        if not preview.items:
            threading.Thread(
                target=self._close_session_in_background,
                args=(preview,),
                daemon=True,
            ).start()
            self._show_result(
                "Nothing to install",
                "DNF5 did not resolve any package changes for this RPM.",
                False,
            )
            return GLib.SOURCE_REMOVE
        if not transaction_is_safe_for_compact_install(preview):
            self._show_review_required(preview)
            return GLib.SOURCE_REMOVE

        self.preview = preview
        self.spinner.set_visible(False)
        self.heading.set_text("Ready to install")
        self.status.set_text(
            f"{preview.package_path.name}\n"
            f"{len(preview.items)} package action(s). No packages will be removed."
        )
        application = self.get_application()
        if (
            application.skip_confirmation
            and preview.signature is not None
            and preview.signature.status == "trusted"
        ):
            self._start_installation(preview)
        else:
            self._show_confirmation(preview)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _review_reasons(preview: TransactionPreview) -> list[str]:
        reasons = [f"DNF5 warning: {warning}" for warning in preview.warnings]
        removal_actions = {"remove", "erase", "obsolete", "obsoleted", "replaced"}
        removals = [
            item.name for item in preview.items
            if item.action.lower() in removal_actions
        ]
        if removals:
            reasons.append(
                "The transaction removes installed packages: " + ", ".join(removals)
            )
        signature = preview.signature
        if signature is None:
            reasons.append("Package signature information is unavailable.")
        elif signature.status in BLOCKED_SIGNATURE_STATUSES:
            reasons.append(signature.explanation or "Package signature verification is blocked.")
        return reasons or ["This transaction requires a closer review."]

    def _show_review_required(self, preview: TransactionPreview) -> None:
        self.preview = preview
        reasons = self._review_reasons(preview)
        dialog = Adw.AlertDialog.new(
            "This installation needs review",
            "RpmDrop found transaction details that should be reviewed before "
            "installing. The full RpmDrop window will only open if you choose "
            "Review transaction. Nothing has been installed.",
        )
        dialog.set_content_width(440)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("review", "Review transaction")
        dialog.set_response_appearance("review", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("review")
        dialog.set_close_response("cancel")

        details = Gtk.Label(label="\n".join(f"• {reason}" for reason in reasons))
        details.set_xalign(0)
        details.set_wrap(True)
        details.set_selectable(True)
        details.add_css_class("warning")
        dialog.set_extra_child(details)
        dialog.connect("response", self._on_review_response, preview)
        self.dialog = dialog
        self.spinner.set_visible(False)
        self.heading.set_text("Review required")
        self.status.set_text("Choose whether to open the full transaction review.")
        dialog.present(self)

    def _on_review_response(
        self,
        dialog: Adw.AlertDialog,
        response: str,
        preview: TransactionPreview,
    ) -> None:
        self.dialog = None
        threading.Thread(
            target=self._close_session_in_background,
            args=(preview,),
            daemon=True,
        ).start()
        if response != "review":
            self.close()
            return
        try:
            app_info = Gio.AppInfo.create_from_commandline(
                "rpmdrop",
                "RpmDrop Review",
                Gio.AppInfoCreateFlags.NONE,
            )
            app_info.launch(
                [Gio.File.new_for_path(str(preview.package_path))],
                None,
            )
        except GLib.Error as error:
            self._show_result("Could not open transaction review", str(error), True)
            return
        self.close()

    def _show_confirmation(self, preview: TransactionPreview) -> None:
        signature = preview.signature
        if signature is None:
            self._show_review_required(preview)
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
        dialog.set_default_response("cancel")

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
        except TransactionExecutionError:
            pass

    def _start_installation(self, preview: TransactionPreview) -> None:
        self.installing = True
        self.transaction_state = {}
        self.heading.set_text("Installing package")
        self.status.set_text("DNF5 is preparing the transaction")
        self.activity_hint.set_text("Requesting authorization and downloading packages")
        self.spinner.set_visible(True)
        self.progress.set_visible(True)
        self.progress.set_fraction(0)
        self.progress.set_text("")
        self.cancel_button.set_visible(True)
        self.close_button.set_visible(False)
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
            except TransactionExecutionError:
                pass
        GLib.idle_add(self._installation_finished, error)

    def _update_progress(self, message: str, fraction: float | None = None) -> bool:
        self.status.set_text(message)
        self.activity_hint.set_text("Installation is in progress")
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
            except (OSError, sqlite3.Error, ValueError) as caught:
                history_error = str(caught)

        title, message, is_error = install_result_presentation(
            error,
            cancelled=cancelled,
            cancel_after_rpm_started=self.cancel_confirmed and rpm_started,
            history_error=history_error,
        )
        if preview is not None:
            message = self._with_package_details(
                message,
                preview,
                installed=error is None,
            )
        self.installing = False
        self.spinner.set_visible(False)
        self.progress.set_visible(False)
        self.cancel_button.set_visible(False)
        self._show_result(title, message, is_error)
        self.get_application().notify_if_background(
            title,
            message,
            error=is_error,
        )
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _with_package_details(
        message: str,
        preview: TransactionPreview,
        *,
        installed: bool,
    ) -> str:
        """Keep the actual RPM and DNF5 package changes visible in the result."""
        rpm_label = "Installed RPM" if installed else "Selected RPM"
        details = [f"{rpm_label}: {preview.package_path.name}"]
        if preview.items:
            groups: dict[str, list[str]] = {}
            for item in preview.items:
                action = item.action.strip().lower()
                reason = item.reason.strip().lower()
                if action in {"install", "upgrade", "downgrade", "reinstall"}:
                    group = {
                        "install": "New packages",
                        "upgrade": "Upgraded packages",
                        "downgrade": "Downgraded packages",
                        "reinstall": "Reinstalled packages",
                    }[action]
                    if action == "install" and reason == "dependency":
                        group = "New dependencies"
                elif action in {"remove", "erase"}:
                    group = "Removed packages"
                elif action in {"obsolete", "obsoleted", "replaced"}:
                    group = "Replaced or obsoleted packages"
                else:
                    group = f"Other changes ({item.action})"
                version = f"{item.version}-{item.release}.{item.architecture}"
                groups.setdefault(group, []).append(f"{item.name}-{version}")

            change_label = "action" if len(preview.items) == 1 else "actions"
            details.append(f"Package changes ({len(preview.items)} {change_label}):")
            for group, packages in groups.items():
                details.append(f"{group} ({len(packages)}):")
                for package in packages[:5]:
                    details.append(f"• {package}")
                remaining = len(packages) - 5
                if remaining > 0:
                    details.append(f"• and {remaining} more")
        return "\n\n".join(["\n".join(details), message])

    def _result_icon_name(self, is_error: bool) -> str:
        """Choose an icon that is actually present in the active icon theme."""
        icon_theme = Gtk.IconTheme.get_for_display(self.get_display())
        candidates = (
            ("dialog-error-symbolic", "process-stop-symbolic")
            if is_error
            else (
                "object-select-symbolic",
                "checkbox-checked-symbolic",
                "emblem-ok-symbolic",
            )
        )
        for icon_name in candidates:
            if icon_theme.has_icon(icon_name):
                return icon_name
        # This is a final theme-independent fallback available in GTK's
        # standard Adwaita icon set on supported desktops.
        return "application-x-executable-symbolic"

    def _show_result(self, title: str, message: str, is_error: bool) -> None:
        self.set_default_size(440, 280)
        self.set_resizable(True)
        self.spinner.set_visible(False)
        self.package_icon.set_from_icon_name(self._result_icon_name(is_error))
        self.package_icon.set_pixel_size(44)
        self.package_icon.remove_css_class("dim-label")
        self.package_icon.remove_css_class("success")
        self.package_icon.remove_css_class("error")
        self.package_icon.add_css_class("error" if is_error else "success")
        self.heading.set_text(title)
        self.status.set_text(message)
        self.status.remove_css_class("dim-label")
        self.status.remove_css_class("error")
        self.status.remove_css_class("success")
        self.status.add_css_class("error" if is_error else "success")
        self.status.set_selectable(True)
        self.activity_hint.set_text(
            "The operation did not complete successfully."
            if is_error else "The package operation has finished."
        )
        self.progress.set_visible(False)
        self.cancel_button.set_visible(False)
        self.close_button.set_visible(True)
        self.close_button.add_css_class("suggested-action")
        self.activity.set_visible(True)


class QuickInstallApplication(Adw.Application):
    def __init__(self, *, skip_confirmation: bool = False):
        application_id = "io.github.sakibshahariar.RpmDrop.Install"
        if skip_confirmation:
            application_id += ".Quick"
        super().__init__(
            application_id=application_id,
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )
        self.skip_confirmation = skip_confirmation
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

    def notify_if_background(
        self,
        title: str,
        body: str,
        *,
        error: bool = False,
    ) -> None:
        """Notify through GNOME Shell only when the result window is not active."""
        window = self.get_active_window()
        if window is not None and window.is_active():
            return

        notification = Gio.Notification.new(title)
        notification.set_body(body[:240])
        notification.set_icon(
            Gio.ThemedIcon.new("io.github.sakibshahariar.RpmDrop")
        )
        notification.set_priority(
            Gio.NotificationPriority.HIGH
            if error
            else Gio.NotificationPriority.NORMAL
        )
        self.send_notification("installation-result", notification)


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
    arguments = list(sys.argv[1:])
    skip_confirmation = "--yes" in arguments
    if skip_confirmation:
        arguments.remove("--yes")
    Adw.init()
    return QuickInstallApplication(skip_confirmation=skip_confirmation).run(
        [sys.argv[0], *arguments]
    )


if __name__ == "__main__":
    raise SystemExit(main())
