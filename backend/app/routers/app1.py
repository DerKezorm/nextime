"""The own app for iPhone and iPad: ``/api/app/1`` (TIME-29; the wording in ``docs/vertrag-app1.md``, ``api`` 1).

**A promise to the own app.** The app in the App Store and the servers out there are never updated at the same time.
As long as ``app/1`` stands in the address nothing here breaks: new fields may come, none is renamed or taken away. A
change that must break goes to ``/api/app/2`` beside it, and ``hello`` says which ones the server speaks (EC-2).

Walls: a device's token in ``Authorization: Bearer ntd_…`` on every call but ``hello`` and the two pickups of a
pairing (a cookie opens nothing here). A disconnected device hears ``401 device_disconnected`` (EC-1), one of a blocked
or deleted account ``401 account_blocked`` (EC-5); neither takes anything. The pickups stand behind the sign-in brake
(EC-3).

Since the shared module geraete 0.1.0 pairing, the devices, ``PUT``/``DELETE push`` and the kinds of notification come
from the module (``module_router``, mounted after this one; ``services/geraete.py``), and every route here checks the
device through it (``geraete_api.device``, G12: a blocked account's device rests, G26). Two old routes stay here in
their old form, ahead of the module's: ``GET /devices`` (the list in the order of before) and ``PUT /push`` (``alerts``
of the published app becomes what it understands, G16).

What changed since a cursor comes from ``changes`` and ``wait``, changes made on the device go through ``ops``
(``services/appsync.py``). Errors are ``{"detail": {"code", "message"}}`` as everywhere in nextime.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from datetime import date, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import __version__
from ..db import SessionLocal
from ..deps import client_ip
from ..errors import error
from ..models import Account as AccountRow
from ..models import AppDevice, Device, utcnow
from ..services import appdevices, apppush, appsync, display, events, geraete, live, logs, settings_service, widget_push
from ..services.appdevices import Caller, Refusal
from ..services.oidc_store import SqlStore
from ..vendor import nexgeraete
from ..vendor.nexgeraete import api as geraete_api
from ..vendor.nexgeraete import forms as geraete_forms
from ..vendor.nexkonten.brake import BRAKE
from ..vendor.nexoidc import providers

logger = logging.getLogger("nextime.app")

router = APIRouter(prefix="/api/app/1", tags=["app"])
# Every change the account hears of nudges its app devices (follow-up 3).
apppush.register()

#: The interface this server speaks, and the oldest one it still answers.
API = 1
MIN_API = 1
#: How long ``wait`` holds a request open; how often it looks again meanwhile.
WAIT_SECONDS = 25.0
WAIT_RECHECK = 5.0
#: The parts of the interface this server has (``hello``): an app tells an older server by their absence.
FEATURES = ("pairing", "changes", "ops", "conflicts", "calendar_account", "push_ticket", "nudge", "notify",
            "collections_write", "tasks", "deadlines", "invitations", "people", "year", "reminders",
            "attachments", "trash", "groups", "member", "sync_more", "reminder_switches", "marks",
            "links", "calendar_account_claim", "shares", "lucide_symbols", "widget")


def features() -> list[str]:
    """``FEATURES``, and ``widget_push`` while there is a relay: a device brings the ticket of its widgets
    (``PUT /widgets/push``, geraete 0.2.0)."""
    return [*FEATURES, *widget_push.WIDGETS.features()]


def _refusal(refusal: Refusal, request: Request | None) -> HTTPException:
    form = geraete_forms.form_of(geraete.CONFIG, request.headers if request is not None else {})
    status, body, headers = geraete_forms.refusal(form, refusal.refused)
    return HTTPException(status_code=status, detail=body["detail"], headers=headers)


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header[:7].lower() == "bearer " else None


def _caller(token: str | None, request: Request | None = None) -> Caller:
    client = nexgeraete.client_of(request.headers.get(nexgeraete.CLIENT_HEADER)) if request is not None else None
    with SessionLocal() as db:
        try:
            return appdevices.authenticate(db, token, client)
        except Refusal as refusal:
            raise _refusal(refusal, request) from refusal


_module_device = geraete_api.device(config=geraete.CONFIG, store=geraete.store, clock=geraete.now)


def device(found: Annotated[nexgeraete.Caller, Depends(_module_device)]) -> Caller:
    """The device of the request, checked by the module (G12), with nextime's rows of its account and itself."""
    with SessionLocal() as db:
        account = db.get(AccountRow, int(found.holder.id))
        row = db.get(AppDevice, int(found.device.id))
        if account is None or row is None:
            raise _refusal(Refusal(nexgeraete.DeviceRefused("device_disconnected")), None)
        db.expunge(account)
        db.expunge(row)
    logs.set_actor(account.name)
    return Caller(account=account, device=row, found=found)


Device_ = Annotated[Caller, Depends(device)]


# --- Server version (EC-2) ------------------------------------------------------------------------------------------


def hello() -> geraete_api.NexgeraeteHello:
    """What nextime answers at ``GET /api/app/1/hello`` besides the module's ``pairing`` (geraete 0.1.6): the route is
    the module's (``module_router``), the answer keeps every field of 0.6."""
    with SessionLocal() as db:
        ways = []
        if settings_service.get(db, "password_login"):
            ways.append("password")
        if providers.public_list(SqlStore(db)):
            ways.append("oidc")
    return geraete_api.NexgeraeteHello(api=API, min_api=MIN_API, version=__version__, sign_in=ways,
                                       features=features())


# --- Pairing, devices, notifications: the module's routes (G1–G30) ---------------------------------------------

#: ``POST pairing/{id}/key``, ``POST pairing/code``, ``POST devices``, ``DELETE devices/{id}``, ``PATCH device``,
#: ``DELETE device``, ``DELETE push``, ``GET``/``PUT push/kinds``; the pickups behind the sign-in brake of konten
#: (pot ``app-pairing:<sender>``, EC-3), after each new device the mail "Neue Anmeldung" (G29) and ``security`` to the
#: account's other devices. ``GET devices`` is the module's since geraete 0.1.7 (oldest first without ``X-Nex-App``,
#: G67); ``PUT push`` is nextime's alone (``skip``, G62), the module leaves its own out.
module_router = geraete_api.app_router(
    config=geraete.CONFIG,
    store=geraete.store,
    skip=("put_push",),
    brake=BRAKE,
    on_paired=lambda holder, device: geraete.on_paired(holder, device),
    send=geraete.send,
    sender=client_ip,
    clock=geraete.now,
    hello=hello,
    widgets=widget_push.WIDGETS,
)


# --- The own device -----------------------------------------------------------------------------------------------


def _calendar_account(db: Any, device_id: int) -> dict[str, Any] | None:
    row = db.scalar(select(Device).where(Device.app_device_id == device_id).order_by(Device.id.desc()))
    if row is None:
        return None
    return {"id": row.id, "name": row.name, "set_up": row.last_used_at is not None,
            "last_seen_at": appdevices.iso(row.last_used_at)}


@router.get("/me", summary="The account, this device, what the server offers")
def me(found: Device_) -> dict[str, Any]:
    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        fields = geraete_api.me_fields(geraete.CONFIG, found.found)
        return {
            **fields,
            "account": appsync.account_out(account),
            "device": fields["device"],
            "display": display.view(account),
            "language": account.language or "",
            "limits": {"ops": appsync.OPS_MAX, "changes_page": appsync.PAGE, "wait_seconds": int(WAIT_SECONDS),
                       "title_chars": events.TITLE_MAX, "notes_chars": events.NOTES_MAX,
                       "location_chars": events.LOCATION_MAX, "upload_mb": settings_service.upload_max_mb(db),
                       "trash_days": settings_service.trash_days(db)},
            # The server nudges devices with a ticket through the relay; empty relay: nothing goes out. ``relay_ok``
            # (0.9): the relay answered its health check, so notifications of changes can arrive (TIMEIOS-20 EC-13).
            "offers": {**fields["offers"], "relay_ok": apppush.relay_ok()},
            "switches": _switches(db, found.device.id),
            "server_id": fields["server_id"],
            "calendar_account": _calendar_account(db, found.device.id),
        }


def _switches(db: Any, device_id: int) -> dict[str, bool]:
    from ..services import reminders

    row = db.get(AppDevice, device_id)
    assert row is not None
    return {"reminders": bool(row.reminders), "notifications": reminders.app_notifications(row)}


class SwitchesIn(BaseModel):
    reminders: bool | None = None
    notifications: bool | None = None


@router.get("/device/switches", summary="\"Remind\" and \"Notifications\" of this device")
def switches(found: Device_) -> dict[str, Any]:
    with SessionLocal() as db:
        return {**_switches(db, found.device.id), "relay_ok": apppush.relay_ok()}


@router.put("/device/switches", summary="Switch \"Remind\" or \"Notifications\" of this device")
def set_switches(found: Device_, body: SwitchesIn) -> dict[str, Any]:
    """TIMEIOS-20 AC-5, AC-12: the same switches the browser shows for this device under Reminders › Devices.
    ``notifications`` is the module's kind ``changes`` (as ``PUT /push/kinds``)."""
    from ..services import reminders

    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        return reminders.set_app_switches(db, account, found.device.id, reminders=body.reminders,
                                          notifications=body.notifications)


class PushIn(BaseModel):
    ticket: str = Field(min_length=1, max_length=appdevices.TICKET_MAX)
    key: str = Field(min_length=1, max_length=100)
    #: The published app (contract 0.3): it shows notifications with text. Becomes ``understands`` ``changed`` and
    #: ``changes``; left out, only the silent nudge (``changed``), so that a build without the notification service
    #: extension never shows an empty notification.
    alerts: bool = False
    #: The kinds the device understands (G16); wins over ``alerts``.
    understands: list[str] | None = Field(default=None, max_length=100)


@router.put("/push", status_code=204, summary="Notifications for this device: the relay's ticket, the key, the kinds")
def push_on(found: Device_, body: PushIn, request: Request) -> Response:
    # G61: ``alerts`` is nextime's own older form, not the device's choice (``chosen=False``): its push card says
    # "kommende App-Version" instead of "Die App zeigt dieselben Haken".
    chosen = body.understands is not None
    understands = body.understands if chosen else (list(geraete.ALERTS) if body.alerts else None)
    with SessionLocal() as db:
        data = geraete.Store(db)
        try:
            nexgeraete.push.register(data, geraete.CONFIG, found.found, body.ticket, body.key, understands,
                                     chosen=chosen)
        except nexgeraete.DeviceRefused as refused:
            data.rollback()
            raise _refusal(Refusal(refused), request) from None
    return Response(status_code=204)


# --- The calendar account on this device (TIMEIOS-4 AC-6, AC-7, EC-14, EC-15) -------------------------------------


class CalendarAccountIn(BaseModel):
    device_name: str = Field(default="", max_length=400)


@router.post("/calendar-account", status_code=201, summary="The calendar account for this iPhone or iPad")
def calendar_account(found: Device_, body: CalendarAccountIn, request: Request) -> dict[str, Any]:
    """A device of the calendar account linked to this app device, and its one-time setup link (ten minutes, once).
    Such a device gets no alarms: only the app reminds (AC-7)."""
    from ..services import devices as dav_devices
    from .devices import base_url, https

    with SessionLocal() as db:
        if not https(request, db):
            raise error("https_required", "Calendar programs connect only over HTTPS.", 409)
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        # A device of before that never signed in goes; one that is set up stays and is replaced only by the browser.
        for old in db.scalars(select(Device).where(Device.app_device_id == found.device.id,
                                                   Device.last_used_at.is_(None))):
            db.delete(old)
        db.flush()
        row, _password, token = dav_devices.create(db, account, body.device_name or found.device.name)
        row.app_device_id = found.device.id
        db.commit()
        link = f"{base_url(request, db)}/setup/{token}"
        until = utcnow() + timedelta(minutes=dav_devices.SETUP_MINUTES)
        logger.info("Calendar account made for an app device device_id=%s", found.device.id)
        return {"link": link, "expires_at": appdevices.iso(until),
                "device": {"id": row.id, "name": row.name, "set_up": False}}


class CalendarAccountClaimIn(BaseModel):
    #: The device of the calendar account the person chose, when several fit (``409 calendar_account_choose``).
    device_id: int | None = None


#: The platforms of the calendar account that fit an app device's kind (``ios`` of before is an iPhone).
_PLATFORMS = {"ios": ("iphone", "ios"), "ipados": ("ipad",), "mac": ("mac",)}


@router.post("/calendar-account/claim", summary="Take over a calendar account set up on this device before the app")
def claim_calendar_account(found: Device_, body: CalendarAccountClaimIn | None = None) -> dict[str, Any]:
    """TIMEIOS-20 AC-13 (contract 0.9, follow-up 4): the profile from the browser was installed before the app, which
    sees a calendar account of this server among the device's calendars and says so. The profile carries no mark of
    its device, so the server takes the account's set-up calendar-account device of this kind that no app device has
    yet: exactly one → linked (from now on without alarms there, as one set up from the app); several →
    ``409 calendar_account_choose`` with ``devices`` (``id``, ``name``, ``last_seen_at``) to ask the person, then
    again with ``device_id``; none → ``404 not_found``."""
    chosen = body.device_id if body is not None else None
    with SessionLocal() as db:
        platforms = _PLATFORMS.get(found.device.kind, ())
        candidates = list(db.scalars(select(Device).where(
            Device.account_id == found.account.id, Device.app_device_id.is_(None),
            Device.last_used_at.is_not(None), Device.platform.in_(platforms)).order_by(Device.last_used_at.desc())))
        if chosen is not None:
            candidates = [row for row in candidates if row.id == chosen]
        if not candidates:
            raise error("not_found", "No calendar account of this kind waits for this device.", 404)
        if len(candidates) > 1:
            raise error("calendar_account_choose", "Several calendar accounts fit; choose one.", 409,
                        devices=[{"id": row.id, "name": row.name, "last_seen_at": appdevices.iso(row.last_used_at)}
                                 for row in candidates])
        # A device of before that the app made and that never signed in gives way.
        for old in db.scalars(select(Device).where(Device.app_device_id == found.device.id,
                                                   Device.last_used_at.is_(None))):
            db.delete(old)
        row = candidates[0]
        row.app_device_id = found.device.id
        db.commit()
        logger.info("Calendar account taken over by an app device device_id=%s", found.device.id)
        return {"calendar_account": _calendar_account(db, found.device.id)}


@router.delete("/calendar-account", status_code=204, summary="Lock out the calendar account of this device")
def drop_calendar_account(found: Device_) -> Response:
    from ..services import devices as dav_devices

    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        for row in db.scalars(select(Device).where(Device.app_device_id == found.device.id)).all():
            dav_devices.lock_out(db, account, row.id)
    return Response(status_code=204)


# --- What changed (AC-6, AC-8, EC-4) ------------------------------------------------------------------------------


CursorText = Annotated[str | None, Query(max_length=200)]


def _only(calendars: str | None) -> set[int] | None:
    if calendars is None:
        return None
    try:
        return {int(part) for part in calendars.split(",") if part.strip()}
    except ValueError:
        raise error("invalid_input", "The input is not valid.", 422, fields=["calendars"]) from None


@router.get("/changes", summary="Everything the account sees that changed after the cursor")
def changes(found: Device_, cursor: CursorText = None,
            calendars: str | None = Query(default=None, max_length=4000)) -> dict[str, Any]:
    with SessionLocal() as db:
        return appsync.changes(db, found.account.id, cursor, _only(calendars))


def _changed_since(token: str | None, cursor: str) -> str | None:
    found = _caller(token)
    with SessionLocal() as db:
        return appsync.changed_since(db, found.account.id, cursor)


_waiting_lock = threading.Lock()
_waiting: dict[int, int] = {}
_turns = itertools.count(1)


@router.get("/wait", summary="Answers as soon as something changed after the cursor, at the latest after 25 s")
async def wait(found: Device_, request: Request, cursor: CursorText = None) -> dict[str, str]:
    """Nothing is held while waiting: neither a thread nor a database connection. A change the account hears of wakes
    the request (``services/live.py``); every few seconds it looks again anyway (and a device disconnected meanwhile
    hears so). A device waits once: asking again ends its waiting request before."""
    token = _bearer(request)
    given = cursor or ""
    turn = next(_turns)
    with _waiting_lock:
        _waiting[found.device.id] = turn
    deadline = time.monotonic() + WAIT_SECONDS
    entry = live.subscribe(found.account.id)
    try:
        while True:
            newer = await asyncio.to_thread(_changed_since, token, given)
            if newer is not None:
                return {"cursor": newer}
            left = deadline - time.monotonic()
            with _waiting_lock:
                replaced = _waiting.get(found.device.id) != turn
            if left <= 0 or replaced or await request.is_disconnected():
                return {"cursor": given}
            try:
                await asyncio.wait_for(entry[1].get(), timeout=min(left, WAIT_RECHECK))
            except TimeoutError:
                pass
    finally:
        live.unsubscribe(found.account.id, entry)
        with _waiting_lock:
            if _waiting.get(found.device.id) == turn:
                _waiting.pop(found.device.id, None)


# --- Writing (AC-2, EC-6, EC-7) -----------------------------------------------------------------------------------


class OpsIn(BaseModel):
    ops: list[dict[str, Any]] = Field(default_factory=list)


@router.post("/ops", summary="Changes made on the device, each once, in order")
def ops(found: Device_, body: OpsIn) -> dict[str, Any]:
    if len(body.ops) > appsync.OPS_MAX:
        raise error("too_many_ops", f"At most {appsync.OPS_MAX} changes at once.", 422, max=appsync.OPS_MAX)
    answers = appsync.run_ops(SessionLocal, found.account.id, body.ops, found.device.id)
    with SessionLocal() as db:
        cursor = appsync.current(db, found.account.id)
    return {"ops": answers, "cursor": cursor}


@router.get("/widget", summary="What the app's widgets show")
def widget(found: Device_) -> dict[str, Any]:
    """0.12: everything the widgets draw of this account in one answer: iOS wakes a widget for seconds only, and it has
    neither the app's copy nor its cursor."""
    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        return widget_push.answer(db, account)


# --- What the browser shows beside the events (0.4) ---------------------------------------------------------------
#
# The browser's own answers, with the device's account: the same rights, the same limits (``routers/nextasks.py``,
# ``routers/nexpaper.py``, ``routers/avatars.py``, ``routers/events.py``).


Day = Annotated[date, Query()]


@router.get("/tasks", summary="The tasks of nextasks due in those days, as the browser gets them")
def tasks(found: Device_, to: Day, start: Annotated[date | None, Query(alias="from")] = None,
          previews: bool = False) -> dict[str, Any]:
    """TIMEIOS-17: ``GET /api/tasks`` with the device's account (no ``from``: overdue ones too)."""
    from . import nextasks as nextasks_router

    with SessionLocal() as db:
        return nextasks_router.tasks(found.account, db, to, start, previews)


@router.get("/deadlines", summary="The open deadlines of nexpaper in those days, as the browser gets them")
def deadlines(found: Device_, to: Day, start: Annotated[date | None, Query(alias="from")] = None) -> dict[str, Any]:
    """TIMEIOS-6, TIMEIOS-7 (G9): ``GET /api/deadlines`` with the device's account."""
    from . import nexpaper as nexpaper_router

    with SessionLocal() as db:
        return nexpaper_router.deadlines(found.account, db, to, start)


@router.get("/avatars/{account_id}", summary="A profile picture, for those who may see it")
def avatar(account_id: int, found: Device_) -> Response:
    """TIMEIOS-9 (people): the browser's rules (``avatars.may_see``; a blocked or deleted person only for itself and
    the operator). The address carries ``?v=<avatar>``, so a new picture is a new address."""
    from .avatars import get_avatar

    with SessionLocal() as db:
        return get_avatar(account_id, found.account, db)


@router.get("/year", summary="How many events each day of a year holds, as the browser counts")
def year(found: Device_, year: int = Query(ge=1900, le=2200), zone: str | None = Query(default=None, max_length=64),
         collection: int | None = None, only: int | None = None) -> dict[str, Any]:
    """TIMEIOS-8 AC-16: the browser's count (``yearmap.year_map``) for comparing; ``collection`` or ``only`` (one
    calendar, "Nur diesen", hidden or not) narrow it as in the browser."""
    from ..services import calendars as calendar_service
    from ..services import collections, yearmap

    if collection is not None and only is not None:
        raise error("invalid_input", "The input is not valid.", 422, fields=["collection", "only"])
    if not yearmap.FIRST_YEAR <= year <= yearmap.LAST_YEAR:
        raise error("invalid_input", "The input is not valid.", 422, fields=["year"])
    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        chosen = zone or str(getattr(display.zone_of(account), "key", "") or "UTC")
        if not display.valid_zone(chosen):
            raise error("invalid_input", "The input is not valid.", 422, fields=["zone"])
        picked: set[int] | None = None
        hidden = False
        if collection is not None:
            entry = next((item for item in collections.view(db, account.id) if item["id"] == collection), None)
            if entry is None:
                raise error("not_found", "Not found.", 404)
            picked = set(entry["calendar_ids"])
        elif only is not None:
            if calendar_service.access(db, account.id, only) is None:
                raise error("not_found", "Not found.", 404)
            picked, hidden = {only}, True
        return yearmap.year_map(db, account, year, chosen, include_hidden=hidden, only=picked)


# --- Attachments (0.5, TIME-9; as nexnotes' app1_files) -------------------------------------------------------------


def _attachment_id(account_id: int, ref: str) -> str:
    """The attachment's id from the app's ``ref``: the same upload sent again is the same attachment."""
    import base64
    import hashlib

    digest = hashlib.sha256(f"nextime-app-upload:{account_id}:{ref}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")[:22]


@router.post("/attachments", status_code=201, summary="A file at an event (the file as the body)")
async def upload(found: Device_, request: Request, response: Response,
                 event_id: Annotated[int | None, Query()] = None,
                 event_ref: Annotated[str | None, Query(max_length=64)] = None,
                 ref: Annotated[str | None, Query(max_length=64)] = None,
                 name: Annotated[str, Query(max_length=2000)] = "") -> dict[str, Any]:
    """``ref`` (or the header ``Idempotency-Key``) names the upload: sent again, nothing doubles. ``event_ref``: the
    ``ref`` of the op that made the event offline; ``404 event_unknown`` while that op has not arrived."""
    from ..models import Attachment, Event
    from ..services import attachments

    key = (ref or request.headers.get("idempotency-key") or "").strip()
    if not appsync.REF.match(key):
        raise error("invalid_input", "The input is not valid.", 422, fields=["ref"])
    if (event_id is None) == (event_ref is None):
        raise error("invalid_input", "The input is not valid.", 422, fields=["event_id", "event_ref"])
    if event_ref is not None:
        with SessionLocal() as db:
            made = db.scalar(select(Event).where(Event.created_by == found.account.id,
                                                 Event.client_ref == event_ref))
            if made is None:
                raise error("event_unknown", "The event is not there yet.", 404)
            event_id = made.id
    declared_text = request.headers.get("content-length")
    declared = int(declared_text) if declared_text and declared_text.isdigit() else None
    try:
        with SessionLocal() as db:
            started = attachments.begin(db, found.account, event_id=event_id, pending_ref=None,
                                        attachment_id=_attachment_id(found.account.id, key), name=name,
                                        declared=declared)
        if isinstance(started, Attachment):
            response.status_code = 200
            return attachments.out(started)
        work = await attachments.receive(started, request.stream())
        row, new = await asyncio.to_thread(attachments.finish, started, work)
    except attachments.AttachmentError as exc:
        raise exc.http() from exc
    if not new:
        response.status_code = 200
    return attachments.out(row)


def _browser_attachments() -> Any:
    from . import attachments as attachments_router

    return attachments_router


@router.get("/attachments/{attachment_id}/file", summary="The file of an attachment")
def attachment_file(attachment_id: str, found: Device_, download: bool = False) -> Any:
    with SessionLocal() as db:
        return _browser_attachments().file(attachment_id, found.account, db, download)


@router.get("/attachments/{attachment_id}/view", summary="A picture as every device shows it (WebP)")
def attachment_view(attachment_id: str, found: Device_) -> Any:
    with SessionLocal() as db:
        return _browser_attachments().view(attachment_id, found.account, db)


@router.get("/attachments/{attachment_id}/thumb", summary="The preview of an attachment")
def attachment_thumb(attachment_id: str, found: Device_) -> Any:
    with SessionLocal() as db:
        return _browser_attachments().thumb(attachment_id, found.account, db)


@router.delete("/attachments/{attachment_id}", status_code=204, summary="Remove an attachment for good")
def attachment_remove(attachment_id: str, found: Device_) -> Response:
    """With the right to change the event; one gone already (or never seen) is gone: ``204``."""
    from ..services import attachments

    with SessionLocal() as db:
        try:
            attachments.remove(db, found.account, attachment_id)
        except HTTPException as exc:
            if not (isinstance(exc.detail, dict) and exc.detail.get("code") == "not_found"):
                raise
    return Response(status_code=204)


@router.get("/events/{event_id}/remote-attachments/{index}", summary="An attachment of an event of a source")
def remote_attachment(event_id: int, index: int, found: Device_) -> Any:
    with SessionLocal() as db:
        return _browser_attachments().remote(event_id, index, found.account, db)


# --- Trash (0.5, TIME-23) -------------------------------------------------------------------------------------------


class TrashRestoreIn(BaseModel):
    calendar_id: int | None = None


class TrashEmptyIn(BaseModel):
    until: str | None = Field(default=None, max_length=40)


@router.get("/trash", summary="The trash as the browser shows it")
def trash_listing(found: Device_, offset: int = Query(default=0, ge=0, le=10_000_000),
                  limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    from ..services import trash

    with SessionLocal() as db:
        return trash.listing(db, found.account, offset=offset, limit=min(limit, trash.PAGE_MAX))


@router.post("/trash/events/{event_id}/restore", summary="Restore an event")
def trash_restore_event(event_id: int, found: Device_, body: TrashRestoreIn | None = None) -> dict[str, Any]:
    from . import trash as trash_router

    with SessionLocal() as db:
        return trash_router.restore_event(event_id, found.account, db,
                                          trash_router.RestoreIn(calendar_id=body.calendar_id if body else None))


@router.post("/trash/parts/{part_id}/restore", summary="Put an occurrence, or the following ones, back")
def trash_restore_part(part_id: int, found: Device_) -> dict[str, Any]:
    from . import trash as trash_router

    with SessionLocal() as db:
        return trash_router.restore_part(part_id, found.account, db)


@router.post("/trash/calendars/{calendar_id}/restore", summary="Restore a calendar with its events")
def trash_restore_calendar(calendar_id: int, found: Device_) -> dict[str, Any]:
    from . import trash as trash_router

    with SessionLocal() as db:
        return trash_router.restore_calendar(calendar_id, found.account, db)


@router.post("/trash/empty", summary="Empty the trash up to what the list showed")
def trash_empty(found: Device_, body: TrashEmptyIn | None = None) -> dict[str, int]:
    from . import trash as trash_router

    with SessionLocal() as db:
        gone = trash_router.empty(found.account, db, trash_router.EmptyIn(until=body.until if body else None))
    return {"count": gone["events"] + gone["calendars"], **gone}


# --- Mitglieder-Wege (0.9, ``member``, Folge 1; TIMEIOS-15 bis 19, 28) -----------------------------------------------
#
# ⚠️ **The browser's handlers registered a second time** (as nexmail 0.37.0): rights, limits, errors and status codes
# are the same because it is the same function. The account comes from ``deps.require_account``, which under
# ``/api/app/`` takes only the device's token (decided by the path, not by what came along). What only the browser does
# (changing the password, the operator's pages, a fresh sign-in at the provider) stays there: those handlers are not
# registered here, and ``PUT /profile`` changes only the display name without the password.


def _second(path: str, source: APIRouter, endpoint: Any, method: str, summary: str) -> None:
    """The same handler once more, with the original's shapes, status code and guards."""
    for route in source.routes:
        if isinstance(route, APIRoute) and route.endpoint is endpoint and method in route.methods:
            router.add_api_route(path, endpoint, methods=[method], response_model=route.response_model,
                                 status_code=route.status_code, responses=route.responses,
                                 dependencies=list(route.dependencies), summary=summary,
                                 description=f"Same as `{method} {route.path}` in the browser.")
            return
    raise LookupError(f"{endpoint.__name__} ({method}) is not a route of {source.prefix or source}")


def _member_ways() -> None:
    from . import auth as auth_ways
    from . import avatars as avatar_ways
    from . import calendars as calendar_ways
    from . import events as event_ways
    from . import nexpaper as nexpaper_ways
    from . import nextasks as nextasks_ways
    from . import notify as notify_ways
    from . import reminders as reminder_ways
    from . import search as search_ways
    from . import shares as share_ways
    from . import sources as source_ways
    from . import transfer as transfer_ways

    # Profile, picture, appearance (TIMEIOS-19)
    _second("/profile", auth_ways.router, auth_ways.set_profile, "PUT", "The own display name (username and address "
            "need the password: in the browser)")
    _second("/avatar", avatar_ways.router, avatar_ways.set_avatar, "PUT", "Set the own profile picture (the body)")
    _second("/avatar", avatar_ways.router, avatar_ways.remove_avatar, "DELETE", "Remove the own profile picture")
    _second("/display", auth_ways.router, auth_ways.set_display, "PUT", "Week start, week numbers, clock, zone, …")
    _second("/language", auth_ways.router, auth_ways.set_language, "PUT", "The account's language; empty follows "
            "the device")

    # Calendars (TIMEIOS-15): make, change, order, into the trash; defaults per calendar
    _second("/calendars", calendar_ways.router, calendar_ways.list_calendars, "GET",
            "The calendars by group, as the browser's settings list them")
    _second("/calendars", calendar_ways.router, calendar_ways.create_calendar, "POST", "A new own calendar")
    _second("/calendars/order", calendar_ways.router, calendar_ways.order_calendars, "PUT",
            "The order of the calendars within one group")
    _second("/calendars/{calendar_id}", calendar_ways.router, calendar_ways.change_calendar, "PATCH",
            "Change a calendar (name, colour, symbol, background, highlight days, default, defaults)")
    _second("/calendars/{calendar_id}", calendar_ways.router, calendar_ways.delete_calendar, "DELETE",
            "Put a calendar with its events into the trash")
    _second("/calendars/{calendar_id}/reminder", reminder_ways.router, reminder_ways.set_default, "PUT",
            "The account's default reminder of a calendar")
    _second("/calendars/{calendar_id}/notify", notify_ways.router, notify_ways.calendar_settings, "GET",
            "Notifications of changes in a calendar")
    _second("/calendars/{calendar_id}/notify", notify_ways.router, notify_ways.set_switch, "PUT",
            "Switch notifications of changes in a calendar on or off")

    # Accounts: iCloud, CalDAV, subscriptions, holidays (TIMEIOS-15)
    _second("/sources", source_ways.router, source_ways.list_sources, "GET",
            "The sources, their state, and notices about refused changes")
    _second("/sources/dav", source_ways.router, source_ways.connect, "POST",
            "Connect iCloud or another CalDAV server (checked at once; the calendars to choose from)")
    _second("/sources/holidays", source_ways.router, source_ways.holiday_regions, "GET",
            "Countries and regions for holidays and school holidays")
    _second("/sources/holidays", source_ways.router, source_ways.set_holidays, "PUT",
            "Holidays and school holidays of one country")
    _second("/sources/subscriptions/preview", source_ways.router, source_ways.preview, "POST",
            "What a subscription link holds")
    _second("/sources/subscriptions", source_ways.router, source_ways.subscribe, "POST", "Subscribe to a link")
    _second("/sources/notices/{notice_id}", source_ways.router, source_ways.settle, "POST",
            "\"Create as a new event\" or \"Discard\"")
    _second("/sources/{source_id}/calendars", source_ways.router, source_ways.source_calendars, "GET",
            "The calendars of a source, to choose from")
    _second("/sources/{source_id}/calendars", source_ways.router, source_ways.choose, "PUT",
            "The calendars of a source that show in nextime")
    _second("/sources/{source_id}/calendars/{calendar_id}", source_ways.router, source_ways.leave, "DELETE",
            "One calendar of a source out of nextime")
    _second("/sources/{source_id}/reconnect", source_ways.router, source_ways.reconnect, "POST",
            "A new password for an expired access")
    _second("/sources/{source_id}/refresh", source_ways.router, source_ways.refresh, "POST", "Fetch again now")
    _second("/sources/{source_id}/link", source_ways.router, source_ways.change_link, "PUT",
            "A new link for a subscription")
    _second("/sources/{source_id}", source_ways.router, source_ways.disconnect, "DELETE",
            "Disconnect a source; at the source everything stays")

    # Shares, guest links, invitations (TIMEIOS-16)
    _second("/shares", share_ways.router, share_ways.overview, "GET",
            "What the account shares and what is shared with it")
    _second("/shares/people", share_ways.router, share_ways.people, "GET", "Members by name or address")
    _second("/shares/notices/{notice_id}", share_ways.router, share_ways.dismiss, "DELETE", "Put a notice away")
    _second("/calendars/{calendar_id}/sharing", share_ways.router, share_ways.sharing, "GET",
            "Who the calendar is shared with")
    _second("/calendars/{calendar_id}/sharing/{person_id}", share_ways.router, share_ways.share, "PUT",
            "Share with a member, or change the right")
    _second("/calendars/{calendar_id}/sharing/{person_id}", share_ways.router, share_ways.unshare, "DELETE",
            "Take a share back")
    _second("/calendars/{calendar_id}/guest-link", share_ways.router, share_ways.set_link, "PUT",
            "Switch the guest link on, or change its last day")
    _second("/calendars/{calendar_id}/guest-link/renew", share_ways.router, share_ways.renew_link, "POST",
            "A new address for the guest link")
    _second("/calendars/{calendar_id}/guest-link", share_ways.router, share_ways.revoke_link, "DELETE",
            "Revoke the guest link")
    _second("/calendars/{calendar_id}/leave", share_ways.router, share_ways.leave, "POST",
            "Leave a calendar shared with you")
    _second("/invitations", source_ways.invitations_router, source_ways.open_invitations, "GET",
            "The open invitations from now on")
    _second("/events/{event_id}/answer", event_ways.router, event_ways.answer_invitation, "POST",
            "Answer an invitation from iCloud, Google or a CalDAV server")

    # Connecting nextasks and nexpaper (TIMEIOS-17), with address and key as in the browser
    _second("/nextasks", nextasks_ways.router, nextasks_ways.connection, "GET", "The connection to nextasks")
    _second("/nextasks", nextasks_ways.router, nextasks_ways.connect, "PUT", "Connect nextasks")
    _second("/nextasks", nextasks_ways.router, nextasks_ways.disconnect, "DELETE", "Disconnect nextasks")
    _second("/nextasks/areas", nextasks_ways.router, nextasks_ways.areas, "GET", "The areas of nextasks")
    _second("/nextasks/areas", nextasks_ways.router, nextasks_ways.choose_areas, "PUT", "Choose the areas to see")
    _second("/nexpaper", nexpaper_ways.router, nexpaper_ways.connection, "GET", "The connection to nexpaper")
    _second("/nexpaper", nexpaper_ways.router, nexpaper_ways.connect, "PUT", "Connect nexpaper")
    _second("/nexpaper", nexpaper_ways.router, nexpaper_ways.disconnect, "DELETE", "Disconnect nexpaper")

    # Export, import, moving as jobs with a state to ask for (TIMEIOS-18)
    _second("/calendars/{calendar_id}/export.ics", transfer_ways.router, transfer_ways.export_one, "GET",
            "One calendar as an ICS file")
    _second("/export.zip", transfer_ways.router, transfer_ways.export_all, "GET", "Every calendar as a ZIP")
    _second("/imports", transfer_ways.router, transfer_ways.take_file, "POST", "An ICS file (the body): its preview")
    _second("/imports/{import_id}", transfer_ways.router, transfer_ways.preview, "GET",
            "The preview of a file for a calendar")
    _second("/imports/{import_id}/apply", transfer_ways.router, transfer_ways.apply, "POST",
            "Starts taking the events of the file into the calendar")
    _second("/imports/{import_id}/state", transfer_ways.router, transfer_ways.import_state, "GET",
            "The state of an import")
    _second("/moves", transfer_ways.router, transfer_ways.movable, "GET",
            "The calendars from iCloud and Google that may move")
    _second("/calendars/{calendar_id}/move", transfer_ways.router, transfer_ways.move_preview, "GET",
            "What moving a calendar would do")
    _second("/calendars/{calendar_id}/move", transfer_ways.router, transfer_ways.move, "POST",
            "Starts moving a calendar from iCloud or Google")
    _second("/moves/{client_ref}", transfer_ways.router, transfer_ways.move_state, "GET", "The state of a move")

    # Upcoming events (TIMEIOS-28)
    _second("/upcoming", search_ways.router, search_ways.upcoming, "GET",
            "Every event of the calendars shown, coming then past, a series once")


class GoogleStartIn(BaseModel):
    source_id: int | None = None


class GoogleFinishIn(BaseModel):
    ticket: str = Field(min_length=1, max_length=100)


@router.post("/sources/google/start", summary="The address of \"Continue to Google\" for the app")
def google_start(found: Device_, body: GoogleStartIn, request: Request) -> dict[str, str]:
    """The app opens ``url`` in the system's sign-in sheet (callback scheme ``nextime``). Google comes back to the
    server, which leads on to ``nextime://google?ticket=…``; then ``POST /sources/google/finish`` with the ticket."""
    from ..services import google

    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        base = str(request.base_url).rstrip("/")
        return {"url": google.start(db, account, base, body.source_id, device_id=found.device.id),
                "return": google.APP_RETURN}


@router.post("/sources/google/finish", summary="Finish \"Continue to Google\" with the ticket of the way back")
def google_finish(found: Device_, body: GoogleFinishIn) -> dict[str, Any]:
    """Only the device that started: another device's ticket, a used or an old one answer ``google: expired``.
    ``google`` as the browser's way back says it (empty: connected, then ``choose`` names the source whose calendars
    to choose), ``sources`` the list as ``GET /sources``."""
    from ..services import google
    from . import sources as source_ways

    with SessionLocal() as db:
        account = db.get(AccountRow, found.account.id)
        assert account is not None
        result = google.app_finish(db, account, found.device.id, body.ticket)
        db.expire_all()
        return {**result, "sources": source_ways._rows(db, account)}


_member_ways()
