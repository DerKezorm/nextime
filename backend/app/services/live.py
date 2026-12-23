"""Telling open pages that something changed (TIME-20 AC-4: a change from a phone shows "at once").

A change to a calendar or an event notes the accounts that see it on the database session; once the session commits,
every open page of those accounts hears "changed" over its stream (``routers/live.py``, Server-Sent Events) and asks
again. Nothing about the change travels, only that there was one. A rolled-back change tells nobody.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from ..models import Calendar, CalendarShare

_KEY = "live_accounts"
_lock = threading.Lock()
#: Per account the queues of its open pages, each with the loop it lives in.
_listeners: dict[int, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]]] = {}
#: Per account how many changes it heard of since the start, and a mark of this start: together the version a
#: program compares (``GET /api/v1/state``) without asking the database. A restart begins anew under another mark.
_counts: dict[int, int] = {}
_boot = secrets.token_hex(4)


def subscribe(account_id: int) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]:
    entry = (asyncio.get_running_loop(), asyncio.Queue(maxsize=8))
    with _lock:
        _listeners.setdefault(account_id, set()).add(entry)
    return entry


def unsubscribe(account_id: int, entry: tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]) -> None:
    with _lock:
        found = _listeners.get(account_id)
        if found is not None:
            found.discard(entry)
            if not found:
                _listeners.pop(account_id, None)


def listening(account_id: int) -> int:
    with _lock:
        return len(_listeners.get(account_id, ()))


def _put(queue: asyncio.Queue[str], message: str) -> None:
    if not queue.full():
        queue.put_nowait(message)


def version(account_id: int) -> str:
    """Changes whenever the account hears of a change to a calendar or event it sees (or to its own list)."""
    with _lock:
        return f"{_boot}-{_counts.get(account_id, 0)}"


#: Called with the accounts on every change they hear of, outside the lock (the iPhone app's nudge,
#: ``services/apppush.py``).
CHANGED: list = []
#: The same with the paired device that made the change as second (``None``: a browser, a calendar program, a source):
#: the widgets of that device know it already (``services/widget_push.py``).
CHANGED_BY: list = []
#: Under this name a database session says which paired device writes with it (``appsync.run_ops``).
DEVICE = "live_device"


def notify(account_ids: set[int], message: str = "changed", device: int | None = None) -> None:
    for callback, args in [(one, ()) for one in CHANGED] + [(one, (device,)) for one in CHANGED_BY]:
        try:
            callback(set(account_ids), *args)
        except Exception:  # a listener never stops a change from being told
            logging.getLogger("nextime.live").exception("A listener of changes failed")
    with _lock:
        for account_id in account_ids:
            _counts[account_id] = _counts.get(account_id, 0) + 1
        targets = [entry for account_id in account_ids for entry in _listeners.get(account_id, ())]
    for loop, queue in targets:
        try:
            loop.call_soon_threadsafe(_put, queue, message)
        except RuntimeError:  # the loop of a page that went away
            continue


def touch_accounts(db: Session, account_ids: set[int]) -> None:
    """These accounts hear of a change once ``db`` commits."""
    db.info.setdefault(_KEY, set()).update(account_ids)


def touch_calendar(db: Session, calendar_id: int) -> None:
    """Everybody who sees this calendar (its owner and the accounts it is shared with) hears of the change."""
    owner = db.scalar(select(Calendar.owner_id).where(Calendar.id == calendar_id))
    shared = set(db.scalars(select(CalendarShare.account_id).where(CalendarShare.calendar_id == calendar_id)))
    touch_accounts(db, ({owner} if owner is not None else set()) | shared)


def touch_guests(db: Session, owner_id: int) -> None:
    """Everybody a calendar of this account is shared with: its name changed, or its calendars went or came back with
    it (``calendars.accesses`` leaves out a deleted owner's)."""
    touch_accounts(db, set(db.scalars(select(CalendarShare.account_id)
                                      .join(Calendar, Calendar.id == CalendarShare.calendar_id)
                                      .where(Calendar.owner_id == owner_id))))


@event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    accounts = session.info.pop(_KEY, None)
    if accounts:
        notify(set(accounts), device=session.info.get(DEVICE))


@event.listens_for(Session, "after_rollback")
def _after_rollback(session: Session) -> None:
    session.info.pop(_KEY, None)


def forget() -> None:
    """For the tests."""
    with _lock:
        _listeners.clear()

