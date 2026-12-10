"""Smoke-test the on-demand Nautilus menu provider and embedded page."""

from __future__ import annotations

import builtins
import faulthandler
import importlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import gi

gi.require_version("Nautilus", "4.1")
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk, Nautilus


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
    Gtk.init()
    extension_path = Path("/usr/share/nautilus-python/extensions/nautilus-rpmdrop.py")
    spec = importlib.util.spec_from_file_location("nautilus_rpmdrop", extension_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Could not load Nautilus extension: {extension_path}")
    module = importlib.util.module_from_spec(spec)
    original_import = builtins.__import__

    def import_without_rpm(name, *args, **kwargs):
        if name == "rpm":
            raise ImportError("python3-rpm is intentionally unavailable in this test")
        return original_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=import_without_rpm):
        spec.loader.exec_module(module)

    provider_classes = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and value is not Nautilus.MenuProvider
        and issubclass(value, Nautilus.MenuProvider)
    ]
    if len(provider_classes) != 1:
        raise SystemExit(
            f"Nautilus must discover exactly one menu provider, found {len(provider_classes)}."
        )

    provider = module.RpmDropMenuProvider()
    selected_paths = ["/tmp/first package.rpm", "/tmp/বাংলা-package.RPM"]
    selected = [
        FakeFileInfo(selected_paths[0]),
        FakeFileInfo(selected_paths[1]),
        FakeFileInfo("/remote/ignored.rpm", scheme="sftp"),
        FakeFileInfo("/tmp/directory.rpm", directory=True),
        FakeFileInfo("/tmp/not-a-package.txt"),
    ]

    menu_items = provider.get_file_items(selected)
    labels = [item.get_property("label") for item in menu_items]
    if labels != ["Install with RpmDrop"]:
        raise SystemExit(f"Multi-selection menu items are incorrect: {labels}")

    single_selection = provider.get_file_items([selected[0]])
    single_labels = [item.get_property("label") for item in single_selection]
    if single_labels != ["Quick Install", "Install with RpmDrop"]:
        raise SystemExit(f"Single-selection menu items are incorrect: {single_labels}")

    if provider.get_file_items([selected[2], selected[3], selected[4]]):
        raise SystemExit("Remote files, directories, and non-RPM files must be ignored.")

    extension_main = importlib.import_module("rpmdrop_nautilus.main")
    launch = MagicMock()
    with patch.object(extension_main.RpmDropExtension, "_launch", launch):
        provider._on_quick_install(single_selection[0], [Gio.File.new_for_path(selected_paths[0])])
    commands = [call.args[0] for call in launch.call_args_list]
    if commands != ["rpmdrop-install --yes"]:
        raise SystemExit(f"Unexpected Nautilus launch commands: {commands}")

    page_type = importlib.import_module("rpmdrop_nautilus.view").RpmDropPage
    page = page_type(lambda _page: None)
    page.set_files([Gio.File.new_for_path(selected_paths[0])])
    if page.file_list.get_first_child() is None:
        raise SystemExit("The on-demand installation page did not display its selected RPM.")
    app_info = MagicMock()
    create_app = MagicMock(return_value=app_info)
    view_module = importlib.import_module("rpmdrop_nautilus.view")
    original_gio = view_module.Gio
    page_module_gio = SimpleNamespace(
        AppInfo=SimpleNamespace(create_from_commandline=create_app),
        AppInfoCreateFlags=Gio.AppInfoCreateFlags,
        File=Gio.File,
    )
    view_module.Gio = page_module_gio
    try:
        page._on_install_clicked()
        if create_app.call_args.args[0] != "rpmdrop-install":
            raise SystemExit("Single-package page Install must use the compact installer.")
        if app_info.launch.call_args.args[0][0].get_path() != selected_paths[0]:
            raise SystemExit("The embedded page did not pass its selected RPM to the installer.")
        page.set_files([
            Gio.File.new_for_path(selected_paths[0]),
            Gio.File.new_for_path(selected_paths[1]),
        ])
        page._on_install_clicked()
        if create_app.call_args.args[0] != "rpmdrop":
            raise SystemExit("Multi-package page Install must use the full review application.")
    finally:
        view_module.Gio = original_gio
    page.close()

    if hasattr(module.RpmDropMenuProvider, "_on_activate"):
        raise SystemExit("The obsolete callback alias should not remain after the menu redesign.")


if __name__ == "__main__":
    main()
