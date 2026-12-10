"""Smoke-test the installed Nautilus menu provider without launching Nautilus."""

from __future__ import annotations

import builtins
import faulthandler
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import gi

gi.require_version("Nautilus", "4.1")
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk


class FakeFileInfo:
    def __init__(self, path: str, scheme: str = "file", directory: bool = False):
        self.path = path
        self.scheme = scheme
        self.directory = directory

    def get_uri_scheme(self):
        return self.scheme

    def is_directory(self):
        return self.directory

    def get_name(self):
        return Path(self.path).name

    def get_location(self):
        return Gio.File.new_for_path(self.path)


def main() -> None:
    faulthandler.enable()
    extension_path = Path(
        "/usr/share/nautilus-python/extensions/nautilus-rpmdrop.py"
    )
    spec = importlib.util.spec_from_file_location("nautilus_rpmdrop", extension_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Could not load Nautilus extension: {extension_path}")
    module = importlib.util.module_from_spec(spec)
    original_import = builtins.__import__

    def import_without_rpm(name, *args, **kwargs):
        if name == "rpm":
            raise ImportError("python3-rpm is intentionally unavailable in this test")
        return original_import(name, *args, **kwargs)

    # The optional Files extension must work without RPM's Python bindings.
    with patch("builtins.__import__", side_effect=import_without_rpm):
        spec.loader.exec_module(module)

    print("Nautilus smoke: initializing GTK", flush=True)
    Gtk.init()
    print("Nautilus smoke: GTK initialized", flush=True)
    provider = module.RpmDropMenuProvider()
    if not hasattr(module.RpmDropMenuProvider, "_on_activate"):
        raise SystemExit("The existing Review callback compatibility alias is missing.")
    page_type = importlib.import_module("rpmdrop_nautilus.view").RpmDropPage
    print("Nautilus smoke: constructing embedded page", flush=True)
    page = page_type(None)
    print("Nautilus smoke: embedded page constructed", flush=True)
    if page.get_first_child() is None:
        raise SystemExit("The embedded Nautilus page has no content.")
    page.close()
    selected_paths = [
        "/tmp/first package.rpm",
        "/tmp/বাংলা-package.RPM",
    ]
    selected = [
        FakeFileInfo(selected_paths[0]),
        FakeFileInfo(selected_paths[1]),
        FakeFileInfo("/remote/ignored.rpm", scheme="sftp"),
        FakeFileInfo("/tmp/directory.rpm", directory=True),
        FakeFileInfo("/tmp/not-a-package.txt"),
    ]

    menu_items = provider.get_file_items(selected)
    labels = [item.get_property("label") for item in menu_items]
    if labels != ["Review with RpmDrop"]:
        raise SystemExit(f"Multi-selection menu items are incorrect: {labels}")

    single_selection = provider.get_file_items([selected[0]])
    single_labels = [item.get_property("label") for item in single_selection]
    if single_labels != ["Install with RpmDrop", "Review with RpmDrop"]:
        raise SystemExit(f"Single-selection menu items are incorrect: {single_labels}")

    if provider.get_file_items([selected[2], selected[3], selected[4]]):
        raise SystemExit("Remote files, directories, and non-RPM files must be ignored.")

    app_info = MagicMock()
    fake_gio = SimpleNamespace(
        AppInfo=SimpleNamespace(
            create_from_commandline=MagicMock(return_value=app_info),
        ),
        AppInfoCreateFlags=Gio.AppInfoCreateFlags,
    )
    extension_main = importlib.import_module("rpmdrop_nautilus.main")
    original_gio = extension_main.Gio
    extension_main.Gio = fake_gio
    try:
        locations = [Gio.File.new_for_path(selected_paths[0])]
        module.RpmDropMenuProvider._on_install_activate(single_selection[0], locations)
        module.RpmDropMenuProvider._on_activate(single_selection[1], locations)
    finally:
        extension_main.Gio = original_gio

    calls = fake_gio.AppInfo.create_from_commandline.call_args_list
    if [call.args[0] for call in calls] != ["rpmdrop-install", "rpmdrop"]:
        raise SystemExit(f"Unexpected RpmDrop launch commands: {calls}")
    if app_info.launch.call_count != 2:
        raise SystemExit("Both Nautilus actions must launch their dedicated commands.")
    for call in app_info.launch.call_args_list:
        if call.args != (locations, None):
            raise SystemExit(f"Unexpected launch arguments: {call.args}")


if __name__ == "__main__":
    main()
