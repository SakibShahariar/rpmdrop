"""Tests for the lightweight GNOME Files installer eligibility rules."""

from dataclasses import replace
from pathlib import Path

from rpmdrop.dnf5 import TransactionItem, TransactionPreview
from rpmdrop.install_flow import transaction_is_safe_for_compact_install
from rpmdrop.package import SignatureInfo


def _preview(signature=None, action="Install", warnings=()):
    return TransactionPreview(
        package_path=Path("/tmp/example.rpm"),
        items=(
            TransactionItem(
                action=action,
                reason="User",
                name="example",
                epoch="0",
                version="1.0",
                release="1.fc45",
                architecture="noarch",
                repository="updates",
                download_size=1024,
                install_size=2048,
            ),
        ),
        warnings=warnings,
        session_path="/session/1",
        signature=signature or SignatureInfo("trusted", "Trusted", "Verified.", ""),
        fingerprint="abc123",
    )


def test_compact_path_accepts_only_warning_free_non_erasing_transactions():
    preview = _preview()
    assert transaction_is_safe_for_compact_install(preview)
    assert not transaction_is_safe_for_compact_install(
        replace(preview, warnings=("Repository warning",))
    )
    removal = replace(
        preview,
        items=(replace(preview.items[0], action="Remove"),),
    )
    assert not transaction_is_safe_for_compact_install(removal)
    blocked_signature = SignatureInfo("signature-failed", "Failed", "Bad.", "")
    assert not transaction_is_safe_for_compact_install(
        replace(preview, signature=blocked_signature)
    )
    assert not transaction_is_safe_for_compact_install(replace(preview, signature=None))


def test_compact_path_allows_unsigned_only_for_explicit_warning_acknowledgement():
    preview = _preview(
        SignatureInfo("unsigned", "Unsigned", "No signing key was found.", "")
    )
    assert transaction_is_safe_for_compact_install(preview)
