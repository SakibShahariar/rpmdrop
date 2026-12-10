"""Small, version-tolerant helpers for Nautilus' private GTK widget tree."""

from __future__ import annotations

import logging
import weakref

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk

_LOG = logging.getLogger("rpmdrop.nautilus")


def all_widgets(root):
    """Yield a GTK widget and its descendants in depth-first order."""
    if root is None:
        return
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from all_widgets(child)
        child = child.get_next_sibling()


def find_tab_view(window: Gtk.Window) -> Adw.TabView | None:
    return next((w for w in all_widgets(window) if isinstance(w, Adw.TabView)), None)


def find_slot_stack(slot: Gtk.Widget) -> Gtk.Stack | None:
    # NautilusWindowSlot owns the first Gtk.Stack in its descendant tree.
    return next((w for w in all_widgets(slot) if isinstance(w, Gtk.Stack)), None)


def watch_slots(window: Gtk.Window, callback) -> bool:
    """Visit existing slots and subscribe to slots attached in the future."""
    tab_view = find_tab_view(window)
    if tab_view is None:
        _LOG.warning("No Adw.TabView found; per-tab RpmDrop pages were not installed")
        return False

    for index in range(tab_view.get_n_pages()):
        page = tab_view.get_nth_page(index)
        slot = page.get_child() if page is not None else None
        if slot is not None:
            callback(window, slot)

    window_ref = weakref.ref(window)

    def on_page_attached(_view, page, _position):
        current_window = window_ref()
        if current_window is not None:
            callback(current_window, page.get_child())

    tab_view.connect("page-attached", on_page_attached)
    return True


def slot_is_settled(slot: Gtk.Widget) -> bool:
    """Wait for the slot location and first native enumeration to settle."""
    try:
        location = slot.get_property("location")
        allow_stop = slot.get_property("allow-stop")
    except (TypeError, AttributeError):
        try:
            return slot.get_property("location") is not None
        except (TypeError, AttributeError):
            return True
    return location is not None and not allow_stop


def schedule_slot_init(slot: Gtk.Widget, callback, *, retry_ms: int = 30, attempts: int = 100) -> None:
    """Defer stack mutation until Nautilus has completed the slot's first load."""
    if getattr(slot, "_rpmdrop_state", None) is not None:
        return

    count = [0]

    def try_init():
        if getattr(slot, "_rpmdrop_state", None) is not None:
            return False
        count[0] += 1
        if not slot_is_settled(slot):
            if count[0] < attempts:
                return True
            _LOG.warning("Slot did not settle; skipping RpmDrop page injection")
            return False
        from gi.repository import GLib

        GLib.idle_add(callback, slot, priority=GLib.PRIORITY_LOW)
        return False

    from gi.repository import GLib

    GLib.timeout_add(retry_ms, try_init)
