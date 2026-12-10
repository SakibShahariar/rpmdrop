import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from rpmdrop.dnf5 import (
    TransactionExecutionError,
    TransactionItem,
    TransactionPreview,
    TransactionResolutionError,
    cancel_transaction,
    classify_transaction_error,
    close_session,
    execute_transaction,
    install_result_presentation,
    resolve_local_rpm,
)
from rpmdrop.package import PackageInspectionError, SignatureInfo


class FakeDBus:
    DBusException = RuntimeError
    ObjectPath = str

    class Dictionary(dict):
        def __init__(self, value, signature):
            super().__init__(value)
            self.signature = signature

    def __init__(self, result=0, items=None, problems=()):
        self.bus = MagicMock()
        self.session_manager = MagicMock()
        self.session_manager.open_session.return_value = "/session/1"
        self.rpm = MagicMock()
        self.goal = MagicMock()
        self.goal.resolve.return_value = (items or [], result)
        self.goal.get_transaction_problems_string.return_value = problems
        self.interfaces = [
            self.session_manager,
            self.rpm,
            self.goal,
        ]

    def SystemBus(self):
        return self.bus

    def Interface(self, _object, dbus_interface):
        if dbus_interface.endswith("SessionManager"):
            return self.session_manager
        if dbus_interface.endswith("rpm.Rpm"):
            return self.rpm
        return self.goal


def make_package():
    return {
        "name": "example",
        "epoch": "0",
        "version": "2.0",
        "release": "3.fc44",
        "arch": "x86_64",
        "repo_id": "fedora",
        "package_size": 1024,
        "install_size": 4096,
    }


def test_requires_existing_rpm_file(tmp_path: Path):
    with pytest.raises(TransactionResolutionError, match="existing local"):
        resolve_local_rpm(tmp_path / "missing.rpm")


def test_reports_missing_python_dbus(tmp_path: Path):
    rpm = tmp_path / "example.rpm"
    rpm.write_bytes(b"rpm")
    with (
        patch("rpmdrop.dnf5._dbus_module", side_effect=TransactionResolutionError("missing")),
        pytest.raises(TransactionResolutionError, match="missing"),
    ):
        resolve_local_rpm(rpm)


def test_returns_structured_transaction_without_executing(tmp_path: Path):
    rpm_file = tmp_path / "example with spaces.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[
        ("package", "Install", "User", {}, make_package()),
        ("package", "Install", "Dependency", {}, {
            **make_package(), "name": "dependency", "repo_id": "updates"
        }),
    ])
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)

    assert [item.name for item in preview.items] == ["example", "dependency"]
    assert preview.items[0].action == "Install"
    assert preview.items[1].reason == "Dependency"
    assert preview.items[0].download_size == 1024
    fake.goal.resolve.assert_called_once()
    assert fake.goal.resolve.call_args.args[0]["allow_erasing"] is True
    assert not hasattr(fake.goal, "do_transaction") or not fake.goal.do_transaction.called


def test_reports_missing_dnf5_daemon(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus()
    fake.bus.get_object.side_effect = RuntimeError("ServiceUnknown")
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionResolutionError, match="dnf5daemon-server"),
    ):
        resolve_local_rpm(rpm_file)


def test_reports_solver_problems(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(result=2, problems=["Unsatisfied dependency: missing-lib"])
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionResolutionError, match="missing-lib"),
    ):
        resolve_local_rpm(rpm_file)


def test_preserves_solver_warnings(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(
        result=1,
        items=[("package", "Install", "User", {}, make_package())],
        problems=["A repository warning"],
    )
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
    assert preview.warnings == ("A repository warning",)



def test_executes_only_after_revalidating_preview(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])

    def confirm_transaction(*_args, **_kwargs):
        receiver = fake.bus.add_signal_receiver.call_args.args[0]
        receiver("/session/1", True)

    fake.goal.do_transaction.side_effect = confirm_transaction
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview)

    assert preview.session_path == "/session/1"
    assert fake.goal.resolve.call_count == 2
    assert all(
        call.args[0]["allow_erasing"] is True
        for call in fake.goal.resolve.call_args_list
    )
    fake.goal.do_transaction.assert_called_once()


def test_requires_dnf5_completion_confirmation(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    state: dict[str, bool] = {}
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionExecutionError, match="did not confirm the final outcome"),
    ):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview, state=state, completion_timeout=0.01)
    # An unconfirmed outcome is unknown, not a plain failure: callers use this
    # flag to avoid recording the transaction as "failed" in history.
    assert state.get("outcome_unknown") is True


def test_dbus_disconnect_after_rpm_transaction_begins_is_unknown(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    state: dict[str, bool] = {}

    def disconnect_after_begin(*_args, **_kwargs):
        before_begin = next(
            call.args[0]
            for call in fake.bus.add_signal_receiver.call_args_list
            if call.kwargs.get("signal_name") == "transaction_before_begin"
        )
        before_begin("/session/1")
        raise RuntimeError("D-Bus connection lost")

    fake.goal.do_transaction.side_effect = disconnect_after_begin
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionExecutionError, match="did not confirm the final outcome"),
    ):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview, state=state)

    assert state["rpm_transaction_started"] is True
    assert state["outcome_unknown"] is True


def test_dbus_disconnect_after_begin_is_unknown_without_optional_state(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])

    def disconnect_after_begin(*_args, **_kwargs):
        before_begin = next(
            call.args[0]
            for call in fake.bus.add_signal_receiver.call_args_list
            if call.kwargs.get("signal_name") == "transaction_before_begin"
        )
        before_begin("/session/1")
        raise RuntimeError("D-Bus connection lost")

    fake.goal.do_transaction.side_effect = disconnect_after_begin
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionExecutionError, match="did not confirm the final outcome"),
    ):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview)


def test_completion_signal_success_wins_over_late_dbus_error(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    state: dict[str, bool] = {}

    def disconnect_after_completion(*_args, **_kwargs):
        receivers = {
            call.kwargs.get("signal_name"): call.args[0]
            for call in fake.bus.add_signal_receiver.call_args_list
        }
        receivers["transaction_before_begin"]("/session/1")
        receivers["transaction_after_complete"]("/session/1", True)
        raise RuntimeError("D-Bus connection closed after completion")

    fake.goal.do_transaction.side_effect = disconnect_after_completion
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview, state=state)

    assert state["rpm_transaction_started"] is True
    assert state["completed"] is True
    assert "outcome_unknown" not in state


def test_refuses_execution_when_transaction_changed(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    initial = [("package", "Install", "User", {}, make_package())]
    changed_package = {**make_package(), "version": "9.9"}
    fake = FakeDBus(items=initial)
    fake.goal.resolve.side_effect = [
        (initial, 0),
        ([("package", "Install", "User", {}, changed_package)], 0),
    ]
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        with pytest.raises(TransactionExecutionError, match="transaction changed"):
            execute_transaction(preview)
    fake.goal.do_transaction.assert_not_called()


def test_cancel_requests_dnf5_goal_cancellation(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    fake.goal.cancel.return_value = (True, "")
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        result = cancel_transaction(preview)
    assert result == (True, "")


def test_reports_dnf5_progress_fraction(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    progress = []
    fake.goal.do_transaction.side_effect = lambda *_args, **_kwargs: fake.bus.add_signal_receiver.call_args.args[0]("/session/1", True)
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(
            preview,
            progress_callback=lambda message, fraction: progress.append((message, fraction)),
        )

    handlers = [
        entry.args[0] for entry in fake.bus.add_signal_receiver.call_args_list
    ]
    handlers[0]("/session/1", "example-2.0-3.fc44.x86_64", 2, 4)
    assert progress[0] == ("Requesting authorization and starting the transaction", None)
    assert progress[-1] == ("Preparing example-2.0-3.fc44.x86_64 (2/4)", 0.5)


def test_refuses_execution_when_dnf5_warnings_change(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    items = [("package", "Install", "User", {}, make_package())]
    fake = FakeDBus(items=items)
    fake.goal.resolve.side_effect = [(items, 0), (items, 1)]
    fake.goal.get_transaction_problems_string.return_value = ["New repository warning"]
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        with pytest.raises(TransactionExecutionError, match="warnings changed"):
            execute_transaction(preview)
    fake.goal.do_transaction.assert_not_called()


def test_reports_failed_rpm_transaction_completion(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])

    def fail_transaction(*_args, **_kwargs):
        completed = fake.bus.add_signal_receiver.call_args_list[-1].args[0]
        completed("/session/1", False)

    fake.goal.do_transaction.side_effect = fail_transaction
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionExecutionError, match="did not complete"),
    ):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview, progress_callback=lambda _message, _fraction: None)



def test_closes_dnf5_session(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    fake.session_manager.close_session.return_value = True
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        assert close_session(preview) is True
    fake.session_manager.close_session.assert_called_once_with("/session/1")


def test_reports_download_byte_progress(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    progress = []
    fake.goal.do_transaction.side_effect = lambda *_args, **_kwargs: fake.bus.add_signal_receiver.call_args.args[0]("/session/1", True)
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(
            preview,
            progress_callback=lambda message, fraction: progress.append((message, fraction)),
        )
    download_receiver = next(
        entry for entry in fake.bus.add_signal_receiver.call_args_list
        if entry.kwargs.get("signal_name") == "download_progress"
    )
    assert download_receiver.kwargs["dbus_interface"] == "org.rpm.dnf.v0.Base"
    download_handler = download_receiver.args[0]
    download_handler("/session/1", "example.rpm", 100, 50)
    assert progress[0] == ("Requesting authorization and starting the transaction", None)
    assert progress[-1] == ("Downloading example.rpm (50/100 bytes)", 0.5)



def test_unregisters_signal_receivers_with_matching_filters(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])

    def complete(*_args, **_kwargs):
        completion = next(
            call.args[0]
            for call in fake.bus.add_signal_receiver.call_args_list
            if call.kwargs.get("signal_name") == "transaction_after_complete"
        )
        completion("/session/1", True)

    fake.goal.do_transaction.side_effect = complete
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(
            preview,
            progress_callback=lambda _message, _fraction: None,
        )

    registered = fake.bus.add_signal_receiver.call_args_list
    removed = fake.bus.remove_signal_receiver.call_args_list
    assert len(removed) == len(registered)
    for add_call, remove_call in zip(registered, removed, strict=True):
        assert remove_call.args[0] is add_call.args[0]
        assert remove_call.kwargs == {
            "signal_name": add_call.kwargs["signal_name"],
            "dbus_interface": add_call.kwargs["dbus_interface"],
            "path": preview.session_path,
        }


def test_empty_preview_cannot_be_executed():
    preview = TransactionPreview(
        package_path=Path("/tmp/empty.rpm"),
        items=(),
        warnings=("No package changes",),
        session_path="/session/1",
    )
    with pytest.raises(TransactionExecutionError, match="no package changes"):
        execute_transaction(preview)



@pytest.mark.parametrize(
    ("message", "expected_category"),
    [
        ("NotAuthorized: PolicyKit denied request", "authorization"),
        ("No space left on device", "disk-space"),
        ("Could not resolve host mirror.example", "network"),
        ("Failed to download repomd.xml", "network"),
        ("No enabled repositories", "repository"),
        ("File conflicts with an existing package", "package-conflict"),
        ("Nothing provides libexample.so.1", "dependency"),
        ("Unexpected daemon error", "generic"),
        (
            "DNF5 did not confirm the final outcome of the RPM transaction.",
            "outcome-unknown",
        ),
    ],
)
def test_classifies_transaction_failures(message, expected_category):
    category, title, explanation = classify_transaction_error(message)
    assert category == expected_category
    assert title
    assert explanation


def test_install_result_presentation_for_success():
    title, message, is_error = install_result_presentation(None)
    assert title == "Installation completed"
    assert "confirmed" in message
    assert is_error is False


def test_install_result_presentation_for_cancellation():
    title, _message, is_error = install_result_presentation(
        "cancelled by user", cancelled=True
    )
    assert title == "Installation cancelled"
    assert is_error is False


def test_install_result_presentation_for_plain_failure():
    # Regression test: a plain failure (no cancellation involved) must produce
    # an error dialog payload, not fall through with an unbound message.
    title, message, is_error = install_result_presentation(
        "Nothing provides libexample.so.1"
    )
    assert title == "Dependency error"
    assert "Diagnostic details:\nNothing provides libexample.so.1" in message
    assert is_error is True


def test_install_result_presentation_for_unknown_outcome():
    title, message, is_error = install_result_presentation(
        "DNF5 did not confirm the final outcome of the RPM transaction. "
        "The transaction may still be running or may have completed; "
        "check the installed packages before trying again."
    )
    assert title == "Transaction outcome unknown"
    assert "did not confirm whether the transaction completed" in message
    assert is_error is True


def test_install_result_presentation_for_authorization_denial():
    title, _message, is_error = install_result_presentation(
        "NotAuthorized: PolicyKit denied request"
    )
    assert title == "Authorization denied"
    assert is_error is True


def test_install_result_presentation_for_cancel_after_rpm_started():
    title, message, is_error = install_result_presentation(
        "Unexpected daemon error", cancel_after_rpm_started=True
    )
    assert title == "Installation failed"
    assert message.startswith("Cancellation was requested after the RPM transaction")
    assert is_error is True


def test_install_result_presentation_appends_history_error():
    _title, message, _is_error = install_result_presentation(
        None, history_error="disk full"
    )
    assert message.endswith("History could not be saved: disk full")
    _title, message, _is_error = install_result_presentation(
        "Unexpected daemon error", history_error="disk full"
    )
    assert message.endswith("History could not be saved: disk full")



def test_closes_session_when_dependency_resolution_fails(tmp_path: Path):
    rpm_file = tmp_path / "broken.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(result=2, problems=["Unsatisfied dependency"])
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionResolutionError, match="Unsatisfied dependency"),
    ):
        resolve_local_rpm(rpm_file)
    fake.session_manager.close_session.assert_called_once_with("/session/1")


def test_closes_session_when_resolution_returns_no_changes(tmp_path: Path):
    rpm_file = tmp_path / "empty.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(result=0, items=[])
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionResolutionError, match="empty transaction"),
    ):
        resolve_local_rpm(rpm_file)
    fake.session_manager.close_session.assert_called_once_with("/session/1")


def test_closes_session_when_dbus_resolution_raises(tmp_path: Path):
    rpm_file = tmp_path / "unavailable.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus()
    fake.goal.resolve.side_effect = RuntimeError("daemon disconnected")
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        pytest.raises(TransactionResolutionError, match="daemon disconnected"),
    ):
        resolve_local_rpm(rpm_file)
    fake.session_manager.close_session.assert_called_once_with("/session/1")


def make_preview(rpm_file: Path) -> TransactionPreview:
    item = TransactionItem(
        action="Install", reason="User", name="example", epoch="0",
        version="2.0", release="3.fc44", architecture="x86_64",
        repository="fedora", download_size=1024, install_size=4096,
    )
    return TransactionPreview(rpm_file, (item,), (), "/session/1")


def test_missing_dbus_module_is_an_execution_error_everywhere(tmp_path: Path):
    preview = make_preview(tmp_path / "example.rpm")
    with patch("rpmdrop.dnf5._dbus_module", side_effect=TransactionResolutionError("missing")):
        with pytest.raises(TransactionExecutionError, match="missing"):
            execute_transaction(preview, completion_timeout=0.01)
        with pytest.raises(TransactionExecutionError, match="missing"):
            cancel_transaction(preview)
        with pytest.raises(TransactionExecutionError, match="missing"):
            close_session(preview)


def test_resolves_identity_check_concurrently_with_session_startup(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    verification_started = threading.Event()
    allow_verification_to_finish = threading.Event()

    def verify_identity(*_args):
        verification_started.set()
        assert allow_verification_to_finish.wait(timeout=2)

    def open_session(*_args):
        assert verification_started.wait(timeout=2)
        allow_verification_to_finish.set()
        return "/session/1"

    fake.session_manager.open_session.side_effect = open_session
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        patch("rpmdrop.dnf5.verify_package_identity", side_effect=verify_identity),
    ):
        preview = resolve_local_rpm(rpm_file, expected_fingerprint="abcdef")

    assert preview.session_path == "/session/1"
    fake.goal.resolve.assert_called_once()


def test_resolve_aborts_when_file_identity_changed(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus()
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        patch("rpmdrop.dnf5.verify_package_identity", side_effect=PackageInspectionError("changed")),
        pytest.raises(TransactionResolutionError, match="changed"),
    ):
        resolve_local_rpm(rpm_file, expected_fingerprint="abcdef")
    fake.session_manager.close_session.assert_called_once_with("/session/1")



def test_compact_resolution_captures_signature_and_fingerprint_during_session_startup(
    tmp_path: Path,
):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    signature = SignatureInfo("trusted", "Trusted", "Verified.", "")
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        patch(
            "rpmdrop.dnf5._inspect_package_identity",
            return_value=(signature, "fingerprint"),
        ) as inspect_identity,
    ):
        preview = resolve_local_rpm(rpm_file, capture_identity=True)

    inspect_identity.assert_called_once_with(rpm_file.resolve())
    assert preview.signature == signature
    assert preview.fingerprint == "fingerprint"


def test_compact_resolution_closes_session_when_identity_capture_fails(
    tmp_path: Path,
):
    rpm_file = tmp_path / "changed.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus()
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        patch(
            "rpmdrop.dnf5._inspect_package_identity",
            side_effect=PackageInspectionError("file changed"),
        ),
        pytest.raises(TransactionResolutionError, match="file changed"),
    ):
        resolve_local_rpm(rpm_file, capture_identity=True)
    fake.session_manager.close_session.assert_called_once_with("/session/1")

def test_execute_rechecks_file_identity_before_transaction(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    preview = replace(make_preview(rpm_file), fingerprint="abcdef")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])
    with (
        patch("rpmdrop.dnf5._dbus_module", return_value=fake),
        patch(
            "rpmdrop.dnf5.verify_package_identity",
            side_effect=PackageInspectionError("package swapped"),
        ),
        pytest.raises(TransactionExecutionError, match="changed since it was previewed"),
    ):
        execute_transaction(preview, completion_timeout=0.01)
    fake.goal.resolve.assert_not_called()
    fake.goal.do_transaction.assert_not_called()


def test_state_reports_rpm_transaction_and_completion_boundaries(tmp_path: Path):
    rpm_file = tmp_path / "example.rpm"
    rpm_file.write_bytes(b"rpm")
    fake = FakeDBus(items=[("package", "Install", "User", {}, make_package())])

    def complete(*_args, **_kwargs):
        handlers = {
            call.kwargs["signal_name"]: call.args[0]
            for call in fake.bus.add_signal_receiver.call_args_list
        }
        handlers["transaction_before_begin"]("/session/1")
        handlers["transaction_after_complete"]("/session/1", True)

    fake.goal.do_transaction.side_effect = complete
    state: dict[str, bool] = {}
    with patch("rpmdrop.dnf5._dbus_module", return_value=fake):
        preview = resolve_local_rpm(rpm_file)
        execute_transaction(preview, state=state)

    assert state == {"rpm_transaction_started": True, "completed": True}
