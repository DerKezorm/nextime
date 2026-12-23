"""The widgets of the iPhone and iPad app follow without the app being opened (``docs/vertrag-app1.md``, "Widgets"):
WidgetKit's own push (iOS 26) through the shared module geraete (``nexgeraete.WidgetPushes``: when, how often and to
whom one goes). nextime's own part is here: what the widgets draw of an account (``answer`` for the widget itself,
``picture`` to see whether that changed) and that every change is heard of (``live.CHANGED_BY``: whatever wakes the open
pages, whichever way it came: browser, app, calendar programs, sources, subscriptions, shares, the trash). The rows are
``geraete.Store``'s (``models.WidgetPush``).

**Everybody who sees the calendar is noted at every change.** ``picture`` decides in the end, so nobody hears of a note,
a reminder or an event in half a year.

**The day changing is no change here.** Which event is next and what "today" is the widget works out from the same
events; ``picture`` counts whole weeks, so a passing day alone gives the same picture (``WINDOW``).

**No switch of its own**: ``changed`` is the app's background sync; the widgets hear all the same."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy.orm import Session

from ..models import Account, utcnow
from ..vendor import nexgeraete
from . import calendars, collections, display, events, geraete, live

#: How far the widgets look ahead (the month and the weeks after it), as the app writes them.
DAYS = 35
#: What ``picture`` looks at, from the Monday of this week on: always at least the ``DAYS`` a widget shows.
WINDOW = 42
#: A line of a widget holds less; the answer stays small whatever somebody pasted.
TEXT_MAX = 200


def _moment(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def shown(db: Session, account: Account, start: datetime, end: datetime) -> dict[str, Any]:
    """What the widgets draw of [start, end): the calendars that are not hidden, the collections with them, and the
    events as every view shows them (series rolled out, declined ones left out, "busy only" without words). Not a
    note, a reminder, an attachment, a version or a picture of a person.

    The same event in two calendars comes twice: a widget that shows a collection holding only one of them needs it,
    and puts doubles together by ``uid``."""
    visible = [item.calendar for item, setting in calendars.ordered(db, account.id) if not setting.hidden]
    there = {calendar.id for calendar in visible}
    view = display.view(account)
    return {
        "display": {"week_start": view["week_start"], "week_numbers": view["week_numbers"]},
        "calendars": [{"id": row.id, "name": row.name, "color": row.color, "background": bool(row.background)}
                      for row in visible],
        "collections": [{"id": row["id"], "name": row["name"],
                         "calendar_ids": [one for one in row["calendar_ids"] if one in there]}
                        for row in collections.view(db, account.id)],
        "events": [_event(entry) for entry in events.occurrence_list(db, account, start, end, merge=False)],
    }


def _event(entry: dict[str, Any]) -> dict[str, Any]:
    invitation, person = entry["invitation"], entry["person"]
    return {
        "id": entry["id"], "occurrence": entry["occurrence"], "calendar_id": entry["calendar_id"], "uid": entry["uid"],
        "title": entry["title"][:TEXT_MAX], "location": entry["location"][:TEXT_MAX],
        "start": entry["start"], "end": entry["end"], "all_day": entry["all_day"], "busy_only": entry["busy_only"],
        # Dashed while it waits for an answer; one that was called off waits for none.
        "open": invitation is not None and invitation["state"] == "open" and not invitation.get("cancelled"),
        "by": (invitation["by"] or "") if invitation is not None else "",
        # Whose time a "busy" is; who entered an event with words the widgets do not say.
        "person": person["name"] if entry["busy_only"] and person is not None else "",
    }


def answer(db: Session, account: Account) -> dict[str, Any]:
    """``GET /api/app/1/widget``: from yesterday on (UTC), so that every zone's today is whole; the widget leaves out
    what is over."""
    start = _moment(utcnow().date() - timedelta(days=1))
    end = start + timedelta(days=DAYS + 3)
    calendars.ensure_seeded(db, account)
    return {"from": start.date().isoformat(), "to": end.date().isoformat(), **shown(db, account, start, end)}


def picture(store: geraete.Store, account_id: Any) -> dict[str, Any]:
    """What ``WIDGETS`` compares. Whole weeks from this Monday on: the same events give the same picture all week."""
    account = store.db.get(Account, int(account_id))
    if account is None:
        return {}
    today = geraete.now().date()
    start = _moment(today - timedelta(days=today.weekday()))
    return shown(store.db, account, start, start + timedelta(days=WINDOW))


#: The one of this server: its routes come with ``routers/app1.py``, ``main`` starts its beat.
WIDGETS = nexgeraete.WidgetPushes(geraete.CONFIG, contextmanager(geraete.store), picture, send=geraete.send)


def changed(account_ids: set[int], device_id: int | None) -> None:
    """Something these accounts see changed (``live.notify``, after the commit), made on this paired device. Accounts
    without a ticket are left out by the module when it looks."""
    WIDGETS.note(account_ids, device_id)


def register() -> None:
    if changed not in live.CHANGED_BY:
        live.CHANGED_BY.append(changed)


register()

__all__ = ["DAYS", "WIDGETS", "WINDOW", "answer", "changed", "picture", "register", "shown"]
