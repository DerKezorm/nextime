"""A failed round of a source: it asks again within minutes, the wait grows up to its own round, and only several
failures in a row make it "unreachable" (one fetch of nexfolk's birthdays that did not come through hid them for an
hour, 30.11.2026). The last events stay visible all along."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import Account, Source
from app.services import sync

from .calendar_helpers import window
from .remote_helpers import quiet_world, source_row  # noqa: F401 - the fixture
from .test_time17 import ABFALL, Feeds, _event, _source_id, _subscribe, feed, feeds  # noqa: F401 - the fixture


class Clock:
    def __init__(self) -> None:
        self.now = sync.clock()

    def __call__(self) -> datetime:
        return self.now

    def forward(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(sync, "clock", found)
    return found


def _stored(source_id: int) -> tuple[int, datetime, str]:
    with SessionLocal() as db:
        row = db.get(Source, source_id)
        assert row is not None
        return row.failures, row.due_at, row.state


def _titles(client: TestClient) -> list[str]:
    return [item["title"] for item in window(client, "2027-01-01T00:00:00Z", "2027-01-31T00:00:00Z")]


def test_retry_waits_grow_up_to_the_own_round() -> None:
    assert [sync.retry_wait("subscription", n) for n in range(1, 7)] == [300, 900, 1800, 3600, 3600, 3600]
    assert [sync.retry_wait("holidays", n) for n in range(1, 6)] == [300, 900, 1800, 3600, 3600]
    # The sources asked every minute keep their doubling, at most a quarter of an hour.
    assert [sync.retry_wait("caldav", n) for n in range(1, 7)] == [60, 120, 240, 480, 900, 900]
    assert sync.FAILURES_UNTIL_UNREACHABLE == 3


def test_a_failed_fetch_asks_again_in_minutes_stays_ok_and_a_good_one_starts_the_count_anew(
        client: TestClient, account: Account, feeds: Feeds, clock: Clock) -> None:
    feeds.answers[ABFALL] = (200, feed(_event("a@x", "Gelbe Tonne", "20270105")), {})
    _subscribe(client)
    source = _source_id(client)
    stand = source_row(client, source)["synced_at"]
    feeds.answers[ABFALL] = (500, "", {})

    clock.forward(61)
    sync.run_due()
    failures, due, state = _stored(source)
    assert (failures, state, due) == (1, "ok", clock.now + timedelta(minutes=5))
    assert source_row(client, source)["synced_at"] == stand and _titles(client) == ["Gelbe Tonne"]

    calls = len(feeds.calls)
    clock.forward(4)
    sync.run_due()
    assert len(feeds.calls) == calls
    clock.forward(1)
    sync.run_due()
    assert len(feeds.calls) == calls + 1
    failures, due, state = _stored(source)
    assert (failures, state, due) == (2, "ok", clock.now + timedelta(minutes=15))

    feeds.answers[ABFALL] = (200, feed(_event("a@x", "Gelbe Tonne", "20270106")), {})
    clock.forward(15)
    sync.run_due()
    failures, due, state = _stored(source)
    assert (failures, state, due) == (0, "ok", clock.now + timedelta(hours=1))
    assert source_row(client, source)["synced_at"] != stand


def test_three_failed_fetches_in_a_row_make_it_unreachable_with_the_last_events_kept(
        client: TestClient, account: Account, feeds: Feeds, clock: Clock) -> None:
    feeds.answers[ABFALL] = (200, feed(_event("a@x", "Gelbe Tonne", "20270105")), {})
    _subscribe(client)
    source = _source_id(client)
    stand = source_row(client, source)["synced_at"]
    feeds.answers[ABFALL] = (500, "", {})

    states = []
    for wait in (61, 5, 15):
        clock.forward(wait)
        sync.run_due()
        states.append(_stored(source)[2])
    assert states == ["ok", "ok", "unreachable"]
    failures, due, _ = _stored(source)
    assert (failures, due) == (3, clock.now + timedelta(minutes=30))
    row = source_row(client, source)
    assert row["problem"] == "subscription_unreachable" and row["synced_at"] == stand
    assert _titles(client) == ["Gelbe Tonne"]

    # Back again: one good fetch makes it ok at once.
    feeds.answers[ABFALL] = (200, feed(_event("a@x", "Gelbe Tonne", "20270105")), {})
    clock.forward(30)
    sync.run_due()
    assert _stored(source)[0::2] == (0, "ok")


def test_the_same_count_holds_for_every_kind_of_source(client: TestClient, account: Account, feeds: Feeds,
                                                       clock: Clock) -> None:
    """``sync.fail`` is the way of CalDAV, iCloud, Google and the holidays too (``_handle``, ``run_source``)."""
    feeds.answers[ABFALL] = (200, feed(_event("a@x", "Gelbe Tonne", "20270105")), {})
    _subscribe(client)
    source = _source_id(client)
    with SessionLocal() as db:
        row = db.get(Source, source)
        assert row is not None
        row.kind = "caldav"
        seen = []
        for _ in range(3):
            sync.fail(db, row, "down_503")
            seen.append((row.failures, row.state, int((row.due_at - clock.now).total_seconds())))
        assert seen == [(1, "ok", 60), (2, "ok", 120), (3, "unreachable", 240)]
        assert row.problem == "down_503"
        db.rollback()
