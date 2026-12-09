"""URL routing for monitoring, readiness, audit logs, and pipeline run history."""

from django.urls import path

from apps.operations.views import (
    LivenessCheckView,
    MetricsSnapshotView,
    OrganizationAuditLogListView,
    ProjectPipelineRunListView,
    ReadinessCheckView,
)

app_name = "operations"

urlpatterns = [
    path("health/", LivenessCheckView.as_view(), name="ops-liveness"),
    path("readiness/", ReadinessCheckView.as_view(), name="ops-readiness"),
    path("metrics/", MetricsSnapshotView.as_view(), name="ops-metrics"),
    path(
        "organizations/<uuid:org_id>/audit-logs/",
        OrganizationAuditLogListView.as_view(),
        name="org-audit-logs",
    ),
    path(
        "projects/<uuid:project_id>/pipeline-runs/",
        ProjectPipelineRunListView.as_view(),
        name="project-pipeline-runs",
    ),
]
