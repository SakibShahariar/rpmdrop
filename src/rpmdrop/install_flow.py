"""Pure transaction eligibility checks for the compact RPM installation frontend."""

from __future__ import annotations

from rpmdrop.package import BLOCKED_SIGNATURE_STATUSES
from rpmdrop.dnf5 import TransactionPreview


_REMOVAL_ACTIONS = {"remove", "erase", "obsolete", "obsoleted", "replaced"}


def transaction_is_safe_for_compact_install(preview: TransactionPreview) -> bool:
    """Only bypass detailed review for warning-free transactions without removals."""
    return (
        bool(preview.items)
        and not preview.warnings
        and all(item.action.lower() not in _REMOVAL_ACTIONS for item in preview.items)
        and preview.signature is not None
        and preview.signature.status not in BLOCKED_SIGNATURE_STATUSES
    )
