"""Login/logout/me + session enforcement (SPEC requirement 1, "API surface"
auth rows). Uses the real Postgres testcontainer (``db_session``) to seed
users/sessions directly and the ASGI ``client`` fixture to drive the HTTP
surface -- both fixtures share the one testcontainer DB (see conftest.py).
"""

import http.cookies
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Session, User
from app.models.enums import UserRole
from app.security import hash_password
from app.services.session_tokens import hash_session_token, new_session_token

USERNAME = "admin"
PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(username=USERNAME, password_hash=hash_password(PASSWORD))
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


def _set_cookie_header(response: httpx.Response) -> str:
    header = response.headers.get("set-cookie")
    assert header is not None, "expected a Set-Cookie header"
    return header


def _session_token(response: httpx.Response) -> str:
    """Pull the ``tdmm_session`` token out of a login response's Set-Cookie
    header, as a string suitable for ``client.cookies.set``.
    """
    cookie: http.cookies.BaseCookie = http.cookies.SimpleCookie()
    cookie.load(_set_cookie_header(response))
    return cookie["tdmm_session"].value


# ---------------------------------------------------------------------------
# login
# ---------------------------------------------------------------------------


async def test_login_unknown_username_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/auth/login", json={"username": "nobody", "password": "whatever"}
    )

    assert response.status_code == 401
    assert "set-cookie" not in response.headers


async def test_login_wrong_password_gives_same_response_as_unknown_username(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    bad_username = await client.post(
        "/api/auth/login", json={"username": "nobody", "password": "whatever"}
    )
    bad_password = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": "wrong-password"}
    )

    assert bad_username.status_code == bad_password.status_code == 401
    assert bad_username.json() == bad_password.json()


async def test_login_correct_credentials_returns_204_and_creates_session(
    client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    before = datetime.now(UTC)

    response = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )

    assert response.status_code == 204
    assert response.content == b""

    header = _set_cookie_header(response)
    cookie: http.cookies.BaseCookie = http.cookies.SimpleCookie()
    cookie.load(header)
    morsel = cookie["tdmm_session"]
    token = morsel.value
    assert len(token) >= 32

    session = await db_session.scalar(
        select(Session).where(Session.token_hash == hash_session_token(token))
    )
    assert session is not None
    assert str(session.id) != token
    assert session.user_id == admin_user.id
    expected_expiry = before + timedelta(days=30)
    assert abs((session.expires_at - expected_expiry).total_seconds()) < 5


async def test_login_cookie_flags_default_not_secure(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    response = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )

    header = _set_cookie_header(response).lower()
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "secure" not in header


async def _login_secure(client: httpx.AsyncClient, base_url: str = "http://test") -> bool:
    response = await client.post(
        f"{base_url}/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    return "secure" in _set_cookie_header(response).lower().replace("samesite", "")


async def test_login_cookie_secure_follows_public_url_https(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    from tests.server_helpers import set_server

    await set_server(public_url="https://models.example.com")
    assert await _login_secure(client) is True


async def test_login_cookie_not_secure_for_http_public_url(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    from tests.server_helpers import set_server

    await set_server(public_url="http://models.example.com")
    assert await _login_secure(client, "https://test") is False


async def test_login_cookie_secure_follows_request_scheme_without_public_url(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    assert await _login_secure(client, "https://test") is True
    assert await _login_secure(client, "http://test") is False


# ---------------------------------------------------------------------------
# protected route enforcement (/api/auth/me stands in for "any protected
# route" -- Task 3 doesn't add any business routers yet)
# ---------------------------------------------------------------------------


async def test_me_without_cookie_is_401_with_www_authenticate(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.headers.get("www-authenticate") == "Cookie"


async def test_me_with_garbage_cookie_is_401(client: httpx.AsyncClient) -> None:
    client.cookies.set("tdmm_session", "not-a-uuid")
    response = await client.get("/api/auth/me")

    assert response.status_code == 401


async def test_me_with_valid_session_returns_username(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    await client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})

    response = await client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["username"] == USERNAME


async def test_expired_session_is_rejected(
    client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    token = new_session_token()
    expired = Session(
        token_hash=hash_session_token(token),
        user_id=admin_user.id,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    db_session.add(expired)
    await db_session.commit()

    client.cookies.set("tdmm_session", token)
    response = await client.get("/api/auth/me")

    assert response.status_code == 401


async def test_unknown_session_uuid_returns_401(
    client: httpx.AsyncClient,
) -> None:
    client.cookies.set("tdmm_session", str(uuid.uuid4()))
    response = await client.get("/api/auth/me")

    assert response.status_code == 401


# ---------------------------------------------------------------------------
# change password
# ---------------------------------------------------------------------------

NEW_PASSWORD = "a different correct horse"


async def test_change_password_success_rotates_credentials(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    await client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})

    response = await client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 200
    assert response.json() == {"api_keys_removed": 0}

    old_login = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    assert old_login.status_code == 401

    new_login = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": NEW_PASSWORD}
    )
    assert new_login.status_code == 204


async def test_change_password_wrong_current_password_is_403_and_leaves_hash_unchanged(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    await client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})

    response = await client.post(
        "/api/auth/password",
        json={"current_password": "wrong-password", "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Current password is incorrect"

    still_works = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    assert still_works.status_code == 204


async def test_change_password_rejects_short_new_password(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    await client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})

    response = await client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "new_password": "short1"},
    )

    assert response.status_code == 422

    still_works = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    assert still_works.status_code == 204


async def test_change_password_invalidates_other_sessions_but_keeps_current(
    client: httpx.AsyncClient, admin_user: User
) -> None:
    first_login = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    first_token = _session_token(first_login)

    second_login = await client.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    second_token = _session_token(second_login)

    client.cookies.set("tdmm_session", first_token)
    response = await client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert response.status_code == 200

    client.cookies.set("tdmm_session", second_token)
    second_followup = await client.get("/api/auth/me")
    assert second_followup.status_code == 401

    client.cookies.set("tdmm_session", first_token)
    first_followup = await client.get("/api/auth/me")
    assert first_followup.status_code == 200


async def test_change_password_without_cookie_is_401(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 401


# ---------------------------------------------------------------------------
# logout
# ---------------------------------------------------------------------------


async def test_logout_deletes_session_and_clears_cookie(
    client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    login = await client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})
    cookie = http.cookies.SimpleCookie()
    cookie.load(_set_cookie_header(login))
    token = cookie["tdmm_session"].value

    response = await client.post("/api/auth/logout")

    assert response.status_code == 204
    clear_header = _set_cookie_header(response).lower()
    assert "max-age=0" in clear_header

    assert (
        await db_session.scalar(
            select(Session).where(Session.token_hash == hash_session_token(token))
        )
    ) is None

    followup = await client.get("/api/auth/me")
    assert followup.status_code == 401


# ---------------------------------------------------------------------------
# last_seen_at throttling
# ---------------------------------------------------------------------------


async def test_last_seen_at_is_not_updated_within_throttle_window(
    client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    now = datetime.now(UTC)
    seeded_last_seen = now - timedelta(seconds=30)
    token = new_session_token()
    session = Session(
        token_hash=hash_session_token(token),
        user_id=admin_user.id,
        expires_at=now + timedelta(days=30),
        last_seen_at=seeded_last_seen,
    )
    db_session.add(session)
    await db_session.commit()
    await db_session.refresh(session)
    stored_last_seen = session.last_seen_at

    client.cookies.set("tdmm_session", token)
    response = await client.get("/api/auth/me")
    assert response.status_code == 200

    await db_session.refresh(session)
    assert session.last_seen_at == stored_last_seen


async def test_last_seen_at_updates_after_throttle_window(
    client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    stale = datetime.now(UTC) - timedelta(minutes=5)
    token = new_session_token()
    session = Session(
        token_hash=hash_session_token(token),
        user_id=admin_user.id,
        expires_at=datetime.now(UTC) + timedelta(days=30),
        last_seen_at=stale,
    )
    db_session.add(session)
    await db_session.commit()

    client.cookies.set("tdmm_session", token)
    response = await client.get("/api/auth/me")
    assert response.status_code == 200

    await db_session.refresh(session)
    assert session.last_seen_at > stale
    assert (datetime.now(UTC) - session.last_seen_at).total_seconds() < 5


async def test_login_refused_when_password_hash_null(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    db_session.add(User(username="sso", password_hash=None, role=UserRole.MEMBER))
    await db_session.commit()
    r = await client.post("/api/auth/login", json={"username": "sso", "password": "anything"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid username or password"


async def test_login_refused_for_inactive_user(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    db_session.add(User(username="off", password_hash=hash_password(PASSWORD), is_active=False))
    await db_session.commit()
    r = await client.post("/api/auth/login", json={"username": "off", "password": PASSWORD})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid username or password"


async def test_login_sets_last_login_at(
    authenticated_client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    await db_session.refresh(admin_user)
    assert admin_user.last_login_at is not None


async def test_existing_session_401_after_deactivation(
    authenticated_client: httpx.AsyncClient, admin_user: User, db_session: AsyncSession
) -> None:
    admin_user.is_active = False
    await db_session.commit()
    assert (await authenticated_client.get("/api/auth/me")).status_code == 401


async def test_change_password_forbidden_without_local_password(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    from app.api.auth import start_session

    user = User(username="sso2", password_hash=None, role=UserRole.MEMBER)
    db_session.add(user)
    await db_session.commit()
    resp = Response()
    await start_session(db_session, resp, user)
    client.cookies.set("tdmm_session", resp.headers["set-cookie"].split("=")[1].split(";")[0])
    r = await client.post(
        "/api/auth/password", json={"current_password": "x", "new_password": "longenough1"}
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "Current password is incorrect"
