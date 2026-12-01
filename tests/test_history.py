import stat
from pathlib import Path

import pytest

from rpmdrop.history import HistoryStore


def test_records_and_lists_recent_operations(tmp_path: Path):
    store = HistoryStore(tmp_path / "data" / "history.sqlite3")
    store.record(
        "success",
        ["Install example-1.0-1.fc44.x86_64", "Install dependency-2.0-1.noarch"],
    )
    store.record("failed", ["Install broken-1.0-1.noarch"], "Missing dependency")

    records = HistoryStore(store.path).list_recent()
    assert len(records) == 2
    assert records[0].status == "failed"
    assert records[0].details == "Missing dependency"
    assert records[1].status == "success"
    assert records[1].packages[0].startswith("Install example")
    assert records[0].created_at.tzinfo is not None


def test_history_is_private_on_posix(tmp_path: Path):
    store = HistoryStore(tmp_path / "private" / "history.sqlite3")
    store.record("success", ["Install example"])
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700


def test_history_rejects_unknown_status(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    with pytest.raises(ValueError, match="Unsupported operation status"):
        store.record("pending", ["Install example"])


def test_history_is_bounded_to_one_hundred_records(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    for index in range(105):
        store.record("success", [f"Install package-{index}"])
    records = store.list_recent(limit=200)
    assert len(records) == 100
    assert records[0].packages == ("Install package-104",)
    assert records[-1].packages == ("Install package-5",)



def test_records_unknown_outcome_status(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    store.record("unknown", ["Install example"], "DNF5 did not confirm the outcome")
    assert store.list_recent()[0].status == "unknown"


def test_default_listing_covers_the_full_history(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    for index in range(60):
        store.record("success", [f"Install package-{index}"])
    assert len(store.list_recent()) == 60


def test_damaged_rows_are_skipped_when_listing(tmp_path: Path):
    import sqlite3

    store = HistoryStore(tmp_path / "history.sqlite3")
    store.record("success", ["Install example"])
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "INSERT INTO operations (created_at, status, packages_json, details)"
            " VALUES (?, ?, ?, ?)",
            ("2026-01-01T00:00:00+00:00", "success", "not json", ""),
        )
        connection.execute(
            "INSERT INTO operations (created_at, status, packages_json, details)"
            " VALUES (?, ?, ?, ?)",
            ("not a timestamp", "success", "[]", ""),
        )
    records = store.list_recent()
    assert len(records) == 1
    assert records[0].status == "success"


def test_records_authorization_denial_and_clears_history(tmp_path: Path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    store.record("authorization-denied", ["Install example"], "Polkit denied authorization")
    assert store.list_recent()[0].status == "authorization-denied"
    store.clear()
    assert store.list_recent() == ()
