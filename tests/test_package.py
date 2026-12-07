import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from rpmdrop.package import (
    BLOCKED_SIGNATURE_STATUSES,
    PackageInspectionError,
    SignatureInfo,
    file_fingerprint,
    inspect_package,
    inspect_signature,
    verify_package_identity,
)


def test_rejects_non_rpm_extension(tmp_path: Path):
    file_path = tmp_path / "notes.txt"
    file_path.write_text("not an rpm")
    with pytest.raises(PackageInspectionError, match="does not have"):
        inspect_package(file_path)


def test_rejects_missing_file(tmp_path: Path):
    with pytest.raises(PackageInspectionError, match="does not exist"):
        inspect_package(tmp_path / "missing.rpm")


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_parses_package_metadata_and_requirements(mock_run, _which, tmp_path: Path):
    rpm_file = tmp_path / "sample.rpm"
    rpm_file.write_bytes(b"test fixture")
    metadata = (
        "sample\x1f1.2.3\x1f4.fc44\x1fx86_64\x1fA sample package"
        "\x1fA longer description.\nWith multiple lines."
        "\x1fExample Vendor\x1fExample Packager\x1fMIT"
    )
    mock_run.side_effect = [
        subprocess.CompletedProcess([], 0, metadata, ""),
        subprocess.CompletedProcess([], 0, "glibc\npython(abi) = 3.12\n", ""),
        subprocess.CompletedProcess([], 0, "sample = 1.2.3-4.fc44\npython3.12dist(sample)\n", ""),
    ]
    with patch(
        "rpmdrop.package.inspect_signature",
        return_value=SignatureInfo("trusted", "Trusted", "Verified.", ""),
    ):
        info = inspect_package(rpm_file)
    assert info.name == "sample"
    assert info.version == "1.2.3"
    assert info.architecture == "x86_64"
    assert "multiple lines" in info.description
    assert info.requirements == ("glibc", "python(abi) = 3.12")
    assert info.provides == ("sample = 1.2.3-4.fc44", "python3.12dist(sample)")


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_reports_rpm_query_errors(mock_run, _which, tmp_path: Path):
    rpm_file = tmp_path / "broken.rpm"
    rpm_file.write_bytes(b"broken")
    mock_run.return_value = subprocess.CompletedProcess([], 1, "", "not an rpm")
    with pytest.raises(PackageInspectionError, match="not an rpm"):
        inspect_package(rpm_file)


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_requirement_metadata_errors_do_not_break_inspection(mock_run, _which, tmp_path: Path):
    rpm_file = tmp_path / "broken-requirements.rpm"
    rpm_file.write_bytes(b"rpm")
    metadata = "sample\x1f1\x1f1\x1fx86_64\x1fsummary\x1fdescription\x1fvendor\x1fpackager\x1fMIT"
    mock_run.side_effect = [
        subprocess.CompletedProcess([], 0, metadata, ""),
        subprocess.CompletedProcess([], 1, "", "cannot read requirements"),
        subprocess.CompletedProcess([], 0, "sample = 1.0-1", ""),
    ]
    with patch(
        "rpmdrop.package.inspect_signature",
        return_value=SignatureInfo("trusted", "Trusted", "Verified.", ""),
    ):
        info = inspect_package(rpm_file)
    assert info.requirements == ()
    assert info.requirements_error == "cannot read requirements"
    assert info.provides == ("sample = 1.0-1",)


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_provides_metadata_errors_do_not_break_inspection(mock_run, _which, tmp_path: Path):
    rpm_file = tmp_path / "broken-provides.rpm"
    rpm_file.write_bytes(b"rpm")
    metadata = "sample\x1f1\x1f1\x1fx86_64\x1fsummary\x1fdescription\x1fvendor\x1fpackager\x1fMIT"
    mock_run.side_effect = [
        subprocess.CompletedProcess([], 0, metadata, ""),
        subprocess.CompletedProcess([], 0, "glibc", ""),
        subprocess.CompletedProcess([], 1, "", "cannot read provides"),
    ]
    with patch(
        "rpmdrop.package.inspect_signature",
        return_value=SignatureInfo("trusted", "Trusted", "Verified.", ""),
    ):
        info = inspect_package(rpm_file)
    assert info.requirements == ("glibc",)
    assert info.provides == ()
    assert info.provides_error == "cannot read provides"


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_accepts_empty_requirements_and_provides(mock_run, _which, tmp_path: Path):
    rpm_file = tmp_path / "minimal.rpm"
    rpm_file.write_bytes(b"rpm")
    metadata = "minimal\x1f1\x1f1\x1fx86_64\x1fsummary\x1fdescription\x1fvendor\x1fpackager\x1fMIT"
    mock_run.side_effect = [
        subprocess.CompletedProcess([], 0, metadata, ""),
        subprocess.CompletedProcess([], 0, "", ""),
        subprocess.CompletedProcess([], 0, "", ""),
    ]
    with patch(
        "rpmdrop.package.inspect_signature",
        return_value=SignatureInfo("unsigned", "Unsigned", "Not signed.", ""),
    ):
        info = inspect_package(rpm_file)
    assert info.requirements == ()
    assert info.provides == ()


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_unsigned_package_is_distinguished_from_trusted(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess([], 0, "digests OK", "")
    result = inspect_signature(tmp_path / "unsigned.rpm")
    assert result.status == "unsigned"
    assert "no cryptographic signature" in result.explanation


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_unknown_signing_key_is_not_trusted(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess(
        [], 1, "Header V4 RSA/SHA256 Signature, key ID 1234: NOKEY", ""
    )
    result = inspect_signature(tmp_path / "unknown-key.rpm")
    assert result.status == "unknown-key"
    assert "not trusted" in result.explanation


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_valid_signature_requires_digest_and_signature_success(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess([], 0, "digests signatures OK", "")
    result = inspect_signature(tmp_path / "signed.rpm")
    assert result.status == "trusted"


@pytest.mark.parametrize(
    ("output", "status"),
    [
        ("BAD signature", "signature-failed"),
        ("BAD digest", "digest-failed"),
        ("digests NOT OK", "digest-failed"),
        ("signatures BAD", "signature-failed"),
    ],
)
@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_failed_signature_and_digest_checks_are_distinct(
    mock_run, _which, tmp_path, output, status
):
    mock_run.return_value = subprocess.CompletedProcess([], 1, output, "")
    result = inspect_signature(tmp_path / "broken.rpm")
    assert result.status == status


@pytest.mark.parametrize(
    ("output", "status"),
    [
        (
            (
                "Header V4 RSA/SHA256 Signature, key ID 1234: NOKEY\n"
                "Header SHA256 digest: BAD (Expected abc != def)\n"
                "Payload SHA256 digest: BAD (Expected abc != def)"
            ),
            "digest-failed",
        ),
        (
            (
                "Header V4 RSA/SHA256 Signature, key ID 1234: NOKEY\n"
                "Header SHA256 digest: OK\n"
                "V4 RSA/SHA256 Signature: BAD"
            ),
            "signature-failed",
        ),
    ],
)
@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_failed_checks_take_precedence_over_unknown_key(
    mock_run, _which, tmp_path, output, status
):
    mock_run.return_value = subprocess.CompletedProcess([], 1, output, "")
    result = inspect_signature(tmp_path / "corrupt-unknown-key.rpm")
    assert result.status == status


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_unknown_key_with_passing_digests_stays_unknown_key(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess(
        [],
        1,
        "Header V4 RSA/SHA256 Signature, key ID 1234: NOKEY\n"
        "Header SHA256 digest: OK\n"
        "Payload SHA256 digest: OK",
        "",
    )
    result = inspect_signature(tmp_path / "unknown-key.rpm")
    assert result.status == "unknown-key"


@patch("rpmdrop.package.shutil.which", return_value=None)
def test_reports_unavailable_signature_tool(_which, tmp_path):
    result = inspect_signature(tmp_path / "unknown.rpm")
    assert result.status == "unavailable"


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_verbose_rpm_output_requires_both_checks_to_pass(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess(
        [],
        0,
        "Header V4 RSA/SHA256 Signature, key ID 1234: OK\n"
        "Header SHA256 digest: OK\nPayload SHA256 digest: OK",
        "",
    )
    result = inspect_signature(tmp_path / "verbose-signed.rpm")
    assert result.status == "trusted"


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_signature_without_digest_success_is_indeterminate(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess(
        [], 0, "Header V4 RSA/SHA256 Signature, key ID 1234: OK", ""
    )
    result = inspect_signature(tmp_path / "incomplete-check.rpm")
    assert result.status == "indeterminate"


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpmkeys")
@patch("rpmdrop.package._run")
def test_digest_only_verbose_output_is_unsigned(mock_run, _which, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess(
        [], 0, "Header SHA256 digest: OK\nPayload SHA256 digest: OK", ""
    )
    result = inspect_signature(tmp_path / "unsigned.rpm")
    assert result.status == "unsigned"


def test_untrusted_statuses_are_blocked():
    assert "trusted" not in BLOCKED_SIGNATURE_STATUSES
    assert "unsigned" not in BLOCKED_SIGNATURE_STATUSES
    assert "unknown-key" not in BLOCKED_SIGNATURE_STATUSES
    assert {
        "digest-failed", "signature-failed", "verification-failed",
        "indeterminate", "unavailable",
    } <= BLOCKED_SIGNATURE_STATUSES


def test_fingerprint_tracks_file_contents(tmp_path: Path):
    rpm = tmp_path / "sample.rpm"
    rpm.write_bytes(b"original")
    first = file_fingerprint(rpm)
    assert first == file_fingerprint(rpm)
    rpm.write_bytes(b"replaced")
    assert file_fingerprint(rpm) != first


@patch("rpmdrop.package.inspect_signature")
def test_identity_check_rejects_changed_signature(mock_signature, tmp_path: Path):
    rpm = tmp_path / "sample.rpm"
    rpm.write_bytes(b"rpm")
    expected = SignatureInfo("trusted", "Trusted", "Verified.", "")
    mock_signature.return_value = SignatureInfo("unsigned", "Unsigned", "Not signed.", "")
    with pytest.raises(PackageInspectionError, match="signature status changed"):
        verify_package_identity(rpm, expected, file_fingerprint(rpm))


@patch("rpmdrop.package.inspect_signature")
def test_identity_check_rejects_changed_file(mock_signature, tmp_path: Path):
    rpm = tmp_path / "sample.rpm"
    rpm.write_bytes(b"original")
    expected = SignatureInfo("trusted", "Trusted", "Verified.", "")
    mock_signature.return_value = expected
    fingerprint = file_fingerprint(rpm)
    rpm.write_bytes(b"replaced")
    with pytest.raises(PackageInspectionError, match="file changed"):
        verify_package_identity(rpm, expected, fingerprint)


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_rejects_rpm_replaced_during_inspection(mock_run, _which, tmp_path: Path):
    rpm_file = tmp_path / "changing.rpm"
    rpm_file.write_bytes(b"original")
    metadata = "sample\x1f1\x1f1\x1fx86_64\x1fsummary\x1fdescription\x1fvendor\x1fpackager\x1fMIT"

    def replace_after_metadata(command):
        if "--provides" in command:
            rpm_file.write_bytes(b"replacement")
        return subprocess.CompletedProcess(command, 0, metadata if "--queryformat" in command else "", "")

    mock_run.side_effect = replace_after_metadata
    with (
        patch(
            "rpmdrop.package.inspect_signature",
            return_value=SignatureInfo("trusted", "Trusted", "Verified.", ""),
        ),
        pytest.raises(PackageInspectionError, match="changed while it was being inspected"),
    ):
        inspect_package(rpm_file)


@patch("rpmdrop.package.shutil.which", return_value="/usr/bin/rpm")
@patch("rpmdrop.package._run")
def test_rejects_rpm_replaced_during_signature_verification(
    mock_run, _which, tmp_path: Path
):
    rpm_file = tmp_path / "changing-during-signature.rpm"
    rpm_file.write_bytes(b"original")
    metadata = (
        "sample\\x1f1\\x1f1\\xx86_64\\x1fsummary\\x1fdescription"
        "\\x1fvendor\\x1fpackager\\x1fMIT"
    )
    mock_run.side_effect = [
        subprocess.CompletedProcess([], 0, metadata, ""),
        subprocess.CompletedProcess([], 0, "", ""),
        subprocess.CompletedProcess([], 0, "", ""),
    ]

    def replace_during_signature(_path):
        rpm_file.write_bytes(b"replacement")
        return SignatureInfo("trusted", "Trusted", "Verified.", "")

    with (
        patch(
            "rpmdrop.package.inspect_signature",
            side_effect=replace_during_signature,
        ),
        pytest.raises(PackageInspectionError, match="changed while it was being inspected"),
    ):
        inspect_package(rpm_file)
