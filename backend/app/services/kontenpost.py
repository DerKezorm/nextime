"""The mails of the shared account module, through the shared post module: the account module says what to send
(``nexkonten.Mail``), this builds the link from the public address and the token and puts the letter into the outbox
(``services/post_store.py``). The language is the chain of the account module (konten 1.2.0, ``mail_language``):
the account's own, else its browser's at the last sign-in, else the operator's own, else the operator's browser's,
else English.
"""

from __future__ import annotations

import logging
from datetime import tzinfo

from sqlalchemy.orm import Session

from ..models import Account
from ..vendor import nexkonten, nexpost
from . import mailer, settings_service
from .konten_store import KontenStore
from .post_store import PostStore

logger = logging.getLogger("nextime.mail")

#: Where each link leads in the interface.
PAGES = {
    nexkonten.MAIL_RESET: "/reset/",
    nexkonten.MAIL_CONFIRM_EMAIL: "/email/",
}
#: The page the mail "New sign-in" leads to (its button "See signed-in devices", konten 1.0.0): Security.
SECURITY_PAGE = "/settings/security"


def mail_language(db: Session, account_id: int | str | None, page: str = "") -> str:
    """The language of a mail to this account, the same in every app (konten 1.2.0, post 1.2.0): the account's own,
    its browser's, the operator's own, the operator's browser's (the oldest operator still active), the first the post
    module has texts for; else English. An invitation to somebody without an account passes the inviting person's id
    and ``page``, the language of the page it was sent from, which comes right after the inviter's own."""
    store = KontenStore(db)
    account = store.get_account(account_id) if account_id is not None else None
    own = account.language if account is not None else ""
    return nexpost.letters.language_for(own, page, *nexkonten.profiles.mail_languages(store, account))


def link_for(db: Session, mail: nexkonten.Mail) -> str:
    if mail.kind == nexkonten.MAIL_NEW_SIGN_IN:
        base = settings_service.public_url(db)
        return f"{base}{SECURITY_PAGE}" if base else ""
    page = PAGES.get(mail.kind)
    if not page or not mail.token:
        return ""
    return f"{settings_service.public_url(db)}{page}{mail.token}"


def zone_for(account: Account | None) -> tzinfo | None:
    """The person's time zone (the one chosen under Appearance, else the home zone): the mail "New sign-in" names the
    moment in it. None: the post module's own choice."""
    if account is None:
        return None
    from . import display

    return display.zone_of(account)


def can_mail(db: Session) -> bool:
    """A mail server and the public address (a link in a mail never points anywhere a request made up)."""
    return mailer.configured(db) and bool(settings_service.public_url(db))


def deliver_now(db: Session, mail: nexkonten.Mail) -> None:
    """At once through the mail server, never through the outbox ("Forgot your password?", konten 0.3.10): raises
    when the mail did not go out (``mailer.MailError``, ``nexpost.MailError``), and the module then takes the link
    back, so that no link stays behind that nobody got."""
    if not mailer.configured(db):
        raise mailer.MailError("mail_off", "No mail server is set up.")
    letter = nexpost.letters.from_account_mail(mail, language=mail_language(db, mail.account_id),
                                               link=link_for(db, mail))
    mailer.deliver_now(db, letter)


def queue(db: Session, mail: nexkonten.Mail | None, *, by: str = "", where: str = "", days: int = 0) -> bool:
    """Into the outbox (committed here); False when nothing went in (no mail, no server, an address the post module
    refuses)."""
    if mail is None or not mailer.configured(db):
        return False
    account = db.get(Account, int(mail.account_id)) if str(mail.account_id).isdigit() else None
    language = mail_language(db, mail.account_id)
    try:
        letter = nexpost.letters.from_account_mail(mail, language=language, link=link_for(db, mail), by=by,
                                                   where=where, days=days, time_zone=zone_for(account))
    except (nexpost.MailError, ValueError) as exc:
        logger.warning("Mail not queued kind=%s reason=%s", mail.kind, type(exc).__name__)
        return False
    nexpost.outbox.queue(PostStore(db), letter)
    db.commit()
    return True
