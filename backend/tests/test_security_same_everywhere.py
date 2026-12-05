"""konten 1.4.0, "the same in all apps": no authenticator app for an account without a password (one from before goes
off after a fresh sign-in at its provider), new recovery codes with any second factor (a passkey alone too), codes
with the first passkey, the code step of a sign-in for a passkey account with codes left, and ``me`` names how many
passkeys the account has."""

from __future__ import annotations

import importlib.util
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.db import SessionLocal
from app.main import app
from app.models import SIGN_IN_OIDC, Account, AuthSession
from app.security import SESSION_COOKIE, start_session
from app.services import settings_service, totp
from app.services.konten_store import KontenStore
from app.vendor.nexkonten import factor
from app.vendor.nexkonten.common import utcnow

from .conftest import PASSWORD, make_account, sign_in

PUBLIC_URL = "https://time.example.com"
ORIGIN = {"origin": PUBLIC_URL}


def _device_class() -> type:
    """The software passkey of the module's contract tests (``tests/nexkonten/webauthn_device.py``)."""
    path = Path(__file__).resolve().parent / "nexkonten" / "webauthn_device.py"
    spec = importlib.util.spec_from_file_location("nextime_webauthn_device", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.Device


Device = _device_class()


@pytest.fixture(autouse=True)
def _public_address() -> None:
    """Passkeys follow the public address the operator set."""
    with SessionLocal() as db:
        settings_service.save(db, {"public_url": PUBLIC_URL})


def add_passkey(client: TestClient, password: str = PASSWORD, name: str = "Laptop"):
    begun = client.post("/api/auth/passkeys/begin", json={"password": password}, headers=ORIGIN)
    assert begun.status_code == 200, begun.text
    device = Device(PUBLIC_URL, "time.example.com")
    credential = device.create(begun.json()["options"])
    return client.post("/api/auth/passkeys/finish", json={"token": begun.json()["token"], "credential": credential,
                                                          "name": name}, headers=ORIGIN)


def provider_account(name: str = "idp-user") -> tuple[TestClient, int]:
    """An account that signs in only at its provider, signed in just now."""
    with SessionLocal() as db:
        row = Account(name=name, role="member", sign_in=SIGN_IN_OIDC, email=f"{name}@example.com")
        db.add(row)
        db.commit()
        token = start_session(db, row, "127.0.0.1", "tests")
        account_id = row.id
    other = TestClient(app, base_url="http://testserver", headers={"X-Nextime-Client": "tab-idpuser0"})
    other.cookies.set(SESSION_COOKIE, token)
    return other, account_id


def sign_in_long_ago(account_id: int) -> None:
    with SessionLocal() as db:
        db.execute(update(AuthSession).where(AuthSession.account_id == account_id)
                   .values(created_at=utcnow() - timedelta(hours=2)))
        db.commit()


# --- 1. No authenticator app for an account without a password -------------------------------------------------------


def test_an_account_without_a_password_sets_up_no_app_but_turns_one_from_before_off(client: TestClient,
                                                                                     operator: Account) -> None:
    other, account_id = provider_account()
    refused = other.post("/api/auth/totp/begin")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "oidc_account"
    refused = other.post("/api/auth/totp/confirm", json={"code": "123456", "password": ""})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "oidc_account"
    # An app from before (set up when nextime still allowed it) stays until the account turns it off.
    with SessionLocal() as db:
        store = KontenStore(db)
        store.set_totp(account_id, factor.new_seed())
        db.commit()
    sign_in_long_ago(account_id)
    stale = other.post("/api/auth/totp/disable", json={"password": ""})
    assert stale.status_code == 403 and stale.json()["detail"]["code"] == "fresh_sign_in_required"
    with SessionLocal() as db:
        assert db.get(Account, account_id).totp_secret_enc  # type: ignore[union-attr]
        token = start_session(db, db.get(Account, account_id), "127.0.0.1", "tests")  # type: ignore[arg-type]
    other.cookies.set(SESSION_COOKIE, token)
    off = other.post("/api/auth/totp/disable", json={"password": ""})
    assert off.status_code == 200, off.text
    assert off.json()["two_factor"] is False


# --- 2. New recovery codes with any second factor --------------------------------------------------------------------


def test_new_codes_come_with_a_passkey_alone_and_not_without_a_factor(client: TestClient, operator: Account) -> None:
    none = client.post("/api/auth/totp/recovery", json={"password": PASSWORD})
    assert none.status_code == 409 and none.json()["detail"]["code"] == "factor_missing"
    first = add_passkey(client).json()["recovery_codes"]
    wrong = client.post("/api/auth/totp/recovery", json={"password": PASSWORD[::-1]})
    assert wrong.status_code == 401 and wrong.json()["detail"]["code"] == "wrong_password"
    renewed = client.post("/api/auth/totp/recovery", json={"password": PASSWORD})
    assert renewed.status_code == 200, renewed.text
    codes = renewed.json()["recovery_codes"]
    assert len(codes) == factor.RECOVERY_CODES and not set(codes) & set(first)
    assert renewed.json()["account"]["two_factor_recovery_left"] == factor.RECOVERY_CODES


def test_an_account_without_a_password_gets_new_codes_after_a_fresh_sign_in(client: TestClient,
                                                                            operator: Account) -> None:
    other, account_id = provider_account()
    with SessionLocal() as db:
        KontenStore(db).set_totp(account_id, factor.new_seed())
        db.commit()
    renewed = other.post("/api/auth/totp/recovery", json={"password": ""})
    assert renewed.status_code == 200, renewed.text
    assert len(renewed.json()["recovery_codes"]) == factor.RECOVERY_CODES
    sign_in_long_ago(account_id)
    stale = other.post("/api/auth/totp/recovery", json={"password": ""})
    assert stale.status_code == 403 and stale.json()["detail"]["code"] == "fresh_sign_in_required"


# --- 3. Codes with the first second factor, the first passkey too ----------------------------------------------------


def test_the_first_passkey_brings_codes_and_the_next_one_none(client: TestClient, operator: Account) -> None:
    first = add_passkey(client, name="Laptop")
    assert first.status_code == 200, first.text
    assert first.json()["name"] == "Laptop" and len(first.json()["recovery_codes"]) == factor.RECOVERY_CODES
    second = add_passkey(client, name="Phone")
    assert second.status_code == 200, second.text
    assert second.json()["recovery_codes"] is None
    # Removing the last second factor takes the codes along.
    for key in client.get("/api/auth/passkeys").json():
        gone = client.request("DELETE", f"/api/auth/passkeys/{key['uid']}", json={"password": PASSWORD})
        assert gone.status_code == 200, gone.text
    assert gone.json()["two_factor_recovery_left"] == 0 and gone.json()["passkeys"] == 0
    with SessionLocal() as db:
        assert KontenStore(db).recovery_hashes(operator.id) == []


# --- 4. The code step of a sign-in for a passkey account with codes left ---------------------------------------------


def test_a_passkey_account_with_codes_gets_the_code_field_and_signs_in_with_a_code(client: TestClient,
                                                                                    operator: Account) -> None:
    codes = add_passkey(client).json()["recovery_codes"]
    # Where the operator asks a second factor of everybody, the passkey is the second step after the password.
    assert client.put("/api/settings", json={"two_factor_required": True}).status_code == 200
    client.post("/api/auth/logout")
    client.cookies.clear()
    answer = client.post("/api/auth/login", json={"name": "tester", "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"second_factor": True, "passkey": True}
    signed = client.post("/api/auth/login/totp", json={"code": codes[0]})
    assert signed.status_code == 200, signed.text
    assert signed.json()["two_factor_recovery_left"] == factor.RECOVERY_CODES - 1
    # No codes left: only the passkey answers, the page shows no code field.
    with SessionLocal() as db:
        KontenStore(db).set_recovery(operator.id, [])
        db.commit()
    client.post("/api/auth/logout")
    client.cookies.clear()
    answer = client.post("/api/auth/login", json={"name": "tester", "password": PASSWORD})
    assert answer.json() == {"second_factor": True, "passkey": True, "code": False}
    refused = client.post("/api/auth/login/totp", json={"code": codes[1]})
    assert refused.status_code == 401


# --- 5. ``me`` names the passkeys ------------------------------------------------------------------------------------


def test_me_counts_the_passkeys_and_their_codes(client: TestClient, operator: Account) -> None:
    me = client.get("/api/auth/me").json()
    assert me["passkeys"] == 0 and me["two_factor_recovery_left"] == 0
    add_passkey(client)
    me = client.get("/api/auth/me").json()
    assert me["passkeys"] == 1 and me["two_factor"] is False
    assert me["two_factor_recovery_left"] == factor.RECOVERY_CODES
    assert len(totp.load_recovery(_stored(operator.id))) == factor.RECOVERY_CODES


# --- 6. A passkey is the way out of the required factor -------------------------------------------------------------


def require_a_factor(client: TestClient) -> None:
    """The operator requires a second factor of everybody (with a passkey of their own first)."""
    assert add_passkey(client).status_code == 200
    assert client.put("/api/settings", json={"two_factor_required": True}).status_code == 200


def test_required_mode_lets_an_account_add_a_passkey_and_go_on(client: TestClient, operator: Account) -> None:
    """The page that asks for the factor shows the box "Passkeys" too: its routes stay open while the account may only
    set up its factor, and the first passkey brings the recovery codes and frees the account."""
    require_a_factor(client)
    anna = TestClient(app, base_url="http://testserver", headers={"X-Nextime-Client": "tab-anna0000"})
    sign_in(anna, make_account("anna"))
    me = anna.get("/api/auth/me").json()
    assert me["second_factor_setup_required"] is True and me["factor_state"] == "required"
    assert anna.get("/api/oidc/me").status_code == 403
    assert anna.get("/api/auth/passkeys").json() == []
    made = add_passkey(anna)
    assert made.status_code == 200, made.text
    assert len(made.json()["recovery_codes"]) == factor.RECOVERY_CODES
    me = anna.get("/api/auth/me").json()
    assert me["second_factor_setup_required"] is False and me["factor_state"] == "passkey"
    assert me["passkeys"] == 1 and me["two_factor_recovery_left"] == factor.RECOVERY_CODES
    assert anna.get("/api/oidc/me").status_code == 200
    assert [key["uid"] for key in anna.get("/api/auth/passkeys").json()] == [made.json()["uid"]]


def test_an_account_without_a_password_is_locked_until_it_adds_a_passkey(client: TestClient,
                                                                          operator: Account) -> None:
    """konten 1.4.0 (the same in every app): where the operator requires a factor and a passkey can be added here, an
    account through a provider that does not check the factor owes one, a passkey (no authenticator, ``oidc_account``).
    It reaches only the page that asks for it, ``factor_state`` and the lock say the same; the passkey frees it."""
    require_a_factor(client)
    other, _account_id = provider_account()
    me = other.get("/api/auth/me").json()
    assert me["factor_state"] == "required" and me["second_factor_setup_required"] is True
    blocked = other.get("/api/oidc/me")
    assert blocked.status_code == 403 and blocked.json()["detail"]["code"] == "second_factor_setup_required"
    assert other.post("/api/auth/totp/begin").json()["detail"]["code"] == "oidc_account"
    made = add_passkey(other, "")
    assert made.status_code == 200, made.text
    assert len(made.json()["recovery_codes"]) == factor.RECOVERY_CODES
    me = other.get("/api/auth/me").json()
    assert me["factor_state"] == "passkey" and me["second_factor_setup_required"] is False
    assert other.get("/api/oidc/me").status_code == 200


@pytest.mark.parametrize("how", ["http", "passkeys_off"])
def test_an_account_without_a_password_is_spared_where_no_passkey_can_be_added(client: TestClient,
                                                                                operator: Account, how: str) -> None:
    """The public address is not https, or the operator switched passkeys off: no way to a factor here, no lock."""
    require_a_factor(client)
    with SessionLocal() as db:
        if how == "http":
            settings_service.save(db, {"public_url": "http://time.example.com"})
        else:
            settings_service.save(db, {"passkeys_allowed": False})
    other, _account_id = provider_account()
    me = other.get("/api/auth/me").json()
    assert me["factor_state"] == "none" and me["second_factor_setup_required"] is False
    assert other.get("/api/oidc/me").status_code == 200


def test_an_account_without_a_password_through_a_provider_that_checks_the_factor_is_not_locked(
        client: TestClient, operator: Account) -> None:
    """A session through a provider whose entry checks the second factor (``provider_checked``) asks nothing here,
    though a passkey could be added; ``factor_state`` says so too. Another session of it without the check is locked."""
    require_a_factor(client)
    with SessionLocal() as db:
        row = Account(name="idp-trust", role="member", sign_in=SIGN_IN_OIDC, email="t@example.com")
        db.add(row)
        db.commit()
        checked = start_session(db, row, "127.0.0.1", "tests", provider_checked=True)
        unchecked = start_session(db, row, "127.0.0.1", "tests")
    for token, locked in ((checked, False), (unchecked, True)):
        browser = TestClient(app, base_url="http://testserver", headers={"X-Nextime-Client": "tab-idptrust"})
        browser.cookies.set(SESSION_COOKIE, token)
        me = browser.get("/api/auth/me").json()
        assert me["second_factor_setup_required"] is locked
        assert me["factor_state"] == ("required" if locked else "none")
        assert browser.get("/api/oidc/me").status_code == (403 if locked else 200)


def _stored(account_id: int) -> str:
    with SessionLocal() as db:
        row = db.get(Account, account_id)
        assert row is not None
        return row.totp_recovery
