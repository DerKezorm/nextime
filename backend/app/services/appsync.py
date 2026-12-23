"""What the nextime app gets and sends (TIME-29, ``docs/vertrag-app1.md``): ``changes`` since a cursor, ``wait``, and
the queue of changes made on the device (``ops``).

**The cursor** is ``<database mark>.<change number>.<mark of the lists>``: the number of the last ``event_changes``
row the device had (the same numbers the calendar account hands out, ``routers/dav.py``), and a short hash of the
lists that come whole on every page (calendars, collections, conflicts, the account). A restored backup has another
database mark, so an old cursor gets the full listing (EC-4). A full listing goes page by page by the events' ids
(``…f<id>`` behind the cursor) and ends with a cursor of the change number it started at, so that what changed
meanwhile comes with the next call.

**Events** come whole as their iCalendar object (series with their exceptions), without alarms: the app plans
reminders itself (G6 of TIMEIOS). "Busy only" gives what the calendar account gives (``dav.busy_view``).

**The queue**: each op stands alone in its own transaction and is answered once; the answer is kept per account and
``ref`` (``app_ops``, 30 days), so the same op sent again changes nothing (EC-6). The later arrival wins (AC-2); the
one overwritten hears of it through ``event_conflicts`` with both versions (TIME-5 EC-2).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import RIGHT_BUSY, Account, AppOp, Event, EventChange, EventConflict, Source, utcnow
from . import calendars, collections, display, events, symbols

logger = logging.getLogger("nextime.app")

#: Events per page of ``changes``.
PAGE = 500
#: Ops per call.
OPS_MAX = 50
#: How long an answer of an op is kept for the same ``ref``.
OPS_DAYS = 30
REF = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
#: Codes after which the same ``ref`` may come again with another answer: the op could not run now.
RETRY_CODES = {"source_busy"}


# --- What the account sees -------------------------------------------------------------------------------------------


class _People:
    """A person as the app shows them (0.4, ``people``): name, the color of the initial's circle (an index into the
    eleven person colors) and when the picture was set; ``avatar`` empty where the viewer may not see it
    (``avatars.may_see``) or the person is blocked or deleted (TIME-14 EC-8)."""

    def __init__(self, db: Session, viewer: Account | None = None) -> None:
        self.db = db
        self.viewer = viewer
        self.known: dict[int, dict[str, Any] | None] = {}

    def __call__(self, account_id: int | None) -> dict[str, Any] | None:
        if account_id is None:
            return None
        if account_id not in self.known:
            from . import accounts, avatars

            row = self.db.get(Account, account_id)
            if row is None:
                self.known[account_id] = None
            else:
                gone = row.blocked_at is not None or row.deleted_at is not None
                seen = self.viewer is None or avatars.may_see(self.db, self.viewer, row.id)
                own = self.viewer is not None and self.viewer.id == row.id
                picture = iso(row.avatar_at) if row.avatar_at and seen and (own or not gone) else ""
                self.known[account_id] = {"id": row.id, "name": row.shown_name, "avatar": picture or "",
                                          "color": accounts.person_color(self.db, row)}
        return self.known[account_id]


def iso(value: Any) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def account_out(account: Account) -> dict[str, Any]:
    """``operator``: whether the account runs the server; the app names the browser's server pages only then."""
    from ..models import OPERATOR

    return {"id": account.id, "name": account.shown_name, "login": account.name, "email": account.email or "",
            "avatar": iso(account.avatar_at) or "", "operator": account.role == OPERATOR}


def account_block(account: Account) -> dict[str, Any]:
    return {**account_out(account), "language": account.language or "", "display": display.view(account)}


def _calendar_out(db: Session, item: calendars.Access, row: Any, default_id: int | None, people: _People
                  ) -> dict[str, Any]:
    from . import reminders

    calendar = item.calendar
    own = item.right == calendars.OWNER
    state = None
    synced = None
    connection = ""
    if own and calendar.source_id is not None:
        found = db.execute(select(Source.state, Source.synced_at, Source.options)
                           .where(Source.id == calendar.source_id)).first()
        if found is not None:
            state, synced, options = found
            # A subscription made by "Mit nexfolk verbinden" names its partner (0.8): the group "Aus nexfolk".
            connection = str((options or {}).get("connection") or "")
    return {
        "id": calendar.id, "name": calendar.name, "color": calendar.color, "icon": symbols.shown(calendar.icon),
        "background": calendar.background, "holiday": calendars.highlighted(calendar, row),
        "reminder": calendar.reminder,
        # The account's default for this calendar's events (0.5, TIME-7 AC-3): "none", "source" or minutes as text.
        "reminder_default": reminders.default_choice(item, row.reminder_default or ""),
        "defaults": row.new_defaults or {}, "group": item.group, "kind": item.kind,
        "right": item.right, "writable": item.writable, "read_only": calendar.read_only, "hidden": row.hidden,
        "position": row.position, "default": calendar.id == default_id,
        "owner": None if own else people(calendar.owner_id),
        "shared": own and events.calendars_shared(db, calendar.id), "source_state": state,
        # The last round with the source that worked (0.4): "<source> not reachable · state of 15:52" (TIMEIOS-6 EC-7).
        "synced_at": iso(synced),
        "connection": connection,
    }


class Seen:
    """The calendars the account sees now (with its rights) and the lists that come whole on every page."""

    def __init__(self, db: Session, account_id: int) -> None:
        account = db.get(Account, account_id)
        assert account is not None
        self.account = account
        calendars.ensure_seeded(db, account)
        chosen = calendars.default_of(db, account_id)
        default_id = chosen.calendar.id if chosen.calendar else None
        rows = calendars.ordered(db, account_id)
        db.commit()
        people = _People(db, account)
        self.people = people
        self.access = {item.calendar.id: item for item, _row in rows}
        # The account's addresses per calendar, for its invitations (0.4, TIME-18): only where it connected the source.
        from . import invitations

        self.mine = {item.calendar.id: invitations.context(db, item)[0] for item, _row in rows}
        self._mail: set[str] | None = None
        self._db = db
        self.calendars = [_calendar_out(db, item, row, default_id, people) for item, row in rows]
        self.collections = [collection_out(entry) for entry in collections.view(db, account_id)]
        self.conflicts = _conflicts(db, account_id, set(self.access), people)
        self.account_block = account_block(account)
        self.german = (account.language or account.browser_language or "").lower().startswith("de")

    def addresses(self, row: Event) -> set[str]:
        """The account's addresses for this event's invitation: its source's, and for one entered from a mail into an
        own calendar its own and every source's (as ``events.occurrence_list``)."""
        from . import invitations

        mine = self.mine.get(row.calendar_id, set())
        item = self.access.get(row.calendar_id)
        if invitations.by_mail(row) and item is not None and item.right == calendars.OWNER:
            if self._mail is None:
                self._mail = invitations.account_addresses(self._db, self.account.id)
            mine = invitations.mail_addresses(row, mine | self._mail)
        return mine

    def lists(self) -> dict[str, Any]:
        return {"calendars": self.calendars, "collections": self.collections, "conflicts": self.conflicts,
                "account": self.account_block}

    def mark(self) -> str:
        text = json.dumps(self.lists(), sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def collection_out(entry: dict[str, Any]) -> dict[str, Any]:
    return {"id": entry["id"], "name": entry["name"], "calendar_ids": entry["calendar_ids"],
            "with_tasks": entry["with_tasks"], "task_areas": entry["task_areas"]}


#: The app's names of the states of an invitation (the browser says ``open`` for the first).
INVITATION_STATES = {"open": "needs-action", "accepted": "accepted", "tentative": "tentative", "declined": "declined"}


def invitation_of(text: str, mine: set[str]) -> dict[str, Any] | None:
    """The account's invitation in this event (0.4, TIME-18): its state, who invites, whether it was cancelled, and
    the occurrences of a series whose state differs from the series'. ``None`` when it is no invitation to it."""
    from . import ical, invitations

    if not mine or "ATTENDEE" not in text.upper():
        return None
    parsed = ical.parse(text)
    master = ical.master_of(parsed)
    found = invitations.state_of(master, mine)
    if found is None:
        return None
    occurrences: dict[str, str] = {}
    for component in ical.overrides_of(parsed):
        state = invitations.state_of(component, mine)
        if state is not None and state["state"] != found["state"]:
            key = ical.recurrence_key(component.decoded("RECURRENCE-ID"))
            occurrences[key] = INVITATION_STATES.get(state["state"], "needs-action")
    return {"state": INVITATION_STATES.get(found["state"], "needs-action"), "from": found["by"],
            "cancelled": bool(found["cancelled"]), "occurrences": occurrences}


def _conflicts(db: Session, account_id: int, seen: set[int], people: _People) -> list[dict[str, Any]]:
    rows = db.execute(select(EventConflict, Event.calendar_id).join(Event, Event.id == EventConflict.event_id)
                      .where(EventConflict.account_id == account_id)
                      .order_by(EventConflict.id.desc())).all()
    out: list[dict[str, Any]] = []
    done: set[int] = set()
    for conflict, calendar_id in rows:
        if conflict.event_id in done or calendar_id not in seen:
            continue
        done.add(conflict.event_id)
        out.append({"event_id": conflict.event_id, "mine": conflict.mine_ical, "by": people(conflict.by_id),
                    "at": iso(conflict.created_at)})
    return out


def extras(db: Session, account_id: int, rows: list[Event]) -> dict[int, dict[str, Any]]:
    """What an event carries for this account besides its text (0.5): its own reminders (``None``: the calendar's
    default) with those of single occurrences, and nextime's attachments. Read once per page."""
    from ..models import Attachment, EventMark, ReminderChoice
    from . import attachments

    ids = [row.id for row in rows]
    found: dict[int, dict[str, Any]] = {event_id: {"reminders": None, "reminder_occurrences": {}, "attachments": [],
                                                   "marks": []}
                                        for event_id in ids}
    for start in range(0, len(ids), 400):
        part = ids[start:start + 400]
        for choice in db.scalars(select(ReminderChoice).where(ReminderChoice.account_id == account_id,
                                                              ReminderChoice.event_id.in_(part))):
            entry = found[choice.event_id]
            entry["reminders"] = None if choice.minutes is None else list(choice.minutes)
            entry["reminder_occurrences"] = {key: list(value.get("minutes") or [])
                                             for key, value in (choice.occurrences or {}).items()
                                             if isinstance(value, dict)}
        for marked in db.scalars(select(EventMark).where(EventMark.account_id == account_id,
                                                         EventMark.event_id.in_(part))):
            found[marked.event_id]["marks"] = sorted(mark for mark in (marked.marks or []) if mark in MARKS)
        for item in db.scalars(select(Attachment).where(Attachment.event_id.in_(part))
                               .order_by(Attachment.created_at, Attachment.id)):
            found[item.event_id]["attachments"].append(attachments.out(item))
    return found


def event_out(row: Event, access: calendars.Access, people: _People, german: bool,
              mine: set[str] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """An event as the app gets it; ``None`` when the account does not see it (a free event of "busy only")."""
    from ..routers.dav import busy_view
    from . import alarms

    busy_only = access.right == RIGHT_BUSY
    if busy_only:
        text = busy_view(row.ical, german)
        if text is None:
            return None
    else:
        text = alarms.strip(row.ical)
    return {
        "id": row.id, "calendar_id": row.calendar_id, "href": row.href, "uid": row.uid, "etag": row.etag,
        "ical": text, "title": "" if busy_only else row.title, "all_day": row.all_day,
        "starts_at": iso(row.starts_at), "ends_at": iso(row.ends_at), "time_zone": row.time_zone,
        "recurring": row.recurring, "busy": row.busy, "location": "" if busy_only else row.location,
        "busy_only": busy_only, "waiting": row.waiting, "origin": row.origin,
        "created_by": None if busy_only else people(row.created_by),
        "updated_by": None if busy_only else people(row.updated_by), "updated_at": iso(row.updated_at),
        "invitation": None if busy_only else invitation_of(row.ical, mine or set()),
        # 0.5: the account's own reminders (TIME-7), attachments of nextime and of the source (TIME-9).
        "reminders": (extra or {}).get("reminders"),
        "reminder_occurrences": (extra or {}).get("reminder_occurrences") or {},
        "attachments": [] if busy_only else (extra or {}).get("attachments") or [],
        "remote_attachments": [] if busy_only else _remote(row, access),
        # 0.9: the account's own marks (``alarm``, ``leave_off``), also under "busy only" (they are its own).
        "marks": (extra or {}).get("marks") or [],
    }


def _remote(row: Event, access: calendars.Access) -> list[dict[str, Any]]:
    """The attachments an event of iCloud or a CalDAV server carries (``ATTACH``), by their place in it."""
    from . import attachments

    if access.calendar.source_id is None or "ATTACH" not in row.ical:
        return []
    return attachments.remote_list(row)


# --- The cursor -----------------------------------------------------------------------------------------------------


def _epoch(db: Session) -> str:
    from ..routers.dav import epoch

    return epoch(db)


def _head(db: Session) -> int:
    return int(db.scalar(select(func.max(EventChange.id))) or 0)


def read_cursor(db: Session, cursor: str | None) -> tuple[int, str, int | None] | None:
    """``(change number, mark of the lists, event id of a full listing going on)``, or ``None``: no cursor, another
    database's, or none the server made."""
    if not cursor or cursor == "0" or len(cursor) > 200:
        return None
    parts = cursor.split(".")
    if len(parts) not in (3, 4) or parts[0] != _epoch(db):
        return None
    try:
        number = int(parts[1])
        after = int(parts[3][1:]) if len(parts) == 4 and parts[3][:1] == "f" else None
    except ValueError:
        return None
    if len(parts) == 4 and after is None or number < 0:
        return None
    return number, parts[2], after


def _cursor(db: Session, number: int, mark: str, after: int | None = None) -> str:
    base = f"{_epoch(db)}.{number}.{mark}"
    return base if after is None else f"{base}.f{after}"


def changes(db: Session, account_id: int, cursor: str | None, only: set[int] | None = None,
            page: int = PAGE) -> dict[str, Any]:
    seen = Seen(db, account_id)
    mark = seen.mark()
    ids = [calendar_id for calendar_id in seen.access if only is None or calendar_id in only]
    head = _head(db)
    known = read_cursor(db, cursor)
    out: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    if known is None or known[2] is not None:
        # The full listing: every event of the calendars, by id; it started at ``start``.
        start, after = (head, 0) if known is None else (known[0], known[2] or 0)
        rows = db.scalars(select(Event).where(Event.calendar_id.in_(ids), Event.deleted_at.is_(None),
                                              Event.id > after).order_by(Event.id).limit(page + 1)).all() if ids else []
        more = len(rows) > page
        rows = rows[:page]
        more_of = extras(db, account_id, list(rows))
        for row in rows:
            shown = event_out(row, seen.access[row.calendar_id], seen.people, seen.german, seen.addresses(row),
                              more_of.get(row.id))
            if shown is not None:
                out.append(shown)
        next_cursor = _cursor(db, start, mark, rows[-1].id) if more else _cursor(db, start, mark)
        full = True
    else:
        number = known[0]
        found = db.execute(select(EventChange.calendar_id, EventChange.href, func.max(EventChange.id).label("last"))
                           .where(EventChange.calendar_id.in_(ids), EventChange.id > number)
                           .group_by(EventChange.calendar_id, EventChange.href)
                           .order_by(func.max(EventChange.id)).limit(page + 1)).all() if ids else []
        more = len(found) > page
        found = found[:page]
        wanted: dict[int, list[str]] = {}
        for calendar_id, href, _last in found:
            wanted.setdefault(calendar_id, []).append(href)
        live: dict[tuple[int, str], Event] = {}
        for calendar_id, hrefs in wanted.items():
            for start in range(0, len(hrefs), 400):
                for row in db.scalars(select(Event).where(Event.calendar_id == calendar_id,
                                                          Event.href.in_(hrefs[start:start + 400]),
                                                          Event.deleted_at.is_(None))):
                    live[(calendar_id, row.href)] = row
        more_of = extras(db, account_id, list(live.values()))
        gone = _trashed(db, [(calendar_id, href) for calendar_id, href, _last in found
                             if (calendar_id, href) not in live])
        for calendar_id, href, _last in found:
            row = live.get((calendar_id, href))
            shown = event_out(row, seen.access[calendar_id], seen.people, seen.german,
                              seen.addresses(row), more_of.get(row.id)) if row is not None else None
            if shown is not None:
                out.append(shown)
            else:
                removed.append({"kind": "event", "calendar_id": calendar_id, "href": href,
                                "trashed": (calendar_id, href) in gone})
        last = found[-1][2] if found else number
        next_cursor = _cursor(db, last if more else max(head, last), mark)
        full = False
    return {"cursor": next_cursor, "full": full, "more": more, "events": out, "removed": removed, **seen.lists()}


def _trashed(db: Session, pairs: list[tuple[int, str]]) -> set[tuple[int, str]]:
    """Which of these gone events lie in the trash (0.5, ``removed[].trashed``): the newest row of each, deleted and
    not yet gone for good."""
    out: set[tuple[int, str]] = set()
    by_calendar: dict[int, list[str]] = {}
    for calendar_id, href in pairs:
        by_calendar.setdefault(calendar_id, []).append(href)
    for calendar_id, hrefs in by_calendar.items():
        for start in range(0, len(hrefs), 400):
            for href, trash_until in db.execute(
                    select(Event.href, Event.trash_until).where(Event.calendar_id == calendar_id,
                                                                Event.href.in_(hrefs[start:start + 400]),
                                                                Event.deleted_at.is_not(None))):
                if trash_until is None or trash_until > utcnow():
                    out.add((calendar_id, href))
    return out


def changed_since(db: Session, account_id: int, cursor: str) -> str | None:
    """A newer cursor once something the account sees changed after ``cursor``; ``None`` while nothing did."""
    known = read_cursor(db, cursor)
    seen = Seen(db, account_id)
    mark = seen.mark()
    if known is None or known[2] is not None:
        return _cursor(db, _head(db), mark)
    number = known[0]
    ids = list(seen.access)
    newer = db.scalar(select(func.max(EventChange.id)).where(EventChange.calendar_id.in_(ids),
                                                             EventChange.id > number)) if ids else None
    if newer is None and mark == known[1]:
        return None
    return _cursor(db, int(newer or number), mark)


def current(db: Session, account_id: int) -> str:
    """The cursor ``changes`` would give right now after everything (for the answer of ``ops``)."""
    return _cursor(db, _head(db), Seen(db, account_id).mark())


# --- The queue of the device ----------------------------------------------------------------------------------------


def _refused(code: str, message: str, **values: Any) -> dict[str, Any]:
    return {"state": "refused", "code": code, "message": message, **values}


def _from_http(exc: HTTPException) -> dict[str, Any]:
    found = exc.detail if isinstance(exc.detail, dict) else {"code": "invalid_input", "message": str(exc.detail)}
    values = {key: value for key, value in found.items() if key not in ("code", "message")}
    return _refused(str(found.get("code") or "invalid_input"), str(found.get("message") or ""), **values)


def _from_validation(exc: ValidationError) -> dict[str, Any]:
    fields = sorted({".".join(str(part) for part in item.get("loc", ())) for item in exc.errors()})
    return _refused("invalid_input", "The input is not valid.", fields=fields)


def _done(db: Session, account: Account, row: Event, **more: Any) -> dict[str, Any]:
    from . import invitations

    access = calendars.access(db, account.id, row.calendar_id)
    shown = None
    if access is not None:
        mine = invitations.context_of(db, access, row)[0]
        shown = event_out(row, access, _People(db, account), (account.language or "").startswith("de"), mine,
                          extras(db, account.id, [row]).get(row.id))
    return {"state": "done", "event": shown, **more}


def _run(db: Session, account: Account, op: dict[str, Any]) -> dict[str, Any]:
    from ..routers.events import EventChangeIn, EventIn, _change

    kind = op.get("op")
    if kind == "create":
        fields = dict(op.get("event") or {}) if isinstance(op.get("event"), dict) else {}
        if not fields.get("all_day") and not fields.get("time_zone"):
            # Without a zone: the account's (as the web, which always sends the one it shows).
            fields["time_zone"] = _zone(account)
        body = EventIn.model_validate({**fields, "client_ref": op["ref"]})
        row, _new = events.create(db, account, _change(body, creating=True), op["ref"])
        return _done(db, account, row)
    if kind == "change":
        event_id = _event_id(op)
        fields = dict(op.get("event") or {}) if isinstance(op.get("event"), dict) else {}
        if fields.get("start") is not None and not fields.get("all_day") and not fields.get("time_zone"):
            # New times without a zone: the event's own, else the account's.
            known = db.get(Event, event_id)
            fields["time_zone"] = (known.time_zone if known is not None and known.time_zone else "") or _zone(account)
        fields.update({"scope": op.get("scope") or "all", "occurrence": op.get("occurrence"), "etag": op.get("etag")})
        body = EventChangeIn.model_validate(fields)
        if body.scope != "all" and not body.occurrence:
            return _refused("occurrence_unknown", "This occurrence is not part of the series.")
        change = _change(body, creating=False)
        try:
            row = events.update(db, account, event_id, change, scope=body.scope, occurrence=body.occurrence,
                                base_etag=body.etag)
        except HTTPException as exc:
            if not (isinstance(exc.detail, dict) and exc.detail.get("code") == "event_deleted"):
                raise
            # Deleted meanwhile, changed here later: the later arrival wins, the event comes back with the change
            # (TIMEIOS-5 EC-5). Only from the account's own trash; otherwise it stays deleted and says so.
            db.rollback()
            from . import trash

            try:
                trash.restore_event(db, account, event_id)
            except HTTPException:
                db.rollback()
                raise exc from None
            row = events.update(db, account, event_id, _change(body, creating=False), scope=body.scope,
                                occurrence=body.occurrence, base_etag=None)
        return _done(db, account, row)
    if kind == "delete":
        event_id = _event_id(op)
        scope = op.get("scope") or "all"
        if scope not in events.SCOPES:
            return _refused("invalid_input", "The input is not valid.", fields=["scope"])
        occurrence = op.get("occurrence")
        if occurrence is not None and (not isinstance(occurrence, str) or len(occurrence) > 20):
            return _refused("invalid_input", "The input is not valid.", fields=["occurrence"])
        try:
            entry = events.delete(db, account, event_id, scope=scope, occurrence=occurrence)
        except HTTPException as exc:
            if isinstance(exc.detail, dict) and exc.detail.get("code") == "event_deleted":
                # Deleted meanwhile somewhere else: what the device wanted is so.
                return {"state": "done", "event": None}
            raise
        row = db.get(Event, event_id)
        if row is not None and row.deleted_at is None:
            return _done(db, account, row, trash=entry)
        return {"state": "done", "event": None, "trash": entry}
    if kind == "resolve":
        event_id = _event_id(op)
        restore = op.get("restore")
        if not isinstance(restore, bool):
            return _refused("invalid_input", "The input is not valid.", fields=["restore"])
        row = db.get(Event, event_id)
        if row is None or calendars.access(db, account.id, row.calendar_id) is None:
            # One the account does not see answers as one that is not there (no one learns that an id exists).
            return _refused("not_found", "Not found.")
        if events.conflict_of(db, account, row) is None and not restore:
            return _done(db, account, row) if row.deleted_at is None else {"state": "done", "event": None}
        row = events.resolve_conflict(db, account, event_id, restore=restore)
        return _done(db, account, row)
    if kind == "hide":
        calendar_id = op.get("calendar_id")
        hidden = op.get("hidden")
        if not isinstance(calendar_id, int) or isinstance(calendar_id, bool) or not isinstance(hidden, bool):
            return _refused("invalid_input", "The input is not valid.", fields=["calendar_id", "hidden"])
        calendars.change(db, account, calendar_id, {"hidden": hidden})
        return {"state": "done"}
    if kind == "tasks_hide":
        # The eye of a row of "Aus nextasks" (0.8, TIMEIOS-17): an area or list by its id, or "Meine Aufgaben".
        from . import nextasks

        area = op.get("area")
        hidden = op.get("hidden")
        if not isinstance(hidden, bool) or (area is not None and not isinstance(area, str)):
            return _refused("invalid_input", "The input is not valid.", fields=["area", "hidden"])
        if nextasks.connection_of(db, account.id) is None:
            return _refused("nextasks_not_connected", "No nextasks is connected.")
        try:
            if area:
                nextasks.set_area_hidden(db, account, area, hidden)
            else:
                nextasks.set_hidden(db, account.id, hidden)
        except nextasks.NextasksError as exc:
            return _refused(exc.code, exc.message)
        return {"state": "done"}
    if kind == "deadlines_hide":
        # The eye of "Meine Fristen" under "Aus nexpaper" (0.8, G9).
        from . import nexpaper

        hidden = op.get("hidden")
        if not isinstance(hidden, bool):
            return _refused("invalid_input", "The input is not valid.", fields=["hidden"])
        if nexpaper.connection_of(db, account.id) is None:
            return _refused("nexpaper_not_connected", "No nexpaper is connected.")
        nexpaper.set_hidden(db, account.id, hidden)
        return {"state": "done"}
    if kind == "reminders":
        # The account's own reminders of an event (0.5, TIME-7 AC-2): minutes, or null for the calendar's default.
        from . import reminders

        event_id = _event_id(op)
        minutes = op.get("minutes")
        if minutes is not None and (not isinstance(minutes, list) or len(minutes) > 50):
            return _refused("invalid_input", "The input is not valid.", fields=["minutes"])
        reminders.set_for_event(db, account, event_id, minutes)
        row = db.get(Event, event_id)
        assert row is not None
        return _done(db, account, row)
    if kind in ("collection_create", "collection_change", "collection_delete"):
        return _collection_op(db, account, kind, op)
    if kind == "mark":
        # A mark of the person at an event (0.9, TIMEIOS-21 alarm, TIMEIOS-22 "Los um" off): with any right to see the
        # event, for the whole series; ``on`` sets or takes it, each on its own, so that two devices with different
        # marks take nothing from each other.
        event_id = _event_id(op)
        mark, on = op.get("mark"), op.get("on")
        if mark not in MARKS or not isinstance(on, bool):
            return _refused("invalid_input", "The input is not valid.", fields=["mark", "on"])
        row = set_mark(db, account, event_id, mark, on)
        return _done(db, account, row)
    if kind == "answer":
        # Answering an invitation, also offline (0.9, TIMEIOS-16): as ``POST /api/events/{id}/answer``.
        from ..routers.events import AnswerIn
        from . import invitations

        event_id = _event_id(op)
        body = AnswerIn.model_validate({key: op[key] for key in ("answer", "scope", "occurrence", "etag")
                                        if key in op})
        row = invitations.answer(db, account, event_id, body.answer, scope=body.scope, occurrence=body.occurrence,
                                 etag=body.etag)
        return _done(db, account, row)
    if kind == "tick":
        # Ticking a task of nextasks off or back (0.9, TIMEIOS-17): as ``POST /api/tasks/{id}/tick``; the op's ``ref``
        # is the tap's, the same tap twice is one.
        from . import nextasks

        task = op.get("task")
        done = op.get("done")
        title = op.get("title", "")
        if not isinstance(task, str) or not isinstance(done, bool) or not isinstance(title, str):
            return _refused("invalid_input", "The input is not valid.", fields=["task", "done", "title"])
        try:
            ticked = nextasks.tick(db, account, task, done=done, ref=op["ref"], title=title[:2000])
        except nextasks.NextasksError as exc:
            db.rollback()
            return _refused(exc.code, exc.message)
        return {"state": "done", "tick": ticked}
    if kind == "calendar_order":
        # The order of the calendars of one group (0.9, TIMEIOS-15 AC-6): as ``PUT /api/calendars/order``.
        ids = op.get("ids")
        if (not isinstance(ids, list) or len(ids) > 500
                or any(not isinstance(item, int) or isinstance(item, bool) for item in ids)):
            return _refused("invalid_input", "The input is not valid.", fields=["ids"])
        calendars.reorder(db, account, ids)
        return {"state": "done"}
    return _refused("op_unknown", "This change is not known.", op=str(kind)[:32])


#: The marks a device can set (0.9): the alarm clock and "Los um" off.
MARKS = ("alarm", "leave_off")


def set_mark(db: Session, account: Account, event_id: int, mark: str, on: bool) -> Event:
    """Sets or takes a mark of the person; only when something changes does the event come again in ``changes`` (for
    everybody with the calendar, unchanged for them) and wake ``wait`` and the nudge of this account."""
    from ..models import EventMark
    from . import live, reminders

    row, _found = events.find(db, account, event_id, for_writing=False)
    known = db.get(EventMark, (row.id, account.id))
    before = set(known.marks or []) if known is not None else set()
    after = (before | {mark}) if on else (before - {mark})
    if after == before:
        return row
    if not after:
        assert known is not None
        db.delete(known)
    elif known is None:
        db.add(EventMark(event_id=row.id, account_id=account.id, marks=sorted(after), updated_at=utcnow()))
    else:
        known.marks, known.updated_at = sorted(after), utcnow()
    reminders._devices_learn(db, row.calendar_id, [row.href])
    live.touch_accounts(db, {account.id})
    db.commit()
    return row


def _collection_out(db: Session, account: Account, collection_id: int) -> dict[str, Any] | None:
    return next((collection_out(entry) for entry in collections.view(db, account.id) if entry["id"] == collection_id),
                None)


def _collection_op(db: Session, account: Account, kind: str, op: dict[str, Any]) -> dict[str, Any]:
    """Collections from the app (0.4, TIMEIOS-9 AC-1): the browser's rules and codes (TIME-13)."""
    from ..routers.collections import CollectionChange, CollectionIn

    fields = op.get("collection") if isinstance(op.get("collection"), dict) else {}
    if kind == "collection_create":
        body = CollectionIn.model_validate({**fields, "client_ref": op["ref"]})
        row, _new = collections.create(db, account, name=body.name, calendar_ids=body.calendar_ids,
                                       client_ref=op["ref"], with_tasks=body.with_tasks, task_areas=body.task_areas)
        return {"state": "done", "collection": _collection_out(db, account, row.id)}
    collection_id = op.get("id")
    if not isinstance(collection_id, int) or isinstance(collection_id, bool) or collection_id <= 0:
        return _refused("invalid_input", "The input is not valid.", fields=["id"])
    if kind == "collection_change":
        change = CollectionChange.model_validate(fields)
        collections.change(db, account, collection_id, name=change.name, calendar_ids=change.calendar_ids,
                           with_tasks=change.with_tasks, task_areas=change.task_areas)
        return {"state": "done", "collection": _collection_out(db, account, collection_id)}
    try:
        collections.remove(db, account, collection_id)
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get("code") == "collection_gone":
            # Deleted already (another device, the browser): what the device wanted is so.
            return {"state": "done"}
        raise
    return {"state": "done"}


def _zone(account: Account) -> str:
    return str(getattr(display.zone_of(account), "key", "") or "UTC")


def _event_id(op: dict[str, Any]) -> int:
    value = op.get("id")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        from ..errors import error

        raise error("invalid_input", "The input is not valid.", 422, fields=["id"])
    return value


def run_ops(session_factory: Any, account_id: int, ops: list[dict[str, Any]],
            device_id: int | None = None) -> list[dict[str, Any]]:
    """Each op in its own session and transaction, in the order given; each answered once (EC-6, EC-7). ``device_id``:
    the paired device that sends them, for those who tell the others (``live.CHANGED_BY``)."""
    from . import live

    answers = []
    with session_factory() as db:
        db.execute(delete(AppOp).where(AppOp.created_at < utcnow() - timedelta(days=OPS_DAYS)))
        db.commit()
    for op in ops:
        ref = op.get("ref") if isinstance(op, dict) else None
        if not isinstance(ref, str) or not REF.match(ref):
            answers.append({"ref": ref if isinstance(ref, str) else None,
                            **_refused("invalid_input", "The input is not valid.", fields=["ref"])})
            continue
        with session_factory() as db:
            db.info[live.DEVICE] = device_id
            kept = db.scalar(select(AppOp).where(AppOp.account_id == account_id, AppOp.ref == ref))
            if kept is not None:
                answers.append({"ref": ref, **kept.answer})
                continue
            account = db.get(Account, account_id)
            assert account is not None
            try:
                answer = _run(db, account, op)
            except HTTPException as exc:
                db.rollback()
                answer = _from_http(exc)
            except ValidationError as exc:
                db.rollback()
                answer = _from_validation(exc)
            if answer.get("code") not in RETRY_CODES:
                db.add(AppOp(account_id=account_id, ref=ref, op=str(op.get("op"))[:16], answer=answer))
                try:
                    db.commit()
                except IntegrityError:
                    # The same ref at the same moment from another request: its answer counts.
                    db.rollback()
                    kept = db.scalar(select(AppOp).where(AppOp.account_id == account_id, AppOp.ref == ref))
                    if kept is not None:
                        answer = kept.answer
            logger.info("App op ref=%s op=%s state=%s code=%s", ref[:8], str(op.get("op"))[:16], answer.get("state"),
                        answer.get("code", ""))
            answers.append({"ref": ref, **answer})
    return answers
