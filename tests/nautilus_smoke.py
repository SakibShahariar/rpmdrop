"""Smoke-test the installed Nautilus menu provider without launching Nautilus."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import gi

gi.require_version("Nautilus", "4.1")
from gi.repository import Gio

from rpmdrop.package import PackageInspectionError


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
    extension_path = Path(
        "/usr/share/nautilus-python/extensions/nautilus-rpmdrop.py"
    )
    spec = importlib.util.spec_from_file_location("nautilus_rpmdrop", extension_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Could not load Nautilus extension: {extension_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    provider = module.RpmDropMenuProvider()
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
    if labels != ["Inspect with RpmDrop"]:
        raise SystemExit(
            "Multi-selection must not expose independent RPM install transactions: "
            f"{labels}"
        )

    single_selection = provider.get_file_items([selected[0]])
    single_labels = [item.get_property("label") for item in single_selection]
    if single_labels != ["Inspect with RpmDrop", "Install RPM…"]:
        raise SystemExit(f"Single-selection menu items are incorrect: {single_labels}")

    app_info = MagicMock()
    fake_gio = SimpleNamespace(
        AppInfo=SimpleNamespace(
            create_from_commandline=MagicMock(return_value=app_info),
        ),
        AppInfoCreateFlags=Gio.AppInfoCreateFlags,
    )
    original_gio = module.Gio
    module.Gio = fake_gio
    try:
        locations = [Gio.File.new_for_path(path) for path in selected_paths]
        module.RpmDropMenuProvider._on_activate(menu_items[0], locations)
    finally:
        module.Gio = original_gio

    fake_gio.AppInfo.create_from_commandline.assert_called_once_with(
        "rpmdrop",
        "RpmDrop",
        Gio.AppInfoCreateFlags.NONE,
    )
    app_info.launch.assert_called_once_with(locations, None)

    # An unreadable RPM must be surfaced on the Files main thread instead of
    # disappearing when the signature check fails.
    corrupt_dialog = MagicMock()
    with (
        patch.object(
            module,
            "_trusted_info",
            side_effect=PackageInspectionError("corrupt RPM fixture"),
        ),
        patch.object(module, "_message", return_value=corrupt_dialog) as message,
        patch.object(module, "_present") as present,
    ):
        module.RpmDropMenuProvider._on_install(None, ["/tmp/corrupt.rpm"])
    message.assert_called_once_with("Cannot install RPM", "corrupt RPM fixture")
    present.assert_called_once_with(corrupt_dialog)

    # A trusted package reaches the direct-install confirmation without any
    # DNF5 preview resolution.
    trusted_signature = SimpleNamespace(
        status="trusted",
        summary="Signature verified with a trusted key",
    )
    with (
        patch.object(
            module,
            "_trusted_info",
            return_value=(trusted_signature, "abc123"),
        ),
        patch.object(module.RpmDropMenuProvider, "_show_confirmation") as confirm,
    ):
        module.RpmDropMenuProvider._on_install(None, ["/tmp/example.rpm"])
    confirm.assert_called_once_with("/tmp/example.rpm", trusted_signature)
    assert module._install_lock.locked()
    module._install_lock.release()

    # A locked/broken history database must not prevent the result path.
    history = MagicMock()
    history.record.side_effect = sqlite3.OperationalError("database is locked")
    module.RpmDropMenuProvider._record_history(
        history, "success", "example.rpm", "smoke test"
    )

    # A successful CLI finish records history and always releases the guard.
    fake_history = MagicMock()
    result_dialog = MagicMock()
    with (
        patch.object(module, "HistoryStore", return_value=fake_history),
        patch.object(module, "_message", return_value=result_dialog) as message,
        patch.object(module, "_present") as present,
    ):
        module.RpmDropMenuProvider._finish_install("/tmp/example.rpm", True, "ok")
    fake_history.record.assert_called_once()
    message.assert_called_once()
    present.assert_called_once_with(result_dialog)
    assert not module._install_lock.locked()

    # A second Files action cannot overwrite the active operation's progress
    # dialog or result state.
    assert module._install_lock.acquire(blocking=False)
    try:
        with (
            patch.object(module, "_message", return_value=MagicMock()),
            patch.object(module, "_present") as present,
        ):
            module.RpmDropMenuProvider._on_install(None, ["/tmp/second.rpm"])
            present.assert_called_once()
    finally:
        module._install_lock.release()


if __name__ == "__main__":
    main()
