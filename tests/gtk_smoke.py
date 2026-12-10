"""Headless GTK smoke test for package details and transaction confirmation."""

import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk

from rpmdrop.application import RpmDropApplication, RpmDropWindow, _markup_safe
from rpmdrop.application import main as application_main
from rpmdrop.dnf5 import TransactionItem, TransactionPreview
from rpmdrop.package import PackageInfo, SignatureInfo
from rpmdrop.quick_install import QuickInstallApplication, QuickInstallWindow


def pump_until(predicate, timeout: float = 5.0) -> bool:
    """Run the main loop until predicate() holds or timeout expires.

    Adw.Dialog closes with an animation, so the widget is detached from its
    root asynchronously; a single non-blocking iteration is not enough.
    """
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)
    return True


def main() -> None:
    print("gtk-smoke: starting", flush=True)
    Adw.init()
    with (
        patch("rpmdrop.application.os.geteuid", return_value=0),
        patch.object(RpmDropApplication, "run") as application_run,
    ):
        assert application_main() == 1
        application_run.assert_not_called()

    application = RpmDropApplication()
    application.register(None)
    window = RpmDropWindow(application=application)
    window.set_default_size(480, 420)
    assert window.get_resizable()

    info = PackageInfo(
        path=Path("/tmp/" + "long-package-path-" * 20 + ".rpm"),
        name="example",
        version="1.0",
        release="1.fc44",
        architecture="x86_64",
        summary="Example package",
        description="A long description. " * 300,
        vendor="Example <Vendor> & Co",
        packager="RpmDrop CI",
        license="MIT",
        signature=SignatureInfo("trusted", "Trusted", "Verified.", ""),
        requirements=tuple(f"dependency-{index}" for index in range(80)),
        provides=tuple(f"capability-{index}" for index in range(80)),
        requirements_error=None,
        provides_error=None,
    )
    window._display_package(info)
    assert _markup_safe("x < y & z") == "x &lt; y &amp; z"
    install_application = RpmDropApplication(install_mode=True)
    assert install_application.get_application_id().endswith(".Install")
    assert RpmDropApplication().get_application_id() == "io.github.sakibshahariar.RpmDrop"
    quick_application = QuickInstallApplication()
    quick_application.register(None)
    quick_window = QuickInstallWindow(quick_application)
    assert quick_window.get_title() == "Install with RpmDrop"
    assert quick_window.get_default_size() == (440, 220)
    assert isinstance(quick_window.get_content(), Adw.ToolbarView)
    assert isinstance(quick_window.activity, Gtk.Box)
    assert quick_window.activity.has_css_class("card")
    assert quick_window.package_icon.get_pixel_size() == 44
    assert quick_window.close_button.get_label() == "Close"
    assert not quick_window.close_button.get_visible()
    assert not quick_window.cancel_button.get_visible()
    assert not hasattr(quick_window, "details")
    result_text = quick_window._with_package_details(
        "Installation completed successfully.",
        TransactionPreview(
            package_path=Path("/tmp/example-2.0-1.fc45.x86_64.rpm"),
            items=(
                TransactionItem(
                    action="Install",
                    reason="User",
                    name="example",
                    epoch="0",
                    version="2.0",
                    release="1.fc45",
                    architecture="x86_64",
                    repository="updates",
                    download_size=1024,
                    install_size=2048,
                ),
            ),
            warnings=(),
            session_path="/session/result",
            signature=SignatureInfo("trusted", "Trusted", "Verified.", ""),
        ),
        installed=True,
    )
    assert "Installed RPM: example-2.0-1.fc45.x86_64.rpm" in result_text
    assert "Package changes (1 actions):" in result_text
    assert "New packages (1):" in result_text
    assert "• example-2.0-1.fc45.x86_64" in result_text
    assert "Installation completed successfully." in result_text
    quick_window._show_result("Installation completed", result_text, False)
    success_icon = quick_window._result_icon_name(False)
    icon_theme = Gtk.IconTheme.get_for_display(quick_window.get_display())
    assert icon_theme.has_icon(success_icon), success_icon
    assert quick_window.package_icon.get_pixel_size() == 44
    assert quick_window.package_icon.has_css_class("success")
    assert not quick_window.package_icon.has_css_class("dim-label")
    quick_window._show_result("Installation failed", "Test failure", True)
    error_icon = quick_window._result_icon_name(True)
    assert icon_theme.has_icon(error_icon), error_icon
    assert quick_window.package_icon.has_css_class("error")
    assert not hasattr(quick_window, "history_button")
    assert not hasattr(quick_window, "preview_button")
    with (
        patch.object(quick_application, "get_active_window", return_value=None),
        patch.object(quick_application, "send_notification") as send_notification,
    ):
        quick_application.notify_if_background("Installed", "Package installed.")
        send_notification.assert_called_once()
        notification = send_notification.call_args.args[1]
        assert isinstance(notification, Gio.Notification)
    with (
        patch.object(quick_application, "get_active_window", return_value=quick_window),
        patch.object(quick_window, "is_active", return_value=True),
        patch.object(quick_application, "send_notification") as send_notification,
    ):
        quick_application.notify_if_background("Installed", "Package installed.")
        send_notification.assert_not_called()

    vendor_rows = [row for row in window._rows if row.get_title() == "Vendor"]
    assert vendor_rows and "&lt;" in vendor_rows[0].get_subtitle()
    print("gtk-smoke: package details constructed", flush=True)

    class FakeFileList:
        def get_files(self):
            return [
                Gio.File.new_for_path("/tmp/first package.rpm"),
                Gio.File.new_for_uri("sftp://example.invalid/remote.rpm"),
            ]

    with patch.object(window, "inspect_paths") as inspect_paths:
        assert window._on_files_dropped(None, FakeFileList(), 0.0, 0.0)
        inspect_paths.assert_called_once_with(["/tmp/first package.rpm"])
    assert isinstance(window.drop_target, Gtk.DropTarget)
    assert window.requirements_row is not None
    assert window.provides_row is not None
    assert isinstance(window.requirements_row, Adw.ExpanderRow)
    assert isinstance(window.provides_row, Adw.ExpanderRow)
    assert window.description.get_wrap()
    assert window.open_button.get_can_focus()
    assert window.open_button.get_label() == "Open RPM"
    assert window.history_button.get_can_focus()
    assert window.history_button.get_label() == "History"
    assert window.preview_button.get_can_focus()
    assert window.preview_button.get_label() == "Preview transaction"
    assert window.preview_button.get_visible()

    preview = TransactionPreview(
        package_path=info.path,
        items=(
            TransactionItem(
                action="Remove",
                reason="Dependency",
                name="old-package",
                epoch="0",
                version="1.0",
                release="1.fc44",
                architecture="noarch",
                repository="installed",
                download_size=0,
                install_size=1024,
            ),
        ),
        warnings=(),
        session_path="/session/1",
        signature=SignatureInfo("trusted", "Trusted", "Verified.", ""),
    )

    safe_preview = TransactionPreview(
        package_path=Path("/tmp/example.rpm"),
        items=(
            TransactionItem(
                action="Install",
                reason="User",
                name="example",
                epoch="0",
                version="1.0",
                release="1.fc45",
                architecture="noarch",
                repository="updates",
                download_size=1024,
                install_size=2048,
            ),
        ),
        warnings=(),
        session_path="/session/2",
        signature=SignatureInfo("trusted", "Trusted", "Verified.", ""),
    )
    assert RpmDropWindow._quick_install_is_safe(safe_preview)
    assert not RpmDropWindow._quick_install_is_safe(
        replace(safe_preview, warnings=("Repository metadata warning",))
    )
    assert not RpmDropWindow._quick_install_is_safe(
        replace(safe_preview, items=preview.items)
    )
    assert not RpmDropWindow._quick_install_is_safe(
        replace(safe_preview, signature=SignatureInfo("signature-failed", "Failed", "Bad signature.", ""))
    )

    review_preview = replace(
        safe_preview,
        warnings=("Repository metadata needs attention",),
    )
    quick_window.present()
    with (
        patch("rpmdrop.quick_install.Gio.AppInfo.create_from_commandline") as create_app,
        patch("rpmdrop.quick_install.threading.Thread") as thread,
    ):
        quick_window._show_review_required(review_preview)
        review_dialog = quick_window.dialog
        assert isinstance(review_dialog, Adw.AlertDialog)
        # Adw dialogs report their own host window as root, not the parent.
        assert review_dialog.get_visible() and review_dialog.get_root() is not None
        assert review_dialog.get_response_label("review") == "Review transaction"
        assert "Repository metadata needs attention" in review_dialog.get_extra_child().get_text()
        create_app.assert_not_called()
        with patch.object(quick_window, "close"):
            quick_window._on_review_response(review_dialog, "cancel", review_preview)
        create_app.assert_not_called()
        thread.assert_called_once()
    quick_window = QuickInstallWindow(quick_application)
    with (
        patch("rpmdrop.quick_install.Gio.AppInfo.create_from_commandline", return_value=MagicMock()) as create_app,
        patch("rpmdrop.quick_install.threading.Thread"),
    ):
        quick_window._on_review_response(None, "review", review_preview)
        create_app.assert_called_once()
        create_app.return_value.launch.assert_called_once()
    quick_window.destroy()
    quick_application.quit()

    window.present()
    assert window.get_content().get_last_child().get_vexpand()
    # Closing the parent while a worker is inspecting or resolving would
    # leave its idle callback targeting a destroyed window (and can leak a
    # newly-created DNF5 preview session).
    window._inspection_active = True
    assert window._on_close_request(window) is True
    window._inspection_active = False
    window._resolving_active = True
    assert window._on_close_request(window) is True
    with patch.object(window, "_start_next_inspection") as start_inspection:
        window.inspect_paths(["/tmp/deferred.rpm"])
        start_inspection.assert_not_called()
    assert window._deferred_paths == ["/tmp/deferred.rpm"]
    window._deferred_paths.clear()
    window._resolving_active = False

    with patch.object(window.history_store, "list_recent", return_value=()):
        window._on_history_clicked(window.history_button)
    while GLib.MainContext.default().iteration(False):
        pass
    history_dialog = window._history_dialog
    assert isinstance(history_dialog, Adw.AlertDialog)
    assert history_dialog.get_root() is window
    history_dialog.close()
    assert pump_until(lambda: history_dialog.get_root() is None)

    with patch("rpmdrop.application.threading.Thread") as thread:
        window._start_installation(preview)
        thread.assert_called_once()
    install_dialog = window._install_dialog
    assert isinstance(install_dialog, Adw.AlertDialog)
    assert install_dialog.get_root() is window
    assert not install_dialog.get_can_close()
    assert install_dialog.get_response_enabled("cancel")
    assert isinstance(window._install_spinner, Adw.Spinner)
    assert window._on_close_request(window) is True
    assert "still running" in window._install_status.get_text()
    # Detach first: force_close() re-emits the "cancel" response, and the
    # cancel handler must not run against a detached dialog.
    window._install_dialog = None
    window._active_preview = None
    assert window._on_close_request(window) is False
    install_dialog.force_close()
    assert pump_until(lambda: install_dialog.get_root() is None)
    window._install_status = None
    window._install_spinner = None
    window._install_progress = None
    window.open_button.set_sensitive(True)
    window.preview_button.set_sensitive(True)

    window._show_install_result("Test result", "Result details. " * 200, False)
    while GLib.MainContext.default().iteration(False):
        pass
    result_dialog = window._result_dialog
    assert isinstance(result_dialog, Adw.AlertDialog)
    assert result_dialog.get_root() is window
    result_dialog.close()
    assert pump_until(lambda: result_dialog.get_root() is None)

    window._show_transaction_preview(preview)
    print("gtk-smoke: transaction preview constructed", flush=True)
    while GLib.MainContext.default().iteration(False):
        pass
    dialog = window._preview_dialog
    assert isinstance(dialog, Adw.AlertDialog)
    assert dialog.get_root() is window
    acknowledgement = window._preview_ack
    assert isinstance(acknowledgement, Gtk.CheckButton)
    assert not dialog.get_response_enabled("install")
    scrollers = []
    child = dialog.get_extra_child().get_first_child()
    while child:
        if isinstance(child, Gtk.ScrolledWindow):
            scrollers.append(child)
        child = child.get_next_sibling()
    assert scrollers and scrollers[0].get_min_content_height() >= 120
    assert "packages will be removed" in acknowledgement.get_label()
    acknowledgement.set_active(True)
    assert dialog.get_response_enabled("install")
    assert window._on_close_request(window) is True
    dialog.close()
    assert pump_until(lambda: dialog.get_root() is None)
    window._preview_dialog = None
    window._preview_ack = None

    blocked_preview = replace(
        preview,
        signature=SignatureInfo("digest-failed", "Digest failed", "Do not install.", ""),
    )
    window._show_transaction_preview(blocked_preview)
    print("gtk-smoke: blocked preview constructed", flush=True)
    while GLib.MainContext.default().iteration(False):
        pass
    blocked_dialog = window._preview_dialog
    assert isinstance(blocked_dialog, Adw.AlertDialog)
    assert blocked_dialog.get_root() is window
    blocked_acknowledgement = window._preview_ack
    assert not blocked_dialog.get_response_enabled("install")
    assert not blocked_acknowledgement.get_sensitive()
    blocked_dialog.close()
    assert pump_until(lambda: blocked_dialog.get_root() is None)
    window._preview_dialog = None
    window._preview_ack = None

    window.destroy()
    application.quit()


if __name__ == "__main__":
    import faulthandler

    faulthandler.enable()
    try:
        main()
    except BaseException as error:
        print(f"gtk-smoke failed: {error!r}", flush=True)
        raise
