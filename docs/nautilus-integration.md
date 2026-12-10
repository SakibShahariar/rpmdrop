# Nautilus integration

## User experience

The optional `rpmdrop-nautilus` package adds context-menu actions for local RPM
files in GNOME Files:

- **Quick Install** starts the compact installer directly. It skips the ordinary
  confirmation dialog only when signature verification is trusted and DNF5
  resolves a warning-free transaction without removals. Signature warnings,
  unsafe transactions, and ambiguous results still require acknowledgement or
  full review.
- **Install with RpmDrop** opens a small RpmDrop page inside the current Nautilus
  tab. The page exists only after the user chooses this action and shows only the
  selected RPM; it does not browse Downloads or remain in the sidebar.
- **Review with RpmDrop** opens the full application for detailed package and
  transaction inspection. It also supports multi-selection.

The embedded page offers a clear handoff to the full review application and a
Back to Files action. Navigating to another folder restores Nautilus' normal
view.

## Architecture

The extension uses Nautilus' Python menu provider and a narrowly scoped
per-tab GTK stack integration for the on-demand page. The integration code is
kept separate from the page widget. No sidebar is modified, no private cache
location is created, and no Downloads directory monitor or file browser is
installed.

The Nautilus process does not inspect RPM metadata, verify signatures, contact
DNF5, request Polkit authorization, or execute package transactions. It passes
local Gio.File handles to the existing unprivileged RpmDrop frontends.

## Compatibility

The embedded page relies on Nautilus' internal slot widget tree, which is not a
stable public extension API. If the expected slot stack cannot be found, the
extension falls back to opening the full RpmDrop application. The ordinary
context-menu actions remain usable.

Automated Fedora 44 and Fedora 45 CI checks import the extension and construct
the page under GTK/Xvfb. Runtime validation in GNOME Files 51 on Fedora 45 is
still required, especially Back to Files, ordinary folder navigation, multiple
tabs, and coexistence with other Nautilus extensions.
