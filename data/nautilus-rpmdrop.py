"""Nautilus context-menu integration for RpmDrop.

The Files action always opens the unprivileged RpmDrop application. Package
inspection, signature verification, DNF5 transaction preview, confirmation,
and installation therefore use the same reviewed workflow as the main app.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Gio, GObject, Nautilus


class RpmDropMenuProvider(GObject.GObject, Nautilus.MenuProvider):
    """Open selected local RPM files in RpmDrop for review and installation."""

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

        item = Nautilus.MenuItem(
            name="RpmDrop::review",
            label="Review with RpmDrop",
            tip="Inspect RPM packages and review the DNF5 transaction before installation",
        )
        item.connect("activate", self._on_activate, rpm_files)
        return [item]

    @staticmethod
    def _on_activate(_menu_item, rpm_files):
        """Pass local files to the app; never install from the Files extension."""
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop",
            "RpmDrop",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch(rpm_files, None)
