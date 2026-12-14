"""Backend tests for organization multi-tenancy, memberships, and RBAC."""

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.organizations.models import Membership, Organization, OrganizationRole

User = get_user_model()


@pytest.fixture
def create_user():
    def _create(email: str, full_name: str = "Test User"):
        return User.objects.create_user(
            email=email,
            password="StrongPassword!2026",
            full_name=full_name,
        )

    return _create


@pytest.mark.django_db
def test_organization_creation_assigns_creator_as_owner(create_user):
    alice = create_user("alice@example.com", "Alice")
    client = APIClient()
    client.force_authenticate(user=alice)

    resp = client.post(
        "/api/organizations/",
        {"name": "Acme Engineering"},
        format="json",
    )

    assert resp.status_code == 201
    org = resp.json()["organization"]
    assert org["name"] == "Acme Engineering"
    assert org["slug"] == "acme-engineering"
    assert org["current_user_role"] == OrganizationRole.OWNER
    assert org["member_count"] == 1

    membership = Membership.objects.get(organization_id=org["id"], user=alice)
    assert membership.role == OrganizationRole.OWNER


@pytest.mark.django_db
def test_user_lists_only_their_own_organizations(create_user):
    alice = create_user("alice@example.com", "Alice")
    bob = create_user("bob@example.com", "Bob")

    alice_client = APIClient()
    alice_client.force_authenticate(user=alice)
    bob_client = APIClient()
    bob_client.force_authenticate(user=bob)

    alice_client.post("/api/organizations/", {"name": "Alice Org 1"}, format="json")
    alice_client.post("/api/organizations/", {"name": "Alice Org 2"}, format="json")
    bob_client.post("/api/organizations/", {"name": "Bob Secret Org"}, format="json")

    list_resp = alice_client.get("/api/organizations/")
    assert list_resp.status_code == 200
    names = [org["name"] for org in list_resp.json()["organizations"]]
    assert names == ["Alice Org 1", "Alice Org 2"]


@pytest.mark.django_db
def test_unauthenticated_organization_access_rejected():
    client = APIClient()
    assert client.get("/api/organizations/").status_code == 401
    assert (
        client.post("/api/organizations/", {"name": "No Auth"}, format="json").status_code
        == 401
    )


@pytest.mark.django_db
def test_membership_management_and_role_hierarchy(create_user):
    owner = create_user("owner@example.com", "Owner")
    admin_user = create_user("admin@example.com", "Admin")
    member_user = create_user("member@example.com", "Member")
    viewer_user = create_user("viewer@example.com", "Viewer")

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)

    org_id = owner_client.post(
        "/api/organizations/", {"name": "Core Platform"}, format="json"
    ).json()["organization"]["id"]

    # Owner adds Admin and Viewer
    add_admin = owner_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": admin_user.email, "role": OrganizationRole.ADMIN},
        format="json",
    )
    assert add_admin.status_code == 201
    admin_membership_id = add_admin.json()["membership"]["id"]

    # Admin can add a Member, but cannot add another Admin or Owner
    admin_client = APIClient()
    admin_client.force_authenticate(user=admin_user)

    add_member = admin_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": member_user.email, "role": OrganizationRole.MEMBER},
        format="json",
    )
    assert add_member.status_code == 201
    member_membership_id = add_member.json()["membership"]["id"]

    admin_escalate = admin_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": viewer_user.email, "role": OrganizationRole.OWNER},
        format="json",
    )
    assert admin_escalate.status_code == 403

    # Member cannot add members
    member_client = APIClient()
    member_client.force_authenticate(user=member_user)
    member_add = member_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": viewer_user.email, "role": OrganizationRole.VIEWER},
        format="json",
    )
    assert member_add.status_code == 403

    # Admin updates Member to Viewer
    demote = admin_client.patch(
        f"/api/organizations/{org_id}/members/{member_membership_id}/",
        {"role": OrganizationRole.VIEWER},
        format="json",
    )
    assert demote.status_code == 200
    assert demote.json()["membership"]["role"] == OrganizationRole.VIEWER

    # Cannot demote or remove last Owner
    owner_membership = Membership.objects.get(organization_id=org_id, user=owner)
    last_owner_demote = owner_client.patch(
        f"/api/organizations/{org_id}/members/{owner_membership.id}/",
        {"role": OrganizationRole.ADMIN},
        format="json",
    )
    assert last_owner_demote.status_code == 400
    assert last_owner_demote.json()["error"]["code"] == "last_owner_required"

    # Admin cannot remove Owner
    admin_remove_owner = admin_client.delete(
        f"/api/organizations/{org_id}/members/{owner_membership.id}/"
    )
    assert admin_remove_owner.status_code == 403

    # Owner can remove Admin
    owner_remove_admin = owner_client.delete(
        f"/api/organizations/{org_id}/members/{admin_membership_id}/"
    )
    assert owner_remove_admin.status_code == 200


@pytest.mark.django_db
def test_organization_update_and_safe_archival(create_user):
    owner = create_user("owner@example.com", "Owner")
    member = create_user("member@example.com", "Member")
    outsider = create_user("outsider@example.com", "Outsider")

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    org_id = owner_client.post(
        "/api/organizations/", {"name": "Initial Name"}, format="json"
    ).json()["organization"]["id"]

    owner_client.post(
        f"/api/organizations/{org_id}/members/",
        {"email": member.email, "role": OrganizationRole.MEMBER},
        format="json",
    )

    # Member cannot update or archive org
    member_client = APIClient()
    member_client.force_authenticate(user=member)
    assert (
        member_client.patch(
            f"/api/organizations/{org_id}/", {"name": "Blocked"}, format="json"
        ).status_code
        == 403
    )
    assert member_client.delete(f"/api/organizations/{org_id}/").status_code == 403

    # Outsider cannot read org
    outsider_client = APIClient()
    outsider_client.force_authenticate(user=outsider)
    assert outsider_client.get(f"/api/organizations/{org_id}/").status_code == 403

    # Owner updates and safely archives org
    upd = owner_client.patch(
        f"/api/organizations/{org_id}/", {"name": "Renamed Org"}, format="json"
    )
    assert upd.status_code == 200
    assert upd.json()["organization"]["name"] == "Renamed Org"

    arch = owner_client.delete(f"/api/organizations/{org_id}/")
    assert arch.status_code == 200
    assert Organization.objects.get(pk=org_id).is_archived is True
    assert owner_client.get("/api/organizations/").json()["organizations"] == []

    # Archived organization appears under ?archived=only and can be unarchived by Owner only
    archived_list = owner_client.get("/api/organizations/?archived=only").json()["organizations"]
    assert len(archived_list) == 1
    assert archived_list[0]["id"] == org_id
    assert archived_list[0]["is_archived"] is True

    assert member_client.post(f"/api/organizations/{org_id}/unarchive/").status_code == 403
    unarch = owner_client.post(f"/api/organizations/{org_id}/unarchive/")
    assert unarch.status_code == 200
    assert unarch.json()["organization"]["is_archived"] is False
    assert Organization.objects.get(pk=org_id).is_archived is False
    assert len(owner_client.get("/api/organizations/").json()["organizations"]) == 1
    assert owner_client.get("/api/organizations/?archived=only").json()["organizations"] == []
