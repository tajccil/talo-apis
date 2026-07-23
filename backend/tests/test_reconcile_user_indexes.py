"""Startup reconcile for stale non-sparse subject-id indexes."""
from __future__ import annotations

from app.extensions import reconcile_user_subject_indexes


class _FakeCol:
    def __init__(self, indexes: dict):
        self._indexes = indexes
        self.dropped: list[str] = []
        self.created: list[tuple] = []

    def index_information(self):
        return dict(self._indexes)

    def drop_index(self, name: str):
        self.dropped.append(name)
        self._indexes.pop(name, None)

    def create_index(self, keys, **opts):
        name = opts.get("name") or f"{keys[0][0]}_1"
        self.created.append((name, keys, opts))
        self._indexes[name] = {
            "key": keys,
            "unique": bool(opts.get("unique")),
            "sparse": bool(opts.get("sparse")),
        }
        return name


class _FakeDb:
    def __init__(self, col: _FakeCol):
        self._col = col

    def __getitem__(self, name: str):
        assert name == "users"
        return self._col


def test_reconcile_drops_non_sparse_and_recreates_sparse(monkeypatch):
    col = _FakeCol(
        {
            "google_subject_id_1": {
                "key": [("google_subject_id", 1)],
                "unique": True,
                "sparse": False,
            },
            "microsoft_subject_id_1": {
                "key": [("microsoft_subject_id", 1)],
                "unique": True,
                "sparse": True,
            },
            "email_1": {"key": [("email", 1)], "unique": True},
        }
    )
    monkeypatch.setattr("mongoengine.connection.get_db", lambda: _FakeDb(col))
    reconcile_user_subject_indexes()
    assert col.dropped == ["google_subject_id_1"]
    # google recreated sparse; apple was missing so also created
    created_names = [c[0] for c in col.created]
    assert "google_subject_id_1" in created_names
    assert "apple_subject_id_1" in created_names
    assert col._indexes["google_subject_id_1"]["sparse"] is True


def test_reconcile_noop_when_already_sparse(monkeypatch):
    col = _FakeCol(
        {
            "google_subject_id_1": {
                "key": [("google_subject_id", 1)],
                "unique": True,
                "sparse": True,
            },
            "microsoft_subject_id_1": {
                "key": [("microsoft_subject_id", 1)],
                "unique": True,
                "sparse": True,
            },
            "apple_subject_id_1": {
                "key": [("apple_subject_id", 1)],
                "unique": True,
                "sparse": True,
            },
        }
    )
    monkeypatch.setattr("mongoengine.connection.get_db", lambda: _FakeDb(col))
    reconcile_user_subject_indexes()
    assert col.dropped == []
    assert col.created == []


def test_reconcile_creates_missing_sparse_indexes(monkeypatch):
    col = _FakeCol({"email_1": {"key": [("email", 1)], "unique": True}})
    monkeypatch.setattr("mongoengine.connection.get_db", lambda: _FakeDb(col))
    reconcile_user_subject_indexes()
    assert col.dropped == []
    assert {c[0] for c in col.created} == {
        "google_subject_id_1",
        "microsoft_subject_id_1",
        "apple_subject_id_1",
    }
