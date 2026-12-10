"""Nautilus extension entry point for RpmDrop's embedded view and menu actions."""

from __future__ import annotations

import os
import sys

# nautilus-python loads this file directly rather than importing it as a package.
# Keep the adjacent helper package importable in both user and RPM installations.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rpmdrop_nautilus.main import RpmDropExtension  # noqa: E402

# Preserve the public provider name used by existing installations and tests.
RpmDropMenuProvider = RpmDropExtension
