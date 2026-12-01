"""Links to events open in the app for iPhone and iPad ("Universal Links", contract of the app 0.9, ``links``;
TIMEIOS-29).

Apple asks every domain an app names for ``/.well-known/apple-app-site-association`` and opens the addresses it lists
in the app instead of the browser. Listed are the fixed addresses of an event (``/day?day=…&event=…[&occurrence=…]``,
the ``web_url`` of ``/api/v1``) and the page of a calendar (``/calendar/<id>``). Everything else stays in the browser:
guest links ``/abo/…`` (for people without an account), the setup of the calendar account ``/setup/…``, the sign-in to
the app ``/app-connect``, the start page, the settings, the API.

The file is served without signing in and before the setup: Apple's servers fetch it, never a person. Whether a link
really opens in the app decides the app: only for a server connected there (otherwise it hands the link back to the
browser), and only for domains the app was built with. For other servers the event's panel in the web has „In der App
öffnen“ (``nextime://open?…``).
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..config import get_settings
from ..errors import detail

router = APIRouter()


def app_ids() -> list[str]:
    """``NEXTIME_APPLE_APP_IDS`` as a list, empty entries left out."""
    return [entry.strip() for entry in get_settings().apple_app_ids.split(",") if entry.strip()]


def association(ids: list[str]) -> dict:
    """The file's content for the given apps. Apple takes the first component that fits, so what stays in the
    browser comes first."""
    components: list[dict] = [
        {"/": "/abo/*", "exclude": True, "comment": "guest links stay in the browser"},
        {"/": "/setup/*", "exclude": True, "comment": "the calendar account is set up in the browser"},
        {"/": "/app-connect", "exclude": True, "comment": "signing the app in happens in the browser"},
        {"/": "/api/*", "exclude": True, "comment": "the interface is no page"},
        {"/": "/day", "?": {"event": "?*"}, "comment": "an event, or one occurrence of a series"},
        {"/": "/calendar/*", "comment": "a calendar's page"},
    ]
    return {"applinks": {"details": [{"appIDs": ids, "components": components}]}}


@router.get("/.well-known/apple-app-site-association", include_in_schema=False)
def apple_app_site_association() -> JSONResponse:
    ids = app_ids()
    if not ids:
        return JSONResponse(status_code=404, content={"detail": detail("not_found", "Not found.")})
    # Apple's CDN fetches it now and then; an hour is plenty for a change of the setting to arrive.
    return JSONResponse(association(ids), headers={"Cache-Control": "public, max-age=3600"})
