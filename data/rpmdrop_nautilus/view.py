"""Small, on-demand installation page embedded in a Nautilus tab."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk, Pango


class RpmDropPage(Gtk.Box):
    """Show only the RPMs selected by the user; never browse Downloads."""

    def __init__(self, on_back):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self._files: list[Gio.File] = []
        self._on_back = on_back
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_margin_top(32)
        self.set_margin_bottom(28)
        self.set_margin_start(32)
        self.set_margin_end(32)

        heading = Gtk.Label(label="Install with RpmDrop")
        heading.add_css_class("title-1")
        heading.set_xalign(0)
        self.append(heading)

        description = Gtk.Label(
            label="The selected RPM will be checked and its DNF5 transaction prepared before installation."
        )
        description.add_css_class("dim-label")
        description.set_xalign(0)
        description.set_wrap(True)
        self.append(description)

        self.file_list = Gtk.ListBox()
        self.file_list.add_css_class("boxed-list")
        self.file_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.append(self.file_list)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)
        self.append(actions)

        back = Gtk.Button(label="Back to Files")
        back.connect("clicked", lambda *_args: self._on_back(self))
        actions.append(back)

        install = Gtk.Button(label="Install")
        install.add_css_class("suggested-action")
        install.connect("clicked", self._on_install_clicked)
        actions.append(install)


    def set_files(self, files: list[Gio.File]) -> None:
        self._files = list(files)
        child = self.file_list.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.file_list.remove(child)
            child = next_child

        for file in self._files:
            row = Gtk.ListBoxRow()
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            content.set_margin_top(10)
            content.set_margin_bottom(10)
            content.set_margin_start(12)
            content.set_margin_end(12)
            icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
            icon.set_pixel_size(24)
            content.append(icon)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            labels.set_hexpand(True)
            name = Gtk.Label(label=file.get_basename() or "RPM package")
            name.set_xalign(0)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            labels.append(name)
            path = Gtk.Label(label=file.get_path() or file.get_uri())
            path.add_css_class("dim-label")
            path.add_css_class("caption")
            path.set_xalign(0)
            path.set_wrap(True)
            labels.append(path)
            content.append(labels)
            row.set_child(content)
            self.file_list.append(row)

    def present_page(self) -> None:
        self.set_visible(True)

    def _on_install_clicked(self, *_args) -> None:
        if not self._files:
            return
        command = "rpmdrop-install" if len(self._files) == 1 else "rpmdrop"
        try:
            app = Gio.AppInfo.create_from_commandline(
                command, "RpmDrop", Gio.AppInfoCreateFlags.NONE
            )
            app.launch(self._files, None)
        except GLib.Error:
            return

    def close(self) -> None:
        self._files.clear()
