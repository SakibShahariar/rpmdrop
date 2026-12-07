"""Read metadata and signature information from a local RPM file."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

BLOCKED_SIGNATURE_STATUSES = frozenset({
    "digest-failed",
    "signature-failed",
    "verification-failed",
    "indeterminate",
    "unavailable",
})


class PackageInspectionError(RuntimeError):
    """Raised when a package cannot be inspected."""


@dataclass(frozen=True, slots=True)
class SignatureInfo:
    status: str
    summary: str
    explanation: str
    details: str


@dataclass(frozen=True, slots=True)
class PackageInfo:
    path: Path
    name: str
    version: str
    release: str
    architecture: str
    summary: str
    description: str
    vendor: str
    packager: str
    license: str
    signature: SignatureInfo
    requirements: tuple[str, ...]
    provides: tuple[str, ...]
    requirements_error: str | None
    provides_error: str | None
    fingerprint: str = ""


_SEPARATOR = "\x1f"
_QUERY_FIELDS = (
    "%{NAME}", "%{VERSION}", "%{RELEASE}", "%{ARCH}", "%{SUMMARY}",
    "%{DESCRIPTION}", "%{VENDOR}", "%{PACKAGER}", "%{LICENSE}",
)
_QUERY_FORMAT = _SEPARATOR.join(_QUERY_FIELDS)


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command, check=False, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20,
        )
    except FileNotFoundError as error:
        raise PackageInspectionError(
            f"Required system tool '{command[0]}' was not found."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise PackageInspectionError("RPM inspection timed out.") from error


def inspect_package(package_path: str | Path) -> PackageInfo:
    """Inspect an RPM without installing it or changing the system."""
    path = Path(package_path).expanduser().resolve()
    if path.suffix.lower() != ".rpm":
        raise PackageInspectionError("The selected file does not have an .rpm extension.")
    if not path.is_file():
        raise PackageInspectionError("The selected RPM file does not exist.")
    if not os.access(path, os.R_OK):
        raise PackageInspectionError("The selected RPM file is not readable.")
    rpm = shutil.which("rpm")
    if rpm is None:
        raise PackageInspectionError("The 'rpm' command is not installed.")

    # Capture the bytes before querying metadata/signatures.  A second hash at
    # the end prevents metadata from one file version being paired with the
    # fingerprint of a replacement that appeared during inspection.
    initial_fingerprint = file_fingerprint(path)
    result = _run([rpm, "-qp", "--queryformat", _QUERY_FORMAT, str(path)])
    if result.returncode != 0:
        raise PackageInspectionError(result.stderr.strip() or "rpm could not read this package.")
    fields = result.stdout.split(_SEPARATOR)
    if len(fields) != len(_QUERY_FIELDS):
        raise PackageInspectionError("The RPM returned incomplete package metadata.")

    requirements_result = _run([rpm, "-qp", "--requires", str(path)])
    requirements_error = None
    if requirements_result.returncode != 0:
        requirements = ()
        requirements_error = (
            requirements_result.stderr.strip() or "Could not read package requirements."
        )
    else:
        requirements = tuple(
            line.strip()
            for line in requirements_result.stdout.splitlines()
            if line.strip()
        )

    provides_result = _run([rpm, "-qp", "--provides", str(path)])
    provides_error = None
    if provides_result.returncode != 0:
        provides = ()
        provides_error = (
            provides_result.stderr.strip() or "Could not read package capabilities."
        )
    else:
        provides = tuple(
            line.strip()
            for line in provides_result.stdout.splitlines()
            if line.strip()
        )

    # Verify the signature before the final fingerprint. Otherwise the file
    # could be replaced after the last hash, causing signature information
    # from different bytes to be returned alongside the original fingerprint.
    signature = inspect_signature(path)
    final_fingerprint = file_fingerprint(path)
    if final_fingerprint != initial_fingerprint:
        raise PackageInspectionError(
            "The RPM file changed while it was being inspected. Try inspecting it again."
        )

    return PackageInfo(
        path=path, name=fields[0] or "Unknown", version=fields[1] or "Unknown",
        release=fields[2] or "Unknown", architecture=fields[3] or "Unknown",
        summary=fields[4] or "No summary provided",
        description=fields[5] or "No description provided",
        vendor=fields[6] or "Unknown", packager=fields[7] or "Unknown",
        license=fields[8] or "Unknown", signature=signature,
        requirements=requirements,
        provides=provides,
        requirements_error=requirements_error,
        provides_error=provides_error,
        fingerprint=initial_fingerprint,
    )


def file_fingerprint(package_path: str | Path) -> str:
    """Return a SHA-256 fingerprint of the RPM bytes that were inspected."""
    path = Path(package_path).expanduser().resolve()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_package_identity(
    package_path: str | Path,
    expected_signature: SignatureInfo | None,
    expected_fingerprint: str,
) -> SignatureInfo:
    """Re-check the signature and file identity before acting on an inspected RPM.

    The trust decision shown to the user is only meaningful if the file on disk
    is still the file that was inspected. This re-runs the signature check and
    hashes the file bytes, raising when either no longer matches the preview.
    """
    path = Path(package_path).expanduser().resolve()
    signature = inspect_signature(path)
    if expected_signature is not None and (
        signature.status != expected_signature.status
        or signature.summary != expected_signature.summary
    ):
        raise PackageInspectionError(
            "Package signature status changed since inspection. Review this package again."
        )
    if expected_fingerprint and file_fingerprint(path) != expected_fingerprint:
        raise PackageInspectionError(
            "The RPM file changed on disk since inspection. Review this package again."
        )
    return signature


def inspect_signature(package_path: Path) -> SignatureInfo:
    """Classify RPM digest integrity separately from signing-key trust."""
    tool = shutil.which("rpmkeys") or shutil.which("rpm")
    if tool is None:
        return SignatureInfo(
            "unavailable",
            "Signature verification unavailable",
            "Install the RPM tooling to check package signatures and digests.",
            "",
        )

    try:
        result = _run([tool, "--checksig", "--verbose", str(package_path)])
    except PackageInspectionError as error:
        return SignatureInfo(
            "unavailable",
            "Signature verification unavailable",
            str(error),
            "",
        )

    output = (result.stdout + result.stderr).strip()
    lowered = output.lower()

    # Failure checks run before the unknown-key check: rpmkeys reports one line
    # per check, so a corrupted package signed with an unimported key produces
    # both a NOKEY line and a BAD line. A failed digest or signature must win,
    # otherwise such a package would pass as merely unknown-key (installable).
    if any(marker in lowered for marker in (
        "bad signature", "signatures bad", "signatures not ok", "signature not ok",
        "signature verification failed",
    )) or any(
        "signature" in line and (": bad" in line or "not ok" in line)
        for line in lowered.splitlines()
    ):
        return SignatureInfo(
            "signature-failed",
            "Package signature verification failed",
            "The cryptographic signature did not verify. Do not install this package.",
            output,
        )
    if any(marker in lowered for marker in (
        "bad digest", "digests bad", "digest bad", "digests not ok",
        "digest not ok", "digest verification failed",
    )) or any(
        "digest" in line and (": bad" in line or "not ok" in line)
        for line in lowered.splitlines()
    ):
        return SignatureInfo(
            "digest-failed",
            "Package digest verification failed",
            "The package contents may be corrupted or altered. Do not install this package.",
            output,
        )
    if "nokey" in lowered or "not trusted" in lowered or "nottrusted" in lowered:
        return SignatureInfo(
            "unknown-key",
            "Signed with an unknown or untrusted key",
            "The signing key is missing or not trusted by the RPM key database. Verify "
            "the publisher and key fingerprint independently before considering installation.",
            output,
        )
    if result.returncode != 0:
        return SignatureInfo(
            "verification-failed",
            "RPM verification failed",
            "RPM could not complete verification. Treat this package as unverified.",
            output or "rpmkeys returned an error without details.",
        )
    digest_lines = [line for line in lowered.splitlines() if "digest" in line]
    signature_lines = [line for line in lowered.splitlines() if "signature" in line]
    combined_success = (
        "digests signatures ok" in lowered or "digests signature ok" in lowered
    )
    digest_ok = combined_success or "digests ok" in lowered or any(
        line.rstrip().endswith(": ok") for line in digest_lines
    )
    signature_ok = combined_success or "signatures ok" in lowered or any(
        line.rstrip().endswith(": ok") for line in signature_lines
    )
    if digest_ok and signature_ok:
        return SignatureInfo(
            "trusted",
            "Signature verified with a trusted key",
            "The package signature and file digests both passed verification.",
            output,
        )
    if digest_ok and not signature_ok:
        return SignatureInfo(
            "unsigned",
            "Unsigned package",
            "The file digests passed, but no cryptographic signature was confirmed. "
            "Digest integrity does not establish who published the package.",
            output,
        )
    return SignatureInfo(
        "indeterminate",
        "Signature status could not be determined",
        "RPM returned an ambiguous verification result. Treat this package as unverified.",
        output or "No verification details were returned.",
    )
