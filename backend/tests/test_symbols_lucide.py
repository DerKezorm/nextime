"""0.6.0, ui 1.6.0: a calendar's symbol is stored and spoken as a lucide name of the kit's catalogue. The stored short
names of before move once (with a backup first), the published iPhone app keeps its short names through ``/api/app/1``
until it says ``X-Nex-Symbols: lucide``, the browser and ``/api/v1`` speak lucide names only. nextasks' symbols arrive
as lucide names whether nextasks still stores its short names or lucide names already."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.db import SessionLocal
from app.models import Account, Calendar, Setting
from app.services import nextasks, symbols

from .calendar_helpers import make_calendar, named
from .test_time25 import Fake, clock, connect, fake, tasks  # noqa: F401 - the fixtures
from .test_time29 import app_client, bearer, pair

ROOT = Path(__file__).resolve().parents[2]
CATALOGUE = ROOT / "frontend" / "src" / "vendor" / "nexui" / "symbolCatalogue.ts"
LUCIDE = {"X-Nex-Symbols": "lucide"}


def _old_database(path: Path, icons: list[str]) -> Any:
    """A database of 0.5 as far as the symbols go: calendars with their short names."""
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE settings (key VARCHAR(64) PRIMARY KEY, value JSON)"))
        connection.execute(text("CREATE TABLE calendars (id INTEGER PRIMARY KEY, icon VARCHAR(32))"))
        for icon in icons:
            connection.execute(text("INSERT INTO calendars (icon) VALUES (:icon)"), {"icon": icon})
    return engine


def _icons(engine: Any) -> list[str]:
    with engine.connect() as connection:
        return [row[0] for row in connection.execute(text("SELECT icon FROM calendars ORDER BY id"))]


def _app(method: str, path: str, token: str, *, lucide: bool = False, **kwargs: Any) -> Any:
    with app_client() as phone:
        return phone.request(method, f"/api/app/1{path}", headers={**bearer(token), **(LUCIDE if lucide else {})},
                             **kwargs)


def test_symbols_the_stored_short_names_become_lucide_names_once_after_a_backup(tmp_path: Path) -> None:
    engine = _old_database(tmp_path / "old.db", ["book", "book-closed", "phone", "call", "star", "", "family",
                                                 "beach", "unicorn"])
    backups: list[int] = []
    assert symbols.migrate(engine, backup=lambda: backups.append(1)) == 6
    assert backups == [1]
    # The open book and the closed one swap their names without running into each other; so do phone and call.
    assert _icons(engine) == ["book-open", "book", "smartphone", "phone", "star", "", "users-round", "tree-palm",
                              "unicorn"]
    # Once: a second start leaves the lucide names alone (``book`` is the closed book now), and backs up nothing.
    assert symbols.migrate(engine, backup=lambda: backups.append(2)) == 0
    assert _icons(engine)[:4] == ["book-open", "book", "smartphone", "phone"]
    assert backups == [1]
    with engine.connect() as connection:
        mark = connection.execute(text("SELECT value FROM settings WHERE key = :key"), {"key": symbols.MIGRATED})
        assert json.loads(mark.scalar_one()) == symbols.LUCIDE


def test_symbols_a_database_without_short_names_is_only_marked(tmp_path: Path) -> None:
    engine = _old_database(tmp_path / "new.db", ["star", "house", ""])
    backups: list[int] = []
    assert symbols.migrate(engine, backup=lambda: backups.append(1)) == 0
    assert backups == []
    with engine.connect() as connection:
        assert connection.execute(text("SELECT 1 FROM settings WHERE key = :key"), {"key": symbols.MIGRATED}).first()


def test_symbols_the_start_renames_after_a_backup_and_marks(client: TestClient, account: Account) -> None:
    from app import db as db_module
    from app.services import backups

    familie = make_calendar(client, "Familie", icon="star")
    with SessionLocal() as db:
        # As a database of 0.5 has it: the short name, and no mark.
        row = db.get(Calendar, familie)
        assert row is not None
        row.icon = "family"
        mark = db.get(Setting, symbols.MIGRATED)
        if mark is not None:
            db.delete(mark)
        db.commit()
    before = len(backups.entries())
    db_module.init_db()
    with SessionLocal() as db:
        assert db.get(Calendar, familie).icon == "users-round"  # type: ignore[union-attr]
        assert db.get(Setting, symbols.MIGRATED).value == symbols.LUCIDE  # type: ignore[union-attr]
    assert len(backups.entries()) == before + 1
    # The next start changes nothing and backs up nothing.
    db_module.init_db()
    assert len(backups.entries()) == before + 1


def test_symbols_the_server_knows_the_kit_s_catalogue_and_its_old_names() -> None:
    source = CATALOGUE.read_text(encoding="utf-8")
    rows = re.findall(r"\{ name: '([a-z0-9-]+)', icon: \w+, group: '\w+', words: '[^']*'(?:, was: '([a-z0-9-]+)')? \}",
                      source)
    assert tuple(name for name, _was in rows) == symbols.SYMBOLS
    assert len(symbols.SYMBOLS) == 272
    # The kit's ``symbolFromAppName(name, 'nexnotes')``: the same 89 short names that were not the lucide name.
    assert {was: name for name, was in rows if was} == symbols.OLD_NAMES
    assert len(symbols.OLD_NAMES) == 89
    assert {symbols.to_old(symbols.from_old(old)) for old in symbols.OLD_NAMES} == set(symbols.OLD_NAMES)
    # nextasks' short names: the kit's ``NEXTASKS_NAMES`` on top of nexnotes' (``book`` is its closed book).
    table = re.search(r"export const NEXTASKS_NAMES[^{]*\{([^}]*)\}", source)
    assert table
    own = dict(re.findall(r"^  ([a-z-]+): '([a-z0-9-]+)',$", table.group(1), re.MULTILINE))
    assert own and all(symbols.from_nextasks(old) == new for old, new in own.items())
    assert len(symbols.NEXTASKS_OLD_NAMES) == 94
    # Twofold: nextasks' ``phone`` was the smartphone, its ``key`` the round key (ui 1.7.0 has the classic ``key`` too).
    assert symbols.NEXTASKS_TWOFOLD == {"phone", "key"}
    assert {symbols.to_nextasks_old(new) for new in symbols.NEXTASKS_OLD_NAMES.values()} == set(
        symbols.NEXTASKS_OLD_NAMES)


def test_symbols_the_browser_and_api_v1_take_and_give_lucide_names_only(client: TestClient, account: Account) -> None:
    refused = client.post("/api/calendars", json={"name": "Alt", "icon": "checklist"})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "calendar_icon_unknown"
    familie = make_calendar(client, "Familie", icon="users-round")
    assert client.patch(f"/api/calendars/{familie}", json={"icon": "book"}).status_code == 200
    with SessionLocal() as db:
        assert db.get(Calendar, familie).icon == "book"  # type: ignore[union-attr]
    assert named(client, "Familie")["icon"] == "book"
    key = client.post("/api/keys", json={"name": "Skript", "level": "read"}).json()["token"]
    with TestClient(client.app) as program:
        listed = program.get("/api/v1/calendars", headers=bearer(key)).json()["calendars"]
    assert {row["name"]: row["icon"] for row in listed}["Familie"] == "book"
    assert "X-NEXTIME-ICON:book\r\n" in client.get(f"/api/calendars/{familie}/export.ics").text


def test_symbols_the_published_app_keeps_its_short_names(client: TestClient, account: Account) -> None:
    device = pair(client)
    with app_client() as phone:
        assert "lucide_symbols" in phone.get("/api/app/1/hello").json()["features"]
    # It sends its open book, ``book``: stored as ``book-open``, listed to it as ``book`` again.
    made = _app("POST", "/calendars", device["token"], json={"name": "Lesen", "icon": "book"})
    assert made.status_code == 201, made.text
    lesen = made.json()["created"]
    with SessionLocal() as db:
        assert db.get(Calendar, lesen).icon == "book-open"  # type: ignore[union-attr]
    assert _app("PATCH", f"/calendars/{lesen}", device["token"], json={"icon": "phone"}).status_code == 200
    with SessionLocal() as db:
        assert db.get(Calendar, lesen).icon == "smartphone"  # type: ignore[union-attr]
    # A symbol chosen in the browser (the lucide ``book``, the closed book) reaches it as its ``book-closed``.
    assert client.patch(f"/api/calendars/{lesen}", json={"icon": "book"}).status_code == 200
    listed = _app("GET", "/calendars", device["token"]).json()["calendars"]
    assert {row["name"]: row["icon"] for row in listed}["Lesen"] == "book-closed"
    changed = _app("GET", "/changes", device["token"]).json()
    assert {row["name"]: row["icon"] for row in changed["calendars"]}["Lesen"] == "book-closed"


def test_symbols_an_app_that_says_lucide_gets_and_sends_lucide_names(client: TestClient, account: Account) -> None:
    device = pair(client)
    made = _app("POST", "/calendars", device["token"], lucide=True, json={"name": "Lesen", "icon": "book"})
    assert made.status_code == 201, made.text
    lesen = made.json()["created"]
    with SessionLocal() as db:
        assert db.get(Calendar, lesen).icon == "book"  # type: ignore[union-attr]
    # A short name that is no lucide name is refused like in the browser.
    refused = _app("PATCH", f"/calendars/{lesen}", device["token"], lucide=True, json={"icon": "checklist"})
    assert refused.status_code == 422
    assert _app("PATCH", f"/calendars/{lesen}", device["token"], lucide=True,
                json={"icon": "list-checks"}).status_code == 200
    listed = _app("GET", "/calendars", device["token"], lucide=True).json()["calendars"]
    assert {row["name"]: row["icon"] for row in listed}["Lesen"] == "list-checks"
    # The same key without the header is the app of the short names again.
    listed = _app("GET", "/calendars", device["token"]).json()["calendars"]
    assert {row["name"]: row["icon"] for row in listed}["Lesen"] == "checklist"


def _nextasks_world(fake: Fake, icons: list[str]) -> None:
    fake.spaces = [{"id": f"s-{index}", "name": f"Bereich {index}", "icon": icon} for index, icon in enumerate(icons)]
    fake.lists = [{"id": f"l-{index}", "space_id": f"s-{index}", "space_name": f"Bereich {index}", "name": f"Liste {index}",
                   "icon": icon, "sections": []} for index, icon in enumerate(icons)]
    for index in range(len(icons)):
        fake.add(f"t{index}", f"Aufgabe {index}", "2026-11-26").update(list_id=f"l-{index}")


def test_symbols_nextasks_short_names_arrive_as_lucide_names(client: TestClient, account: Account,
                                                             fake: Fake) -> None:
    # A nextasks of before its move: ``book`` its closed book, ``open`` the open one, ``phone`` the smartphone.
    _nextasks_world(fake, ["idea", "book", "open", "phone", "call", "unicorn", ""])
    connect(client)
    areas = client.get("/api/nextasks/areas").json()["areas"]
    wanted = ["lightbulb", "book", "book-open", "smartphone", "phone", "", ""]
    assert [area["icon"] for area in areas] == wanted
    assert [area["lists"][0]["icon"] for area in areas] == wanted
    assert [row["icon"] for row in tasks(client)["areas"]] == wanted
    # The published app gets nextasks' short names back (it draws them as nextasks' marks); one that says lucide not.
    device = pair(client)
    old = _app("GET", "/tasks", device["token"], params={"to": "2026-11-30"}).json()
    assert [row["icon"] for row in old["areas"]] == ["idea", "book", "open", "phone", "call", "", ""]
    old_tree = _app("GET", "/nextasks/areas", device["token"]).json()["areas"]
    assert [area["icon"] for area in old_tree] == ["idea", "book", "open", "phone", "call", "", ""]
    new = _app("GET", "/tasks", device["token"], lucide=True, params={"to": "2026-11-30"}).json()
    assert [row["icon"] for row in new["areas"]] == wanted


def test_symbols_nextasks_lucide_names_stay_and_its_phone_is_the_receiver_once_it_says_so(
        client: TestClient, account: Account, fake: Fake) -> None:
    fake.features = [*fake.features, nextasks.LUCIDE_FEATURE]
    _nextasks_world(fake, ["lightbulb", "book-open", "list-checks", "phone", "chef-hat"])
    connect(client)
    areas = client.get("/api/nextasks/areas").json()["areas"]
    assert [area["icon"] for area in areas] == ["lightbulb", "book-open", "list-checks", "phone", "chef-hat"]
    # nextasks 0.12.0 answers with lucide names only for a caller that asks so (else its short names of before).
    assert fake.symbols_header == "lucide"
