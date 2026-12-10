"""On-demand Nautilus integration for RpmDrop."""

from __future__ import annotations

import logging
import weakref

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Gio, GLib, GObject, Gtk, Nautilus

from .common import find_slot_stack, find_tab_view, schedule_slot_init
from .view import RpmDropPage

_LOG = logging.getLogger("rpmdrop.nautilus")


class RpmDropExtension(GObject.GObject, Nautilus.MenuProvider):
    """Expose quick installation and an on-demand embedded review page."""

    def __init__(self):
        super().__init__()
        self._windows = weakref.WeakSet()
        GLib.idle_add(self._late_init)

    def get_file_items(self, files):
        rpm_files = [
            info.get_location()
            for info in files
            if info.get_uri_scheme() == "file"
            and not info.is_directory()
            and info.get_name().lower().endswith(".rpm")
        ]
        if not rpm_files:
            return []

        items = []
        if len(rpm_files) == 1:
            quick = Nautilus.MenuItem(
                name="RpmDrop::quick-install",
                label="Quick Install",
                tip="Install a trusted, safe RPM transaction without a confirmation dialog",
            )
            quick.connect("activate", self._on_quick_install, rpm_files)
            items.append(quick)

            install = Nautilus.MenuItem(
                name="RpmDrop::install",
                label="Install with RpmDrop",
                tip="Open the RpmDrop installation page inside Files",
            )
            install.connect("activate", self._on_install, rpm_files)
            items.append(install)

        review = Nautilus.MenuItem(
            name="RpmDrop::review",
            label="Review with RpmDrop",
            tip="Open the full package and transaction review",
        )
        review.connect("activate", self._on_review, rpm_files)
        items.append(review)
        return items

    @staticmethod
    def _launch(command: str, files: list[Gio.File]) -> None:
        app_info = Gio.AppInfo.create_from_commandline(
            command, "RpmDrop", Gio.AppInfoCreateFlags.NONE
        )
        app_info.launch(files, None)

    @staticmethod
    def _on_quick_install(_item, files):
        try:
            RpmDropExtension._launch("rpmdrop-install --yes", files)
        except GLib.Error:
            _LOG.exception("Could not start RpmDrop Quick Install")

    def _on_install(self, _item, files):
        window = self._active_window()
        if window is None:
            self._launch("rpmdrop", files)
            return
        slot = self._active_slot(window)
        if slot is None:
            self._launch("rpmdrop", files)
            return
        self._show_page(window, slot, files)

    @staticmethod
    def _on_review(_item, files):
        try:
            RpmDropExtension._launch("rpmdrop", files)
        except GLib.Error:
            _LOG.exception("Could not start RpmDrop review")

    def _late_init(self):
        app = Gtk.Application.get_default()
        if app is not None:
            app.connect("window-added", self._on_window_added)
        for window in Gtk.Window.list_toplevels():
            self._track_window(window)
        return GLib.SOURCE_REMOVE

    def _on_window_added(self, _app, window):
        self._track_window(window)

    def _track_window(self, window):
        attempts = [0]

        def wait_for_nautilus():
            attempts[0] += 1
            if find_tab_view(window) is not None:
                self._windows.add(window)
                return GLib.SOURCE_REMOVE
            if attempts[0] >= 100:
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        GLib.timeout_add(30, wait_for_nautilus)

    def _active_window(self):
        windows = [window for window in self._windows if window.get_visible()]
        return next((window for window in windows if window.is_active()), None) or (
            windows[0] if windows else None
        )

    @staticmethod
    def _active_slot(window):
        try:
            slot = window.get_property("active-slot")
            if slot is not None:
                return slot
        except (TypeError, AttributeError):
            pass
        tab_view = find_tab_view(window)
        page = tab_view.get_selected_page() if tab_view is not None else None
        return page.get_child() if page is not None else None

    def _show_page(self, window, slot, files):
        state = getattr(slot, "_rpmdrop_state", None)
        if state is not None:
            self._present_page(state, files)
            return

        window_ref = weakref.ref(window)

        def inject(current_slot):
            current_window = window_ref()
            if current_window is None:
                return GLib.SOURCE_REMOVE
            stack = find_slot_stack(current_slot)
            if stack is None:
                _LOG.warning("Nautilus slot has no discoverable view stack")
                self._launch("rpmdrop", files)
                return GLib.SOURCE_REMOVE

            page = RpmDropPage(current_window, self._return_to_files)
            previous = stack.get_visible_child()
            state = {
                "stack": stack,
                "page": page,
                "slot_ref": weakref.ref(current_slot),
                "previous": previous,
                "location": self._location_uri(current_slot),
                "showing": False,
                "switching": False,
            }
            stack.add_named(page, "rpmdrop-review-page")
            current_slot._rpmdrop_state = state
            current_slot.connect("notify::location", self._on_location_changed, state)
            stack.connect("notify::visible-child", self._on_visible_child_changed, state)
            current_slot.weak_ref(lambda *_args: page.close())
            self._present_page(state, files)
            return GLib.SOURCE_REMOVE

        schedule_slot_init(slot, inject)

    @staticmethod
    def _location_uri(slot):
        if slot is None:
            return None
        try:
            location = slot.get_property("location")
        except (TypeError, AttributeError):
            return None
        return location.get_uri() if location is not None else None

    def _present_page(self, state, files):
        state["page"].set_files(files)
        stack = state["stack"]
        current = stack.get_visible_child()
        if current is not state["page"] and current is not None:
            state["previous"] = current
        state["showing"] = True
        state["location"] = self._location_uri(state["slot_ref"]())
        state["switching"] = True
        try:
            stack.set_visible_child(state["page"])
        finally:
            state["switching"] = False
        state["page"].present_page()

    def _return_to_files(self, page):
        for window in list(self._windows):
            slot = self._active_slot(window)
            state = getattr(slot, "_rpmdrop_state", None) if slot is not None else None
            if state is not None and state["page"] is page:
                self._restore_native_view(state)
                return

    def _on_location_changed(self, slot, _pspec, state):
        uri = self._location_uri(slot)
        if state["showing"] and uri != state["location"]:
            self._restore_native_view(state)

    @staticmethod
    def _on_visible_child_changed(stack, _pspec, state):
        if state["switching"] or stack.get_visible_child() is state["page"]:
            return
        state["showing"] = False

    @staticmethod
    def _restore_native_view(state):
        state["showing"] = False
        stack = state["stack"]
        previous = state["previous"]
        if previous is not None and previous.get_parent() is stack:
            state["switching"] = True
            try:
                stack.set_visible_child(previous)
            finally:
                state["switching"] = False

    def get_background_items(self, *_args):
        return []
