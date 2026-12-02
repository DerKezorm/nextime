"""The mail "X shared Y with you" in nextime (shared module teilen 0.1.3, decision 8): on from the start, each person
switches it off on My account › Notifications (``PUT /api/reminders/share-mail``), kept beside the other choices in
``Account.preferences["share_mail"]``; ``GET /api/reminders`` names it and what keeps it from going out. The contract
(``tests/nexteilen/test_nexteilen_mail.py``) proves the mail itself; here nextime's own part.

Counter-checks (run once by hand, each red): ``TeilenStore.share_mail`` left out (the contract and the last test here);
``share_mail`` reading a missing choice as off; the route writing ``reminders_not_double`` instead.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import Account
from app.services import settings_service
from app.services.teilen_store import TeilenStore
from app.vendor.nexpost import testing

from .calendar_helpers import make_calendar
from .conftest import make_account, new_client


def _preferences(account_id: int) -> dict:
    with SessionLocal() as db:
        row = db.get(Account, account_id)
        assert row is not None
        return dict(row.preferences or {})


def test_the_mail_of_a_share_is_on_until_switched_off_and_only_the_choice_is_kept(client: TestClient,
                                                                                operator: Account) -> None:
    first = client.get("/api/reminders").json()
    assert first["share_mail"] is True
    assert "share_mail" not in _preferences(operator.id)

    off = client.put("/api/reminders/share-mail", json={"on": False})
    assert off.status_code == 200, off.text
    assert off.json()["share_mail"] is False
    # A switch of its own: "Nicht doppelt" stays as it was.
    assert off.json()["not_double"] is True
    assert _preferences(operator.id) == {"share_mail": False}
    assert client.get("/api/reminders").json()["share_mail"] is False

    # Changing "Nicht doppelt" leaves the mail of a share alone, and the other way round.
    client.put("/api/reminders", json={"not_double": False})
    assert _preferences(operator.id) == {"share_mail": False, "reminders_not_double": False}
    assert client.put("/api/reminders/share-mail", json={"on": True}).json()["share_mail"] is True
    assert _preferences(operator.id) == {"share_mail": True, "reminders_not_double": False}


def test_the_switch_needs_a_signed_in_account_and_a_yes_or_no(client: TestClient, operator: Account) -> None:
    with new_client() as stranger:
        assert stranger.put("/api/reminders/share-mail", json={"on": False}).status_code == 401
    assert client.put("/api/reminders/share-mail", json={"on": "maybe"}).status_code == 422
    assert client.put("/api/reminders/share-mail", json={}).status_code == 422
    assert "share_mail" not in _preferences(operator.id)


def test_the_area_says_what_keeps_the_mail_from_going_out(client: TestClient, operator: Account) -> None:
    assert client.get("/api/reminders").json()["share_mail_blocked"] == "server"
    with SessionLocal() as db:
        settings_service.save(db, {"smtp_host": "mail.example.com", "smtp_from": "nextime@example.com"})
    assert client.get("/api/reminders").json()["share_mail_blocked"] == ""
    with SessionLocal() as db:
        row = db.get(Account, operator.id)
        assert row is not None
        row.email_confirmed = False
        db.commit()
    assert client.get("/api/reminders").json()["share_mail_blocked"] == "address"


def test_a_person_who_switched_it_off_gets_no_mail_and_still_the_calendar(client: TestClient,
                                                                         operator: Account) -> None:
    family = make_calendar(client, "Familie")
    ben, cleo = make_account("ben"), make_account("cleo")
    with new_client(ben) as as_ben:
        assert as_ben.put("/api/reminders/share-mail", json={"on": False}).status_code == 200
    with SessionLocal() as db:
        store = TeilenStore(db)
        assert store.share_mail(ben.id) is False
        assert store.share_mail(cleo.id) is True
        # Nobody by that id: nothing to switch off, the module's own checks decide.
        assert store.share_mail(999999) is True
    with testing.catch_mail() as caught:
        for person in (ben, cleo):
            answer = client.put(f"/api/sharing/calendar/{family}/people/{person.id}", json={"level": "read"})
            assert answer.status_code == 200, answer.text
    assert [(letter.kind, letter.to) for letter in caught.letters] == [("share", "cleo@example.com")]
    with new_client(ben) as as_ben:
        assert family in {row["id"] for row in as_ben.get("/api/calendars").json()["calendars"]}
