"""Marks per person and event that travel between the devices (``/api/app/1`` 0.9, feature ``marks``, follow-up 6):
``alarm`` (the alarm clock, TIMEIOS-21 AC-8) and ``leave_off`` ("Los um" off, TIMEIOS-22 AC-11)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.models import RIGHT_BUSY, RIGHT_READ, Account

from .calendar_helpers import make_calendar, make_event, share
from .conftest import make_account, new_client
from .test_time29 import _fresh, all_changes, ops, pair, ref  # noqa: F401


def test_hello_names_marks(client: TestClient) -> None:
    with TestClient(client.app) as phone:
        assert "marks" in phone.get("/api/app/1/hello").json()["features"]


def test_a_mark_set_on_one_device_arrives_on_the_other(client: TestClient, account: Account) -> None:
    event = make_event(client, "Flug nach Lissabon")
    phone = pair(client)
    pad = pair(client, "Mikas iPad", "ipados")
    body, events = all_changes(pad["token"])
    assert next(row for row in events if row["id"] == event["id"])["marks"] == []
    cursor = body["cursor"]
    answer = ops(phone["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm", "on": True})[0]
    assert answer["state"] == "done" and answer["event"]["marks"] == ["alarm"], answer
    # The other device: the event comes again with the mark.
    later, events = all_changes(pad["token"], cursor)
    assert [row["marks"] for row in events if row["id"] == event["id"]] == [["alarm"]]
    # A second mark from the other device keeps the first.
    ops(pad["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "leave_off", "on": True})
    _body, events = all_changes(phone["token"], later["cursor"])
    assert [row["marks"] for row in events if row["id"] == event["id"]] == [["alarm", "leave_off"]]
    taken = ops(phone["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm", "on": False})[0]
    assert taken["event"]["marks"] == ["leave_off"]


def test_marks_are_the_persons_own_and_need_only_the_right_to_see(client: TestClient, account: Account) -> None:
    familie = make_calendar(client, "Familie")
    event = make_event(client, "Elternabend", calendar_id=familie)
    anna = make_account("anna")
    share(familie, anna.id, RIGHT_READ)
    with new_client(anna) as browser:
        hers = pair(browser, "Annas iPhone")
    mine = pair(client)
    # Read only is enough: a mark is the person's own, as reminders are.
    assert ops(hers["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm",
                               "on": True})[0]["event"]["marks"] == ["alarm"]
    _body, events = all_changes(mine["token"])
    assert next(row for row in events if row["id"] == event["id"])["marks"] == []
    # Busy only: still the person's own.
    share(familie, anna.id, RIGHT_BUSY)
    _body, events = all_changes(hers["token"])
    assert next(row for row in events if row["id"] == event["id"])["marks"] == ["alarm"]
    # Somebody who does not see the event cannot mark it, and learns nothing of it.
    ben = make_account("ben")
    with new_client(ben) as browser:
        his = pair(browser, "Bens iPhone")
    refused = ops(his["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm", "on": True})[0]
    assert refused["state"] == "refused" and refused["code"] == "not_found"


def test_an_unknown_mark_or_a_missing_on_is_refused(client: TestClient, account: Account) -> None:
    event = make_event(client, "Zahnarzt")
    device = pair(client)
    answers = ops(device["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "important", "on": True},
                  {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm"},
                  {"ref": ref(), "op": "mark", "id": "x", "mark": "alarm", "on": True})
    assert [row["code"] for row in answers] == ["invalid_input", "invalid_input", "invalid_input"]
    _body, events = all_changes(device["token"])
    assert next(row for row in events if row["id"] == event["id"])["marks"] == []


def test_the_same_mark_twice_changes_nothing(client: TestClient, account: Account) -> None:
    event = make_event(client, "Training")
    device = pair(client)
    ops(device["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm", "on": True})
    body, _events = all_changes(device["token"])
    again = ops(device["token"], {"ref": ref(), "op": "mark", "id": event["id"], "mark": "alarm", "on": True})[0]
    assert again["event"]["marks"] == ["alarm"]
    later, events = all_changes(device["token"], body["cursor"])
    assert later["cursor"] == body["cursor"] and events == []
