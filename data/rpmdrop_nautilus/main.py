"""Nautilus extension coordinator for RpmDrop's embedded view and menu actions."""

from __future__ import annotations

import logging
import os
import weakref

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Nautilus", "4.1")
from gi.repository import Gio, GLib, GObject, Gtk, Nautilus

from .common import all_widgets, find_slot_stack, find_tab_view, schedule_slot_init, watch_slots
from .sidebar import attach_sidebar
from .view import RpmDropPage

_LOG = logging.getLogger("rpmdrop.nautilus")


class RpmDropExtension(GObject.GObject, Nautilus.MenuProvider):
    """Keep the existing context menu and add an isolated page to every tab."""

    def __init__(self):
        super().__init__()
        self._windows = weakref.WeakKeyDictionary()
        self._rpmdrop_location = Gio.File.new_for_path(
            os.path.join(GLib.get_user_cache_dir(), "rpmdrop", "RpmDrop")
        )
        self._rpmdrop_uri = self._rpmdrop_location.get_uri()
        try:
            self._rpmdrop_location.make_directory_with_parents(None)
        except GLib.Error as error:
            if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                _LOG.warning("Could not create the private RpmDrop location: %s", error)
        self._late_init_source = GLib.idle_add(self._late_init)

    # -- Existing, intentionally small MenuProvider surface -----------------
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
        review_item.connect("activate", self._on_review_activate, rpm_files)
        items.append(review_item)
        return items

    @staticmethod
    def _launch(command: str, files: list[Gio.File]) -> None:
        app_info = Gio.AppInfo.create_from_commandline(
            command, "RpmDrop", Gio.AppInfoCreateFlags.NONE
        )
        app_info.launch(files, None)

    @staticmethod
    def _on_install_activate(_menu_item, rpm_files):
        RpmDropExtension._launch("rpmdrop-install", rpm_files)

    @staticmethod
    def _on_review_activate(_menu_item, rpm_files):
        RpmDropExtension._launch("rpmdrop", rpm_files)

    # Retain the old callback name for installations with a cached extension module.
    _on_activate = _on_review_activate

    # -- Nautilus window and per-tab lifecycle -------------------------------
    def _late_init(self):
        app = Gtk.Application.get_default()
        if app is not None:
            app.connect("window-added", self._on_window_added)
        for window in Gtk.Window.list_toplevels():
            self._schedule_window_init(window)
        return GLib.SOURCE_REMOVE

    def _on_window_added(self, _app, window):
        self._schedule_window_init(window)

    def _schedule_window_init(self, window):
        if window in self._windows:
            return
        attempts = [0]

        def try_init():
            if window in self._windows:
                return GLib.SOURCE_REMOVE
            attempts[0] += 1
            if find_tab_view(window) is None:
                if attempts[0] < 100:
                    return GLib.SOURCE_CONTINUE
                _LOG.debug("Ignoring non-Nautilus window %s", type(window).__name__)
                return GLib.SOURCE_REMOVE
            GLib.idle_add(
                self._init_window,
                window,
                priority=GLib.PRIORITY_LOW,
            )
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(30, try_init)

    def _init_window(self, window):
        if window in self._windows or find_tab_view(window) is None:
            return GLib.SOURCE_REMOVE

        state = {"sidebar": None}
        self._windows[window] = state
        window_ref = weakref.ref(window)
        state["sidebar"] = attach_sidebar(
            window,
            lambda: self._on_sidebar_activated(window_ref),
        )
        watch_slots(window, self._on_slot_attached)
        window.connect("notify::active-slot", self._on_active_slot_changed)
        window.connect("destroy", self._on_window_destroyed)
        self._sync_sidebar_selection(window)
        _LOG.info("Initialized RpmDrop integration for %s", type(window).__name__)
        return GLib.SOURCE_REMOVE

    def _on_slot_attached(self, window, slot):
        window_ref = weakref.ref(window)

        def inject(current_slot):
            current_window = window_ref()
            if current_window is None:
                return GLib.SOURCE_REMOVE
            return self._inject_slot(current_window, current_slot)

        schedule_slot_init(slot, inject)

    def _inject_slot(self, window, slot):
        if getattr(slot, "_rpmdrop_state", None) is not None:
            return GLib.SOURCE_REMOVE
        stack = find_slot_stack(slot)
        if stack is None:
            _LOG.warning("No slot GtkStack found; RpmDrop page skipped for this tab")
            return GLib.SOURCE_REMOVE

        page = RpmDropPage(window)
        previous_child = stack.get_visible_child()
        state = {
            "stack": stack,
            "page": page,
            "slot_ref": weakref.ref(slot),
            "previous_child": previous_child,
            "showing": False,
            "location_uri": self._slot_location_uri(slot),
            "reasserting": False,
        }
        stack.add_named(page, "rpmdrop-page")
        slot._rpmdrop_state = state
        state["slot_handler"] = slot.connect(
            "notify::location", self._on_slot_location_changed, state
        )
        state["stack_handler"] = stack.connect(
            "notify::visible-child", self._on_slot_visible_child_changed, state
        )
        slot.weak_ref(lambda *_args: self._on_slot_finalized(state))
        if state["location_uri"] == self._rpmdrop_uri:
            self._show_page(state)
            self._sync_sidebar_for_slot(slot)
        _LOG.debug("Installed embedded page in Nautilus tab")
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _on_slot_finalized(state):
        try:
            state["stack"].disconnect(state["stack_handler"])
        except (KeyError, TypeError, RuntimeError):
            pass
        state["page"].close()

    @staticmethod
    def _slot_location_uri(slot):
        try:
            location = slot.get_property("location")
        except (TypeError, AttributeError):
            return None
        return location.get_uri() if location is not None else None

    def _on_sidebar_activated(self, window_ref):
        window = window_ref()
        if window is None:
            return
        slot = self._active_slot(window)
        if slot is None:
            _LOG.warning("No active Nautilus tab is available for RpmDrop")
            return
        if getattr(slot, "_rpmdrop_state", None) is None:
            schedule_slot_init(
                slot,
                lambda current_slot, window_ref=window_ref: self._open_rpmdrop_slot(
                    window_ref, current_slot
                ),
            )
            return
        self._open_rpmdrop_slot(window_ref, slot)

    def _open_rpmdrop_slot(self, window_ref, slot):
        window = window_ref()
        if window is None:
            return GLib.SOURCE_REMOVE
        state = getattr(slot, "_rpmdrop_state", None)
        if state is None:
            return GLib.SOURCE_REMOVE
        parameter = GLib.Variant("s", self._rpmdrop_uri)
        for action in ("slot.open-location", "win.open-location"):
            for target in (slot, window):
                try:
                    if target.activate_action(action, parameter):
                        return GLib.SOURCE_REMOVE
                except (AttributeError, TypeError, GLib.Error):
                    continue
        # Older or distro-patched Nautilus builds may expose neither action.
        # Keep the view usable without changing the real folder location.
        _LOG.warning("Nautilus open-location action unavailable; showing RpmDrop in place")
        self._show_page(state)
        self._sync_sidebar_selection(window)
        return GLib.SOURCE_REMOVE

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

    def _on_slot_location_changed(self, slot, _pspec, state):
        uri = self._slot_location_uri(slot)
        if uri == state["location_uri"]:
            return
        state["location_uri"] = uri
        if uri == self._rpmdrop_uri:
            self._show_page(state)
        elif state["showing"]:
            self._hide_state(state)
        self._sync_sidebar_for_slot(slot)

    def _on_slot_visible_child_changed(self, stack, _pspec, state):
        if state["reasserting"] or stack.get_visible_child() is state["page"]:
            return
        if state["showing"] and state["location_uri"] == self._rpmdrop_uri:
            # Defer reassertion until Nautilus has had a chance to publish the
            # matching location notification for an in-flight folder change.
            GLib.idle_add(self._reassert_page_if_current, state, priority=GLib.PRIORITY_LOW)
            return
        if state["showing"]:
            state["showing"] = False
            self._sync_sidebar_for_slot_widget(state)

    def _reassert_page_if_current(self, state):
        slot = state["slot_ref"]()
        if (
            slot is None
            or not state["showing"]
            or self._slot_location_uri(slot) != self._rpmdrop_uri
        ):
            return GLib.SOURCE_REMOVE
        stack = state["stack"]
        page = state["page"]
        current = stack.get_visible_child()
        if current is not page:
            if current is not None:
                state["previous_child"] = current
            state["reasserting"] = True
            try:
                stack.set_visible_child(page)
            finally:
                state["reasserting"] = False
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _show_page(state):
        stack = state["stack"]
        page = state["page"]
        current = stack.get_visible_child()
        if current is not page and current is not None:
            state["previous_child"] = current
        state["showing"] = True
        if current is not page:
            stack.set_visible_child(page)
        page.activate()

    @staticmethod
    def _hide_state(state):
        state["showing"] = False
        stack = state["stack"]
        page = state["page"]
        if stack.get_visible_child() is not page:
            return
        previous = state.get("previous_child")
        if previous is None or previous.get_parent() is not stack:
            previous = next(
                (child for child in all_widgets(stack) if child is not stack and child.get_parent() is stack and child is not page),
                None,
            )
        if previous is not None:
            stack.set_visible_child(previous)

    def _on_active_slot_changed(self, window, _pspec):
        self._sync_sidebar_selection(window)

    def _on_sidebar_row_selection(self, window):
        self._sync_sidebar_selection(window)

    def _sync_sidebar_selection(self, window):
        window_state = self._windows.get(window)
        sidebar_state = window_state.get("sidebar") if window_state else None
        if not sidebar_state:
            return
        slot = self._active_slot(window)
        slot_state = getattr(slot, "_rpmdrop_state", None) if slot is not None else None
        listbox = sidebar_state.get("listbox")
        row = sidebar_state.get("row")
        if listbox is None or row is None:
            return
        if slot_state is not None and slot_state["showing"]:
            if listbox.get_selected_row() is not row:
                listbox.select_row(row)
        elif listbox.get_selected_row() is row:
            listbox.unselect_all()

    def _sync_sidebar_for_slot(self, slot):
        for window in list(self._windows):
            if self._active_slot(window) is slot:
                self._sync_sidebar_selection(window)
                break

    def _sync_sidebar_for_slot_widget(self, state):
        for window in list(self._windows):
            if self._active_slot(window) is not None:
                active_state = getattr(self._active_slot(window), "_rpmdrop_state", None)
                if active_state is state:
                    self._sync_sidebar_selection(window)
                    break

    def _on_window_destroyed(self, window):
        state = self._windows.pop(window, None)
        sidebar = state.get("sidebar") if state else None
        handlers = sidebar.get("monitor_handler") if sidebar else None
        if handlers:
            children, model_handler, property_handler = handlers
            try:
                children.disconnect(model_handler)
            except (TypeError, RuntimeError):
                pass
            scrolled = sidebar.get("scrolled")
            if scrolled is not None:
                try:
                    scrolled.disconnect(property_handler)
                except (TypeError, RuntimeError):
                    pass

    def get_background_items(self, *_args):
        return []
