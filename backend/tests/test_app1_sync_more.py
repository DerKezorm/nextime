"""The remaining ops of the queue (``/api/app/1`` 0.9, feature ``sync_more``, rest of follow-up 2): ``answer``
(an invitation, also offline; TIMEIOS-16), ``tick`` (nextasks, TIMEIOS-17) and ``calendar_order`` (TIMEIOS-15 AC-6),
each with the browser's rules and codes and once per ``ref``."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import update

from app.db import SessionLocal
from app.models import Account, Source

from .calendar_helpers import make_calendar, make_event
from .test_time25 import Fake, connect, fake  # noqa: F401 - the fixture
from .test_time29 import _fresh, all_changes, ops, pair, ref  # noqa: F401
from .test_time29_app2 import INVITE


def test_hello_names_sync_more(client: TestClient) -> None:
    with TestClient(client.app) as phone:
        assert "sync_more" in phone.get("/api/app/1/hello").json()["features"]


def _invited(client: TestClient, account: Account) -> int:
    from .test_time19 import from_source, source_calendar

    work = source_calendar(account.id, "Arbeit")
    with SessionLocal() as db:
        db.execute(update(Source).values(addresses=["mailto:tester@example.com"]))
        db.commit()
    from_source(work, INVITE)
    return work


def test_an_invitation_is_answered_from_the_queue_once(client: TestClient, account: Account) -> None:
    _invited(client, account)
    device = pair(client)
    _body, events = all_changes(device["token"])
    invited = next(row for row in events if row["uid"] == "jour-fixe@example.com")
    assert invited["invitation"]["state"] == "needs-action"
    same = ref()
    answer = ops(device["token"], {"ref": same, "op": "answer", "id": invited["id"], "answer": "accepted",
                                   "etag": invited["etag"]})[0]
    assert answer["state"] == "done", answer
    assert answer["event"]["invitation"]["state"] == "accepted" and answer["event"]["waiting"] is True
    # The browser sees the same; the same ref again gives the first answer and sends nothing new.
    assert client.get(f"/api/events/{invited['id']}").json()["invitation"]["state"] == "accepted"
    again = ops(device["token"], {"ref": same, "op": "answer", "id": invited["id"], "answer": "declined"})[0]
    assert again == answer
    assert client.get(f"/api/events/{invited['id']}").json()["invitation"]["state"] == "accepted"


def test_an_answer_the_browser_refuses_is_refused_with_its_code(client: TestClient, account: Account) -> None:
    plain = make_event(client, "Ohne Einladung")["id"]
    device = pair(client)
    browser = client.post(f"/api/events/{plain}/answer", json={"answer": "accepted"})
    assert browser.status_code >= 400
    answers = ops(device["token"], {"ref": ref(), "op": "answer", "id": plain, "answer": "accepted"},
                  {"ref": ref(), "op": "answer", "id": plain, "answer": "maybe"},
                  {"ref": ref(), "op": "answer", "id": 999999, "answer": "accepted"})
    assert answers[0]["state"] == "refused" and answers[0]["code"] == browser.json()["detail"]["code"]
    assert answers[1]["code"] == "invalid_input"
    unknown = client.post("/api/events/999999/answer", json={"answer": "accepted"}).json()["detail"]["code"]
    assert answers[2]["code"] == unknown


def test_a_task_is_ticked_from_the_queue_and_the_same_tap_is_one(client: TestClient, account: Account,
                                                                  fake: Fake) -> None:
    fake.add("t1", "Müll rausbringen", "2026-11-26")
    connect(client)
    device = pair(client)
    tap = ref()
    done = ops(device["token"], {"ref": tap, "op": "tick", "task": "t1", "done": True, "title": "Müll rausbringen"})
    assert done[0]["state"] == "done" and done[0]["tick"]["state"] == "sent", done
    assert fake.tasks["t1"]["completed"] is True
    writes = len(fake.writes())
    assert ops(device["token"], {"ref": tap, "op": "tick", "task": "t1", "done": True}) == done
    assert len(fake.writes()) == writes
    back = ops(device["token"], {"ref": ref(), "op": "tick", "task": "t1", "done": False})[0]
    assert back["tick"]["state"] == "sent" and fake.tasks["t1"]["completed"] is False


def test_ticking_without_nextasks_or_with_a_wrong_task_says_why(client: TestClient, account: Account) -> None:
    device = pair(client)
    answers = ops(device["token"], {"ref": ref(), "op": "tick", "task": "t1", "done": True},
                  {"ref": ref(), "op": "tick", "task": "t1"},
                  {"ref": ref(), "op": "tick", "task": "../x", "done": True})
    assert [row["code"] for row in answers] == ["nextasks_not_connected", "invalid_input", "nextasks_not_found"]


def _own_order(client: TestClient) -> list[int]:
    return [row["id"] for row in client.get("/api/calendars").json()["calendars"] if row["group"] == "own"]


def test_the_order_of_the_calendars_changes_from_the_queue(client: TestClient, account: Account) -> None:
    first, second, third = (make_calendar(client, name) for name in ("Eins", "Zwei", "Drei"))
    device = pair(client)
    body, _events = all_changes(device["token"])
    cursor = body["cursor"]
    wanted = [third, first, second]
    tap = ref()
    assert ops(device["token"], {"ref": tap, "op": "calendar_order", "ids": wanted}) == [{"ref": tap,
                                                                                          "state": "done"}]
    assert [item for item in _own_order(client) if item in wanted] == wanted
    later, _events = all_changes(device["token"], cursor)
    assert [row["id"] for row in later["calendars"] if row["id"] in wanted] == wanted


def test_a_wrong_order_is_refused_as_the_browser_refuses_it(client: TestClient, account: Account) -> None:
    first, second = make_calendar(client, "Eins"), make_calendar(client, "Zwei")
    before = _own_order(client)
    device = pair(client)
    answers: list[dict[str, Any]] = ops(device["token"],
                                        {"ref": ref(), "op": "calendar_order", "ids": [first, first]},
                                        {"ref": ref(), "op": "calendar_order", "ids": [first, 999999]},
                                        {"ref": ref(), "op": "calendar_order", "ids": "eins"})
    assert [row["code"] for row in answers] == ["invalid_order", "invalid_order", "invalid_input"]
    assert _own_order(client) == before
    assert second in before
