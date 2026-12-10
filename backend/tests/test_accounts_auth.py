"""Backend tests for registration, login, JWT rotation, blacklist, CSRF, and throttling."""

from urllib.parse import parse_qs, urlparse

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from rest_framework.test import APIClient

User = get_user_model()


@pytest.fixture(autouse=True)
def clear_throttle_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client():
    return APIClient()


@pytest.mark.django_db
def test_register_success_sets_httponly_cookie_and_hashes_password(api_client):
    response = api_client.post(
        "/api/auth/register/",
        {
            "email": "Alice.Dev@Example.com",
            "full_name": "Alice Developer",
            "job_title": "Staff Engineer",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )

    assert response.status_code == 201
    data = response.json()
    assert "access" in data
    assert "refresh" not in data
    assert data["user"]["email"] == "alice.dev@example.com"
    assert data["user"]["full_name"] == "Alice Developer"

    cookie = response.cookies[settings.JWT_REFRESH_COOKIE_NAME]
    assert cookie.value
    assert cookie["httponly"] is True
    assert cookie["path"] == settings.JWT_REFRESH_COOKIE_PATH

    user = User.objects.get(email="alice.dev@example.com")
    assert user.check_password("StrongPassword!2026")
    assert user.password != "StrongPassword!2026"


@pytest.mark.django_db
def test_register_rejects_duplicate_email_case_insensitive(api_client):
    User.objects.create_user(
        email="dup@example.com",
        password="StrongPassword!2026",
        full_name="Existing User",
    )

    response = api_client.post(
        "/api/auth/register/",
        {
            "email": "DUP@example.com",
            "full_name": "Another User",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "email_already_exists"


@pytest.mark.django_db
def test_register_rejects_invalid_email_and_weak_password(api_client):
    bad_email_resp = api_client.post(
        "/api/auth/register/",
        {
            "email": "not-an-email",
            "full_name": "Test User",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )
    assert bad_email_resp.status_code == 400
    assert "email" in bad_email_resp.json()["error"]["details"]

    weak_pw_resp = api_client.post(
        "/api/auth/register/",
        {
            "email": "valid@example.com",
            "full_name": "Test User",
            "password": "123",
            "password_confirm": "123",
        },
        format="json",
    )
    assert weak_pw_resp.status_code == 400
    assert "error" in weak_pw_resp.json()


@pytest.mark.django_db
def test_login_success_and_wrong_password(api_client):
    User.objects.create_user(
        email="bob@example.com",
        password="StrongPassword!2026",
        full_name="Bob Builder",
    )

    bad_resp = api_client.post(
        "/api/auth/login/",
        {"email": "bob@example.com", "password": "WrongPassword!999"},
        format="json",
    )
    assert bad_resp.status_code == 401
    assert bad_resp.json()["error"]["code"] == "invalid_credentials"

    ok_resp = api_client.post(
        "/api/auth/login/",
        {"email": "bob@example.com", "password": "StrongPassword!2026"},
        format="json",
    )
    assert ok_resp.status_code == 200
    data = ok_resp.json()
    assert "access" in data
    assert "refresh" not in data
    assert data["user"]["email"] == "bob@example.com"
    assert settings.JWT_REFRESH_COOKIE_NAME in ok_resp.cookies


@pytest.mark.django_db
def test_login_throttling_enforced(api_client):
    User.objects.create_user(
        email="throttle@example.com",
        password="StrongPassword!2026",
        full_name="Throttle User",
    )

    statuses = []
    for _ in range(6):
        resp = api_client.post(
            "/api/auth/login/",
            {"email": "throttle@example.com", "password": "WrongPassword!"},
            format="json",
        )
        statuses.append(resp.status_code)

    assert statuses[:5] == [401, 401, 401, 401, 401]
    assert statuses[5] == 429


@pytest.mark.django_db
def test_access_token_validation_and_protected_endpoints(api_client):
    unauth_resp = api_client.get("/api/auth/me/")
    assert unauth_resp.status_code == 401

    api_client.credentials(HTTP_AUTHORIZATION="Bearer invalid.jwt.token")
    invalid_resp = api_client.get("/api/auth/me/")
    assert invalid_resp.status_code == 401

    reg_resp = api_client.post(
        "/api/auth/register/",
        {
            "email": "carol@example.com",
            "full_name": "Carol Coder",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )
    access_token = reg_resp.json()["access"]
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")

    me_resp = api_client.get("/api/auth/me/")
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["email"] == "carol@example.com"


@pytest.mark.django_db
def test_refresh_token_rotation_and_old_token_blacklisting(api_client):
    reg_resp = api_client.post(
        "/api/auth/register/",
        {
            "email": "rotate@example.com",
            "full_name": "Rotate User",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )
    old_refresh = reg_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME].value

    refresh_resp = api_client.post("/api/auth/refresh/")
    assert refresh_resp.status_code == 200
    new_refresh = refresh_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME].value
    assert new_refresh != old_refresh
    assert "access" in refresh_resp.json()

    # Replaying the old refresh token must fail because rotation blacklists it.
    api_client.cookies[settings.JWT_REFRESH_COOKIE_NAME] = old_refresh
    replay_resp = api_client.post("/api/auth/refresh/")
    assert replay_resp.status_code == 401
    assert replay_resp.json()["error"]["code"] == "invalid_refresh_token"


@pytest.mark.django_db
def test_logout_blacklists_refresh_token_and_clears_cookie(api_client):
    reg_resp = api_client.post(
        "/api/auth/register/",
        {
            "email": "logout@example.com",
            "full_name": "Logout User",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )
    refresh_val = reg_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME].value

    logout_resp = api_client.post("/api/auth/logout/")
    assert logout_resp.status_code == 200
    assert logout_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME].value == ""

    api_client.cookies[settings.JWT_REFRESH_COOKIE_NAME] = refresh_val
    reuse_resp = api_client.post("/api/auth/refresh/")
    assert reuse_resp.status_code == 401


@pytest.mark.django_db
def test_csrf_protection_enforced_on_refresh_and_logout():
    csrf_client = APIClient(enforce_csrf_checks=True)
    reg_resp = csrf_client.post(
        "/api/auth/register/",
        {
            "email": "csrf@example.com",
            "full_name": "CSRF User",
            "password": "StrongPassword!2026",
            "password_confirm": "StrongPassword!2026",
        },
        format="json",
    )
    assert reg_resp.status_code == 201
    csrf_token = reg_resp.cookies["csrftoken"].value

    # Missing X-CSRFToken header must be rejected with 403.
    blocked_resp = csrf_client.post("/api/auth/refresh/")
    assert blocked_resp.status_code == 403
    assert blocked_resp.json()["error"]["code"] == "csrf_failed"

    # Valid X-CSRFToken header succeeds.
    allowed_resp = csrf_client.post(
        "/api/auth/refresh/",
        HTTP_X_CSRFTOKEN=csrf_token,
    )
    assert allowed_resp.status_code == 200


@pytest.mark.django_db
def test_forgot_and_reset_password_workflow(api_client):
    User.objects.create_user(
        email="reset@example.com",
        password="OldPassword!2026",
        full_name="Reset User",
    )

    # Non-existent email still returns generic 200 without sending email.
    unknown_resp = api_client.post(
        "/api/auth/forgot-password/",
        {"email": "missing@example.com"},
        format="json",
    )
    assert unknown_resp.status_code == 200
    assert len(mail.outbox) == 0

    forgot_resp = api_client.post(
        "/api/auth/forgot-password/",
        {"email": "reset@example.com"},
        format="json",
    )
    assert forgot_resp.status_code == 200
    assert len(mail.outbox) == 1

    body = mail.outbox[0].body
    reset_link = next(line for line in body.splitlines() if "reset-password?" in line)
    query = parse_qs(urlparse(reset_link).query)
    uid = query["uid"][0]
    token = query["token"][0]

    # Invalid token fails.
    bad_reset = api_client.post(
        "/api/auth/reset-password/",
        {
            "uid": uid,
            "token": "invalid-token",
            "new_password": "NewStrongPassword!2026",
            "new_password_confirm": "NewStrongPassword!2026",
        },
        format="json",
    )
    assert bad_reset.status_code == 400

    # Valid token succeeds.
    ok_reset = api_client.post(
        "/api/auth/reset-password/",
        {
            "uid": uid,
            "token": token,
            "new_password": "NewStrongPassword!2026",
            "new_password_confirm": "NewStrongPassword!2026",
        },
        format="json",
    )
    assert ok_reset.status_code == 200

    # Token cannot be reused after password changed.
    reuse_reset = api_client.post(
        "/api/auth/reset-password/",
        {
            "uid": uid,
            "token": token,
            "new_password": "AnotherPassword!2026",
            "new_password_confirm": "AnotherPassword!2026",
        },
        format="json",
    )
    assert reuse_reset.status_code == 400

    # Login succeeds with the new password.
    login_resp = api_client.post(
        "/api/auth/login/",
        {"email": "reset@example.com", "password": "NewStrongPassword!2026"},
        format="json",
    )
    assert login_resp.status_code == 200


@pytest.mark.django_db
def test_session_expires_7_days_after_first_login_even_across_rotations(
    monkeypatch, api_client
):
    from datetime import timedelta
    from django.utils import timezone
    from rest_framework_simplejwt.tokens import RefreshToken

    User.objects.create_user(
        email="session7@example.com",
        password="StrongPassword!2026",
        full_name="Session User",
    )
    t0 = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: t0)

    login_resp = api_client.post(
        "/api/auth/login/",
        {"email": "session7@example.com", "password": "StrongPassword!2026"},
        format="json",
    )
    assert login_resp.status_code == 200
    tok1 = login_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME].value
    initial_deadline = RefreshToken(tok1)["session_expires_at"]

    # Refreshing 3 days later keeps session logged in and preserves original 7-day deadline.
    t3 = t0 + timedelta(days=3)
    monkeypatch.setattr(timezone, "now", lambda: t3)
    mid_resp = api_client.post("/api/auth/refresh/")
    assert mid_resp.status_code == 200
    tok2 = mid_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME].value
    assert RefreshToken(tok2)["session_expires_at"] == initial_deadline
    assert mid_resp.cookies[settings.JWT_REFRESH_COOKIE_NAME]["max-age"] <= 4 * 86400 + 5

    # After 7 days + 1 second from first login, refresh must require relogin.
    t8 = t0 + timedelta(days=7, seconds=1)
    monkeypatch.setattr(timezone, "now", lambda: t8)
    expired_resp = api_client.post("/api/auth/refresh/")
    assert expired_resp.status_code == 401
    assert expired_resp.json()["error"]["code"] == "session_expired"
