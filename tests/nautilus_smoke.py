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

    # DNF5 resolution failures must also reach the confirmation dialog's
    # "Not available for installation" list.
    scheduled = []

    def capture_idle(callback, *args):
        scheduled.append((callback, args))
        return 1

    trusted_signature = SimpleNamespace(
        status="trusted",
        summary="Signature verified with a trusted key",
    )
    with (
        patch.object(
            module.dnf5_glib,
            "resolve_local_rpm",
            side_effect=RuntimeError("corrupt RPM fixture"),
        ),
        patch.object(module.GLib, "idle_add", side_effect=capture_idle),
    ):
        module.RpmDropMenuProvider._prepare_worker(
            ["/tmp/corrupt.rpm"], trusted_signature, "abc123"
        )

    assert len(scheduled) == 1
    callback, args = scheduled[0]
    assert callback == module.RpmDropMenuProvider._show_confirmation
    assert args[0] == []
    assert "corrupt RPM fixture" in args[1][0]

    # A locked/broken history database must not prevent the result path or
    # leak the DNF5 session after an install attempt.
    history = MagicMock()
    history.record.side_effect = sqlite3.OperationalError("database is locked")
    preview = SimpleNamespace(package_path=Path("/tmp/example.rpm"))
    module.RpmDropMenuProvider._record_history(
        history, "success", preview, "smoke test"
    )

    # The warning summary must explicitly call out removals, not bury them in
    # the ordinary transaction action list.
    removal = SimpleNamespace(
        action="Remove",
        name="old-library",
        version="1.0",
        release="2.fc44",
        architecture="x86_64",
        reason="Dependency",
    )
    preview = SimpleNamespace(
        package_path=Path("/tmp/example.rpm"),
        items=(removal,),
        warnings=(),
    )
    info = SimpleNamespace(
        signature=SimpleNamespace(summary="Trusted signature")
    )
    summary = module.RpmDropMenuProvider._summary([(preview, info)], [])
    assert "IMPORTANT: this transaction removes 1 installed package(s)" in summary
    assert "old-library-1.0-2.fc44.x86_64" in summary

    # A second Files action cannot overwrite the active operation's progress
    # dialog or result state.
    assert module._install_lock.acquire(blocking=False)
    try:
        with (
            patch.object(module, "_message", return_value=MagicMock()),
            patch.object(module, "_present") as present,
            patch("threading.Thread") as thread,
        ):
            module.RpmDropMenuProvider._on_install(None, ["/tmp/second.rpm"])
            thread.assert_not_called()
            present.assert_called_once()
    finally:
        module._install_lock.release()


if __name__ == "__main__":
    main()
