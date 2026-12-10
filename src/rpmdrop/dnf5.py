"""DNF5 daemon integration for read-only local RPM transaction resolution.

The daemon resolves dependencies and returns structured transaction items.
This module never calls Goal.do_transaction(), so resolving a preview cannot
install or remove packages.
"""

from __future__ import annotations

import importlib
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rpmdrop.package import (
    BLOCKED_SIGNATURE_STATUSES,
    PackageInspectionError,
    SignatureInfo,
    file_fingerprint,
    inspect_signature,
    verify_package_identity,
)


class TransactionResolutionError(RuntimeError):
    """Raised when DNF5 cannot resolve a local RPM transaction."""


class TransactionExecutionError(RuntimeError):
    """Raised when a confirmed DNF5 transaction cannot be executed."""


@dataclass(frozen=True, slots=True)
class TransactionItem:
    action: str
    reason: str
    name: str
    epoch: str
    version: str
    release: str
    architecture: str
    repository: str
    download_size: int
    install_size: int


@dataclass(frozen=True, slots=True)
class TransactionPreview:
    package_path: Path
    items: tuple[TransactionItem, ...]
    warnings: tuple[str, ...]
    session_path: str
    signature: SignatureInfo | None = None
    fingerprint: str = ""


def transaction_is_safe_for_compact_install(preview: TransactionPreview) -> bool:
    """Only bypass detailed review for warning-free transactions without removals."""
    removal_actions = {"remove", "erase", "obsolete", "obsoleted", "replaced"}
    return (
        bool(preview.items)
        and not preview.warnings
        and all(item.action.lower() not in removal_actions for item in preview.items)
        and preview.signature is not None
        and preview.signature.status not in BLOCKED_SIGNATURE_STATUSES
    )


def _dbus_module() -> Any:
    try:
        return importlib.import_module("dbus")
    except ImportError as error:
        raise TransactionResolutionError(
            "Python D-Bus bindings are unavailable. Install the system dbus-python package."
        ) from error


def _execution_dbus_module() -> Any:
    """Acquire dbus-python with an execution-specific error type."""
    try:
        return _dbus_module()
    except TransactionResolutionError as error:
        raise TransactionExecutionError(str(error)) from error


def _items_from_raw(raw_items: Any) -> tuple[TransactionItem, ...]:
    items: list[TransactionItem] = []
    for object_type, action, reason, _attributes, package in raw_items:
        if str(object_type).lower() != "package":
            continue
        values = dict(package)
        items.append(
            TransactionItem(
                action=str(action),
                reason=str(reason),
                name=str(values.get("name", "Unknown")),
                epoch=str(values.get("epoch", "0")),
                version=str(values.get("version", "Unknown")),
                release=str(values.get("release", "Unknown")),
                architecture=str(values.get("arch", "Unknown")),
                repository=str(values.get("repo_id", "")),
                download_size=int(values.get("package_size", 0)),
                install_size=int(values.get("install_size", 0)),
            )
        )
    return tuple(items)


def _goal_for_session(dbus: Any, session_path: str) -> tuple[Any, Any]:
    bus_name = "org.rpm.dnf.v0"
    bus = dbus.SystemBus()
    session_object = bus.get_object(bus_name, session_path)
    goal = dbus.Interface(session_object, dbus_interface=f"{bus_name}.Goal")
    return bus, goal


def _inspect_package_identity(path: Path) -> tuple[SignatureInfo, str]:
    """Capture a consistent signature and fingerprint for a local RPM."""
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


def resolve_local_rpm(
    package_path: str | Path,
    *,
    expected_signature: SignatureInfo | None = None,
    expected_fingerprint: str = "",
    capture_identity: bool = False,
) -> TransactionPreview:
    """Resolve a local RPM with dnf5daemon without executing the transaction.

    When requested, capture signature and file identity here while the DNF5
    session starts. This avoids the full descriptive RPM metadata query in the
    compact Files installer. Supplied identity values are always re-checked.
    """
    path = Path(package_path).expanduser().resolve()
    if path.suffix.lower() != ".rpm" or not path.is_file():
        raise TransactionResolutionError("Choose an existing local .rpm file.")
    dbus = _dbus_module()
    bus_name = "org.rpm.dnf.v0"
    object_path = "/" + bus_name.replace(".", "/")
    session_path = None
    try:
        bus = dbus.SystemBus()
        session_manager = dbus.Interface(
            bus.get_object(bus_name, object_path),
            dbus_interface=f"{bus_name}.SessionManager",
        )
        # Repository initialization can be the slowest part of opening a
        # DNF5 session. Run the file identity check concurrently with it.
        verified_signature = expected_signature
        verified_fingerprint = expected_fingerprint
        if expected_signature is not None or expected_fingerprint or capture_identity:
            with ThreadPoolExecutor(max_workers=1) as executor:
                if capture_identity and expected_signature is None and not expected_fingerprint:
                    identity_check = executor.submit(_inspect_package_identity, path)
                else:
                    identity_check = executor.submit(
                        verify_package_identity,
                        path,
                        expected_signature,
                        expected_fingerprint,
                    )
                session_path = session_manager.open_session(
                    dbus.Dictionary({}, signature="sv")
                )
                try:
                    identity = identity_check.result()
                    if capture_identity and expected_signature is None and not expected_fingerprint:
                        verified_signature, verified_fingerprint = identity
                except (PackageInspectionError, OSError) as error:
                    raise TransactionResolutionError(str(error)) from error
        else:
            session_path = session_manager.open_session(
                dbus.Dictionary({}, signature="sv")
            )
        session_object = bus.get_object(bus_name, session_path)
        rpm = dbus.Interface(
            session_object,
            dbus_interface=f"{bus_name}.rpm.Rpm",
        )
        goal = dbus.Interface(
            session_object,
            dbus_interface=f"{bus_name}.Goal",
        )

        # Loading a local RPM through the daemon may require Polkit
        # authorization. This queues a goal only; it does not execute it.
        rpm.install(
            [str(path)],
            dbus.Dictionary({}, signature="sv"),
        )
        raw_items, result = goal.resolve(
            dbus.Dictionary({"allow_erasing": True}, signature="sv")
        )
        warnings: tuple[str, ...] = ()
        if int(result) == 2:
            problems = tuple(str(problem) for problem in goal.get_transaction_problems_string())
            raise TransactionResolutionError(
                "\n".join(problems) or "DNF5 could not resolve this transaction."
            )
        if int(result) == 1:
            warnings = tuple(
                str(problem) for problem in goal.get_transaction_problems_string()
            )
        elif int(result) != 0:
            raise TransactionResolutionError(
                f"DNF5 returned an unknown transaction resolution status: {result}"
            )

        items = _items_from_raw(raw_items)
        if not items and not warnings:
            raise TransactionResolutionError(
                "DNF5 resolved an empty transaction. Nothing will be installed."
            )
        return TransactionPreview(
            path,
            items,
            warnings,
            str(session_path),
            verified_signature,
            verified_fingerprint,
        )
    except TransactionResolutionError:
        if session_path is not None:
            with suppress(Exception):
                session_manager.close_session(dbus.ObjectPath(str(session_path)))
        raise
    except Exception as error:
        if session_path is not None:
            with suppress(Exception):
                session_manager.close_session(dbus.ObjectPath(str(session_path)))
        message = str(error)
        dbus_name = getattr(error, "get_dbus_name", lambda: "")()
        if dbus_name == "org.freedesktop.DBus.Error.ServiceUnknown" or "ServiceUnknown" in message:
            raise TransactionResolutionError(
                "The DNF5 daemon is unavailable. Install the dnf5daemon-server package "
                "and make sure its system D-Bus service is available."
            ) from error
        raise TransactionResolutionError(
            f"DNF5 transaction resolution failed: {message}"
        ) from error



def execute_transaction(
    preview: TransactionPreview,
    progress_callback: Any | None = None,
    state: dict[str, bool] | None = None,
    completion_timeout: float = 60.0,
) -> None:
    """Revalidate and execute the exact previewed DNF5 goal after user approval."""
    if not preview.items:
        raise TransactionExecutionError("The preview contains no package changes to install.")
    receivers: list[tuple[Any, str, str]] = []
    completion_state: dict[str, bool | None] = {"success": None}
    completion_event = threading.Event()
    transaction_started = False
    try:
        dbus = _execution_dbus_module()
        if preview.signature is not None or preview.fingerprint:
            try:
                verify_package_identity(
                    preview.package_path, preview.signature, preview.fingerprint
                )
            except (PackageInspectionError, OSError) as error:
                raise TransactionExecutionError(
                    f"The package changed since it was previewed: {error}"
                ) from error
        bus, goal = _goal_for_session(dbus, preview.session_path)
        raw_items, result = goal.resolve(
            dbus.Dictionary({"allow_erasing": True}, signature="sv")
        )
        if int(result) == 2:
            problems = tuple(str(problem) for problem in goal.get_transaction_problems_string())
            raise TransactionExecutionError(
                "\n".join(problems) or "DNF5 could not revalidate the transaction."
            )
        if int(result) not in (0, 1):
            raise TransactionExecutionError(
                f"DNF5 returned an unknown transaction status: {result}"
            )
        current_warnings = ()
        if int(result) == 1:
            current_warnings = tuple(
                str(problem) for problem in goal.get_transaction_problems_string()
            )
        if current_warnings != preview.warnings:
            raise TransactionExecutionError(
                "DNF5 warnings changed since the preview. Review a new preview "
                "before installing."
            )
        current_items = _items_from_raw(raw_items)
        if current_items != preview.items:
            raise TransactionExecutionError(
                "The DNF5 transaction changed since the preview. Review a new preview "
                "before installing."
            )

        if progress_callback is not None:
            def report(prefix: str, has_progress: bool = True, has_subject: bool = False):
                def handler(_session, *values):
                    fraction = None
                    if has_progress and len(values) >= 2:
                        try:
                            processed = float(values[-2])
                            total = float(values[-1])
                            if total > 0:
                                fraction = max(0.0, min(1.0, processed / total))
                        except (TypeError, ValueError):
                            fraction = None
                    if has_progress and len(values) >= 2:
                        subject = f" {values[0]}" if has_subject and values else ""
                        message = f"{prefix}{subject} ({values[-2]}/{values[-1]})"
                    else:
                        detail = " ".join(str(value) for value in values)
                        message = f"{prefix}: {detail}" if detail else prefix
                    progress_callback(message, fraction)
                return handler

            signal_handlers = (
                ("transaction_elem_progress", "Preparing", True, True),
                ("transaction_transaction_progress", "Preparing transaction packages", True, False),
                ("transaction_action_progress", "Processing", True, True),
            )
            for signal_name, prefix, has_progress, has_subject in signal_handlers:
                handler = report(prefix, has_progress, has_subject)
                bus.add_signal_receiver(
                    handler,
                    signal_name=signal_name,
                    dbus_interface="org.rpm.dnf.v0.rpm.Rpm",
                    path=preview.session_path,
                )
                receivers.append((handler, "org.rpm.dnf.v0.rpm.Rpm", signal_name))

            def action_started(_session, nevra, _action, _total):
                progress_callback(f"Starting package action: {nevra}", None)

            def download_progress(_session, download_id, total, downloaded):
                fraction = None
                if int(total) > 0:
                    fraction = max(0.0, min(1.0, int(downloaded) / int(total)))
                progress_callback(
                    f"Downloading {download_id} ({downloaded}/{total} bytes)",
                    fraction,
                )

            bus.add_signal_receiver(
                download_progress,
                signal_name="download_progress",
                dbus_interface="org.rpm.dnf.v0.Base",
                path=preview.session_path,
            )
            receivers.append((download_progress, "org.rpm.dnf.v0.Base", "download_progress"))

            bus.add_signal_receiver(
                action_started,
                signal_name="transaction_action_start",
                dbus_interface="org.rpm.dnf.v0.rpm.Rpm",
                path=preview.session_path,
            )
            receivers.append((action_started, "org.rpm.dnf.v0.rpm.Rpm", "transaction_action_start"))

        def transaction_before_begin(_session, *_values):
            nonlocal transaction_started
            transaction_started = True
            if state is not None:
                state["rpm_transaction_started"] = True
            if progress_callback is not None:
                progress_callback("Starting RPM transaction", None)

        bus.add_signal_receiver(
            transaction_before_begin,
            signal_name="transaction_before_begin",
            dbus_interface="org.rpm.dnf.v0.rpm.Rpm",
            path=preview.session_path,
        )
        receivers.append(
            (transaction_before_begin, "org.rpm.dnf.v0.rpm.Rpm", "transaction_before_begin")
        )

        def transaction_completed(_session, success):
            completion_state["success"] = bool(success)
            if state is not None:
                state["completed"] = bool(success)
            completion_event.set()
            if progress_callback is not None:
                progress_callback(
                    "RPM transaction completed." if success else "RPM transaction failed.",
                    1.0 if success else None,
                )

        bus.add_signal_receiver(
            transaction_completed,
            signal_name="transaction_after_complete",
            dbus_interface="org.rpm.dnf.v0.rpm.Rpm",
            path=preview.session_path,
        )
        receivers.append((transaction_completed, "org.rpm.dnf.v0.rpm.Rpm", "transaction_after_complete"))

        if progress_callback is not None:
            progress_callback("Requesting authorization and starting the transaction", None)
        goal.do_transaction(
            dbus.Dictionary({"interactive": True}, signature="sv"),
            timeout=3600,
        )
        # The completion signal is delivered on the GTK main loop, while this
        # call runs on a worker thread. Wait for the signal rather than reading
        # a shared field immediately after the D-Bus method reply.
        if not completion_event.wait(timeout=completion_timeout):
            # do_transaction() has already returned, so this wait only covers
            # delivery of the completion signal. If it never arrives the final
            # state is unknown — the transaction may still have completed —
            # so flag it instead of letting callers record a plain failure.
            if state is not None:
                state["outcome_unknown"] = True
            raise TransactionExecutionError(
                "DNF5 did not confirm the final outcome of the RPM transaction. "
                "The transaction may still be running or may have completed; "
                "check the installed packages before trying again."
            )
        if completion_state["success"] is False:
            raise TransactionExecutionError(
                "The DNF5 daemon reported that the RPM transaction did not complete."
            )
    except TransactionExecutionError:
        raise
    except Exception as error:
        # A D-Bus error after transaction_before_begin is not proof that the
        # RPM operation failed. The daemon may have committed changes before
        # the connection was lost. Prefer a completion signal if one arrived;
        # otherwise surface an explicitly unknown outcome to prevent blind retry.
        if completion_event.is_set():
            if completion_state["success"] is True:
                return
            if completion_state["success"] is False:
                raise TransactionExecutionError(
                    "The DNF5 daemon reported that the RPM transaction did not complete."
                ) from error
        elif transaction_started or (state is not None and state.get("rpm_transaction_started")):
            if state is not None:
                state["outcome_unknown"] = True
            raise TransactionExecutionError(
                "DNF5 did not confirm the final outcome of the RPM transaction. "
                "The D-Bus connection failed after the RPM transaction started; "
                "the operation may have completed. Check installed packages before retrying."
            ) from error
        raise TransactionExecutionError(
            f"DNF5 installation failed: {error}"
        ) from error
    finally:
        if "bus" in locals():
            for handler, interface, signal_name in receivers:
                with suppress(dbus.DBusException):
                    bus.remove_signal_receiver(
                        handler,
                        signal_name=signal_name,
                        dbus_interface=interface,
                        path=preview.session_path,
                    )


def cancel_transaction(preview: TransactionPreview) -> tuple[bool, str]:
    """Ask DNF5 to cancel an active download phase, if cancellation is still possible."""
    try:
        dbus = _execution_dbus_module()
        _bus, goal = _goal_for_session(dbus, preview.session_path)
        success, message = goal.cancel()
        return bool(success), str(message)
    except Exception as error:
        raise TransactionExecutionError(
            f"Could not cancel the DNF5 transaction: {error}"
        ) from error



def close_session(preview: TransactionPreview) -> bool:
    """Release a DNF5 daemon session after preview cancellation or completion."""
    try:
        dbus = _execution_dbus_module()
        bus_name = "org.rpm.dnf.v0"
        object_path = "/" + bus_name.replace(".", "/")
        bus = dbus.SystemBus()
        manager = dbus.Interface(
            bus.get_object(bus_name, object_path),
            dbus_interface=f"{bus_name}.SessionManager",
        )
        return bool(manager.close_session(dbus.ObjectPath(preview.session_path)))
    except Exception as error:
        raise TransactionExecutionError(
            f"Could not close the DNF5 session: {error}"
        ) from error


def classify_transaction_error(error: str) -> tuple[str, str, str]:
    """Return a stable category, user-facing title, and explanation."""
    lowered = error.strip().lower()
    categories = (
        (
            "outcome-unknown",
            "Transaction outcome unknown",
            (
                "DNF5 did not confirm whether the transaction completed. "
                "Check the installed packages before trying again."
            ),
            ("did not confirm the final outcome",),
        ),
        (
            "authorization",
            "Authorization denied",
            (
                "RpmDrop could not obtain permission to apply this transaction. "
                "Approve the DNF5 authentication prompt and try again."
            ),
            (
                "notauthorized",
                "not authorized",
                "authorization denied",
                "access denied",
                "polkit",
            ),
        ),
        (
            "disk-space",
            "Not enough disk space",
            (
                "The transaction could not continue because the system reported "
                "insufficient disk space."
            ),
            ("no space left", "not enough space", "insufficient space", "disk space"),
        ),
        (
            "network",
            "Network error",
            (
                "DNF5 could not complete a required network operation. "
                "Check your connection and try again."
            ),
            (
                "could not resolve host",
                "network is unreachable",
                "connection timed out",
                "failed to download",
            ),
        ),
        (
            "repository",
            "Repository error",
            (
                "DNF5 could not use one of the configured software repositories. "
                "Check repository availability and configuration."
            ),
            ("repository", "repo metadata", "no enabled repos", "repomd.xml"),
        ),
        (
            "package-conflict",
            "Package conflict",
            (
                "The requested transaction conflicts with packages or files "
                "already present on the system."
            ),
            ("file conflicts", "package conflict", "conflicting requests", "conflict"),
        ),
        (
            "dependency",
            "Dependency error",
            (
                "DNF5 could not find a consistent set of package dependencies "
                "for this transaction."
            ),
            ("nothing provides", "dependency", "requires ", "cannot install"),
        ),
    )
    for category, title, explanation, markers in categories:
        if any(marker in lowered for marker in markers):
            return category, title, explanation
    return (
        "generic",
        "Installation failed",
        (
            "DNF5 could not complete the package transaction. "
            "Review the diagnostic details below."
        ),
    )


def install_result_presentation(
    error: str | None,
    *,
    cancelled: bool = False,
    cancel_after_rpm_started: bool = False,
    history_error: str | None = None,
) -> tuple[str, str, bool]:
    """Return the result dialog's (title, message, is_error) for a finished install.

    Pure presentation logic for the window's installation-finished callback,
    kept here so every outcome — including a plain transaction failure — is
    covered by unit tests instead of only by the GTK smoke test.
    """
    if error is None:
        title = "Installation completed"
        message = "The DNF5 daemon confirmed that the package transaction completed."
        is_error = False
    elif cancelled:
        title = "Installation cancelled"
        message = (
            "The cancellation was requested and DNF5 did not confirm a completed "
            "RPM transaction. Check the installed packages before trying again."
        )
        is_error = False
    else:
        _category, title, summary = classify_transaction_error(error)
        if cancel_after_rpm_started:
            message = (
                "Cancellation was requested after the RPM transaction had started. "
                "DNF5 cannot cancel that phase; the transaction result below is "
                f"authoritative.\n\n{summary}\n\nDiagnostic details:\n{error}"
            )
        else:
            message = f"{summary}\n\nDiagnostic details:\n{error}"
        is_error = True
    if history_error:
        message += f"\n\nHistory could not be saved: {history_error}"
    return title, message, is_error
