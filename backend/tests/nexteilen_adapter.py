"""nexteilen contract tests: nextime's adapter (copied once from the module's template, now nextime's file).

The contract tests in ``backend/tests/nexteilen/`` run the module inside nextime: its configuration
(``services/teilen_store.py``), its routes under ``/api/sharing`` and ``/api/app/1/sharing``, the calendars as the
things (an own one with ``read``/``edit`` and a guest link, a subscription that cannot be shared), the calendar list
of the page as what a person sees, the guest page ``/api/guest/<token>``. The database is the one of the test session
(``tests/conftest.py`` empties it before every test).
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from teilen_contract import StandardAdapter

ROLES = ("owner", "friend", "other")
_names = itertools.count()


class Adapter(StandardAdapter):
    package = "app.vendor.nexteilen"
    post_package = "app.vendor.nexpost"
    prefix = "/api/sharing"
    app_prefix: str | None = "/api/app/1/sharing"
    hello: str | None = "/api/app/1/hello"

    def start(self) -> None:
        from app.db import SessionLocal
        from app.models import MEMBER, OPERATOR, Account
        from app.security import hash_password
        from app.services import settings_service, teilen_store

        teilen_store.configure()
        self.ids: dict[str, int] = {}
        self.clients: list[Any] = []
        run = next(_names)
        with SessionLocal() as db:
            for role in ROLES:
                row = Account(name=f"teilen{run}-{role}", display_name=f"{role.capitalize()} {run}",
                              email=f"{role}{run}@example.com", role=OPERATOR if role == "owner" else MEMBER,
                              password_hash=hash_password("correct horse battery"))
                db.add(row)
                db.commit()
                self.ids[role] = row.id
            settings_service.save(db, {"share_links": True})

    def stop(self) -> None:
        for found in self.clients:
            found.close()

    def client(self, role: str) -> Any:
        from fastapi.testclient import TestClient

        from app.db import SessionLocal
        from app.main import app
        from app.models import Account
        from app.security import SESSION_COOKIE, start_session

        made = TestClient(app, base_url="https://kalender.example.com", headers={"X-Nextime-Client": "tab-teilen0"})
        if role in self.ids:
            with SessionLocal() as db:
                row = db.get(Account, self.ids[role])
                assert row is not None
                made.cookies.set(SESSION_COOKIE, start_session(db, row, "127.0.0.1", "contract"))
        self.clients.append(made)
        return made

    def device(self, role: str) -> Any:
        from fastapi.testclient import TestClient

        from app.main import app
        from tests.test_time29 import pair

        token = pair(self.client(role))["token"]
        made = TestClient(app, base_url="https://testserver", headers={"Authorization": f"Bearer {token}"})
        self.clients.append(made)
        return made

    def account_id(self, role: str) -> Any:
        return self.ids[role]

    def address(self, role: str) -> str:
        from app.db import SessionLocal
        from app.models import Account

        with SessionLocal() as db:
            row = db.get(Account, self.ids[role])
            assert row is not None
            return row.email

    def _from_source(self, kind: str, name: str) -> tuple[str, Any]:
        """A calendar of the owner from a source of this kind, straight into the database (nothing is fetched)."""
        from app.db import SessionLocal
        from app.models import Calendar, Source

        with SessionLocal() as db:
            source = Source(account_id=self.ids["owner"], kind=kind, identity=uuid.uuid4().hex[:16],
                            server="https://calendars.example.com/")
            db.add(source)
            db.flush()
            calendar = Calendar(owner_id=self.ids["owner"], dav_name=uuid.uuid4().hex, name=name, source_id=source.id)
            db.add(calendar)
            db.commit()
            return "calendar", calendar.id

    def thing(self) -> tuple[str, Any]:
        # A calendar from iCloud: "busy only" or whole, no guest link.
        return self._from_source("icloud", f"Arbeit {next(_names)}")

    def guest_thing(self) -> tuple[str, Any] | None:
        made = self.client("owner").post("/api/calendars", json={"name": f"Familie {next(_names)}"})
        assert made.status_code in (200, 201), made.text
        return "calendar", int(made.json()["created"])

    def unshareable(self) -> tuple[str, Any] | None:
        return self._from_source("subscription", "School")

    def sees(self, role: str, kind: str, thing_id: Any) -> bool:
        listed = self.client(role).get("/api/calendars")
        assert listed.status_code == 200, listed.text
        return int(thing_id) in {row["id"] for row in listed.json()["calendars"]}

    def guest_opens(self, url: str) -> bool:
        from fastapi.testclient import TestClient

        from app.main import app

        token = urlsplit(url).path.removeprefix("/abo/")
        with TestClient(app, base_url="https://kalender.example.com") as guest:
            return guest.get(f"/api/guest/{token}").status_code == 200

    def allow_guest_links(self, allowed: bool) -> None:
        from app.db import SessionLocal
        from app.services import settings_service

        with SessionLocal() as db:
            settings_service.save(db, {"share_links": allowed})

    def switch_share_mail(self, role: str, on: bool) -> None:
        # The person's own switch on My account › Notifications, through nextime's route.
        answer = self.client(role).put("/api/reminders/share-mail", json={"on": on})
        assert answer.status_code == 200, answer.text
        assert answer.json()["share_mail"] is on

    def block(self, role: str) -> None:
        from app.db import SessionLocal
        from app.models import Account, utcnow

        with SessionLocal() as db:
            row = db.get(Account, self.ids[role])
            assert row is not None
            row.blocked_at = utcnow()
            db.commit()

    @contextmanager
    def store(self) -> Iterator[Any]:
        from app.db import SessionLocal
        from app.services.teilen_store import TeilenStore

        with SessionLocal() as db:
            yield TeilenStore(db, base="https://kalender.example.com")
