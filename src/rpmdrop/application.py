"""GTK 4/libadwaita application window."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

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
    PackageInfo,
    PackageInspectionError,
    SignatureInfo,
    inspect_package,
)


def _markup_safe(value: str) -> str:
    """Escape text used in libadwaita titles/subtitles, which parse Pango markup."""
    return GLib.markup_escape_text(value)


class RpmDropWindow(Adw.ApplicationWindow):
    """Main window for selecting and inspecting local RPM packages."""

    def __init__(self, install_mode: bool = False, **kwargs):
        super().__init__(**kwargs)
        self.set_title("RpmDrop")
        self.set_default_size(680, 600)
        self.set_size_request(480, 420)
        self.set_resizable(True)

        self._pending_paths: list[str] = []
        self._install_without_review = install_mode
        self._deferred_paths: list[str] = []
        self._inspection_active = False
        self._resolving_active = False
        self.current_package_path: Path | None = None
        self.current_fingerprint = ""
        self.current_signature: SignatureInfo | None = None
        self._active_preview: TransactionPreview | None = None
        self._transaction_state: dict[str, bool] = {}
        self._install_dialog: Adw.AlertDialog | None = None
        self._preview_dialog: Adw.AlertDialog | None = None
        self._history_dialog: Adw.AlertDialog | None = None
        self._result_dialog: Adw.AlertDialog | None = None
        self._preview_ack: Gtk.CheckButton | None = None
        self._install_status: Gtk.Label | None = None
        self._install_spinner: Adw.Spinner | None = None
        self._install_progress: Gtk.ProgressBar | None = None
        self._cancel_confirmed = False
        self.history_store = HistoryStore()
        self.connect("close-request", self._on_close_request)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_content(outer)

        header = Adw.HeaderBar()
        outer.append(header)
        self.history_button = Gtk.Button(label="History")
        self.history_button.set_tooltip_text("View recent package operations")
        self.history_button.connect("clicked", self._on_history_clicked)
        header.pack_start(self.history_button)
        self.open_button = Gtk.Button(label="Open RPM")
        self.open_button.add_css_class("suggested-action")
        self.open_button.connect("clicked", self._on_open_clicked)
        header.pack_end(self.open_button)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        outer.append(scroller)

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_top=24,
            margin_bottom=24,
            margin_start=28,
            margin_end=28,
        )
        scroller.set_child(content)

        intro = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        content.append(intro)
        self.package_icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        self.package_icon.set_pixel_size(48)
        self.package_icon.add_css_class("dim-label")
        intro.append(self.package_icon)

        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        intro.append(titles)
        self.heading = Gtk.Label(label="Install RPM packages with ease")
        self.heading.add_css_class("title-1")
        self.heading.set_xalign(0)
        self.heading.set_wrap(True)
        titles.append(self.heading)
        self.status = Gtk.Label(
            label="Choose a local .rpm file to inspect it before making system changes."
        )
        self.status.set_xalign(0)
        self.status.set_wrap(True)
        self.status.add_css_class("dim-label")
        titles.append(self.status)

        self.spinner = Adw.Spinner()
        self.spinner.set_halign(Gtk.Align.START)
        self.spinner.set_visible(False)
        content.append(self.spinner)

        self.drop_area = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            hexpand=True,
            vexpand=True,
            margin_top=12,
            margin_bottom=12,
        )
        self.drop_area.add_css_class("card")
        self.drop_area.set_size_request(-1, 170)
        content.append(self.drop_area)
        drop_icon = Gtk.Image.new_from_icon_name("folder-download-symbolic")
        drop_icon.set_pixel_size(40)
        drop_icon.add_css_class("dim-label")
        self.drop_area.append(drop_icon)
        drop_label = Gtk.Label(label="Drop RPM files here")
        drop_label.add_css_class("title-3")
        self.drop_area.append(drop_label)
        drop_hint = Gtk.Label(label="Or click Open RPM to choose files.")
        drop_hint.add_css_class("dim-label")
        drop_hint.set_wrap(True)
        drop_hint.set_justify(Gtk.Justification.CENTER)
        self.drop_area.append(drop_hint)
        self.drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        self.drop_target.connect("drop", self._on_files_dropped)
        self.drop_area.add_controller(self.drop_target)

        self.details = Adw.PreferencesGroup(title="Package details")
        self.details.set_visible(False)
        content.append(self.details)

        self.requirements_group = Adw.PreferencesGroup(title="Dependencies and capabilities")
        self.requirements_group.set_visible(False)
        content.append(self.requirements_group)
        self.requirements_row: Adw.ExpanderRow | None = None
        self.provides_row: Adw.ExpanderRow | None = None

        self.preview_button = Gtk.Button(label="Preview transaction")
        self.preview_button.add_css_class("suggested-action")
        self.preview_button.set_halign(Gtk.Align.END)
        self.preview_button.set_visible(False)
        self.preview_button.connect("clicked", self._on_preview_clicked)
        content.append(self.preview_button)

        self.description = Gtk.Label()
        self.description.set_xalign(0)
        self.description.set_wrap(True)
        self.description.set_selectable(True)
        self.description.set_visible(False)
        content.append(self.description)
        self._rows: list[Adw.ActionRow] = []

        footer = Gtk.Label(
            label="RpmDrop inspects packages first. Nothing is installed during inspection."
        )
        footer.set_wrap(True)
        footer.set_xalign(0)
        footer.add_css_class("dim-label")
        footer.add_css_class("caption")
        content.append(footer)

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        """Keep the window alive while background work or a DNF5 session is active."""
        if self._active_preview is not None:
            self._set_install_status(
                "Installation is still running. Wait for DNF5 to report the outcome "
                "before closing RpmDrop."
            )
            return True
        if self._inspection_active or self._resolving_active or self._preview_dialog is not None:
            self.status.set_text(
                "An operation is still running or awaiting confirmation. "
                "Finish it before closing RpmDrop."
            )
            return True
        return False

    def _clear_details(self) -> None:
        for row in self._rows:
            self.details.remove(row)
        self._rows.clear()
        if self.requirements_row is not None:
            self.requirements_group.remove(self.requirements_row)
            self.requirements_row = None
        if self.provides_row is not None:
            self.requirements_group.remove(self.provides_row)
            self.provides_row = None
        self.details.set_visible(False)
        self.requirements_group.set_visible(False)
        self.description.set_visible(False)
        self.preview_button.set_visible(False)
        self.current_package_path = None
        self.current_fingerprint = ""
        self.current_signature = None

    def _add_row(self, title: str, value: str) -> None:
        row = Adw.ActionRow(title=_markup_safe(title), subtitle=_markup_safe(value))
        row.set_subtitle_selectable(True)
        self.details.add(row)
        self._rows.append(row)

    def _on_history_clicked(self, _button: Gtk.Button) -> None:
        dialog = Adw.AlertDialog.new(
            "RpmDrop History",
            "Only transactions started by RpmDrop are listed here.",
        )
        dialog.set_content_width(600)
        dialog.set_content_height(440)
        dialog.add_response("clear", "Clear History")
        dialog.add_response("close", "Close")
        dialog.set_close_response("close")

        try:
            records = self.history_store.list_recent()
        except (OSError, sqlite3.Error, ValueError) as error:
            records = ()
            message = f"Could not read local history: {error}"
        else:
            message = "No RpmDrop-initiated package operations have been recorded yet."

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_min_content_height(180)
        scroller.set_margin_top(12)
        scroller.set_margin_bottom(12)
        scroller.set_margin_start(12)
        scroller.set_margin_end(12)
        if not records:
            empty = Gtk.Label(label=message)
            empty.set_wrap(True)
            empty.set_xalign(0)
            empty.set_margin_top(12)
            empty.set_margin_bottom(12)
            empty.set_margin_start(12)
            empty.set_margin_end(12)
            scroller.set_child(empty)
        else:
            rows = Gtk.ListBox()
            rows.set_selection_mode(Gtk.SelectionMode.NONE)
            for record in records:
                packages = "\n".join(record.packages) or "No package details recorded"
                timestamp = record.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
                subtitle = f"{timestamp} · {record.status.title()}\n{packages}"
                if record.details:
                    subtitle += f"\n{record.details}"
                row = Adw.ActionRow(
                    title=_markup_safe(f"{len(record.packages)} package(s)"),
                    subtitle=_markup_safe(subtitle),
                )
                row.set_subtitle_selectable(True)
                rows.append(row)
            scroller.set_child(rows)
        dialog.set_extra_child(scroller)

        self._history_dialog = dialog
        dialog.connect("response", self._on_history_response)
        dialog.present(self)

    def _on_history_response(self, dialog: Adw.AlertDialog, response: str) -> None:
        self._history_dialog = None
        if response == "clear":
            try:
                self.history_store.clear()
            except (OSError, sqlite3.Error) as error:
                self.status.set_text(f"Could not clear history: {error}")
            # The dialog dismisses itself after emitting the response; open a
            # fresh one so the cleared list is shown immediately.
            self._on_history_clicked(self.history_button)
            return
        # Any other response ("close") closes the dialog automatically.

    def _on_files_dropped(self, _target, value: Gdk.FileList, _x: float, _y: float) -> bool:
        paths = [
            path
            for path in (file.get_path() for file in value.get_files())
            if path and path.lower().endswith(".rpm")
        ]
        if not paths:
            return False
        self.inspect_paths(paths)
        return True

    def _on_open_clicked(self, _button: Gtk.Button) -> None:
        chooser = Gtk.FileChooserNative.new(
            "Open an RPM package",
            self,
            Gtk.FileChooserAction.OPEN,
            "Open",
            "Cancel",
        )
        rpm_filter = Gtk.FileFilter()
        rpm_filter.set_name("RPM packages")
        rpm_filter.add_pattern("*.rpm")
        rpm_filter.add_pattern("*.RPM")
        chooser.add_filter(rpm_filter)
        chooser.connect("response", self._on_file_selected)
        chooser.show()

    def _on_file_selected(self, chooser: Gtk.FileChooserNative, response: int) -> None:
        if response == Gtk.ResponseType.ACCEPT:
            selected = chooser.get_file()
            if selected is not None and selected.get_path():
                self.inspect_paths([selected.get_path()])
        chooser.destroy()

    def inspect_path(self, path: str) -> None:
        """Queue one path for inspection; retained for desktop file opening."""
        self.inspect_paths([path])

    def inspect_paths(
        self,
        paths: list[str],
        *,
        install_without_review: bool = False,
    ) -> None:
        """Inspect paths sequentially without blocking the GTK main loop."""
        valid_paths = [str(Path(path).expanduser()) for path in paths if path]
        if install_without_review and len(valid_paths) != 1:
            self.status.set_text(
                "Install without review accepts one RPM at a time. "
                "Use Review with RpmDrop for multiple packages."
            )
            return
        self._install_without_review = install_without_review
        if not valid_paths:
            return
        if (
            self._preview_dialog is not None
            or self._install_dialog is not None
            or self._active_preview is not None
            or self._resolving_active
        ):
            # Desktop activation and drag-and-drop must not swap the package
            # out from under a preview or a running transaction.
            self._deferred_paths.extend(valid_paths)
            return
        self._pending_paths.extend(valid_paths)
        if not self._inspection_active:
            self._start_next_inspection()

    def _flush_deferred_paths(self) -> None:
        if not self._deferred_paths:
            return
        paths = list(self._deferred_paths)
        self._deferred_paths.clear()
        self.inspect_paths(paths)

    def _start_next_inspection(self) -> None:
        if not self._pending_paths:
            self._inspection_active = False
            self.spinner.set_visible(False)
            self.open_button.set_sensitive(True)
            return

        path = self._pending_paths.pop(0)
        self._inspection_active = True
        self.open_button.set_sensitive(False)
        self.spinner.set_visible(True)
        self.drop_area.set_visible(False)
        self._clear_details()
        self.package_icon.set_from_icon_name("package-x-generic-symbolic")
        self.heading.set_text("Inspecting package")
        self.status.set_text(Path(path).name)

        thread = threading.Thread(
            target=self._inspect_in_background,
            args=(path,),
            daemon=True,
        )
        thread.start()

    def _inspect_in_background(self, path: str) -> None:
        info: PackageInfo | None = None
        error: str | None = None
        try:
            info = inspect_package(path)
        except PackageInspectionError as inspection_error:
            error = str(inspection_error)
        except (OSError, RuntimeError, ValueError) as unexpected_error:
            error = f"Unexpected inspection error: {unexpected_error}"
        GLib.idle_add(self._inspection_finished, path, info, error)

    def _inspection_finished(
        self,
        path: str,
        info: PackageInfo | None,
        error: str | None,
    ) -> bool:
        if error is not None:
            self._install_without_review = False
            self._clear_details()
            self.heading.set_text("Could not inspect package")
            self.status.set_text(error)
            self.package_icon.set_from_icon_name("dialog-error-symbolic")
        elif info is not None:
            self._display_package(info)
            if self._install_without_review:
                self._on_install_without_review()

        self._inspection_active = False
        if not self._resolving_active:
            self._start_next_inspection()
        return GLib.SOURCE_REMOVE

    def _on_install_without_review(self) -> None:
        """Resolve a Files fast-install request without displaying package details."""
        if (
            self.current_package_path is None
            or self._preview_dialog is not None
            or self._active_preview is not None
            or self._install_dialog is not None
        ):
            return
        path = self.current_package_path
        signature = self.current_signature
        fingerprint = self.current_fingerprint
        self._resolving_active = True
        self.open_button.set_sensitive(False)
        self.status.set_text("Checking dependencies before installation…")
        self.spinner.set_visible(True)
        threading.Thread(
            target=self._resolve_in_background,
            args=(path, signature, fingerprint),
            daemon=True,
        ).start()

    @staticmethod
    def _quick_install_is_safe(preview: TransactionPreview) -> bool:
        """Only bypass detailed review for a warning-free, non-erasing transaction."""
        removal_actions = {"remove", "erase", "obsolete", "obsoleted", "replaced"}
        return (
            bool(preview.items)
            and not preview.warnings
            and all(item.action.lower() not in removal_actions for item in preview.items)
            and preview.signature is not None
            and preview.signature.status not in BLOCKED_SIGNATURE_STATUSES
        )

    def _show_quick_install_confirmation(self, preview: TransactionPreview) -> None:
        """Ask for a concise explicit confirmation while retaining normal safeguards."""
        signature = preview.signature
        if signature is None:
            self._install_without_review = False
            self._show_transaction_preview(preview)
            return
        dialog = Adw.AlertDialog.new(
            "Install with RpmDrop?",
            f"Install {_markup_safe(preview.package_path.name)} and the "
            f"{len(preview.items)} package action(s) resolved by DNF5? "
            "No packages will be removed. DNF5 will revalidate the transaction "
            "before requesting authorization.",
        )
        dialog.set_content_width(460)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("install", "Install")
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        trust = Gtk.Label(label=signature.explanation)
        trust.set_xalign(0)
        trust.set_wrap(True)
        trust.add_css_class(
            "warning" if signature.status in {"unsigned", "unknown-key"} else "dim-label"
        )
        content.append(trust)
        acknowledgement_text = (
            "I understand the package signature warning and still want to install."
            if signature.status in {"unsigned", "unknown-key"}
            else "I confirm that I want to install this package and its dependencies."
        )
        acknowledgement = Gtk.CheckButton(label=acknowledgement_text)
        content.append(acknowledgement)
        dialog.set_response_enabled("install", False)
        acknowledgement.connect(
            "toggled",
            lambda check: dialog.set_response_enabled("install", check.get_active()),
        )
        dialog.set_extra_child(content)
        self._preview_dialog = dialog
        dialog.connect(
            "response",
            self._on_quick_install_response,
            preview,
            acknowledgement,
        )
        dialog.present(self)

    def _on_quick_install_response(
        self,
        _dialog: Adw.AlertDialog,
        response: str,
        preview: TransactionPreview,
        acknowledgement: Gtk.CheckButton,
    ) -> None:
        self._preview_dialog = None
        proceed = response == "install" and acknowledgement.get_active()
        self._install_without_review = False
        if proceed:
            self._start_installation(preview)
            return
        threading.Thread(
            target=self._close_preview_session_in_background,
            args=(preview,),
            daemon=True,
        ).start()
        self._flush_deferred_paths()

    def _on_preview_clicked(self, _button: Gtk.Button) -> None:
        if (
            self.current_package_path is None
            or self._preview_dialog is not None
            or self._active_preview is not None
            or self._install_dialog is not None
        ):
            return
        path = self.current_package_path
        signature = self.current_signature
        fingerprint = self.current_fingerprint
        self._resolving_active = True
        self.preview_button.set_sensitive(False)
        self.open_button.set_sensitive(False)
        self.status.set_text("Resolving dependencies with DNF5…")
        self.spinner.set_visible(True)
        threading.Thread(
            target=self._resolve_in_background,
            args=(path, signature, fingerprint),
            daemon=True,
        ).start()

    def _resolve_in_background(
        self,
        path: Path,
        signature: SignatureInfo | None,
        fingerprint: str,
    ) -> None:
        preview: TransactionPreview | None = None
        error: str | None = None
        try:
            preview = resolve_local_rpm(
                path,
                expected_signature=signature,
                expected_fingerprint=fingerprint,
            )
        except TransactionResolutionError as resolution_error:
            error = str(resolution_error)
        except Exception as unexpected_error:  # noqa: BLE001 - worker must report a result
            error = f"Unexpected DNF5 error: {unexpected_error}"
        GLib.idle_add(self._preview_finished, preview, error)

    def _preview_finished(
        self,
        preview: TransactionPreview | None,
        error: str | None,
    ) -> bool:
        self._resolving_active = False
        self.spinner.set_visible(False)
        self.preview_button.set_sensitive(True)
        self.open_button.set_sensitive(True)
        if error is not None:
            self._install_without_review = False
            _category, title, summary = classify_transaction_error(error)
            self.status.set_text(f"{title}: {summary} ({error})")
            self._flush_deferred_paths()
            return GLib.SOURCE_REMOVE
        if preview is not None:
            self.status.set_text("Transaction preview ready — no changes made.")
            if self._install_without_review and self._quick_install_is_safe(preview):
                self._show_quick_install_confirmation(preview)
            else:
                self._install_without_review = False
                self._show_transaction_preview(preview)
        return GLib.SOURCE_REMOVE

    def _show_transaction_preview(self, preview: TransactionPreview) -> None:
        dialog = Adw.AlertDialog.new(
            "Transaction Preview",
            f"Selected RPM: {_markup_safe(preview.package_path.name)}\n"
            "Review the changes DNF5 resolved. Nothing has been installed.",
        )
        dialog.set_content_width(560)
        dialog.set_content_height(440)
        dialog.add_response("close", "Close")
        dialog.add_response("install", "Install")
        dialog.set_close_response("close")
        dialog.set_default_response("close")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        lines = []
        for item in preview.items:
            nevra = (
                f"{item.name}-{item.epoch}:{item.version}-{item.release}."
                f"{item.architecture}"
            )
            lines.append(f"{item.action:<12} {nevra}  [{item.reason}]")
        if preview.warnings:
            lines.extend(("", "DNF5 warnings:"))
            lines.extend(f"- {warning}" for warning in preview.warnings)
        download_actions = {"install", "upgrade", "downgrade", "reinstall"}
        removal_actions = {"remove", "erase", "obsolete", "obsoleted", "replaced"}
        removals = [
            item for item in preview.items
            if item.action.lower() in removal_actions
        ]

        download_size = sum(
            item.download_size
            for item in preview.items
            if item.action.lower() in download_actions
        )
        disk_delta = sum(
            -item.install_size
            if item.action.lower() in removal_actions
            else item.install_size
            if item.action.lower() in download_actions
            else 0
            for item in preview.items
        )
        lines.extend((
            "",
            f"Packages in transaction: {len(preview.items)}",
            f"Download size (reported): {download_size:,} bytes",
            (
                f"Estimated additional disk space: {disk_delta:,} bytes"
                if disk_delta > 0
                else f"Estimated disk space freed: {abs(disk_delta):,} bytes"
                if disk_delta < 0
                else "No additional installed size reported"
            ),
        ))

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_min_content_height(160)
        text_view = Gtk.TextView()
        text_view.set_editable(False)
        text_view.set_cursor_visible(False)
        text_view.set_monospace(True)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.get_buffer().set_text("\n".join(lines))
        scroller.set_child(text_view)
        content.append(scroller)

        # Use the signature verified together with this preview, never the
        # window's current selection, which may have changed in the meantime.
        signature = preview.signature
        status = signature.status if signature else "unavailable"
        blocked = not preview.items or status in BLOCKED_SIGNATURE_STATUSES
        if not preview.items:
            trust_text = "DNF5 resolved no package changes. There is nothing to install."
        elif signature is None:
            trust_text = "Package verification information is missing. Installation is blocked."
        else:
            trust_text = signature.explanation
        if removals:
            trust_text = (
                f"This transaction will remove {len(removals)} installed package(s). " + trust_text
            )
        trust_label = Gtk.Label(label=trust_text)
        trust_label.set_xalign(0)
        trust_label.set_wrap(True)
        trust_label.add_css_class(
            "warning" if removals or status in {"unsigned", "unknown-key"} else "dim-label"
        )
        content.append(trust_label)

        if not preview.items:
            acknowledgement_text = "No package changes were resolved."
        elif blocked:
            acknowledgement_text = "Installation is blocked until package verification succeeds."
        elif removals and status in {"unsigned", "unknown-key"}:
            acknowledgement_text = (
                "I understand the signature warning and that packages will be removed, "
                "and want to continue."
            )
        elif removals:
            acknowledgement_text = (
                "I reviewed the transaction, understand that packages will be removed, "
                "and want to continue."
            )
        elif status in {"unsigned", "unknown-key"}:
            acknowledgement_text = (
                "I understand the package signature warning and still want to install."
            )
        else:
            acknowledgement_text = "I reviewed this transaction and want to install these packages."
        acknowledgement = Gtk.CheckButton(label=acknowledgement_text)
        acknowledgement.set_sensitive(not blocked)
        content.append(acknowledgement)
        self._preview_ack = acknowledgement
        dialog.set_response_enabled("install", False)
        acknowledgement.connect(
            "toggled",
            lambda check: dialog.set_response_enabled(
                "install", not blocked and check.get_active()
            ),
        )
        dialog.set_extra_child(content)
        self._preview_dialog = dialog
        dialog.connect(
            "response",
            self._on_preview_response,
            preview,
            acknowledgement,
            blocked,
        )
        dialog.present(self)

    def _on_preview_response(
        self,
        dialog: Adw.AlertDialog,
        response: str,
        preview: TransactionPreview,
        acknowledgement: Gtk.CheckButton,
        blocked: bool,
    ) -> None:
        self._preview_dialog = None
        self._preview_ack = None
        proceed = response == "install" and not blocked and acknowledgement.get_active()
        if proceed:
            self._start_installation(preview)
            return
        threading.Thread(
            target=self._close_preview_session_in_background,
            args=(preview,),
            daemon=True,
        ).start()
        self._flush_deferred_paths()

    def _close_preview_session_in_background(self, preview: TransactionPreview) -> None:
        try:
            close_session(preview)
        except Exception:  # noqa: BLE001 - session cleanup is best effort
            return

    def _start_installation(self, preview: TransactionPreview) -> None:
        if self._active_preview is not None or self._install_dialog is not None:
            return
        self._active_preview = preview
        self._cancel_confirmed = False
        self._transaction_state = {}
        dialog = Adw.AlertDialog.new(
            "Installing packages",
            "Requesting authorization and preparing installation…",
        )
        dialog.set_content_width(460)
        dialog.set_content_height(180)
        # Keep the dialog open after Cancel is pressed so the status can show
        # "Requesting cancellation…"; force_close() dismisses it when finished.
        dialog.set_can_close(False)
        dialog.add_response("cancel", "Cancel")
        dialog.set_close_response("cancel")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(20)
        content.set_margin_bottom(20)
        content.set_margin_start(20)
        content.set_margin_end(20)

        self._install_spinner = Adw.Spinner()
        self._install_spinner.set_halign(Gtk.Align.CENTER)
        content.append(self._install_spinner)
        self._install_status = Gtk.Label(label="Requesting authorization and preparing installation…")
        self._install_status.set_wrap(True)
        self._install_status.set_xalign(0)
        content.append(self._install_status)
        self._install_progress = Gtk.ProgressBar()
        self._install_progress.set_show_text(True)
        content.append(self._install_progress)
        dialog.set_extra_child(content)
        dialog.connect("response", self._on_install_cancel)
        self._install_dialog = dialog
        self.open_button.set_sensitive(False)
        self.preview_button.set_sensitive(False)
        dialog.present(self)

        threading.Thread(
            target=self._install_in_background,
            args=(preview,),
            daemon=True,
        ).start()

    def _install_in_background(self, preview: TransactionPreview) -> None:
        error: str | None = None
        state = self._transaction_state
        try:
            execute_transaction(
                preview,
                progress_callback=lambda message, fraction: GLib.idle_add(
                    self._set_install_status, message, fraction
                ),
                state=state,
            )
        except (TransactionExecutionError, TransactionResolutionError) as execution_error:
            error = str(execution_error)
        except Exception as unexpected_error:  # noqa: BLE001 - worker must report a result
            error = f"Unexpected installation error: {unexpected_error}"
        finally:
            # Never let session cleanup suppress the result callback.
            try:
                close_session(preview)
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                pass
        GLib.idle_add(self._installation_finished, error, state)

    def _set_install_status(self, message: str, fraction: float | None = None) -> bool:
        if self._install_status is not None:
            self._install_status.set_text(message)
        if self._install_progress is not None and fraction is not None:
            self._install_progress.set_fraction(fraction)
            self._install_progress.set_text(f"{fraction:.0%}")
        return GLib.SOURCE_REMOVE

    def _enable_install_cancel(self) -> bool:
        if self._install_dialog is not None:
            self._install_dialog.set_response_enabled("cancel", True)
        return GLib.SOURCE_REMOVE

    def _on_install_cancel(self, _dialog: Adw.AlertDialog, response: str) -> None:
        if response != "cancel" or self._active_preview is None:
            return
        if self._install_dialog is not None:
            self._install_dialog.set_response_enabled("cancel", False)
        self._set_install_status("Requesting cancellation. DNF5 can cancel during download; the RPM transaction itself may not be cancellable.")
        threading.Thread(
            target=self._cancel_install_in_background,
            args=(self._active_preview,),
            daemon=True,
        ).start()

    def _cancel_install_in_background(self, preview: TransactionPreview) -> None:
        try:
            success, message = cancel_transaction(preview)
            status = (
                "Cancellation requested. Waiting for DNF5 to finish…"
                if success else f"DNF5 could not cancel: {message}"
            )
            if success:
                self._cancel_confirmed = True
        except Exception as error:  # noqa: BLE001 - cancel must always update the UI
            status = str(error)
        GLib.idle_add(self._set_install_status, status)
        if "could not cancel" in status.lower():
            GLib.idle_add(self._enable_install_cancel)

    def _installation_finished(
        self,
        error: str | None,
        state: dict[str, bool] | None = None,
    ) -> bool:
        state = state or {}
        rpm_started = bool(state.get("rpm_transaction_started"))
        outcome_unknown = bool(state.get("outcome_unknown"))
        preview = self._active_preview
        history_error = None
        failure_category, _failure_title, _failure_summary = (
            classify_transaction_error(error) if error else ("", "", "")
        )
        # A cancel request is only a known outcome when DNF5 had not started
        # the RPM transaction yet. Otherwise report the real transaction result.
        cancelled = self._cancel_confirmed and error is not None and not rpm_started
        if preview is not None:
            packages = tuple(
                f"{item.action} {item.name}-{item.version}-{item.release}.{item.architecture}"
                for item in preview.items
            )
            operation_status = (
                "success" if error is None
                else "cancelled" if cancelled
                else "unknown" if outcome_unknown
                else "authorization-denied" if failure_category == "authorization"
                else "failed"
            )
            try:
                self.history_store.record(operation_status, packages, error or "")
            except (OSError, sqlite3.Error, ValueError) as save_error:
                history_error = str(save_error)

        install_dialog = self._install_dialog
        if self._install_progress is not None:
            self._install_progress.set_fraction(0.0)
            self._install_progress.set_text("")
        if self._install_spinner is not None:
            self._install_spinner.set_visible(False)
        self._install_dialog = None
        self._install_status = None
        self._install_spinner = None
        self._install_progress = None
        # Clear these first: force_close() re-emits the close response
        # synchronously, and the cancel handler must become a no-op.
        self._active_preview = None
        if install_dialog is not None:
            install_dialog.force_close()
        self.open_button.set_sensitive(True)
        self.preview_button.set_sensitive(True)
        if error is None:
            self.status.set_text("Installation completed successfully.")
        elif cancelled:
            self.status.set_text("Cancellation requested.")
        else:
            self.status.set_text("Installation did not complete.")
        title, message, is_error = install_result_presentation(
            error,
            cancelled=cancelled,
            cancel_after_rpm_started=self._cancel_confirmed and rpm_started,
            history_error=history_error,
        )
        self._show_install_result(title, message, is_error)
        self._cancel_confirmed = False
        self._transaction_state = {}
        self._flush_deferred_paths()
        return GLib.SOURCE_REMOVE

    def _show_install_result(self, title: str, message: str, is_error: bool) -> None:
        dialog = Adw.AlertDialog.new(title, None)
        dialog.set_content_width(560)
        dialog.set_content_height(360)
        dialog.add_response("close", "Close")
        dialog.set_close_response("close")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(20)
        content.set_margin_bottom(20)
        content.set_margin_start(20)
        content.set_margin_end(20)
        icon = Gtk.Image.new_from_icon_name(
            "dialog-error-symbolic" if is_error else "emblem-ok-symbolic"
        )
        icon.set_pixel_size(40)
        content.append(icon)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_min_content_height(120)
        label = Gtk.Label(label=message)
        label.set_wrap(True)
        label.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        label.set_xalign(0)
        label.set_selectable(True)
        scroller.set_child(label)
        content.append(scroller)
        dialog.set_extra_child(content)
        self._result_dialog = dialog
        dialog.connect("response", self._on_result_response)
        dialog.present(self)

    def _on_result_response(self, _dialog: Adw.AlertDialog, _response: str) -> None:
        self._result_dialog = None

    def _display_package(self, info: PackageInfo) -> None:
        self._clear_details()
        self.package_icon.set_from_icon_name("package-x-generic-symbolic")
        self.heading.set_text(info.name)
        self.status.set_text(f"{info.version}-{info.release} · {info.architecture}")
        for title, value in (
            ("Version", f"{info.version}-{info.release}"),
            ("Architecture", info.architecture),
            ("Vendor", info.vendor),
            ("Packager", info.packager),
            ("License", info.license),
            ("File", str(info.path)),
        ):
            self._add_row(title, value)

        self._add_row("Signature verification", info.signature.summary)
        self._add_row("Verification details", info.signature.explanation)

        requirement_text = (
            f"Could not read requirements: {info.requirements_error}"
            if info.requirements_error
            else "\n".join(info.requirements) if info.requirements else "No requirements listed"
        )
        self.requirements_row = Adw.ExpanderRow(
            title=f"Requires ({len(info.requirements)})"
        )
        requirements_details = Adw.ActionRow(
            title="Declared requirements",
            subtitle=_markup_safe(requirement_text),
        )
        requirements_details.set_subtitle_selectable(True)
        self.requirements_row.add_row(requirements_details)
        self.requirements_group.add(self.requirements_row)

        provides_text = (
            f"Could not read capabilities: {info.provides_error}"
            if info.provides_error
            else "\n".join(info.provides) if info.provides else "No capabilities listed"
        )
        self.provides_row = Adw.ExpanderRow(
            title=f"Provides ({len(info.provides)})"
        )
        provides_details = Adw.ActionRow(
            title="Declared capabilities",
            subtitle=_markup_safe(provides_text),
        )
        provides_details.set_subtitle_selectable(True)
        self.provides_row.add_row(provides_details)
        self.requirements_group.add(self.provides_row)
        self.details.set_visible(True)
        self.requirements_group.set_visible(True)
        self.description.set_text(f"{info.summary}\n\n{info.description}")
        self.description.set_visible(True)
        self.drop_area.set_visible(False)
        self.current_package_path = info.path
        self.current_fingerprint = info.fingerprint
        self.current_signature = info.signature
        self.preview_button.set_visible(True)


class RpmDropApplication(Adw.Application):
    def __init__(self, install_mode: bool = False):
        self.install_mode = install_mode
        application_id = "io.github.sakibshahariar.RpmDrop"
        if install_mode:
            # Keep the one-shot Files action separate from an already-running
            # review window so its launch mode cannot leak into normal opens.
            application_id += ".Install"
        super().__init__(
            application_id=application_id,
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )
        self.window: RpmDropWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = RpmDropWindow(application=self, install_mode=self.install_mode)
        self.window.present()

    def do_open(self, files: list[Gio.File], _n_files: int, _hint: str) -> None:
        self.do_activate()
        if self.window:
            paths = [file.get_path() for file in files if file.get_path()]
            self.window.inspect_paths(paths, install_without_review=self.install_mode)


def main() -> int:
    if os.geteuid() == 0:
        print("RpmDrop must be run as an unprivileged user; DNF5 handles authorization.", file=sys.stderr)
        return 1
    try:
        from dbus.mainloop.glib import DBusGMainLoop

        DBusGMainLoop(set_as_default=True)
    except ImportError as error:
        print(
            f"Warning: D-Bus main loop integration unavailable ({error}). "
            "DNF5 progress signals and transaction completion may not be reported.",
            file=sys.stderr,
        )
    arguments = list(sys.argv[1:])
    install_mode = "--install" in arguments
    if install_mode:
        arguments.remove("--install")
    Adw.init()
    return RpmDropApplication(install_mode=install_mode).run([sys.argv[0], *arguments])
