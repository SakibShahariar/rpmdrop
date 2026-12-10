"""The embedded RpmDrop landing page shown inside a Nautilus tab."""

from __future__ import annotations

import os
import weakref

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: I001


RPM_ATTRIBUTES = (
    f"{Gio.FILE_ATTRIBUTE_STANDARD_NAME},"
    f"{Gio.FILE_ATTRIBUTE_STANDARD_SIZE},"
    f"{Gio.FILE_ATTRIBUTE_STANDARD_TYPE}"
)


def downloads_file() -> Gio.File:
    path = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    if not path:
        path = os.path.join(GLib.get_home_dir(), "Downloads")
    return Gio.File.new_for_path(path)


class RpmDropPage(Gtk.Box):
    """A lightweight file browser; all package inspection stays out of Nautilus."""

    def __init__(self, parent_window: Gtk.Window | None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._parent_window_ref = weakref.ref(parent_window) if parent_window is not None else lambda: None
        self._downloads = downloads_file()
        self._enumerator = None
        self._cancellable: Gio.Cancellable | None = None
        self._monitor: Gio.FileMonitor | None = None
        self._monitor_handler = None
        self._watching_downloads_parent = False
        self._refresh_source = 0
        self._generation = 0
        self._closed = False
        self._activated = False
        self._files: list[Gio.File] = []
        self._row_files: dict[Gtk.ListBoxRow, Gio.File] = {}

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
            margin_top=28,
            margin_bottom=24,
            margin_start=28,
            margin_end=28,
        )
        content.set_vexpand(True)
        self.append(content)

        heading = Gtk.Label(label="RpmDrop")
        heading.add_css_class("title-1")
        heading.set_xalign(0)
        content.append(heading)

        description = Gtk.Label(
            label="Review and install local RPM packages without leaving Files."
        )
        description.add_css_class("dim-label")
        description.set_xalign(0)
        description.set_wrap(True)
        content.append(description)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        content.append(actions)

        choose_button = Gtk.Button(label="Choose RPMs")
        choose_button.connect("clicked", self._on_choose_clicked)
        actions.append(choose_button)

        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text("Refresh Downloads")
        refresh_button.connect("clicked", lambda *_args: self.refresh())
        actions.append(refresh_button)

        self.review_button = Gtk.Button(label="Review selected")
        self.review_button.add_css_class("suggested-action")
        self.review_button.set_sensitive(False)
        self.review_button.connect("clicked", lambda *_args: self._launch_selected("rpmdrop"))
        actions.append(self.review_button)

        self.install_button = Gtk.Button(label="Install")
        self.install_button.set_sensitive(False)
        self.install_button.connect("clicked", lambda *_args: self._launch_selected("rpmdrop-install"))
        actions.append(self.install_button)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.listbox.add_css_class("boxed-list")
        self.listbox.connect("selected-rows-changed", self._on_selection_changed)

        self.empty_label = Gtk.Label(label="Loading Downloads…")
        self.empty_label.add_css_class("dim-label")
        self.empty_label.set_wrap(True)
        self.empty_label.set_justify(Gtk.Justification.CENTER)
        self.empty_label.set_margin_top(36)
        self.empty_label.set_margin_bottom(36)

        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        self.content_stack.add_named(self.empty_label, "empty")

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(self.listbox)
        self.content_stack.add_named(scroller, "files")
        content.append(self.content_stack)

        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_files_dropped)
        self.add_controller(drop_target)

    def activate(self) -> None:
        if self._closed:
            return
        if not self._activated:
            self._activated = True
            self._start_monitor()
        self.refresh()

    def _start_monitor(self) -> None:
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        try:
            self._monitor = self._downloads.monitor_directory(
                Gio.FileMonitorFlags.WATCH_MOVES, None
            )
            self._watching_downloads_parent = False
        except GLib.Error:
            # If Downloads is absent or temporarily unavailable, watch its
            # actual parent (which may be outside HOME) for recreation.
            parent = self._downloads.get_parent()
            if parent is None:
                parent = Gio.File.new_for_path(GLib.get_home_dir())
            try:
                self._monitor = parent.monitor_directory(Gio.FileMonitorFlags.NONE, None)
                self._watching_downloads_parent = True
            except GLib.Error:
                self._monitor = None
                return
        self._monitor_handler = self._monitor.connect(
            "changed", self._on_downloads_changed
        )

    def _on_downloads_changed(self, _monitor, file, other_file, *_args) -> None:
        if self._closed:
            return
        if self._watching_downloads_parent:
            names = {file.get_basename() if file else None,
                     other_file.get_basename() if other_file else None}
            if self._downloads.get_basename() not in names:
                return
            self._start_monitor()
        if self._refresh_source:
            return
        self._refresh_source = GLib.timeout_add(180, self._debounced_refresh)

    def _debounced_refresh(self) -> bool:
        self._refresh_source = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def refresh(self) -> None:
        if self._closed:
            return
        self._generation += 1
        generation = self._generation
        if self._cancellable is not None:
            self._cancellable.cancel()
        self._cancellable = Gio.Cancellable()
        self.empty_label.set_text("Loading Downloads…")
        self.content_stack.set_visible_child_name("empty")
        try:
            self._downloads.enumerate_children_async(
                RPM_ATTRIBUTES,
                Gio.FileQueryInfoFlags.NONE,
                GLib.PRIORITY_DEFAULT,
                self._cancellable,
                lambda folder, result: self._on_enumerated(folder, result, generation),
            )
        except GLib.Error as error:
            self._show_error(error, generation)

    def _on_enumerated(self, folder, result, generation: int) -> None:
        if self._closed or generation != self._generation:
            return
        try:
            self._enumerator = folder.enumerate_children_finish(result)
        except GLib.Error as error:
            self._show_error(error, generation)
            return
        self._pending_infos = []
        self._read_next_batch(generation)

    def _read_next_batch(self, generation: int) -> None:
        if self._closed or generation != self._generation or self._enumerator is None:
            return
        try:
            self._enumerator.next_files_async(
                100,
                GLib.PRIORITY_DEFAULT,
                self._cancellable,
                lambda enumerator, result: self._on_next_batch(enumerator, result, generation),
            )
        except GLib.Error as error:
            self._show_error(error, generation)

    def _on_next_batch(self, enumerator, result, generation: int) -> None:
        if self._closed or generation != self._generation:
            return
        try:
            infos = enumerator.next_files_finish(result)
        except GLib.Error as error:
            self._show_error(error, generation)
            return
        if infos:
            self._pending_infos.extend(
                info for info in infos
                if info.get_file_type() == Gio.FileType.REGULAR
                and info.get_name().lower().endswith(".rpm")
            )
            self._read_next_batch(generation)
            return

        self._enumerator = None
        self._populate_rows(generation)

    def _show_error(self, error: GLib.Error, generation: int) -> None:
        if self._closed or generation != self._generation:
            return
        self._enumerator = None
        self._files = []
        self._clear_rows()
        if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
            self.empty_label.set_text("Your Downloads folder does not exist yet.")
            self._start_monitor()
        elif error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
            return
        else:
            self.empty_label.set_text("Couldn't read the Downloads folder.")
        self.content_stack.set_visible_child_name("empty")
        self._on_selection_changed()

    def _populate_rows(self, generation: int) -> None:
        if self._closed or generation != self._generation:
            return
        self._clear_rows()
        infos = sorted(
            self._pending_infos,
            key=lambda info: info.get_name().casefold(),
        )
        for info in infos:
            file = self._downloads.get_child(info.get_name())
            self._files.append(file)
            row = Gtk.ListBoxRow()
            self._row_files[row] = file
            row_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=12,
                margin_top=8,
                margin_bottom=8,
                margin_start=12,
                margin_end=12,
            )
            icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
            icon.set_pixel_size(24)
            row_box.append(icon)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            labels.set_hexpand(True)
            name = Gtk.Label(label=info.get_name())
            name.set_xalign(0)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            labels.append(name)
            size = Gtk.Label(label=GLib.format_size(info.get_size()))
            size.add_css_class("dim-label")
            size.set_xalign(0)
            size.add_css_class("caption")
            labels.append(size)
            row_box.append(labels)
            row.set_child(row_box)
            self.listbox.append(row)

        if self._files:
            self.content_stack.set_visible_child_name("files")
        else:
            self.empty_label.set_text("No RPM packages found in Downloads.")
            self.content_stack.set_visible_child_name("empty")
        self._on_selection_changed()

    def _clear_rows(self) -> None:
        child = self.listbox.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.listbox.remove(child)
            child = next_child
        self._files = []
        self._row_files.clear()

    def _selected_files(self) -> list[Gio.File]:
        return [
            self._row_files[row]
            for row in self.listbox.get_selected_rows()
            if row in self._row_files
        ]

    def _on_selection_changed(self, *_args) -> None:
        count = len(self._selected_files())
        self.review_button.set_sensitive(count > 0)
        self.install_button.set_sensitive(count == 1)

    def _launch_selected(self, command: str) -> None:
        files = self._selected_files()
        if not files or (command == "rpmdrop-install" and len(files) != 1):
            return
        self._launch(command, files)

    def _launch(self, command: str, files: list[Gio.File]) -> None:
        try:
            app_info = Gio.AppInfo.create_from_commandline(
                command, "RpmDrop", Gio.AppInfoCreateFlags.NONE
            )
            launched = app_info.launch(files, None)
            if not launched:
                self._show_launch_error()
        except GLib.Error:
            self._show_launch_error()

    def _show_launch_error(self) -> None:
        self.empty_label.set_text("RpmDrop could not be started. Check that it is installed.")
        self.content_stack.set_visible_child_name("empty")

    def _on_files_dropped(self, _target, value, _x, _y) -> bool:
        try:
            dropped = value.get_files()
        except (AttributeError, TypeError):
            return False
        files = [
            file for file in dropped
            if file.get_uri_scheme() == "file"
            and file.get_basename().lower().endswith(".rpm")
        ]
        if not files:
            return False
        self._launch("rpmdrop", files)
        return True

    def _on_choose_clicked(self, *_args) -> None:
        dialog = Gtk.FileChooserNative.new(
            "Choose RPM packages",
            self._parent_window_ref(),
            Gtk.FileChooserAction.OPEN,
            "Open",
            "Cancel",
        )
        dialog.set_select_multiple(True)
        file_filter = Gtk.FileFilter()
        file_filter.set_name("RPM packages")
        file_filter.add_pattern("*.rpm")
        file_filter.add_pattern("*.RPM")
        dialog.add_filter(file_filter)

        def on_response(native_dialog, response):
            if response == Gtk.ResponseType.ACCEPT:
                model = native_dialog.get_files()
                files = [
                    model.get_item(i)
                    for i in range(model.get_n_items())
                    if model.get_item(i).get_uri_scheme() == "file"
                    and model.get_item(i).get_basename().lower().endswith(".rpm")
                ]
                if files:
                    self._launch("rpmdrop", files)
            native_dialog.destroy()

        dialog.connect("response", on_response)
        dialog.show()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._refresh_source:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = 0
        if self._cancellable is not None:
            self._cancellable.cancel()
            self._cancellable = None
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        self._enumerator = None
