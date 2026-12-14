"""URL routing for organization and membership management."""

from django.urls import path

from apps.organizations.views.membership_views import (
    MembershipDetailView,
    MembershipListCreateView,
)
from apps.organizations.views.organization_views import (
    OrganizationDetailView,
    OrganizationListCreateView,
    OrganizationUnarchiveView,
)
from apps.projects.views.project_views import (
    OrganizationProjectListCreateView,
    ProjectDetailView,
    ProjectUnarchiveView,
)

app_name = "organizations"

urlpatterns = [
    path("", OrganizationListCreateView.as_view(), name="organization-list-create"),
    path("<uuid:org_id>/", OrganizationDetailView.as_view(), name="organization-detail"),
    path(
        "<uuid:org_id>/unarchive/",
        OrganizationUnarchiveView.as_view(),
        name="organization-unarchive",
    ),
    path(
        "<uuid:org_id>/members/",
        MembershipListCreateView.as_view(),
        name="membership-list-create",
    ),
    path(
        "<uuid:org_id>/members/<uuid:membership_id>/",
        MembershipDetailView.as_view(),
        name="membership-detail",
    ),
    path(
        "<uuid:org_id>/projects/",
        OrganizationProjectListCreateView.as_view(),
        name="organization-project-list-create",
    ),
    path(
        "<uuid:org_id>/projects/<uuid:project_id>/",
        ProjectDetailView.as_view(),
        name="organization-project-detail",
    ),
    path(
        "<uuid:org_id>/projects/<uuid:project_id>/unarchive/",
        ProjectUnarchiveView.as_view(),
        name="organization-project-unarchive",
    ),
]
