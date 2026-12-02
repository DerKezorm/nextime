"""Mails in the language of whoever receives them, the same in every app since konten 1.2.0 and post 1.2.0: the
receiver's own language, else their browser's (kept at the setup, the invitation and every sign-in), else the
operator's own, else the operator's browser's, else English (``kontenpost.mail_language``). An invitation goes to an
address no account has yet: the operator's language. The operator's test mail asks the operator and the page before the
server. The letters are the shared post module's (``vendor/nexpost``, the same in every nex app); the texts are compared
word for word where a word is the proof."""

from __future__ import annotations

import json
from collections.abc import Iterator
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import Account
from app.services import settings_service

from .conftest import PASSWORD, make_account
from .oidc_helpers import FakeProvider, configure, fresh_browser, sign_in_via_oidc
from .oidc_helpers import provider as oidc_provider

provider = oidc_provider


class _FakeSmtp:
    """Stands in for the mail server of the shared post module (``nexpost.use_smtp``)."""

    def __init__(self, mails: list[EmailMessage]) -> None:
        self.mails = mails

    def send_message(self, message: EmailMessage) -> None:
        self.mails.append(message)

    def login(self, *_: object) -> None:
        pass

    def quit(self) -> None:
        pass

    def close(self) -> None:
        pass



@pytest.fixture
def sent() -> Iterator[list[EmailMessage]]:
    from app.vendor import nexpost

    mails: list[EmailMessage] = []
    nexpost.use_smtp(lambda _settings, _timeout, _context: _FakeSmtp(mails))
    with SessionLocal() as db:
        settings_service.save(db, {"smtp_host": "smtp.example.com", "smtp_from": "notes@example.com",
                                   "public_url": "https://notes.example.com"})
        db.commit()
    yield mails
    nexpost.use_smtp(None)


def _set(name: str, **values: str) -> None:
    with SessionLocal() as db:
        row = db.query(Account).filter_by(name=name).one()
        for key, value in values.items():
            setattr(row, key, value)
        db.commit()


def _get(name: str) -> Account:
    with SessionLocal() as db:
        row = db.query(Account).filter_by(name=name).one()
        db.expunge(row)
        return row


def _body(message: EmailMessage) -> str:
    plain = message.get_body(("plain",))
    return str(plain.get_content() if plain is not None else message.get_content())


def _queued_subjects() -> list[str]:
    from sqlalchemy import select

    from app.models_accounts import MailOutbox

    with SessionLocal() as db:
        return [json.loads(letter)["subject"] for letter in db.scalars(select(MailOutbox.letter).order_by(MailOutbox.id))]


def test_the_mail_new_sign_in_speaks_the_browser_of_an_account_without_a_language(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    """konten 1.2.0: the account chose nothing, the operator chose English; the browser it signs in with speaks
    German, and the mail about that sign-in (from a browser it never used) is German."""
    _set("tester", language="en")
    make_account("zoe")
    with fresh_browser(client) as browser:
        answer = browser.post("/api/auth/login", json={"name": "zoe", "password": PASSWORD},
                              headers={"Accept-Language": "de-AT,de;q=0.9,en;q=0.8"})
        assert answer.status_code == 200, answer.text
    assert _get("zoe").browser_language == "de"
    assert _queued_subjects()[-1] == "Neue Anmeldung bei nextime"


def test_the_link_mailed_while_accepting_an_invitation_speaks_the_new_accounts_browser(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    """konten 1.2.0: the invitation chooses no language, the browser that accepts it speaks German; the link for the
    address typed there goes out before the session starts, and already in German (the operator chose English)."""
    _set("tester", language="en")
    made = client.post("/api/invites", json={"email": "", "send": False})
    assert made.status_code == 201, made.text
    token = made.json()["link"].rstrip("/").rsplit("/", 1)[-1]
    with fresh_browser(client) as browser:
        answer = browser.post(f"/api/invite/{token}", headers={"Accept-Language": "de-CH,de;q=0.9"},
                              json={"display_name": "Nora", "name": "nora", "email": "nora@example.com",
                                    "password": PASSWORD, "password_confirm": PASSWORD})
        assert answer.status_code == 200, answer.text
    assert (_get("nora").language, _get("nora").browser_language) == ("", "de")
    assert _queued_subjects()[-1] == "Bestätige deine Adresse für nextime"


def test_a_letter_of_the_app_takes_the_same_language(client: TestClient, operator: Account) -> None:
    """The post store names the same language for the app's own letters (``Store.recipient``): the account's, else
    its browser's, else the operator's."""
    from app.services.post_store import PostStore

    _set("tester", language="en")
    make_account("zoe")
    _set("zoe", browser_language="de")
    with SessionLocal() as db:
        found = PostStore(db).recipient(_get("zoe").id)
        assert found is not None and found.language == "de"
        _set("zoe", language="fr")
        db.expire_all()
        found = PostStore(db).recipient(_get("zoe").id)
        assert found is not None and found.language == "fr"


def test_an_invitation_to_an_address_without_an_account_speaks_the_inviters_language(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    _set("tester", display_name="Robin Keller", language="de")
    answer = client.post("/api/invites", json={"email": "new@example.com", "send": True, "days": 7, "language": "en"})
    assert answer.status_code == 201, answer.text
    message = sent[-1]
    assert message["Subject"] == "Robin Keller lädt dich zu nextime ein"
    body = _body(message)
    assert "Robin Keller lädt dich zu nextime ein. Mit dem Knopf legst du dein Konto an." in body
    assert answer.json()["link"] in body
    # How long it holds, in the receiver's words.
    assert "Die Einladung gilt 7 Tage." in body
    assert "nexsuite" not in body


def test_an_english_invitation_keeps_its_wording_and_says_how_long_it_holds(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    answer = client.post("/api/invites", json={"email": "new@example.com", "send": True})
    assert answer.status_code == 201, answer.text
    message = sent[-1]
    assert message["Subject"] == "Tester invites you to nextime"
    body = _body(message)
    assert "Tester invites you to nextime. The button below makes your account." in body
    assert "The invitation holds for 7 days." in body


def test_an_invitation_speaks_the_inviters_language_before_their_page(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    """konten 1.2.0: the invitation reaches somebody without an account; whoever invites speaks for it (their own
    language, their page, their browser), only then the operator who stands for the server."""
    make_account("lead", role="operator")
    _set("tester", language="de")
    _set("lead", language="en")
    with fresh_browser(client) as other:
        assert other.post("/api/auth/login", json={"name": "lead", "password": PASSWORD}).status_code == 200
        answer = other.post("/api/invites", json={"email": "new@example.com", "send": True, "language": "de"})
    assert answer.status_code == 201, answer.text
    assert sent[-1]["Subject"] == "Lead invites you to nextime"


def test_an_invitation_by_somebody_without_a_language_speaks_their_page(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    make_account("lead", role="operator")
    _set("tester", language="en")
    with fresh_browser(client) as other:
        assert other.post("/api/auth/login", json={"name": "lead", "password": PASSWORD}).status_code == 200
        answer = other.post("/api/invites", json={"email": "new@example.com", "send": True, "language": "fr"})
    assert answer.status_code == 201, answer.text
    assert "Lead" in str(sent[-1]["Subject"]) and "invites you" not in str(sent[-1]["Subject"])
    assert sent[-1]["Content-Language"] == "fr"


def test_names_stay_on_one_line(client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    """A display name with a line break would start a new header line in the subject."""
    _set("tester", display_name="Robin\r\nBcc: x@example.com")
    answer = client.post("/api/invites", json={"email": "new@example.com", "send": True})
    assert answer.status_code == 201, answer.text
    message = sent[-1]
    assert message["Subject"] == "Robin Bcc: x@example.com invites you to nextime"
    assert "\n" not in str(message["Subject"]) and message["Bcc"] is None


def test_without_anybody_saying_a_language_the_first_operators_counts(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    """The inviter has no language and their page sends none: the instance speaks, which is its first operator."""
    make_account("lead", role="operator")
    _set("tester", language="de")
    with fresh_browser(client) as other:
        assert other.post("/api/auth/login", json={"name": "lead", "password": PASSWORD}).status_code == 200
        answer = other.post("/api/invites", json={"email": "new@example.com", "send": True})
    assert answer.status_code == 201, answer.text
    assert "lädt dich" in str(sent[-1]["Subject"])


def test_names_lose_every_control_character(client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    """Not only line breaks: DEL, C1 controls such as NEL and the Unicode line and paragraph separators break a header
    or a line too, and none of them belongs in a name."""
    odd = "Robin" + chr(127) + "Keller" + chr(0x85) + "aus" + chr(0x2028) + "Team" + chr(0x2029) + "Nord" + chr(27) + "!" + chr(0x9b) + "2J"
    _set("tester", display_name=odd)
    answer = client.post("/api/invites", json={"email": "new@example.com", "send": True})
    assert answer.status_code == 201, answer.text
    message = sent[-1]
    assert message["Subject"] == "Robin Keller aus Team Nord ! 2J invites you to nextime"
    assert "Robin Keller aus Team Nord ! 2J invites you to nextime." in _body(message)


def test_the_test_mail_finds_the_account_whatever_the_case_of_the_address(
        client: TestClient, operator: Account, sent: list[EmailMessage]) -> None:
    make_account("zoe")
    _set("zoe", email="zoe@example.com", language="de")
    answer = client.post("/api/settings/mail-test", json={"to": "Zoe@Example.COM", "language": "en"})
    assert answer.status_code == 204, answer.text
    assert sent[-1]["Subject"] == "Testmail von nextime"


@pytest.mark.parametrize(("owner", "operator_language", "page", "expect"), [
    ("de", "en", "en", "Testmail von nextime"),
    ("", "de", "en", "Testmail von nextime"),
    ("", "", "de", "Testmail von nextime"),
    ("en", "de", "de", "Test mail from nextime"),
    ("", "", "", "Test mail from nextime"),
])
def test_time3_ec10_a_mail_speaks_the_language_of_whoever_receives_it(
        client: TestClient, operator: Account, sent: list[EmailMessage], owner: str, operator_language: str,
        page: str, expect: str) -> None:
    make_account("zoe")
    _set("zoe", email="zoe@example.com", language=owner)
    _set("tester", language=operator_language)
    answer = client.post("/api/settings/mail-test", json={"to": "zoe@example.com", "language": page})
    assert answer.status_code == 204, answer.text
    assert sent[-1]["Subject"] == expect
    assert (
        "Wenn du das liest, kann nextime Mails verschicken." if "Testmail" in expect
        else "If you read this, nextime can send mail."
    ) in _body(sent[-1])


def test_a_sign_in_notes_the_browsers_language(client: TestClient, operator: Account) -> None:
    make_account("zoe")
    with fresh_browser(client) as browser:
        answer = browser.post("/api/auth/login", json={"name": "zoe", "password": PASSWORD},
                              headers={"Accept-Language": "de-AT,de;q=0.9,en;q=0.8"})
        assert answer.status_code == 200, answer.text
    assert _get("zoe").browser_language == "de"
    with fresh_browser(client) as browser:
        browser.post("/api/auth/login", json={"name": "zoe", "password": PASSWORD}, headers={"Accept-Language": "*"})
    assert _get("zoe").browser_language == "de", "a header without a language keeps what was known"


def test_a_sign_in_through_oidc_notes_the_browsers_language(
        client: TestClient, operator: Account, provider: FakeProvider) -> None:
    configure(client, provider)
    browser = fresh_browser(client)
    browser.headers["Accept-Language"] = "de-CH"
    answer = sign_in_via_oidc(browser, provider)
    assert answer.status_code == 303, answer.text
    with SessionLocal() as db:
        row = db.query(Account).filter_by(email="alex@example.com").one()
        assert row.browser_language == "de"
