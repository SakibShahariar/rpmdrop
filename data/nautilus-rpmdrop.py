"""Nautilus context-menu integration for RpmDrop.

The Install action starts a small one-shot installer rather than the full
package-details application. Review continues to open the full application.
The extension only passes local file handles; all verification and DNF5 work
runs unprivileged in the dedicated installer process.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Gio, GObject, Nautilus


class RpmDropMenuProvider(GObject.GObject, Nautilus.MenuProvider):
    """Expose focused install and full-review actions for local RPM files."""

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

        items = []
        if len(rpm_files) == 1:
            install_item = Nautilus.MenuItem(
                name="RpmDrop::install",
                label="Install with RpmDrop",
                tip="Install this RPM through a compact confirmation flow",
            )
            install_item.connect("activate", self._on_install_activate, rpm_files)
            items.append(install_item)

        review_item = Nautilus.MenuItem(
            name="RpmDrop::review",
            label="Review with RpmDrop",
            tip="Inspect RPM details and review the complete DNF5 transaction",
        )
        review_item.connect("activate", self._on_activate, rpm_files)
        items.append(review_item)
        return items

    @staticmethod
    def _on_install_activate(_menu_item, rpm_files):
        """Launch the dedicated one-shot installer for one selected RPM."""
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop-install",
            "RpmDrop Install",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch(rpm_files, None)

    @staticmethod
    def _on_activate(_menu_item, rpm_files):
        """Open selected local RPM files in the full review application."""
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop",
            "RpmDrop",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch(rpm_files, None)
