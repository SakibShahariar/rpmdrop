"""Tests for the lightweight GNOME Files installer."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from rpmdrop.dnf5 import TransactionItem, TransactionPreview
from rpmdrop.package import PackageInspectionError, SignatureInfo
from rpmdrop.install_flow import inspect_install_identity, transaction_is_safe_for_compact_install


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
    assert not transaction_is_safe_for_compact_install(replace(preview, warnings=("Repository warning",)))
    assert not transaction_is_safe_for_compact_install(replace(preview, action="Remove"))
    assert not transaction_is_safe_for_compact_install(
        replace(preview, signature=SignatureInfo("signature-failed", "Failed", "Bad.", ""))
    )
    assert not transaction_is_safe_for_compact_install(replace(preview, signature=None))


def test_compact_path_allows_unsigned_only_for_explicit_warning_acknowledgement():
    preview = _preview(
        SignatureInfo("unsigned", "Unsigned", "No signing key was found.", "")
    )
    assert transaction_is_safe_for_compact_install(preview)


def test_identity_inspection_skips_descriptive_rpm_metadata(tmp_path):
    rpm = tmp_path / "sample.rpm"
    rpm.write_bytes(b"sample rpm")
    signature = SignatureInfo("trusted", "Trusted", "Verified.", "")
    with (
        patch("rpmdrop.install_flow.file_fingerprint", side_effect=["same", "same"]),
        patch("rpmdrop.install_flow.inspect_signature", return_value=signature) as inspect,
    ):
        actual_signature, fingerprint = inspect_install_identity(rpm)
    assert actual_signature == signature
    assert fingerprint == "same"
    inspect.assert_called_once_with(rpm.resolve())


def test_identity_inspection_rejects_a_file_changed_during_signature_check(tmp_path):
    rpm = tmp_path / "changing.rpm"
    rpm.write_bytes(b"sample rpm")
    signature = SignatureInfo("trusted", "Trusted", "Verified.", "")
    with (
        patch("rpmdrop.install_flow.file_fingerprint", side_effect=["before", "after"]),
        patch("rpmdrop.install_flow.inspect_signature", return_value=signature),
    ):
        try:
            inspect_install_identity(rpm)
        except PackageInspectionError as error:
            assert "changed while it was being verified" in str(error)
        else:
            raise AssertionError("A replaced RPM must not pass identity inspection")


def test_identity_inspection_blocks_failed_signature_statuses(tmp_path):
    rpm = tmp_path / "bad.rpm"
    rpm.write_bytes(b"sample rpm")
    signature = SignatureInfo("digest-failed", "Digest failed", "Do not install.", "")
    with (
        patch("rpmdrop.install_flow.file_fingerprint", side_effect=["same", "same"]),
        patch("rpmdrop.install_flow.inspect_signature", return_value=signature),
    ):
        try:
            inspect_install_identity(rpm)
        except PackageInspectionError as error:
            assert "Do not install" in str(error)
        else:
            raise AssertionError("A failed digest must block the compact installer")
