"""The shares and guest links of nextime 0.6.0 under the module teilen, without loss: the rows stay as they were (the
module's levels are nextime's names), and the module's routes, the routes of before and the guest's address show the
same people, levels, days and address. Plus what the module changes in nextime: no address of others in the routes of
before, a mail for a new share, the feature ``shares`` for the app.

Counter-checks (run once by hand, each red): a store that maps ``busy`` to ``read``; a store that forgets ``since``; a
store that hashes the token another way (the old address dies); the old people search handing out the address again.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Account, Calendar, CalendarShare, GuestLink, Source
from app.security import encrypt_secret, hash_token
from app.services import settings_service
from app.services.shares import TOKEN_CONTEXT
from app.vendor.nexpost import testing

from .calendar_helpers import make_calendar
from .conftest import make_account, new_client
from .test_time29 import pair

SINCE = datetime(2026, 11, 22, 18, 30, tzinfo=UTC)
TOKEN = "Bestand-0.6.0-guest-token-of-32-chars"


def _as_0_6_0(owner: Account, calendar_id: int, people: dict[str, Account]) -> int:
    """What 0.6.0 left in the database: shares of each level and a guest link with a last day, written as its own
    services wrote them (token as SHA-256 and sealed with ``guest-link``). Returns the iCloud calendar's id."""
    with SessionLocal() as db:
        source = Source(account_id=owner.id, kind="icloud", identity="bestand-icloud", server="https://caldav.example.com/")
        db.add(source)
        db.flush()
        work = Calendar(owner_id=owner.id, dav_name="bestand-work", name="Arbeit", source_id=source.id)
        db.add(work)
        db.flush()
        db.add_all([
            CalendarShare(calendar_id=calendar_id, account_id=people["ben"].id, right="edit", created_at=SINCE),
            CalendarShare(calendar_id=calendar_id, account_id=people["cleo"].id, right="read",
                          created_at=SINCE + timedelta(minutes=5)),
            CalendarShare(calendar_id=work.id, account_id=people["ben"].id, right="busy", created_at=SINCE),
            GuestLink(calendar_id=calendar_id, token_hash=hash_token(TOKEN), token_enc=encrypt_secret(TOKEN, TOKEN_CONTEXT),
                      created_by=owner.id, created_at=SINCE, expires_at=datetime(2999, 1, 1, tzinfo=UTC),
                      expires_on="2998-12-31"),
        ])
        settings_service.save(db, {"share_links": True}, commit=False)
        db.commit()
        return work.id


def _rows() -> list[tuple[int, int, str]]:
    with SessionLocal() as db:
        return sorted((row.calendar_id, row.account_id, row.right) for row in db.scalars(select(CalendarShare)))


def test_the_shares_and_the_guest_link_of_0_6_0_stay_and_read_the_same(client: TestClient, operator: Account) -> None:
    family = make_calendar(client, "Familie")
    people = {"ben": make_account("ben"), "cleo": make_account("cleo")}
    work = _as_0_6_0(operator, family, people)
    before = _rows()

    answer = client.get(f"/api/sharing/calendar/{family}")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert [(row["person"]["id"], row["level"]) for row in body["people"]] == [(people["ben"].id, "edit"),
                                                                                (people["cleo"].id, "read")]
    assert datetime.fromisoformat(body["people"][0]["since"]) == SINCE
    assert body["levels"] == ["read", "edit"] and body["owner"]["id"] == operator.id
    link = body["guest"]["link"]
    assert link["url"].endswith(f"://testserver/abo/{TOKEN}") and link["feed"].endswith(f"/abo/{TOKEN}.ics")
    assert link["expires_on"] == "2998-12-31" and link["readable"] and link["holds"]
    assert datetime.fromisoformat(link["since"]) == SINCE

    busy = client.get(f"/api/sharing/calendar/{work}").json()
    assert busy["levels"] == ["busy", "read"] and busy["guest"]["offered"] is False
    assert [(row["person"]["id"], row["level"]) for row in busy["people"]] == [(people["ben"].id, "busy")]

    # The routes of before (contract 0.9) still answer, with the same people and rights.
    old = client.get(f"/api/calendars/{family}/sharing").json()
    assert [(row["id"], row["right"]) for row in old["people"]] == [(people["ben"].id, "edit"),
                                                                     (people["cleo"].id, "read")]
    assert old["link"]["url"] == link["url"]

    # The guest's address of before opens, and the people of before still see the calendars.
    with TestClient(client.app) as guest:
        assert guest.get(f"/api/guest/{TOKEN}").status_code == 200
    ben = new_client(people["ben"])
    seen = {row["id"]: row for row in ben.get("/api/calendars").json()["calendars"]}
    assert family in seen and work in seen
    # Reading changed nothing in the database.
    assert _rows() == before


def test_the_routes_of_before_name_no_address_and_find_by_the_whole_one_only(client: TestClient,
                                                                             operator: Account) -> None:
    make_account("dora")
    found = client.get("/api/shares/people", params={"q": "dora"}).json()["people"]
    assert [person["email"] for person in found] == [""]
    assert client.get("/api/shares/people", params={"q": "dora@example"}).json()["people"] == []
    assert len(client.get("/api/shares/people", params={"q": "DORA@example.com"}).json()["people"]) == 1
    family = make_calendar(client, "Familie")
    dora = client.get("/api/shares/people", params={"q": "dora"}).json()["people"][0]
    with testing.catch_mail() as caught:
        shared = client.put(f"/api/calendars/{family}/sharing/{dora['id']}", json={"right": "read"})
    assert shared.status_code == 200, shared.text
    assert all(person["email"] == "" for person in shared.json()["people"])
    assert [(letter.kind, letter.to) for letter in caught.letters] == [("share", "dora@example.com")]
    assert "den Kalender „Familie“" in caught.letters[0].text or "the calendar “Familie”" in caught.letters[0].text


def test_the_routes_of_before_keep_their_codes(client: TestClient, operator: Account) -> None:
    family = make_calendar(client, "Familie")
    ben = make_account("ben")
    wrong = client.put(f"/api/calendars/{family}/sharing/{ben.id}", json={"right": "busy"})
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "invalid_right"
    mine = client.put(f"/api/calendars/{family}/sharing/{operator.id}", json={"right": "read"})
    assert mine.status_code == 422 and mine.json()["detail"]["code"] == "share_self"
    nobody = client.put(f"/api/calendars/{family}/sharing/999999", json={"right": "read"})
    assert nobody.status_code == 404 and nobody.json()["detail"]["code"] == "person_not_found"
    past = client.put(f"/api/calendars/{family}/guest-link", json={"expires_on": "2000-01-01"})
    assert past.status_code == 422 and past.json()["detail"]["code"] == "date_past"


def test_the_app_names_shares_and_shares_through_the_modules_routes(client: TestClient, operator: Account) -> None:
    device = pair(client)
    family = make_calendar(client, "Familie")
    ben = make_account("ben")
    with TestClient(client.app, base_url="https://testserver") as phone:
        headers = {"Authorization": f"Bearer {device['token']}"}
        assert "shares" in phone.get("/api/app/1/hello").json()["features"]
        people = phone.get("/api/app/1/sharing/people", headers=headers).json()["people"]
        assert ben.id in [person["id"] for person in people] and "@" not in str(people)
        shared = phone.put(f"/api/app/1/sharing/calendar/{family}/people/{ben.id}", json={"level": "edit"},
                           headers=headers)
        assert shared.status_code == 200, shared.text
        # The browser's cookie opens no way of the app, the device's token none of the browser.
        assert client.get(f"/api/app/1/sharing/calendar/{family}").status_code == 401
        assert phone.get(f"/api/sharing/calendar/{family}", headers=headers).status_code == 401
    assert (family, ben.id, "edit") in _rows()


def test_a_calendar_in_the_trash_keeps_its_shares_for_its_way_back(client: TestClient, operator: Account) -> None:
    """teilen 0.1.1 lets people leave a thing in the trash where the app lists their shares; nextime lists none there:
    the shares wait for the calendar's way back (TIME-23), as before the module."""
    family = make_calendar(client, "Familie")
    ben = make_account("ben")
    assert client.put(f"/api/sharing/calendar/{family}/people/{ben.id}", json={"level": "read"}).status_code == 200
    assert client.delete(f"/api/calendars/{family}").status_code == 200
    with new_client(ben) as theirs:
        left = theirs.delete(f"/api/sharing/calendar/{family}/people/{ben.id}")
    assert left.status_code == 404 and left.json()["detail"]["code"] == "share_not_found"
    assert (family, ben.id, "read") in _rows()
