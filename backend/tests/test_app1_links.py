"""Links to events open in the app (``/api/app/1`` 0.9, feature ``links``, follow-up 7; TIMEIOS-29):
``/.well-known/apple-app-site-association`` lists an event's fixed address and a calendar's page, and keeps guest
links, the calendar account's setup, the app's sign-in and the API in the browser."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.routers import app_links


def test_hello_names_links(client: TestClient) -> None:
    with TestClient(client.app) as phone:
        assert "links" in phone.get("/api/app/1/hello").json()["features"]


def test_the_association_names_the_app_and_the_addresses_of_an_event(client: TestClient) -> None:
    with TestClient(client.app) as apple:
        answer = apple.get("/.well-known/apple-app-site-association")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("application/json")
    assert "max-age=3600" in answer.headers["cache-control"]
    details = answer.json()["applinks"]["details"]
    assert details[0]["appIDs"] == ["6KQSFL9GA3.dev.nexapps.nextime"]
    components = details[0]["components"]
    opened = [item for item in components if not item.get("exclude")]
    assert {"/": "/day", "?": {"event": "?*"}} in [{k: v for k, v in item.items() if k != "comment"} for item in opened]
    assert any(item["/"] == "/calendar/*" for item in opened)
    # What stays in the browser comes before anything that opens in the app (Apple takes the first that fits).
    kept = [item["/"] for item in components if item.get("exclude")]
    assert set(kept) == {"/abo/*", "/setup/*", "/app-connect", "/api/*"}
    assert max(components.index(item) for item in components if item.get("exclude")) < min(
        components.index(item) for item in opened)


def test_without_app_ids_there_is_no_file(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "apple_app_ids", "")
    with TestClient(client.app) as apple:
        assert apple.get("/.well-known/apple-app-site-association").status_code == 404
    assert app_links.app_ids() == []


def test_the_setting_takes_only_apple_app_ids() -> None:
    assert Settings(apple_app_ids="ABCDE12345.com.example.calendar, 6KQSFL9GA3.dev.nexapps.nextime").apple_app_ids
    with pytest.raises(ValueError):
        Settings(apple_app_ids="dev.nexapps.nextime")
