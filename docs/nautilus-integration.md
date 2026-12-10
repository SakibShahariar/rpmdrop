# Nautilus integration design

## Goal

Make RpmDrop a first-class destination inside GNOME Files, using the same general
integration technique as My Computer for Nautilus: a sidebar destination backed by
a custom GTK page inserted into each Nautilus tab's existing view stack.

The existing **Install with RpmDrop** and **Review with RpmDrop** context-menu
actions remain unchanged. They are not the new feature.

## User experience

- A **RpmDrop** destination appears in the Files sidebar.
- Selecting it shows an embedded RpmDrop landing page in the current tab.
- The page lists local RPM files from the user's Downloads folder and supports
  refresh, file selection, file chooser, and drag-and-drop.
- Selecting **Review** opens the existing full RpmDrop review workflow.
- Selecting **Install** launches the existing compact installer. That installer
  retains its signature checks, DNF5 resolution/revalidation, explicit consent,
  and full-review handoff for warnings or removals.
- Navigating to an ordinary folder restores Nautilus' native file view.
- Each tab owns its own page state; switching tabs must not leak selection,
  scroll position, or stale widget references.

The embedded page is a discovery/launch surface first. Package inspection and
transaction execution remain in the existing RpmDrop application processes until
the application UI is deliberately refactored into a reusable widget.

## Integration architecture

### 1. Keep the Nautilus extension thin

Keep the existing Nautilus extension entry point responsible for:
- Nautilus.MenuProvider context actions;
- detecting Nautilus windows;
- registering window/tab lifecycle hooks;
- delegating sidebar and per-slot view integration to small helpers.

Do not put RPM parsing, DNF5 calls, or Polkit handling in the Nautilus process.

### 2. Per-tab view injection

Follow the proven My Computer pattern:
- discover the Adw.TabView and its current/future pages;
- identify each NautilusWindowSlot and its own top-level Gtk.Stack;
- wait until the slot's first native load settles before adding a named stack child;
- keep a distinct RpmDrop page/state per slot;
- watch notify::location and show the page only for the RpmDrop destination;
- restore the native stack child when leaving the destination;
- guard against duplicate injection, closed tabs, and Nautilus replacing the visible
  stack child.

Do not copy My Computer's full implementation. Reuse the pattern, not its disk
management code or private helper modules.

### 3. Sidebar coexistence

My Computer and RpmDrop may be installed at the same time. A naive second
Gtk.ScrolledWindow.set_child() wrapper would replace the first extension's
wrapper and can remove its injected row.

Therefore sidebar integration must:
- detect an existing RpmDrop row and avoid duplicate insertion;
- support either extension load order: if RpmDrop wraps the native sidebar first,
  observe the scrolled-window child and rehome only its own row if My Computer
  replaces that wrapper later;
- detect My Computer's separate sidebar list when present and add RpmDrop to the
  existing extension-owned section when that can be done safely;
- otherwise insert one RpmDrop-owned section without reparenting a widget that is
  already owned by another extension;
- never destroy, replace, or reorder Nautilus' native rows;
- fail closed (leave the existing sidebar untouched) if the expected widget
  structure cannot be identified;
- log the detected structure and fallback decision for GNOME-version debugging.

This coexistence requirement is a release blocker, not a best-effort detail.

### 4. Refresh and lifecycle

- Use a Gio.FileMonitor for the Downloads directory.
- Coalesce bursts of file changes with a short GLib idle/debounce.
- Handle missing/unreadable Downloads directories, deleted files, symlinks,
  non-local files, and duplicate basenames.
- Cancel directory monitors and pending refresh/enumeration work when a tab is
  finalized; release window-owned sidebar observers when the window is destroyed.
- Never run blocking RPM or DNF5 operations in Nautilus' GTK main loop.

### 5. Installation safety boundary

The Nautilus page only passes Gio.File handles to the existing executables.
The extension must never:
- inspect RPM metadata or signatures itself;
- construct shell command strings from file names or package metadata;
- create DNF5 sessions or call privileged services;
- run as root or launch a graphical application as root.

The compact installer and full review application remain the only transaction
entry points and continue sharing the same verification and revalidation path.

## GNOME compatibility strategy

My Computer demonstrates that this private-widget integration path works in the
user's GNOME Files 51 environment. It is still an internal Nautilus API, not a
stable public extension API.

- Use layered widget discovery (buildable ID, GObject type, CSS class, then
  structural checks).
- Keep all private-widget access in one integration module.
- Add explicit feature flags and diagnostic logging.
- Never mutate the native file view's contents or Nautilus' native sidebar rows.
- If a required widget cannot be found, keep the normal RpmDrop application and
  existing context-menu actions working.
- Validate with GNOME Files 51 on Fedora 45, including My Computer installed at
  the same time.

## Implementation sequence

1. **Compatibility foundation:** implemented thin extension coordinator, per-window
   lifecycle, per-tab stack discovery, sidebar coexistence detection, and diagnostics.
2. **Embedded landing page:** implemented Downloads RPM listing, asynchronous
   enumeration, refresh monitoring, file chooser, and drag-and-drop. No package
   work runs in Nautilus.
3. **Safe action handoff:** implemented Review and Install launch through the
   existing executables with local Gio.File arguments.
4. **Lifecycle hardening:** initial tab-finalization cleanup, directory-monitor
   cancellation, navigation-race guards, and duplicate-injection protection are
   implemented; further runtime validation is still required.
5. **Validation:** automated GTK/extension smoke tests plus manual Fedora 45 /
   GNOME Files 51 tests with My Computer enabled remain required. Test ordinary
   navigation, multiple tabs/windows, empty and missing Downloads, unreadable
   Downloads, rapid file changes, drag/drop, and both extension load orders.

## Explicit non-goals for the first embedded-view milestone

- Replacing Nautilus' native file view globally.
- Reimplementing RPM signature verification or DNF5 in the extension.
- Embedding a second transaction engine in Nautilus.
- Copying My Computer's unrelated path-bar, location-filter, disk cards, or
  column-view features.
- Depending on My Computer being installed; coexistence must be optional.