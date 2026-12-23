"""The widgets of the app, nextime's part (``services/widget_push.py``, ``docs/vertrag-app1.md`` "Widgets"): what they
get in one answer, that every way something in it can change is heard of, and who is told. When and how often a push
goes, and what happens when the relay refuses, is the shared module's (``tests/nexgeraete``, and its own tests)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.main import app
from app.models import Account, WidgetPush, utcnow
from app.services import apppush, geraete, live, settings_service, sync
from app.services.konten_store import KontenStore
from app.services.widget_push import WIDGETS, picture

from .calendar_helpers import make_calendar, make_event, share, unshare
from .conftest import make_account, new_client
from .remote_helpers import (
    Remote,
    connected,
    dav_server,  # noqa: F401 - the fixture
    event_text,
    quiet_world,  # noqa: F401 - the fixture
    remote_account,
    round_now,
)
from .test_time17 import ABFALL, _subscribe, feed, feeds  # noqa: F401 - the fixture
from .test_time17 import _event as waste
from .test_time20 import calendar_url, device_for, raw
from .test_time29 import call, ops, pair, ref

#: Long enough for the next push to the same account.
NEXT = WIDGETS.gap + WIDGETS.quiet


class Relay:
    """What went out to widgets."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.now = 1000.0

    def send(self, url: str, body: dict[str, Any]) -> int:
        if body.get("widget"):
            assert url == "https://push.example.com/v1/send"
            self.posts.append(body)
        return 200

    def after(self, seconds: float = NEXT) -> list[str]:
        """The tickets told once ``seconds`` have passed."""
        self.now += seconds
        self.posts.clear()
        WIDGETS.flush()
        return sorted(post["ticket"] for post in self.posts)


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch) -> Iterator[Relay]:
    found = Relay()
    monkeypatch.setattr(apppush, "POST", found.send)
    monkeypatch.setattr(WIDGETS, "clock", lambda: found.now)
    WIDGETS.forget()
    yield found
    WIDGETS.forget()


@pytest.fixture
def remote() -> Iterator[Remote]:
    yield from remote_account()


def phone(browser: TestClient, ticket: str, name: str = "iPhone") -> str:
    """A paired device whose widgets hear; its token."""
    token = pair(browser, name)["token"]
    assert call("PUT", "/widgets/push", token, json={"ticket": ticket}).status_code == 204
    return str(token)


def day(offset: int = 0) -> str:
    return (utcnow().date() + timedelta(days=offset)).isoformat()


def at(offset: int, hour: int = 10) -> dict[str, str]:
    return {"start": f"{day(offset)}T{hour:02d}:00", "end": f"{day(offset)}T{hour + 1:02d}:00"}


def weekday(offset: int) -> str:
    return ("MO", "TU", "WE", "TH", "FR", "SA", "SU")[(utcnow() + timedelta(days=offset)).weekday()]


def shown(account_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        return picture(geraete.Store(db), account_id)


def drawn(token: str) -> dict[str, Any]:
    answer = call("GET", "/widget", token)
    assert answer.status_code == 200, answer.text
    return answer.json()


def fine(answer: Any) -> Any:
    assert answer.is_success, answer.text
    return answer


# --- What the widgets get ------------------------------------------------------------------------------------------


def test_the_ways_are_named_and_the_push_only_while_there_is_a_relay(client: TestClient, account: Account,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    token = pair(client)["token"]
    for address, named in (("https://push.example.com", True), ("", False)):
        monkeypatch.setattr(get_settings(), "push_relay", address)
        features = call("GET", "/hello", token).json()["features"]
        assert "widget" in features
        assert ("widget_push" in features) is named


def test_one_answer_with_everything_a_widget_draws(client: TestClient, account: Account) -> None:
    kim = make_account("kim")
    with new_client(kim) as kims:
        private = make_calendar(kims, "Kim privat")
        share(private, account.id, "busy")
        make_event(kims, "Geheim", calendar_id=private, **at(2, 14))
    family = make_calendar(client, "Familie", color="teal")
    aside = make_calendar(client, "Müll", background=True)
    away = make_calendar(client, "Weg")
    series = make_event(client, "Training", calendar_id=family, location="Halle", notes="Schuhe",
                        rule={"freq": "weekly", "weekdays": [weekday(1)]}, **at(1, 18))
    make_event(client, "Restmüll", start=day(3), end=day(3), all_day=True, calendar_id=aside)
    make_event(client, "Versteckt", calendar_id=away, **at(1))
    make_event(client, "Vorbei", calendar_id=family, **at(-3))
    make_event(client, "Weit weg", calendar_id=family, **at(60))
    fine(client.patch(f"/api/calendars/{away}", json={"hidden": True}))
    made = fine(client.post("/api/collections", json={"name": "Zuhause", "calendar_ids": [family, aside, away]}))
    token = pair(client)["token"]
    got = drawn(token)

    assert got["from"] == day(-1) and got["to"] == day(37)
    assert set(got["display"]) == {"week_start", "week_numbers"}
    calendars = {row["name"]: row for row in got["calendars"]}
    assert calendars["Familie"] == {"id": family, "name": "Familie", "color": "teal", "background": False}
    assert calendars["Müll"]["background"] is True and "Weg" not in calendars and "Kim privat" in calendars
    assert [(row["name"], sorted(row["calendar_ids"])) for row in got["collections"]] == [
        ("Zuhause", sorted([family, aside]))], made.text
    titles = [row["title"] for row in got["events"]]
    assert titles.count("Training") in (5, 6) and "Restmüll" in titles
    assert not {"Versteckt", "Vorbei", "Weit weg", "Geheim"} & set(titles)
    first = next(row for row in got["events"] if row["title"] == "Training")
    assert first["id"] == series["id"] and first["location"] == "Halle" and first["occurrence"].endswith("Z")
    assert set(first) == {"id", "occurrence", "calendar_id", "uid", "title", "location", "start", "end", "all_day",
                          "busy_only", "open", "by", "person"}, "nothing a widget does not draw, no notes"
    waste_row = next(row for row in got["events"] if row["title"] == "Restmüll")
    assert (waste_row["start"], waste_row["end"], waste_row["all_day"]) == (day(3), day(3), True)
    busy = next(row for row in got["events"] if row["busy_only"])
    assert (busy["title"], busy["location"], busy["uid"], busy["person"]) == ("", "", "", "Kim")


def test_the_same_event_in_two_calendars_comes_for_both(client: TestClient, account: Account) -> None:
    """A collection may hold only one of the two; the widget puts doubles together itself, by ``uid``."""
    password = device_for(account)
    start = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y%m%dT100000")
    both = [make_calendar(client, name) for name in ("Arbeit", "Familie")]
    for calendar in both:
        assert raw("PUT", f"{calendar_url(account, calendar)}same.ics", account, password,
                   event_text("same@x", "Sommerfest", start, start.replace("T10", "T11")),
                   **{"Content-Type": "text/calendar"}).status_code == 201
    rows = [row for row in drawn(pair(client)["token"])["events"] if row["title"] == "Sommerfest"]
    assert sorted(row["calendar_id"] for row in rows) == sorted(both)
    assert {row["uid"] for row in rows} == {"same@x"}


def test_an_open_invitation_is_marked_and_one_called_off_is_not(client: TestClient, account: Account,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import invitations

    make_event(client, "Grillen", **at(1))
    token = pair(client)["token"]
    said = {"state": "open", "by": "Tom", "cancelled": False}
    monkeypatch.setattr(invitations, "state_of", lambda _component, _mine: dict(said))
    monkeypatch.setattr("app.services.events.QUICK", False)

    def row() -> dict[str, Any]:
        return next(one for one in drawn(token)["events"] if one["title"] == "Grillen")

    assert (row()["open"], row()["by"]) == (True, "Tom")
    said["cancelled"] = True
    assert row()["open"] is False
    said.update(state="accepted", cancelled=False)
    assert (row()["open"], row()["by"]) == (False, "Tom")
    said["state"] = "declined"
    assert not [one for one in drawn(token)["events"] if one["title"] == "Grillen"]


def test_a_browser_has_no_widgets(client: TestClient, account: Account) -> None:
    assert client.put("/api/app/1/widgets/push", json={"ticket": "w"}).status_code == 401
    assert client.get("/api/app/1/widget").status_code == 401


# --- Who hears -----------------------------------------------------------------------------------------------------


def test_everybody_who_sees_the_calendar_hears_and_nobody_else(client: TestClient, account: Account,
                                                               relay: Relay) -> None:
    kim, olli = make_account("kim"), make_account("olli")
    with new_client(kim) as kims, new_client(olli) as ollis:
        phone(client, "w-own")
        phone(kims, "w-kim")
        phone(ollis, "w-olli")
        family = make_calendar(client, "Familie")
        share(family, kim.id, "read")
        relay.after()
        make_event(client, "Elternabend", calendar_id=family, **at(1))
        assert relay.after() == ["w-kim", "w-own"]
        assert all(set(post) == {"ticket", "widget", "collapse"} for post in relay.posts), "nothing about the event"


def test_every_way_is_told(client: TestClient, account: Account, relay: Relay) -> None:
    kim = make_account("kim")
    with new_client(kim) as kims:
        family = make_calendar(kims, "Familie")
        made: dict[str, Any] = {}
        phone(client, "w-own")
        other = pair(client, "iPad")["token"]
        password = device_for(kim)
        dav = f"{calendar_url(kim, family)}dav-1.ics"
        start = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y%m%dT100000")
        end = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y%m%dT110000")

        def add() -> None:
            made["event"] = make_event(kims, "Elternabend", calendar_id=family, **at(1))["id"]

        def change(**fields: Any) -> Callable[[], None]:
            return lambda: fine(kims.patch(f"/api/events/{made['event']}", json=fields)) and None

        def look(**fields: Any) -> Callable[[], None]:
            return lambda: fine(kims.patch(f"/api/calendars/{family}", json=fields)) and None

        def mine(**fields: Any) -> Callable[[], None]:
            return lambda: fine(client.patch(f"/api/calendars/{family}", json=fields)) and None

        def from_app() -> None:
            [answer] = ops(other, {"ref": ref(), "op": "create", "event": {
                "title": "Vom iPad", "time_zone": "Europe/Berlin", **at(3)}})
            assert answer["state"] == "done", answer

        def by_dav() -> None:
            answer = raw("PUT", dav, kim, password, event_text("dav-1", "Aus Apple Kalender", start, end),
                         **{"Content-Type": "text/calendar"})
            assert answer.status_code in (201, 204), answer.text

        def dav_gone() -> None:
            assert raw("DELETE", dav, kim, password).status_code == 204

        def trash(kind: str, thing: Callable[[], int]) -> Callable[[], None]:
            return lambda: fine(kims.post(f"/api/trash/{kind}s/{thing()}/restore")) and None

        def collection() -> None:
            made["collection"] = fine(client.post("/api/collections", json={
                "name": "Zuhause", "calendar_ids": [family]})).json()

        def account_out(moment: datetime | None) -> Callable[[], None]:
            def run() -> None:
                with SessionLocal() as db:
                    KontenStore(db).set_deleted(kim.id, moment)
                    db.commit()
            return run

        def called(name: str) -> None:
            with SessionLocal() as db:
                KontenStore(db).set_display_name(kim.id, name)
                db.commit()

        steps: list[tuple[str, Callable[[], None]]] = [
            ("shared with me", lambda: share(family, account.id, "read")),
            ("a new event in the shared calendar", add),
            ("its title", change(title="Elternabend 3b")),
            ("its place", change(location="Aula")),
            ("its time", change(time_zone="Europe/Berlin", **at(2))),
            ("in the trash", lambda: fine(kims.delete(f"/api/events/{made['event']}")) and None),
            ("out of the trash", trash("event", lambda: made["event"])),
            ("from the app of another device", from_app),
            ("from a calendar program", by_dav),
            ("deleted by it", dav_gone),
            ("the calendar's name", look(name="Alle")),
            ("the calendar's colour", look(color="pink")),
            ("hidden for me", mine(hidden=True)),
            ("shown again", mine(hidden=False)),
            ("in the background for all", look(background=True)),
            ("a collection", collection),
            ("the first day of the week", lambda: fine(client.put("/api/me/display", json={
                "week_start": 0})) and None),
            ("busy only", lambda: share(family, account.id, "busy")),
            ("the name of whose time it is", lambda: called("Kimberley")),
            ("the owner's account deleted", account_out(utcnow())),
            ("and brought back", account_out(None)),
            ("the calendar in the trash", lambda: fine(kims.delete(f"/api/calendars/{family}")) and None),
            ("and back", trash("calendar", lambda: family)),
            ("no longer shared", lambda: unshare(family, account.id)),
        ]
        relay.after()
        for name, step in steps:
            step()
            assert relay.after() == ["w-own"], f"told wrongly of: {name}"


def test_another_language_is_a_change_too(client: TestClient, account: Account) -> None:
    """Holidays carry their names in two languages: the pages and the widgets show other words."""
    before = live.version(account.id)
    fine(client.put("/api/me/language", json={"language": "en"}))
    assert live.version(account.id) != before


def test_a_source_and_a_subscription_are_told(client: TestClient, account: Account, relay: Relay, remote: Remote,
                                              dav_server: str, feeds: Any) -> None:
    phone(client, "w-own")
    tomorrow = (utcnow().date() + timedelta(days=1)).strftime("%Y%m%d")
    calendar = remote.calendar("Arbeit")
    source = connected(client, dav_server, remote)
    relay.after()
    remote.put(calendar, "besprechung", event_text("b@x", "Besprechung", f"{tomorrow}T080000",
                                                   f"{tomorrow}T090000"))
    round_now(source)
    assert relay.after() == ["w-own"]
    remote.delete(calendar, "besprechung")
    round_now(source)
    assert relay.after() == ["w-own"]
    round_now(source)
    assert relay.after() == [], "a round without news"
    feeds.answers[ABFALL] = (200, feed(waste("m1@abfall", "Restmüll", tomorrow)), {"Content-Type": "text/calendar"})
    _subscribe(client)
    assert relay.after() == ["w-own"]
    feeds.answers[ABFALL] = (200, feed(waste("m1@abfall", "Biomüll", tomorrow)), {"Content-Type": "text/calendar"})
    subscribed = next(row["id"] for row in client.get("/api/sources").json()["sources"]
                      if row["kind"] == "subscription")
    sync.run_source(subscribed, force=True)
    assert relay.after() == ["w-own"]


def test_only_what_a_widget_draws_counts(client: TestClient, account: Account, relay: Relay) -> None:
    phone(client, "w-own")
    family = make_calendar(client, "Familie")
    dentist = make_event(client, "Zahnarzt", calendar_id=family, **at(1))["id"]
    assert relay.after() == ["w-own"]

    def quiet(what: str, answer: Any) -> None:
        fine(answer)
        assert relay.after() == [], what

    quiet("a note", client.patch(f"/api/events/{dentist}", json={"notes": "Karte mitnehmen"}))
    quiet("the calendar's symbol", client.patch(f"/api/calendars/{family}", json={"icon": "house"}))
    quiet("half a year from now", client.post("/api/events", json={
        "title": "Urlaub", "time_zone": "Europe/Berlin", "calendar_id": family, **at(180)}))
    quiet("last month", client.post("/api/events", json={
        "title": "Gewesen", "time_zone": "Europe/Berlin", "calendar_id": family, **at(-30)}))
    slip = make_event(client, "Vertippt", calendar_id=family, **at(2))["id"]
    quiet("undone before anybody was told", client.delete(f"/api/events/{slip}"))
    hidden = make_calendar(client, "Weg")
    fine(client.patch(f"/api/calendars/{hidden}", json={"hidden": True}))
    relay.after()
    quiet("in a hidden calendar", client.post("/api/events", json={
        "title": "Unsichtbar", "time_zone": "Europe/Berlin", "calendar_id": hidden, **at(1)}))


def test_the_day_changing_costs_no_push(client: TestClient, account: Account, relay: Relay,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    phone(client, "w-own")
    make_event(client, "Zahnarzt", **at(1))
    make_event(client, "Training", rule={"freq": "daily"}, **at(0, 18))
    monday = utcnow().date() - timedelta(days=utcnow().weekday())

    def on(moment: date) -> None:
        monkeypatch.setattr(geraete, "now", lambda: datetime(moment.year, moment.month, moment.day, 9, tzinfo=UTC))

    on(monday)
    relay.after()
    before = shown(account.id)
    assert before["events"]
    for later in range(1, 7):
        on(monday + timedelta(days=later))
        assert shown(account.id) == before
        WIDGETS.catch_up()
        assert relay.after() == []


def test_the_picture_reaches_as_far_as_the_answer_on_every_day(client: TestClient, account: Account,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Else a change at the end of what a widget shows would tell nobody."""
    from app.services.widget_push import DAYS

    make_event(client, "Training", rule={"freq": "daily"}, **at(-10, 18))
    monday = utcnow().date() - timedelta(days=utcnow().weekday())
    for later in range(7):
        today = monday + timedelta(days=later)
        monkeypatch.setattr(geraete, "now", lambda today=today: datetime(today.year, today.month, today.day, 9,
                                                                         tzinfo=UTC))
        days = {row["start"][:10] for row in shown(account.id)["events"]}
        assert {(today + timedelta(days=ahead)).isoformat() for ahead in range(DAYS)} <= days


def test_the_device_that_did_it_knows_already(client: TestClient, account: Account, relay: Relay) -> None:
    own = phone(client, "w-phone")
    phone(client, "w-pad", "iPad")

    def enter(title: str) -> None:
        [answer] = ops(own, {"ref": ref(), "op": "create", "event": {
            "title": title, "time_zone": "Europe/Berlin", **at(1)}})
        assert answer["state"] == "done", answer

    make_event(client, "Zahnarzt", **at(1))
    assert relay.after() == ["w-pad", "w-phone"]
    enter("Friseur")
    assert relay.after() == ["w-pad"]
    # Somebody else at it in the same burst: both hear.
    enter("Einkaufen")
    make_event(client, "Kino", **at(2))
    assert relay.after() == ["w-pad", "w-phone"]


def test_what_was_undone_is_told_to_nobody_and_the_device_comes_along(client: TestClient, account: Account) -> None:
    heard: list[tuple[set[int], int | None]] = []

    def listen(accounts: set[int], device: int | None) -> None:
        heard.append((accounts, device))

    live.CHANGED_BY.append(listen)
    try:
        with SessionLocal() as db:
            db.get(Account, account.id)
            live.touch_accounts(db, {account.id})
            db.rollback()
            db.commit()
            assert heard == []
            db.info[live.DEVICE] = 7
            live.touch_accounts(db, {account.id})
            settings_service.save(db, {})
            db.commit()
            db.commit()
        assert heard == [({account.id}, 7)]
    finally:
        live.CHANGED_BY.remove(listen)


def test_a_ticket_goes_with_the_device_and_the_account(client: TestClient, account: Account) -> None:
    def kept() -> int:
        with SessionLocal() as db:
            return db.query(WidgetPush).count()

    token = phone(client, "w-own")
    assert kept() == 1
    assert call("DELETE", "/device", token).status_code == 204
    assert kept() == 0
    kim = make_account("kim")
    with new_client(kim) as kims:
        phone(kims, "w-kim")
    assert kept() == 1
    with SessionLocal() as db:
        db.delete(db.get(Account, kim.id))
        db.commit()
    assert kept() == 0


def test_the_server_starts_the_beat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without it no widget ever hears, and no other test would notice."""
    started: list[Any] = []

    async def beat(stop: Any) -> None:
        started.append(stop)

    async def nothing(_stop: Any) -> None:
        return None

    monkeypatch.setattr(get_settings(), "disable_background", False)
    monkeypatch.setattr(WIDGETS, "run_forever", beat)
    monkeypatch.setattr(sync, "run_forever", nothing)
    monkeypatch.setattr(apppush, "run_forever", nothing)
    with TestClient(app):
        pass
    assert len(started) == 1
