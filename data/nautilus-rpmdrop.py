"""Nautilus extension entry point for RpmDrop's embedded view and menu actions."""

from __future__ import annotations

import os
import sys

# nautilus-python loads this file directly rather than importing it as a package.
# Keep the adjacent helper package importable in both user and RPM installations.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# The extension is installed under /usr/share; avoid unowned __pycache__ files
# that would remain after the optional package is removed.
sys.dont_write_bytecode = True

from rpmdrop_nautilus.main import RpmDropExtension

# Preserve the public provider name used by existing installations and tests.
RpmDropMenuProvider = RpmDropExtension
