"""Hourly sweep of expired 2FA ephemeral tokens, email OTP codes and OAuth
tokens and connections."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, or_

from app.models import AuthEphemeralToken, OAuthGrant, OAuthToken, UserOtpCode
from app.tasks import base
from app.tasks.celery_app import celery_app

# A used code or refresh token is remembered this long, to notice its reuse.
_USED_KEPT = timedelta(days=30)


@celery_app.task(name="app.tasks.auth.sweep_ephemeral")
def sweep_ephemeral() -> int:
    now = datetime.now(UTC)
    with base.sync_session() as session:
        n = session.execute(
            delete(AuthEphemeralToken).where(AuthEphemeralToken.expires_at < now)
        ).rowcount
        n += session.execute(delete(UserOtpCode).where(UserOtpCode.expires_at < now)).rowcount
        n += session.execute(
            delete(OAuthToken).where(
                or_(
                    and_(OAuthToken.used_at.is_(None), OAuthToken.expires_at < now),
                    OAuthToken.used_at < now - _USED_KEPT,
                )
            )
        ).rowcount
        # Never exchanged, or unused for too long.
        n += session.execute(
            delete(OAuthGrant).where(OAuthGrant.expires_at < now - timedelta(hours=1))
        ).rowcount
        session.commit()
    return n
