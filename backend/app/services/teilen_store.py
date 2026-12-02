"""The shared module teilen (``vendor/nexteilen``) over nextime's own tables: a calendar is the thing,
``calendar_shares`` holds who has it at which level, ``guest_links`` the read link for guests, the accounts are the
people.

The levels are the module's names, and nextime's were the same before (``busy``, ``read``, ``edit``): the rows of
0.6.0 stay as they are, no migration moves them (``tests/test_teilen_bestand.py`` proves it on a database of before).
An own calendar offers ``read``/``edit`` and may have a guest link; one from iCloud, Google or another CalDAV server
``busy``/``read`` (shown whole, or as "busy only"); subscriptions and holidays cannot be shared.

Sharing, changing and ending keep their consequences from ``services/shares.py`` (every event counts as changed, the
account's collections, the notice "… is no longer there"); the module adds the mail "X shared Y with you" and the people
of the server with their pictures, never their addresses."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import tzinfo
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Account, Calendar, CalendarShare, GuestLink
from ..security import decrypt_secret, encrypt_secret
from ..vendor import nexpost, nexteilen
from . import display, settings_service
from .accounts import person_hex
from .post_store import PostStore
from .shares import SHAREABLE_SOURCES, TOKEN_CONTEXT, _kind, end, set_right

KIND = "calendar"
#: What the browser opens for a calendar: its page "Settings and notifications" (TIME-21), where a person it was
#: shared with also switches on the notifications of its changes.
LINK = "/calendar/{id}"
#: Where a calendar's levels come from: an own one, one from a source that can be shared.
OWN_LEVELS = (nexteilen.READ, nexteilen.EDIT)
SOURCE_LEVELS = (nexteilen.BUSY, nexteilen.READ)


def configure() -> None:
    nexteilen.configure(nexteilen.AppConfig(
        app_name="nextime",
        kinds=(nexteilen.Kind(
            KIND,
            levels=(nexteilen.BUSY, nexteilen.READ, nexteilen.EDIT),
            guest=True,
            phrase={"de": "den Kalender „{name}“", "en": "the calendar “{name}”", "fr": "le calendrier « {name} »"},
        ),),
        guest_path=lambda kind, token: f"/abo/{token}",
        guest_feed=lambda kind, token: f"/abo/{token}.ics",
    ))


class TeilenStore:
    """``nexteilen.Store`` inside one session. ``app`` true under ``/api/app/1``: the pictures' addresses are the app's
    (a device opens no way of the browser)."""

    def __init__(self, db: Session, *, base: str = "", app: bool = False) -> None:
        self.db = db
        self.base = base
        self.app = app
        self._post: PostStore | None = None

    # --- Things and shares --------------------------------------------------------------------------------------

    def thing(self, kind: str, thing_id: Any) -> nexteilen.Thing | None:
        if kind != KIND:
            return None
        calendar = self.db.get(Calendar, int(thing_id))
        if calendar is None or calendar.deleted_at is not None:
            return None
        owner = self.db.get(Account, calendar.owner_id)
        # A deleted owner's calendars went for everybody (TIME-19 EC-17); a blocked owner's stay shared.
        if owner is None or owner.deleted_at is not None:
            return None
        source = _kind(self.db, calendar)
        levels = OWN_LEVELS if source == "own" else SOURCE_LEVELS if source in SHAREABLE_SOURCES else ()
        return nexteilen.Thing(kind=KIND, id=calendar.id, name=calendar.name, owner=calendar.owner_id, levels=levels,
                               guest=source == "own", link=LINK.format(id=calendar.id))

    def shares(self, kind: str, thing_id: Any) -> list[nexteilen.Share]:
        # A calendar in the trash keeps its shares for its way back (TIME-23); nobody leaves it there, the notice "…
        # is no longer there" stands for it (teilen 0.1.1 lets an app decide this here).
        if self.thing(kind, thing_id) is None:
            return []
        rows = self.db.execute(select(CalendarShare).join(Account, Account.id == CalendarShare.account_id)
                               .where(CalendarShare.calendar_id == int(thing_id), Account.deleted_at.is_(None))
                               .order_by(CalendarShare.created_at, CalendarShare.account_id)).scalars()
        return [nexteilen.Share(account=row.account_id, level=row.right, since=row.created_at) for row in rows]

    def set_share(self, kind: str, thing_id: Any, account: Any, level: str, change: nexteilen.Change) -> None:
        set_right(self.db, int(thing_id), int(account), level, commit=False)

    def remove_share(self, kind: str, thing_id: Any, account: Any, change: nexteilen.Change) -> None:
        # Taken back by the owner: the person finds "… is no longer there" (AC-14); leaving oneself leaves none.
        end(self.db, int(thing_id), int(account), notice=not change.left, commit=False)

    # --- People -----------------------------------------------------------------------------------------------

    def _person(self, row: Account) -> nexteilen.Person:
        gone = row.deleted_at is not None or row.blocked_at is not None
        picture = ""
        if row.avatar_at is not None and not gone:
            stamp = row.avatar_at.isoformat()
            picture = f"/api/app/1/avatars/{row.id}?v={stamp}" if self.app else f"/api/avatars/{row.id}?v={stamp}"
        return nexteilen.Person(id=row.id, name=row.shown_name, picture=picture, color=person_hex(row), blocked=gone)

    def people(self) -> list[nexteilen.Person]:
        return [self._person(row) for row in self.db.scalars(select(Account).where(Account.deleted_at.is_(None)))]

    def person(self, account: Any) -> nexteilen.Person | None:
        row = self.db.get(Account, int(account)) if str(account).lstrip("-").isdigit() else None
        return self._person(row) if row is not None else None

    def person_by_address(self, address: str) -> nexteilen.Person | None:
        rows = self.db.scalars(select(Account).where(func.lower(Account.email) == address.strip().lower(),
                                                     Account.deleted_at.is_(None))).all()
        return self._person(rows[0]) if len(rows) == 1 else None

    # --- Guest links ------------------------------------------------------------------------------------------

    @staticmethod
    def _link(row: GuestLink) -> nexteilen.GuestLink:
        return nexteilen.GuestLink(token_hash=row.token_hash, sealed=row.token_enc, since=row.created_at,
                                   expires_at=row.expires_at, expires_on=row.expires_on or "", by=row.created_by)

    def guest_link(self, kind: str, thing_id: Any) -> nexteilen.GuestLink | None:
        row = self.db.scalar(select(GuestLink).where(GuestLink.calendar_id == int(thing_id)))
        return self._link(row) if row is not None else None

    def save_guest_link(self, kind: str, thing_id: Any, link: nexteilen.GuestLink) -> None:
        row = self.db.scalar(select(GuestLink).where(GuestLink.calendar_id == int(thing_id)))
        if row is None:
            row = GuestLink(calendar_id=int(thing_id), created_by=link.by)
            if link.since is not None:
                row.created_at = link.since
            self.db.add(row)
        row.token_hash, row.token_enc = link.token_hash, link.sealed
        row.expires_at, row.expires_on = link.expires_at, link.expires_on
        from . import live

        live.touch_calendar(self.db, int(thing_id))

    def remove_guest_link(self, kind: str, thing_id: Any) -> None:
        row = self.db.scalar(select(GuestLink).where(GuestLink.calendar_id == int(thing_id)))
        if row is not None:
            self.db.delete(row)

    def guest_link_by_hash(self, token_hash: str) -> tuple[str, Any, nexteilen.GuestLink] | None:
        row = self.db.scalar(select(GuestLink).where(GuestLink.token_hash == token_hash))
        return (KIND, row.calendar_id, self._link(row)) if row is not None else None

    def guest_links_allowed(self) -> bool:
        return bool(settings_service.get(self.db, "share_links"))

    def seal(self, text: str) -> str:
        return encrypt_secret(text, TOKEN_CONTEXT)

    def unseal(self, sealed: str) -> str:
        return decrypt_secret(sealed, TOKEN_CONTEXT)

    def time_zone(self, account: Any) -> tzinfo:
        row = self.db.get(Account, int(account))
        if row is None:
            from ..config import server_zone

            return server_zone().zone
        return display.zone_of(row)

    def base_url(self) -> str:
        return self.base

    # --- Mail ---------------------------------------------------------------------------------------------------

    def share_mail(self, account: Any) -> bool:
        """The person's choice of the mail "X shared Y with you" (teilen 0.1.3, decision 8), kept beside the other
        notification choices in ``Account.preferences["share_mail"]``: on unless switched off."""
        from .reminders import share_mail

        row = self.db.get(Account, int(account)) if str(account).lstrip("-").isdigit() else None
        return True if row is None else share_mail(row)

    def notify(self, account: Any) -> Any:
        self._post = self._post or PostStore(self.db)
        return self._post.recipient(account)

    def send(self, letter: Any) -> None:
        self._post = self._post or PostStore(self.db)
        nexpost.outbox.queue(self._post, letter)

    def commit(self) -> None:
        self.db.commit()


def request_store(request: Request) -> Iterator[TeilenStore]:
    """The dependency of the module's routes: a store over a session of its own, with the server's address as the
    request reached it."""
    from ..db import SessionLocal
    from ..routers.devices import base_url

    with SessionLocal() as db:
        yield TeilenStore(db, base=base_url(request, db), app=request.url.path.startswith("/api/app/"))


def viewer_of(account: Account, language: str = "") -> nexteilen.Viewer:
    return nexteilen.Viewer(id=account.id, operator=account.role == "operator", language=language or account.language)
