"""Nautilus context-menu integration for RpmDrop.

Both Files actions open the unprivileged application. The streamlined action
skips the detailed transaction screen only for warning-free transactions
without removals; verification, confirmation, authorization, and revalidation
remain in the main application.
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

        items = []
        if len(rpm_files) == 1:
            install_item = Nautilus.MenuItem(
                name="RpmDrop::install",
                label="Install with RpmDrop",
                tip=(
                    "Resolve dependencies and install with a concise confirmation; "
                    "transactions that remove packages require full review"
                ),
            )
            install_item.connect("activate", self._on_install_activate, rpm_files)
            items.append(install_item)

        review_item = Nautilus.MenuItem(
            name="RpmDrop::review",
            label="Review with RpmDrop",
            tip="Inspect RPM packages and review the complete DNF5 transaction",
        )
        review_item.connect("activate", self._on_activate, rpm_files)
        items.append(review_item)
        return items

    @staticmethod
    def _on_install_activate(_menu_item, rpm_files):
        """Request the app's guarded fast-install workflow for one local RPM."""
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop --install",
            "RpmDrop Install",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch(rpm_files, None)

    @staticmethod
    def _on_activate(_menu_item, rpm_files):
        """Open local files in the full review workflow."""
        app_info = Gio.AppInfo.create_from_commandline(
            "rpmdrop",
            "RpmDrop",
            Gio.AppInfoCreateFlags.NONE,
        )
        app_info.launch(rpm_files, None)
