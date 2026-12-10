"""Sidebar integration with conservative coexistence handling."""

from __future__ import annotations

import logging

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .common import all_widgets

_LOG = logging.getLogger("rpmdrop.nautilus")


def _find_sidebar_listbox(sidebar):
    places_sidebar = next(
        (
            widget for widget in all_widgets(sidebar)
            if (
                (widget.get_buildable_id() if hasattr(widget, "get_buildable_id") else None)
                == "places_sidebar"
                or widget.get_name() == "places_sidebar"
                or type(widget).__name__ == "NautilusSidebar"
            )
        ),
        None,
    )
    search_root = places_sidebar or sidebar
    excluded = {"sidebar_rpmdrop_listbox", "sidebar_my_computer_listbox"}
    for css_class in ("navigation-sidebar", "places-sidebar-list"):
        for widget in all_widgets(search_root):
            if (
                isinstance(widget, Gtk.ListBox)
                and widget.get_name() not in excluded
                and widget.has_css_class(css_class)
            ):
                return widget
    return next(
        (
            widget for widget in all_widgets(search_root)
            if isinstance(widget, Gtk.ListBox) and widget.get_name() not in excluded
        ),
        None,
    )

def _find_scrolled_window(sidebar, listbox):
    for widget in all_widgets(sidebar):
        if not isinstance(widget, Gtk.ScrolledWindow):
            continue
        parent = listbox.get_parent()
        while parent is not None:
            if parent is widget:
                return widget
            parent = parent.get_parent()
    return None


def _make_row(on_activate):
    row = Gtk.ListBoxRow()
    row.set_name("rpmdrop_sidebar_row")
    row.add_css_class("activatable")
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    box.set_margin_top(6)
    box.set_margin_bottom(6)
    box.set_margin_start(8)
    box.set_margin_end(8)
    icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
    icon.add_css_class("sidebar-icon")
    box.append(icon)
    label = Gtk.Label(label="RpmDrop")
    label.add_css_class("sidebar-label")
    label.set_xalign(0)
    label.set_hexpand(True)
    label.set_ellipsize(Pango.EllipsizeMode.END)
    box.append(label)
    row.set_child(box)

    click = Gtk.GestureClick()
    click.set_button(Gdk.BUTTON_PRIMARY)
    click.connect("released", lambda *_args: on_activate())
    row.add_controller(click)
    return row


def attach_sidebar(window: Gtk.Window, on_activate):
    """Add RpmDrop without replacing another extension's sidebar wrapper."""
    split_view = next(
        (widget for widget in all_widgets(window) if isinstance(widget, Adw.OverlaySplitView)),
        None,
    )
    toolbar = split_view.get_sidebar() if split_view is not None else None
    if not isinstance(toolbar, Adw.ToolbarView):
        _LOG.warning("Sidebar integration skipped: no Adw.OverlaySplitView sidebar")
        return None
    sidebar = toolbar.get_content()
    if sidebar is None:
        _LOG.warning("Sidebar integration skipped: sidebar content is missing")
        return None

    # My Computer owns this wrapper when installed. Add a sibling section to
    # that wrapper; never replace its child or reparent its native listbox.
    mc_wrapper = next(
        (w for w in all_widgets(sidebar) if w.get_name() == "sidebar_my_computer_wrapper"),
        None,
    )
    if mc_wrapper is not None:
        existing = next(
            (w for w in all_widgets(mc_wrapper) if w.get_name() == "sidebar_rpmdrop_listbox"),
            None,
        )
        if existing is not None:
            row = next((w for w in all_widgets(existing) if w.get_name() == "rpmdrop_sidebar_row"), None)
            return {"sidebar": sidebar, "listbox": existing, "row": row}
        anchor = next(
            (w for w in all_widgets(mc_wrapper) if w.get_name() == "sidebar_my_computer_listbox"),
            None,
        )
        if anchor is None or not isinstance(mc_wrapper, Gtk.Box):
            _LOG.warning("Sidebar coexistence skipped: My Computer wrapper has an unknown layout")
            return None
        listbox = Gtk.ListBox()
        listbox.set_name("sidebar_rpmdrop_listbox")
        listbox.add_css_class("navigation-sidebar")
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        row = _make_row(on_activate)
        listbox.append(row)
        mc_wrapper.insert_child_after(listbox, anchor)
        _connect_cross_deselect(sidebar, listbox)
        _LOG.info("Added RpmDrop beside My Computer's injected sidebar section")
        return {"sidebar": sidebar, "listbox": listbox, "row": row}

    native_listbox = _find_sidebar_listbox(sidebar)
    scrolled = _find_scrolled_window(sidebar, native_listbox) if native_listbox else None
    if native_listbox is None or scrolled is None:
        _LOG.warning("Sidebar integration skipped: native places list was not found")
        return None

    current_child = scrolled.get_child()
    if isinstance(current_child, Gtk.Viewport):
        current_child = current_child.get_child()
    # Do not take over an unknown extension-owned wrapper. Only wrap the plain
    # native listbox, the same narrow case used by My Computer's integration.
    if current_child is not native_listbox:
        _LOG.warning(
            "Sidebar integration skipped: an unknown widget already wraps Nautilus' places list"
        )
        return None

    wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    wrapper.set_name("sidebar_rpmdrop_wrapper")
    wrapper.add_css_class("navigation-sidebar")
    listbox = Gtk.ListBox()
    listbox.set_name("sidebar_rpmdrop_listbox")
    listbox.add_css_class("navigation-sidebar")
    listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
    row = _make_row(on_activate)
    listbox.append(row)
    separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
    scrolled.set_child(wrapper)
    wrapper.append(listbox)
    wrapper.append(separator)
    wrapper.append(native_listbox)
    _connect_cross_deselect(sidebar, listbox)
    monitor_handler = _watch_for_my_computer_wrapper(scrolled, sidebar, listbox)
    _LOG.info("Added RpmDrop sidebar section above Nautilus' native places")
    return {
        "sidebar": sidebar,
        "listbox": listbox,
        "row": row,
        "scrolled": scrolled,
        "monitor_handler": monitor_handler,
    }


def _watch_for_my_computer_wrapper(scrolled, sidebar, own_listbox):
    """Handle My Computer loading after RpmDrop by rehoming our own row."""
    def on_child_changed(*_args):
        def rehome():
            wrapper = next(
                (w for w in all_widgets(sidebar)
                 if w.get_name() == "sidebar_my_computer_wrapper"),
                None,
            )
            if wrapper is None or not isinstance(wrapper, Gtk.Box):
                return GLib.SOURCE_REMOVE
            anchor = next(
                (w for w in all_widgets(wrapper)
                 if w.get_name() == "sidebar_my_computer_listbox"),
                None,
            )
            if anchor is None or own_listbox.get_parent() is wrapper:
                return GLib.SOURCE_REMOVE
            old_parent = own_listbox.get_parent()
            if old_parent is not None:
                if not isinstance(old_parent, Gtk.Box):
                    _LOG.warning("Cannot safely move RpmDrop row into My Computer sidebar")
                    return GLib.SOURCE_REMOVE
                old_parent.remove(own_listbox)
            wrapper.insert_child_after(own_listbox, anchor)
            _connect_cross_deselect(sidebar, own_listbox)
            _LOG.info("Reattached RpmDrop beside My Computer after sidebar replacement")
            return GLib.SOURCE_REMOVE

        GLib.idle_add(rehome, priority=GLib.PRIORITY_LOW)

    children = scrolled.observe_children()
    model_handler = children.connect("items-changed", on_child_changed)
    property_handler = scrolled.connect("notify::child", on_child_changed)
    return (children, model_handler, property_handler)

def _connect_cross_deselect(sidebar, own_listbox) -> None:
    other_listboxes = [
        widget for widget in all_widgets(sidebar)
        if isinstance(widget, Gtk.ListBox) and widget is not own_listbox
    ]
    guard = [False]

    def on_own_selected(_listbox, row):
        if row is None or guard[0]:
            return
        guard[0] = True
        try:
            for other in other_listboxes:
                other.unselect_all()
        finally:
            guard[0] = False

    def on_native_selected(_listbox, row):
        if row is None or guard[0] or own_listbox.get_selected_row() is None:
            return
        guard[0] = True
        try:
            own_listbox.unselect_all()
        finally:
            guard[0] = False

    own_listbox.connect("row-selected", on_own_selected)
    for other in other_listboxes:
        other.connect("row-selected", on_native_selected)
