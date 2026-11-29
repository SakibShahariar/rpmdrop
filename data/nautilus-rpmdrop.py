"""Nautilus context-menu integration for RpmDrop.

Two actions are offered for local RPM files:

* "Inspect with RpmDrop" opens the normal RpmDrop review UI (the default).
* "Install RPM…" shows a small confirmation dialog inside Files, then installs
  trusted packages through the DNF5 daemon without opening the application.
  Untrusted packages never reach the install button.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Gio, GLib, GObject, Gtk, Nautilus

try:
    from rpmdrop.dnf5 import (
        TransactionExecutionError,
        TransactionResolutionError,
        close_session,
        execute_transaction,
        resolve_local_rpm,
    )
    from rpmdrop.history import HistoryStore
    from rpmdrop.package import inspect_package
except ImportError:  # pragma: no cover - depends on the runtime installation
    INSTALL_AVAILABLE = False
else:
    INSTALL_AVAILABLE = True

try:
    from dbus.mainloop.glib import DBusGMainLoop

    DBusGMainLoop(set_as_default=True)
except ImportError:
    pass

_dialogs: list[Gtk.AlertDialog] = []


def _present(dialog: Gtk.AlertDialog) -> None:
    _dialogs.append(dialog)
    dialog.connect("response", lambda *_args: _dialogs.remove(dialog) if dialog in _dialogs else None)
    dialog.present(None)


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
        if INSTALL_AVAILABLE:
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
        threading.Thread(
            target=RpmDropMenuProvider._prepare_worker,
            args=(list(paths),),
            daemon=True,
        ).start()

    @staticmethod
    def _prepare_worker(paths: list[str]) -> None:
        """Resolve previews off the Files main loop, then ask for confirmation."""
        prepared: list[tuple[Any, Any]] = []
        errors: list[str] = []
        for path in paths:
            preview = None
            try:
                info = inspect_package(path)
                if info.signature.status != "trusted":
                    raise TransactionExecutionError(
                        f"Signature is {info.signature.status}; only trusted packages "
                        "can be installed from Files. Open the package in RpmDrop to review it."
                    )
                preview = resolve_local_rpm(
                    Path(path),
                    expected_signature=info.signature,
                    expected_fingerprint=info.fingerprint,
                )
                prepared.append((preview, info))
            except (TransactionExecutionError, TransactionResolutionError, OSError) as error:
                errors.append(f"{Path(path).name}: {error}")
                if preview is not None:
                    RpmDropMenuProvider._close_session(preview)
        GLib.idle_add(RpmDropMenuProvider._show_confirmation, prepared, errors)

    @staticmethod
    def _close_session(preview: Any) -> None:
        try:
            close_session(preview)
        except TransactionExecutionError:
            pass

    @staticmethod
    def _summary(prepared: list[tuple[Any, Any]], errors: list[str]) -> str:
        lines: list[str] = []
        for preview, info in prepared:
            lines.append(f"Selected RPM: {preview.package_path.name}")
            lines.append(f"Signature: {info.signature.summary}")
            for item in preview.items:
                lines.append(
                    f"  {item.action} {item.name}-{item.version}-{item.release}."
                    f"{item.architecture} [{item.reason}]"
                )
            if preview.warnings:
                lines.extend(f"  Warning: {warning}" for warning in preview.warnings)
            lines.append("")
        if errors:
            lines.append("Not available for installation:")
            lines.extend(f"  {error}" for error in errors)
        return "\n".join(lines).strip()

    @staticmethod
    def _show_confirmation(prepared: list[tuple[Any, Any]], errors: list[str]) -> bool:
        dialog = Gtk.AlertDialog()
        dialog.set_message("Install RPM packages?")
        dialog.set_detail(
            "DNF5 resolved the following transaction. Nothing has been installed.\n\n"
            + RpmDropMenuProvider._summary(prepared, errors)
        )
        dialog.add_response("cancel", "Cancel")
        if prepared and not errors:
            dialog.add_response("install", "Install")
            dialog.set_default_response("cancel")
            dialog.set_response_enabled("install", False)
            acknowledgement = Gtk.CheckButton(
                label="I reviewed these changes and want to install the packages."
            )
            dialog.set_extra_child(acknowledgement)
            acknowledgement.connect(
                "toggled",
                lambda check: dialog.set_response_enabled("install", check.get_active()),
            )
        else:
            dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", RpmDropMenuProvider._on_confirm_response, prepared)
        _present(dialog)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _on_confirm_response(
        _dialog: Gtk.AlertDialog,
        response: str,
        prepared: list[tuple[Any, Any]],
    ) -> None:
        threading.Thread(
            target=RpmDropMenuProvider._execute_worker,
            args=(prepared if response == "install" else [],),
            daemon=True,
        ).start()

    @staticmethod
    def _execute_worker(prepared: list[tuple[Any, Any]]) -> None:
        history = HistoryStore()
        errors: list[str] = []
        installed: list[str] = []
        for preview, _info in prepared:
            try:
                execute_transaction(preview, state={})
                installed.append(preview.package_path.name)
                history.record(
                    "success",
                    (preview.package_path.name,),
                    "Installed from Files with confirmation",
                )
            except (TransactionExecutionError, OSError) as error:
                errors.append(f"{preview.package_path.name}: {error}")
                history.record("failed", (preview.package_path.name,), str(error))
            finally:
                RpmDropMenuProvider._close_session(preview)
        GLib.idle_add(RpmDropMenuProvider._show_result, installed, errors)

    @staticmethod
    def _show_result(installed: list[str], errors: list[str]) -> bool:
        dialog = Gtk.AlertDialog()
        if errors:
            dialog.set_message("Installation did not complete")
            detail = "\n\n".join(errors)
            if installed:
                detail += f"\n\nInstalled: {', '.join(installed)}"
        else:
            dialog.set_message("Installation completed")
            detail = f"Installed: {', '.join(installed)}" if installed else "No packages were installed."
        dialog.set_detail(detail)
        dialog.add_response("close", "Close")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        _present(dialog)
        return GLib.SOURCE_REMOVE
