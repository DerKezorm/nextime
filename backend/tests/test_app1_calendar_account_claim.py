"""A calendar account set up on the device before the app (``/api/app/1`` 0.9, follow-up 4; TIMEIOS-20 AC-13):
the app takes it over, and from then on the server sends that device no alarms, as for one set up from the app."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import Account, Device, utcnow
from app.services import devices as dav_devices
from app.services import reminders

from .conftest import make_account
from .test_time29 import _fresh, call, pair  # noqa: F401


def calendar_account(account_id: int, name: str, platform: str, used: bool = True) -> int:
    """A device of the calendar account as the profile from the browser makes it, signed in once (or not)."""
    with SessionLocal() as db:
        owner = db.get(Account, account_id)
        assert owner is not None
        row, _password, _token = dav_devices.create(db, owner, name)
        row.platform = platform
        row.last_used_at = utcnow() - timedelta(hours=1) if used else None
        db.commit()
        return row.id


def linked_to(device_id: int) -> int | None:
    with SessionLocal() as db:
        row = db.get(Device, device_id)
        return row.app_device_id if row is not None else None


def test_the_one_calendar_account_of_this_kind_is_taken_and_reminds_no_more(client: TestClient,
                                                                            account: Account) -> None:
    phone_profile = calendar_account(account.id, "Mikas iPhone (Profil)", "iphone")
    pad_profile = calendar_account(account.id, "Mikas iPad (Profil)", "ipad")
    with SessionLocal() as db:
        assert "iphone" in reminders.apple_devices(db, account.id)
    device = pair(client)
    assert call("GET", "/me", device["token"]).json()["calendar_account"] is None
    taken = call("POST", "/calendar-account/claim", device["token"], json={})
    assert taken.status_code == 200, taken.text
    assert taken.json()["calendar_account"]["id"] == phone_profile
    assert taken.json()["calendar_account"]["set_up"] is True
    assert linked_to(phone_profile) == int(device["device"]["id"]) and linked_to(pad_profile) is None
    assert call("GET", "/me", device["token"]).json()["calendar_account"]["id"] == phone_profile
    # Apple Calendar on that iPhone gets no alarms any more: it no longer counts as a device that reminds.
    with SessionLocal() as db:
        assert reminders.apple_devices(db, account.id) == {"ipad"}


def test_several_fitting_ask_the_person_and_the_choice_counts(client: TestClient, account: Account) -> None:
    older = calendar_account(account.id, "Altes iPhone", "iphone")
    newer = calendar_account(account.id, "Neues iPhone", "ios")
    calendar_account(account.id, "Nie angemeldet", "iphone", used=False)
    device = pair(client)
    asked = call("POST", "/calendar-account/claim", device["token"], json={})
    assert asked.status_code == 409
    assert asked.json()["detail"]["code"] == "calendar_account_choose"
    assert sorted(row["id"] for row in asked.json()["detail"]["devices"]) == sorted([older, newer])
    assert linked_to(older) is None and linked_to(newer) is None
    chosen = call("POST", "/calendar-account/claim", device["token"], json={"device_id": older})
    assert chosen.status_code == 200 and chosen.json()["calendar_account"]["id"] == older
    assert linked_to(newer) is None


def test_none_of_another_kind_another_account_or_taken_already(client: TestClient, account: Account) -> None:
    calendar_account(account.id, "Mikas iPad (Profil)", "ipad")
    other = make_account("ben")
    bens = calendar_account(other.id, "Bens iPhone", "iphone")
    device = pair(client)
    refused = call("POST", "/calendar-account/claim", device["token"], json={})
    assert refused.status_code == 404
    assert call("POST", "/calendar-account/claim", device["token"], json={"device_id": bens}).status_code == 404
    assert linked_to(bens) is None
    mine = calendar_account(account.id, "Mikas iPhone (Profil)", "iphone")
    second = pair(client, "Zweites iPhone")
    assert call("POST", "/calendar-account/claim", second["token"], json={}).status_code == 200
    # Taken by the other app device: not there for this one.
    assert call("POST", "/calendar-account/claim", device["token"], json={"device_id": mine}).status_code == 404
