"""Die Wege der Mitglieder für die App (``/api/app/1`` 0.9, Feature ``member``, Folge 1): Zweitschriften der Handler
des Browsers mit dem Geräte-Token, und „Weiter zu Google“ mit Rückleitung in die App.

Gegenproben: ein Cookie öffnet keinen Weg der App, ein Geräte-Token keinen des Browsers; der Rückweg von Google ist
nur für das Gerät, das begann.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from app.models import RIGHT_READ, Account
from app.services import google, transfer

from .calendar_helpers import make_calendar
from .conftest import make_account, new_client
from .test_avatars import photo
from .test_time16 import _google_calendar, _set_up, fake, remote  # noqa: F401 - the fixtures
from .test_time24 import ics, vevent
from .test_time29 import _fresh, app_client, bearer, call, pair  # noqa: F401
from .remote_helpers import dav_server, quiet_world  # noqa: F401 - the fixtures


def test_hello_names_member(client: TestClient) -> None:
    with TestClient(client.app) as phone:
        assert "member" in phone.get("/api/app/1/hello").json()["features"]


def test_a_cookie_opens_no_way_of_the_app_and_a_token_none_of_the_browser(client: TestClient,
                                                                          account: Account) -> None:
    device = pair(client)
    # The browser's cookie on the app's address: refused like no token at all.
    assert client.get("/api/app/1/calendars").status_code == 401
    assert client.post("/api/app/1/calendars", json={"name": "Über Cookie"}).status_code == 401
    # The device's token on the browser's address: no session.
    with app_client() as phone:
        assert phone.get("/api/calendars", headers=bearer(device["token"])).status_code == 401
    # A token that is no device's.
    assert call("GET", "/calendars", "ntd_nothing").status_code == 401


def test_calendars_are_made_changed_ordered_and_trashed_from_the_app(client: TestClient, account: Account) -> None:
    device = pair(client)
    made = call("POST", "/calendars", device["token"], json={"name": "Sport", "color": "green"})
    assert made.status_code == 201, made.text
    sport = made.json()["created"]
    other = call("POST", "/calendars", device["token"], json={"name": "Arbeit"}).json()["created"]
    changed = call("PATCH", f"/calendars/{sport}", device["token"], json={"name": "Sport und Spiel", "icon": "house"})
    assert changed.status_code == 200, changed.text
    own = [row for row in client.get("/api/calendars").json()["calendars"] if row["group"] == "own"]
    assert {row["name"] for row in own} >= {"Sport und Spiel", "Arbeit"}
    order = call("PUT", "/calendars/order", device["token"], json={"group": "own", "ids": [other, sport]})
    assert order.status_code == 200, order.text
    own = [row["id"] for row in client.get("/api/calendars").json()["calendars"] if row["group"] == "own"]
    assert own.index(other) < own.index(sport)
    # The browser's rules: an empty name is refused the same way.
    assert call("PATCH", f"/calendars/{sport}", device["token"], json={"name": " "}).json()["detail"]["code"] == \
        client.patch(f"/api/calendars/{sport}", json={"name": " "}).json()["detail"]["code"]
    assert call("DELETE", f"/calendars/{sport}", device["token"]).status_code == 200
    assert sport not in [row["id"] for row in client.get("/api/calendars").json()["calendars"]]
    assert any(item["kind"] == "calendar" and item["id"] == sport
               for item in call("GET", "/trash", device["token"]).json()["items"])


def test_another_members_calendar_stays_closed_to_the_app(client: TestClient, account: Account) -> None:
    hers = make_calendar(client, "Nur meins")
    other = make_account("ben")
    with new_client(other) as ben_browser:
        device = pair(ben_browser, "Bens iPhone")
    assert call("PATCH", f"/calendars/{hers}", device["token"], json={"name": "Weg"}).status_code == 404
    assert call("DELETE", f"/calendars/{hers}", device["token"]).status_code == 404
    assert call("GET", f"/calendars/{hers}/export.ics", device["token"]).status_code == 404


def test_profile_picture_and_display_from_the_app(client: TestClient, account: Account) -> None:
    device = pair(client)
    named = call("PUT", "/profile", device["token"], json={"display_name": "Mika M."})
    assert named.status_code == 200, named.text
    assert client.get("/api/auth/me").json()["display_name"] == "Mika M."
    # The username needs the password, which the app does not send: refused, nothing changed.
    refused = call("PUT", "/profile", device["token"], json={"name": "neuer-name"})
    assert refused.status_code >= 400
    assert client.get("/api/auth/me").json()["name"] == account.name
    shown = call("PUT", "/display", device["token"], json={"week_start": 0, "clock": "12"})
    assert shown.status_code == 200, shown.text
    assert call("GET", "/me", device["token"]).json()["display"]["week_start"] == 0
    assert call("PUT", "/display", device["token"], json={"clock": "7"}).status_code == 422
    set_picture = call("PUT", "/avatar", device["token"], content=photo())
    assert set_picture.status_code == 200, set_picture.text
    assert call("GET", "/me", device["token"]).json()["account"]["avatar"]
    assert call("DELETE", "/avatar", device["token"]).status_code == 200
    assert not call("GET", "/me", device["token"]).json()["account"]["avatar"]


def test_shares_and_the_guest_link_from_the_app(client: TestClient, account: Account) -> None:
    familie = make_calendar(client, "Familie")
    anna = make_account("anna")
    device = pair(client)
    shared = call("PUT", f"/calendars/{familie}/sharing/{anna.id}", device["token"], json={"right": RIGHT_READ})
    assert shared.status_code == 200, shared.text
    people = call("GET", f"/calendars/{familie}/sharing", device["token"]).json()
    assert people == client.get(f"/api/calendars/{familie}/sharing").json()
    link = call("PUT", f"/calendars/{familie}/guest-link", device["token"], json={"expires_on": None})
    assert link.status_code == 200, link.text
    assert call("DELETE", f"/calendars/{familie}/guest-link", device["token"]).status_code == 200
    assert call("DELETE", f"/calendars/{familie}/sharing/{anna.id}", device["token"]).status_code == 200
    assert client.get(f"/api/calendars/{familie}/sharing").json() == \
        call("GET", f"/calendars/{familie}/sharing", device["token"]).json()


def test_answer_holidays_and_upcoming_answer_as_the_browser(client: TestClient, account: Account) -> None:
    familie = make_calendar(client, "Familie")
    made = client.post("/api/events", json={"calendar_id": familie, "title": "Zahnarzt", "all_day": False,
                                            "start": "2030-01-10T09:00", "end": "2030-01-10T10:00",
                                            "time_zone": "Europe/Berlin"}).json()
    device = pair(client)
    # No invitation in this event: the app hears the browser's refusal.
    app_answer = call("POST", f"/events/{made['id']}/answer", device["token"], json={"answer": "accepted"})
    browser_answer = client.post(f"/api/events/{made['id']}/answer", json={"answer": "accepted"})
    assert app_answer.status_code == browser_answer.status_code != 200
    assert app_answer.json() == browser_answer.json()
    assert call("GET", "/invitations", device["token"]).json() == []
    regions = call("GET", "/sources/holidays", device["token"])
    assert regions.status_code == 200 and regions.json() == client.get("/api/sources/holidays").json()
    upcoming = call("GET", "/upcoming", device["token"], params={"zone": "Europe/Berlin"})
    assert upcoming.status_code == 200, upcoming.text
    assert "Zahnarzt" in [item["title"] for item in upcoming.json()["items"]]


def test_an_import_runs_as_a_job_whose_state_the_app_asks(client: TestClient, account: Account) -> None:
    familie = make_calendar(client, "Familie")
    device = pair(client)
    with app_client() as phone:
        sent = phone.post("/api/app/1/imports", params={"name": "ferien.ics"},
                          content=ics(vevent("a@x", "Zeltlager"), vevent("b@x", "Ferienfahrt")),
                          headers={**bearer(device["token"]), "Content-Type": "text/calendar"})
    assert sent.status_code == 201, sent.text
    import_id = sent.json()["id"]
    assert call("GET", f"/imports/{import_id}/state", device["token"]).json()["state"] == "ready"
    started = call("POST", f"/imports/{import_id}/apply", device["token"], json={"calendar_id": familie})
    assert started.status_code in (200, 202), started.text
    transfer.wait_jobs()
    state = call("GET", f"/imports/{import_id}/state", device["token"]).json()
    assert state["state"] == "done", state
    assert client.get(f"/api/imports/{import_id}/state").json() == state
    # Another member's import is not there for this account.
    other = make_account("ben")
    with new_client(other) as ben_browser:
        ben = pair(ben_browser, "Bens iPhone")
    assert call("GET", f"/imports/{import_id}/state", ben["token"]).status_code == 404
    exported = call("GET", f"/calendars/{familie}/export.ics", device["token"])
    assert exported.status_code == 200 and "Zeltlager" in exported.text


def _google_back(state: str, code_value: str = "good-code") -> str:
    """Google sends the browser of whoever signed in back to the server: no cookie, no token."""
    with TestClient(google_app(), base_url="http://testserver") as nobody:
        back = nobody.get("/api/google/callback", params={"state": state, "code": code_value},
                          follow_redirects=False)
    assert back.status_code == 303, back.text
    return back.headers["location"]


def google_app() -> Any:
    from app.main import app

    return app


def test_google_from_the_app_comes_back_into_the_app_and_only_the_starting_device_finishes(
        client: TestClient, account: Account, fake: Any, remote: Any) -> None:
    _google_calendar(remote, fake, "Elternbeirat")
    _set_up(client, fake)
    device = pair(client)
    second = pair(client, "Mikas iPad", "ipados")
    started = call("POST", "/sources/google/start", device["token"], json={})
    assert started.status_code == 200, started.text
    assert started.json()["return"] == "nextime://google"
    state = parse_qs(urlsplit(started.json()["url"]).query)["state"][0]
    place = _google_back(state)
    assert place.startswith("nextime://google?ticket=")
    ticket = parse_qs(urlsplit(place).query)["ticket"][0]
    # Another device (even of the same account) cannot finish it, and trying uses nothing up.
    assert call("POST", "/sources/google/finish", second["token"], json={"ticket": ticket}).json()["google"] == \
        "expired"
    finished = call("POST", "/sources/google/finish", device["token"], json={"ticket": ticket})
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert body["google"] == "" and body["choose"], body
    assert any(row["id"] == body["choose"] for row in body["sources"]["sources"])
    # Once: the same ticket again is gone.
    assert call("POST", "/sources/google/finish", device["token"], json={"ticket": ticket}).json()["google"] == \
        "expired"
    choice = call("GET", f"/sources/{body['choose']}/calendars", device["token"]).json()
    assert [item["name"] for item in choice["calendars"]] == ["Elternbeirat"]


def test_google_started_in_the_browser_still_needs_its_session(client: TestClient, account: Account, fake: Any,
                                                               remote: Any) -> None:
    _set_up(client, fake)
    started = client.post("/api/sources/google/start", json={}).json()["url"]
    state = parse_qs(urlsplit(started).query)["state"][0]
    with TestClient(google_app(), base_url="http://testserver") as nobody:
        back = nobody.get("/api/google/callback", params={"state": state, "code": "good-code"},
                          follow_redirects=False)
    assert back.status_code == 401
    assert not google._app_tickets
