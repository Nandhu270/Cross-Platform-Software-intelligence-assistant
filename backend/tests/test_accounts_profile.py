"""Backend tests for user profile retrieval, updates, and password changes."""

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

User = get_user_model()


@pytest.mark.django_db
def test_profile_retrieval_and_update():
    user = User.objects.create_user(
        email="profile@example.com",
        password="StrongPassword!2026",
        full_name="Original Name",
        job_title="Developer",
    )
    client = APIClient()
    client.force_authenticate(user=user)

    get_resp = client.get("/api/auth/me/")
    assert get_resp.status_code == 200
    assert get_resp.json()["user"]["full_name"] == "Original Name"

    patch_resp = client.patch(
        "/api/auth/me/",
        {
            "full_name": "Updated Name",
            "job_title": "Principal Architect",
            "bio": "Building universal software intelligence.",
            "is_staff": True,
            "email": "hijack@example.com",
        },
        format="json",
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()["user"]
    assert updated["full_name"] == "Updated Name"
    assert updated["job_title"] == "Principal Architect"
    assert updated["bio"] == "Building universal software intelligence."
    assert updated["email"] == "profile@example.com"

    user.refresh_from_db()
    assert user.is_staff is False


@pytest.mark.django_db
def test_change_password_success_and_wrong_current_password():
    user = User.objects.create_user(
        email="changepw@example.com",
        password="InitialPassword!2026",
        full_name="PW User",
    )
    client = APIClient()
    client.force_authenticate(user=user)

    bad_resp = client.post(
        "/api/auth/change-password/",
        {
            "current_password": "WrongPassword!2026",
            "new_password": "NewStrongPassword!2026",
            "new_password_confirm": "NewStrongPassword!2026",
        },
        format="json",
    )
    assert bad_resp.status_code == 400
    assert bad_resp.json()["error"]["code"] == "incorrect_password"

    ok_resp = client.post(
        "/api/auth/change-password/",
        {
            "current_password": "InitialPassword!2026",
            "new_password": "NewStrongPassword!2026",
            "new_password_confirm": "NewStrongPassword!2026",
        },
        format="json",
    )
    assert ok_resp.status_code == 200

    user.refresh_from_db()
    assert user.check_password("NewStrongPassword!2026")
