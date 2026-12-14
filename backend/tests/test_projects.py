"""Backend tests for project management, RBAC, and cross-tenant isolation."""

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.organizations.models import OrganizationRole
from apps.projects.models import Project

User = get_user_model()


@pytest.fixture
def create_user():
    def _create(email: str, full_name: str = "User"):
        return User.objects.create_user(
            email=email,
            password="StrongPassword!2026",
            full_name=full_name,
        )

    return _create


@pytest.mark.django_db
def test_project_crud_and_role_permissions(create_user):
    owner = create_user("owner@example.com", "Owner")
    member = create_user("member@example.com", "Member")
    viewer = create_user("viewer@example.com", "Viewer")

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)

    org_id = owner_client.post(
        "/api/organizations/", {"name": "Project Org"}, format="json"
    ).json()["organization"]["id"]

    owner_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": member.email, "role": OrganizationRole.MEMBER},
        format="json",
    )
    owner_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": viewer.email, "role": OrganizationRole.VIEWER},
        format="json",
    )

    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)
    member_client = APIClient()
    member_client.force_authenticate(user=member)

    # Viewer cannot create project
    viewer_create = viewer_client.post(
        f"/api/organizations/{org_id}/projects/",
        {"name": "Viewer Blocked"},
        format="json",
    )
    assert viewer_create.status_code == 403

    # Member can create project
    member_create = member_client.post(
        f"/api/organizations/{org_id}/projects/",
        {"name": "Parser Engine", "description": "Tree-sitter core"},
        format="json",
    )
    assert member_create.status_code == 201
    project_id = member_create.json()["project"]["id"]

    # Viewer can read project list and detail, but cannot edit or archive
    assert len(viewer_client.get(f"/api/organizations/{org_id}/projects/").json()["projects"]) == 1
    assert viewer_client.get(f"/api/projects/{project_id}/").status_code == 200
    assert (
        viewer_client.patch(
            f"/api/projects/{project_id}/", {"name": "Viewer Edit"}, format="json"
        ).status_code
        == 403
    )

    # Member can edit, but cannot archive (Admin/Owner only)
    member_edit = member_client.patch(
        f"/api/organizations/{org_id}/projects/{project_id}/",
        {"description": "Updated description"},
        format="json",
    )
    assert member_edit.status_code == 200
    assert member_edit.json()["project"]["description"] == "Updated description"
    assert member_client.delete(f"/api/projects/{project_id}/").status_code == 403

    # Owner can archive project safely
    owner_archive = owner_client.delete(f"/api/organizations/{org_id}/projects/{project_id}/")
    assert owner_archive.status_code == 200
    assert Project.objects.get(pk=project_id).is_archived is True
    assert owner_client.get(f"/api/organizations/{org_id}/projects/").json()["projects"] == []

    # Archived project appears under ?archived=only and can be unarchived by Admin/Owner
    archived_projects = owner_client.get(
        f"/api/organizations/{org_id}/projects/?archived=only"
    ).json()["projects"]
    assert len(archived_projects) == 1
    assert archived_projects[0]["id"] == project_id
    assert archived_projects[0]["is_archived"] is True

    assert member_client.post(f"/api/projects/{project_id}/unarchive/").status_code == 403
    unarch_resp = owner_client.post(f"/api/projects/{project_id}/unarchive/")
    assert unarch_resp.status_code == 200
    assert unarch_resp.json()["project"]["is_archived"] is False
    assert Project.objects.get(pk=project_id).is_archived is False
    assert len(owner_client.get(f"/api/organizations/{org_id}/projects/").json()["projects"]) == 1
    assert (
        owner_client.get(f"/api/organizations/{org_id}/projects/?archived=only").json()["projects"]
        == []
    )


@pytest.mark.django_db
def test_cross_tenant_project_access_blocked(create_user):
    alice = create_user("alice@example.com", "Alice")
    bob = create_user("bob@example.com", "Bob")

    alice_client = APIClient()
    alice_client.force_authenticate(user=alice)
    bob_client = APIClient()
    bob_client.force_authenticate(user=bob)

    org_a = alice_client.post(
        "/api/organizations/", {"name": "Org Alpha"}, format="json"
    ).json()["organization"]["id"]
    org_b = bob_client.post(
        "/api/organizations/", {"name": "Org Beta"}, format="json"
    ).json()["organization"]["id"]

    proj_b = bob_client.post(
        f"/api/organizations/{org_b}/projects/",
        {"name": "Beta Private Repo"},
        format="json",
    ).json()["project"]["id"]

    # Alice cannot list Org Beta projects
    assert alice_client.get(f"/api/organizations/{org_b}/projects/").status_code == 403

    # Alice cannot access Beta project via Org Beta URL
    assert (
        alice_client.get(f"/api/organizations/{org_b}/projects/{proj_b}/").status_code
        == 403
    )

    # Alice cannot access Beta project by mixing Org Alpha ID + Beta project ID
    assert (
        alice_client.get(f"/api/organizations/{org_a}/projects/{proj_b}/").status_code
        == 404
    )

    # Alice cannot access Beta project via direct /api/projects/<id>/ endpoint
    assert alice_client.get(f"/api/projects/{proj_b}/").status_code == 403
    assert (
        alice_client.patch(
            f"/api/projects/{proj_b}/", {"name": "Hijacked"}, format="json"
        ).status_code
        == 403
    )
    assert alice_client.delete(f"/api/projects/{proj_b}/").status_code == 403
