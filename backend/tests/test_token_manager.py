import pytest

import app.integrations.core.token_manager as tm
from app.integrations.core.permission_policy import NotConnectedError

CAL_SCOPE = "https://www.googleapis.com/auth/calendar.events"


class _Resp:
    def __init__(self, status_code, payload=None, text="ok"):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError("raise_for_status should not be reached in this test")

    def json(self):
        return self._payload


def test_get_access_token_refreshes(app, make_user, connect_account, monkeypatch):
    user = make_user()
    account = connect_account(user, [CAL_SCOPE], refresh_token="r1")
    monkeypatch.setattr(tm.requests, "post",
                        lambda *a, **k: _Resp(200, {"access_token": "fresh-at", "expires_in": 3600}))
    assert tm.get_access_token(account) == "fresh-at"
    # second call is served from cache (no exception even if post would fail)
    monkeypatch.setattr(tm.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("cached")))
    assert tm.get_access_token(account) == "fresh-at"


def test_invalid_grant_marks_revoked(app, make_user, connect_account, monkeypatch):
    user = make_user()
    account = connect_account(user, [CAL_SCOPE], refresh_token="r1")
    monkeypatch.setattr(tm.requests, "post", lambda *a, **k: _Resp(400, text="invalid_grant"))
    with pytest.raises(NotConnectedError):
        tm.get_access_token(account)
    assert account.connection_status == "revoked"


def test_revoke_account_deletes_row(app, make_user, connect_account, monkeypatch):
    from app.integrations.core import permission_policy as pp
    from app.models import ConnectedAccount

    user = make_user()
    connect_account(user, [CAL_SCOPE], refresh_token="r1")
    monkeypatch.setattr(tm.requests, "post", lambda *a, **k: _Resp(200))
    tm.revoke_account(pp.get_connected_account(user))
    assert ConnectedAccount.query.filter_by(user_id=user.id).first() is None
