"""Non-GTK safety checks shared by the compact RPM installation frontend."""

from __future__ import annotations

from pathlib import Path

from rpmdrop.dnf5 import TransactionPreview
from rpmdrop.package import (
    BLOCKED_SIGNATURE_STATUSES,
    PackageInspectionError,
    SignatureInfo,
    file_fingerprint,
    inspect_signature,
)


_REMOVAL_ACTIONS = {"remove", "erase", "obsolete", "obsoleted", "replaced"}


def inspect_install_identity(path: Path) -> tuple[SignatureInfo, str]:
    """Verify only what installation needs; skip descriptive RPM metadata."""
    path = path.expanduser().resolve()
    if path.suffix.lower() != ".rpm" or not path.is_file():
        raise PackageInspectionError("Choose an existing local .rpm file.")
    initial_fingerprint = file_fingerprint(path)
    signature = inspect_signature(path)
    final_fingerprint = file_fingerprint(path)
    if initial_fingerprint != final_fingerprint:
        raise PackageInspectionError(
            "The RPM file changed while it was being verified. Try again."
        )
    if signature.status in BLOCKED_SIGNATURE_STATUSES:
        raise PackageInspectionError(signature.explanation)
    return signature, final_fingerprint


def transaction_is_safe_for_compact_install(preview: TransactionPreview) -> bool:
    """Only bypass detailed review for warning-free transactions without removals."""
    return (
        bool(preview.items)
        and not preview.warnings
        and all(item.action.lower() not in _REMOVAL_ACTIONS for item in preview.items)
        and preview.signature is not None
        and preview.signature.status not in BLOCKED_SIGNATURE_STATUSES
    )
