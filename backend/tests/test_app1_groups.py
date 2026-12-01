"""The groups "Aus nexfolk", "Aus nextasks" and "Aus nexpaper" for the app (``/api/app/1`` 0.8, nextime-ios round 2
F4): the partner of a subscription made over a connection (``calendars[].connection``), and the eyes of the rows of
nextasks and nexpaper from the device (ops ``tasks_hide`` and ``deadlines_hide``), each as the browser has them."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.models import Account

from . import test_nexpaper as paper
from . import test_time25 as tasks_side
from .calendar_helpers import make_calendar
from .test_dav_partners import both  # noqa: F401 - nextasks and nexpaper connected
from .test_time29 import _fresh, all_changes, call, ops, pair, ref  # noqa: F401
from .test_v18_guest import click_connection
from .test_v18_nexfolk import folk  # noqa: F401 - nexfolk's birthdays


def test_hello_names_the_groups(client: TestClient) -> None:
    with TestClient(client.app) as phone:
        assert "groups" in phone.get("/api/app/1/hello").json()["features"]


def test_the_birthdays_of_nexfolk_name_their_partner_and_other_calendars_none(client: TestClient, account: Account,
                                                                              folk: dict) -> None:
    from app.db import SessionLocal
    from app.services import verbinden_store

    own = make_calendar(client, "Familie")
    click_connection(account.id, "nexfolk", "https://folk.example.com")
    with SessionLocal() as db:
        assert verbinden_store.calendars_due(db) == 1
    device = pair(client)
    body, _events = all_changes(device["token"])
    by_name = {row["name"]: row for row in body["calendars"]}
    assert by_name["Geburtstage"]["connection"] == "nexfolk"
    assert by_name["Geburtstage"]["group"] == "subscriptions"
    assert next(row for row in body["calendars"] if row["id"] == own)["connection"] == ""
    # The browser says the same: one source of truth for both.
    shown = client.get("/api/calendars").json()["calendars"]
    assert next(row for row in shown if row["name"] == "Geburtstage")["origin"]["connection"] == "nexfolk"


def test_the_eye_of_an_area_and_of_my_tasks_from_the_app(client: TestClient, account: Account,
                                                         both: dict[str, Any]) -> None:  # noqa: F811
    fake: tasks_side.Fake = both["tasks"]
    fake.spaces = [{"id": "s-home", "name": "Zuhause"}, {"id": "s-work", "name": "Arbeit"}]
    fake.lists = [{"id": "l-home", "space_id": "s-home", "space_name": "Zuhause", "name": "Haus", "sections": []},
                  {"id": "l-work", "space_id": "s-work", "space_name": "Arbeit", "name": "Büro", "sections": []}]
    fake.add("bin", "Müll rausbringen", "2026-11-27").update(list_id="l-home")
    device = pair(client)
    listed = call("GET", "/tasks", device["token"], params={"to": "2026-11-30"}).json()
    assert {row["id"]: row["hidden"] for row in listed["areas"]} == {"s-home": False, "s-work": False}
    answer = ops(device["token"], {"ref": ref(), "op": "tasks_hide", "area": "s-work", "hidden": True})[0]
    assert answer["state"] == "done", answer
    listed = call("GET", "/tasks", device["token"], params={"to": "2026-11-30"}).json()
    assert {row["id"]: row["hidden"] for row in listed["areas"]} == {"s-home": False, "s-work": True}
    assert next(row for row in client.get("/api/tasks", params={"to": "2026-11-30"}).json()["areas"]
                if row["id"] == "s-work")["hidden"] is True
    ops(device["token"], {"ref": ref(), "op": "tasks_hide", "area": "s-work", "hidden": False})
    assert not any(row["hidden"] for row in call("GET", "/tasks", device["token"],
                                                 params={"to": "2026-11-30"}).json()["areas"])
    # Without an area: "Meine Aufgaben" as a whole, as the browser's PATCH /api/nextasks.
    assert ops(device["token"], {"ref": ref(), "op": "tasks_hide", "hidden": True})[0]["state"] == "done"
    assert client.get("/api/nextasks").json()["hidden"] is True
    wrong = ops(device["token"], {"ref": ref(), "op": "tasks_hide", "area": 7, "hidden": True},
                {"ref": ref(), "op": "tasks_hide", "area": "s-work"})
    assert [row["code"] for row in wrong] == ["invalid_input", "invalid_input"]


def test_the_eye_of_my_deadlines_from_the_app(client: TestClient, account: Account,
                                              both: dict[str, Any]) -> None:  # noqa: F811
    device = pair(client)
    assert ops(device["token"], {"ref": ref(), "op": "deadlines_hide", "hidden": True})[0]["state"] == "done"
    assert call("GET", "/deadlines", device["token"], params={"to": "2026-12-31"}).json()["hidden"] is True
    assert client.get("/api/nexpaper").json()["hidden"] is True
    assert ops(device["token"], {"ref": ref(), "op": "deadlines_hide", "hidden": False})[0]["state"] == "done"
    assert call("GET", "/deadlines", device["token"], params={"to": "2026-12-31"}).json()["hidden"] is False
    assert ops(device["token"], {"ref": ref(), "op": "deadlines_hide", "hidden": "yes"})[0]["code"] == "invalid_input"


def test_without_a_connection_the_eyes_say_so(client: TestClient, account: Account) -> None:
    device = pair(client)
    answers = ops(device["token"], {"ref": ref(), "op": "tasks_hide", "hidden": True},
                  {"ref": ref(), "op": "deadlines_hide", "hidden": True})
    assert [row["code"] for row in answers] == ["nextasks_not_connected", "nexpaper_not_connected"]
    assert paper  # the stand-in of nexpaper is imported for the fixture
