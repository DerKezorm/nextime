""""Erinnern" and "Mitteilungen" per device with the app, and whether the server reaches the relay (``/api/app/1`` 0.9,
feature ``reminder_switches``, rest of follow-up 5; TIMEIOS-20 AC-5, AC-12, EC-13): the same switch in the app and in
the web."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.models import Account, AppDevice
from app.services import apppush

from .conftest import make_account, new_client
from .test_time29 import _fresh, call, pair  # noqa: F401


@pytest.fixture(autouse=True)
def quiet_relay(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    asked: list[str] = []
    monkeypatch.setattr(get_settings(), "push_relay", "https://push.example.com/")
    monkeypatch.setattr(apppush, "GET", lambda url: asked.append(url) or 200)
    apppush.forget()
    yield asked
    apppush.forget()


def test_hello_names_reminder_switches(client: TestClient) -> None:
    with TestClient(client.app) as phone:
        assert "reminder_switches" in phone.get("/api/app/1/hello").json()["features"]


def test_both_switches_start_on_and_the_app_switches_what_the_browser_shows(client: TestClient,
                                                                             account: Account) -> None:
    device = pair(client)
    me = call("GET", "/me", device["token"]).json()
    assert me["switches"] == {"reminders": True, "notifications": True}
    changed = call("PUT", "/device/switches", device["token"], json={"reminders": False})
    assert changed.status_code == 200, changed.text
    assert changed.json()["reminders"] is False and changed.json()["notifications"] is True
    shown = client.get("/api/reminders").json()["apps"]
    assert [(row["name"], row["reminders"], row["notifications"]) for row in shown] == [
        ("Mika's iPhone", False, True)]
    call("PUT", "/device/switches", device["token"], json={"notifications": False})
    assert call("GET", "/device/switches", device["token"]).json()["notifications"] is False
    # "Mitteilungen" is the module's kind "changes": no notifications of changes reach the device.
    with SessionLocal() as db:
        row = db.get(AppDevice, int(device["device"]["id"]))
        assert row is not None and apppush.shows_alerts(row) is False


def test_the_browser_switches_the_same_and_only_the_own_devices(client: TestClient, account: Account) -> None:
    device = pair(client)
    device_id = int(device["device"]["id"])
    answer = client.put(f"/api/reminders/apps/{device_id}", json={"reminders": False, "notifications": False})
    assert answer.status_code == 200, answer.text
    assert call("GET", "/me", device["token"]).json()["switches"] == {"reminders": False, "notifications": False}
    other = make_account("ben")
    with new_client(other) as ben:
        assert ben.put(f"/api/reminders/apps/{device_id}", json={"reminders": True}).status_code == 404
        assert ben.get("/api/reminders").json()["apps"] == []
    assert call("GET", "/device/switches", device["token"]).json()["reminders"] is False


def test_relay_ok_says_whether_the_relay_answered(client: TestClient, account: Account,
                                                  monkeypatch: pytest.MonkeyPatch,
                                                  quiet_relay: list[str]) -> None:
    device = pair(client)
    # Not asked yet: not known to work.
    assert call("GET", "/me", device["token"]).json()["offers"]["relay_ok"] is False
    assert apppush.check_relay() is True
    assert quiet_relay == ["https://push.example.com/health"]
    assert call("GET", "/me", device["token"]).json()["offers"]["relay_ok"] is True
    assert client.get("/api/reminders").json()["relay_ok"] is True
    monkeypatch.setattr(apppush, "GET", lambda url: 503)
    assert apppush.check_relay() is False
    assert call("GET", "/device/switches", device["token"]).json()["relay_ok"] is False

    def unreachable(url: str) -> int:
        raise OSError("no route")

    monkeypatch.setattr(apppush, "GET", unreachable)
    apppush.check_relay()
    assert call("GET", "/me", device["token"]).json()["offers"]["relay_ok"] is False
    # Without a relay nothing is asked and nothing can arrive.
    monkeypatch.setattr(get_settings(), "push_relay", "")
    assert apppush.check_relay() is False
