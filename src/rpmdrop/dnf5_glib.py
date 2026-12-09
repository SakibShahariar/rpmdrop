"""GLib-native DNF5 daemon adapter for Nautilus.

Nautilus embeds Python, and dbus-python method calls made from its worker
threads can silently miss replies. GDBus is thread-safe, so this adapter uses
Gio.DBusConnection.call_sync for methods and Gio.DBusConnection.signal_subscribe
for signals. Signal handlers run on the thread that subscribes (the Files main
thread) and publish completion through a threading.Event.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from rpmdrop.dnf5 import (
    TransactionExecutionError,
    TransactionPreview,
    TransactionResolutionError,
    _items_from_raw,
)

BUS_NAME = "org.rpm.dnf.v0"
MANAGER_PATH = "/org/rpm/dnf/v0"
IFACE_MANAGER = f"{BUS_NAME}.SessionManager"
IFACE_GOAL = f"{BUS_NAME}.Goal"
IFACE_RPM = f"{BUS_NAME}.rpm.Rpm"
IFACE_BASE = f"{BUS_NAME}.Base"

ProgressCallback = Callable[[str, float | None], None]


def _call(
    connection: Gio.DBusConnection,
    path: str,
    interface: str,
    method: str,
    parameters: GLib.Variant | None = None,
    reply_type: str | None = None,
    timeout_ms: int = 180_000,
) -> Any:
    try:
        return connection.call_sync(
            BUS_NAME,
            path,
            interface,
            method,
            parameters,
            GLib.VariantType(reply_type) if reply_type is not None else None,
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
        )
    except GLib.Error as error:
        raise TransactionExecutionError(f"DNF5 D-Bus call {method} failed: {error.message}") from error


def _options(values: dict[str, bool]) -> GLib.Variant:
    return GLib.Variant("(a{sv})", ({key: GLib.Variant("b", value) for key, value in values.items()},))


_CACHE: dict[str, Gio.DBusConnection] = {}


def _connection() -> Gio.DBusConnection:
    """Return one shared bus connection; DNF5 ties sessions to their creator."""
    if "connection" not in _CACHE:
        try:
            _CACHE["connection"] = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error as error:
            raise TransactionExecutionError(
                f"System D-Bus unavailable: {error.message}"
            ) from error
    return _CACHE["connection"]


def ensure_connection() -> Gio.DBusConnection:
    """Create the shared connection now; callers must invoke this on the
    thread whose main loop should dispatch signals (the Files main thread).
    A connection created in a worker thread binds to that thread's context,
    which never iterates, so transaction signals would be lost."""
    return _connection()


def open_session() -> str:
    connection = _connection()
    result = _call(connection, MANAGER_PATH, IFACE_MANAGER, "open_session", _options({}), "(o)")
    return str(result[0])


def _close_session_path(session_path: str) -> bool:
    result = _call(
        _connection(),
        MANAGER_PATH,
        IFACE_MANAGER,
        "close_session",
        GLib.Variant("(o)", (session_path,)),
        "(b)",
    )
    return bool(result[0])


def close_session(preview: TransactionPreview) -> bool:
    return _close_session_path(preview.session_path)


def resolve_local_rpm(package_path: str) -> TransactionPreview:
    """Resolve a local RPM without executing the transaction."""
    session_path = open_session()
    connection = _connection()
    try:
        _call(
            connection,
            session_path,
            IFACE_RPM,
            "install",
            GLib.Variant("(asa{sv})", ([str(package_path)], {})),
        )
        raw_items, result = _call(
            connection,
            session_path,
            IFACE_GOAL,
            "resolve",
            _options({"allow_erasing": True}),
            "(a(sssa{sv}a{sv})u)",
        )
        status = int(result)
        warnings: tuple[str, ...] = ()
        if status == 2:
            problems = _call(
                connection, session_path, IFACE_GOAL, "get_transaction_problems_string",
                reply_type="(as)",
            )[0]
            raise TransactionResolutionError(
                "\n".join(str(problem) for problem in problems)
                or "DNF5 could not resolve this transaction."
            )
        if status == 1:
            problems = _call(
                connection, session_path, IFACE_GOAL, "get_transaction_problems_string",
                reply_type="(as)",
            )[0]
            warnings = tuple(str(problem) for problem in problems)
        elif status != 0:
            raise TransactionResolutionError(f"DNF5 returned an unknown resolution status: {status}")
        items = _items_from_raw(raw_items)
        if not items and not warnings:
            raise TransactionResolutionError("DNF5 resolved an empty transaction.")
        return TransactionPreview(Path(package_path), items, warnings, session_path)
    except Exception:
        try:
            _close_session_path(session_path)
        except TransactionExecutionError:
            pass
        raise


def subscribe(
    preview: TransactionPreview,
    state: dict[str, bool],
    progress_callback: ProgressCallback | None = None,
) -> tuple[threading.Event, list[int]]:
    """Subscribe to DNF5 signals. Must be called on the Files main thread."""
    connection = _connection()
    event = threading.Event()
    handles: list[int] = []

    def handler(callback: Callable[[tuple], None]):
        def wrapped(
            _connection: Gio.DBusConnection,
            _sender: str,
            _path: str,
            _interface: str,
            _signal: str,
            parameters: GLib.Variant,
            _user_data: Any,
        ) -> None:
            callback(parameters.unpack())

        return wrapped

    def completed(values: tuple) -> None:
        state["completed"] = bool(values[1])
        event.set()
        if progress_callback:
            progress_callback(
                "RPM transaction completed." if values[1] else "RPM transaction failed.",
                1.0 if values[1] else None,
            )

    def before_begin(values: tuple) -> None:
        state["rpm_transaction_started"] = True
        if progress_callback:
            progress_callback("Starting RPM transaction", None)

    def progress(prefix: str, with_subject: bool = False):
        def callback(values: tuple) -> None:
            if progress_callback is None:
                return
            processed, total = values[-2], values[-1]
            fraction = None
            if total:
                fraction = max(0.0, min(1.0, float(processed) / float(total)))
            subject = f" {values[1]}" if with_subject and len(values) > 1 else ""
            progress_callback(f"{prefix}{subject} ({processed}/{total})", fraction)

        return callback

    def download(values: tuple) -> None:
        if progress_callback is None:
            return
        download_id, total, downloaded = values[1], values[2], values[3]
        fraction = max(0.0, min(1.0, float(downloaded) / float(total))) if total else None
        progress_callback(
            f"Downloading {download_id} ({downloaded}/{total} bytes)", fraction
        )

    subscriptions = (
        (IFACE_RPM, "transaction_after_complete", handler(completed)),
        (IFACE_RPM, "transaction_before_begin", handler(before_begin)),
        (IFACE_RPM, "transaction_elem_progress", handler(progress("Preparing", True))),
        (IFACE_RPM, "transaction_transaction_progress", handler(progress("Transaction"))),
        (IFACE_RPM, "transaction_action_progress", handler(progress("Processing", True))),
        (IFACE_RPM, "transaction_action_start", handler(
            lambda values: progress_callback and progress_callback(
                f"Starting package action: {values[1]}", None
            )
        )),
        (IFACE_BASE, "download_progress", handler(download)),
    )
    for interface, name, callback in subscriptions:
        handles.append(
            connection.signal_subscribe(
                BUS_NAME, interface, name, preview.session_path, None,
                Gio.DBusSignalFlags.NONE, callback, None,
            )
        )
    return event, handles


def unsubscribe(handles: list[int]) -> None:
    connection = _connection()
    for handle in handles:
        try:
            connection.signal_unsubscribe(handle)
        except GLib.Error:
            pass


def execute_transaction(
    preview: TransactionPreview,
    event: threading.Event,
    completion_timeout: float = 60.0,
) -> None:
    """Execute a previewed transaction. Call from a worker thread."""
    connection = _connection()
    try:
        _call(
            connection,
            preview.session_path,
            IFACE_GOAL,
            "do_transaction",
            _options({"interactive": True}),
            timeout_ms=3_600_000,
        )
        if not event.wait(completion_timeout):
            raise TransactionExecutionError(
                "DNF5 did not confirm the final transaction outcome."
            )
    finally:
        unsubscribe([])


def cancel_transaction(preview: TransactionPreview) -> tuple[bool, str]:
    connection = _connection()
    result = _call(connection, preview.session_path, IFACE_GOAL, "cancel", reply_type="(bs)")
    return bool(result[0]), str(result[1])
