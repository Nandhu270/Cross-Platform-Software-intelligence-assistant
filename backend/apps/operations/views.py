"""Operational views for readiness checks, HTTP metrics, pipeline runs, and audit logs."""

from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.operations.serializers import AuditLogSerializer, PipelineRunSerializer
from apps.operations.services.audit_service import list_organization_audit_logs
from apps.operations.services.monitoring_service import (
    METRICS_COLLECTOR,
    get_system_readiness_report,
)
from apps.operations.services.pipeline_tracker import list_project_pipeline_runs


class ReadinessCheckView(APIView):
    """Handle GET /api/ops/readiness/ verifying DB, storage, and configured integrations."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        report = get_system_readiness_report()
        http_status = (
            status.HTTP_200_OK
            if report["status"] == "ready"
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        return Response(report, status=http_status)


class LivenessCheckView(APIView):
    """Handle GET /api/ops/health/ as a lightweight unauthenticated liveness probe."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


class MetricsSnapshotView(APIView):
    """Handle GET /api/ops/metrics/ returning live HTTP latency and error-rate metrics."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(METRICS_COLLECTOR.snapshot(), status=status.HTTP_200_OK)


class OrganizationAuditLogListView(APIView):
    """Handle GET /api/ops/organizations/<org_id>/audit-logs/ (Admin+ only)."""

    permission_classes = [IsAuthenticated]

    def get(self, request, org_id):
        logs = list_organization_audit_logs(
            user=request.user,
            organization_id=org_id,
            action=request.query_params.get("action"),
            outcome=request.query_params.get("outcome"),
        )
        return Response(
            {"logs": AuditLogSerializer(logs, many=True).data},
            status=status.HTTP_200_OK,
        )


class ProjectPipelineRunListView(APIView):
    """Handle GET /api/ops/projects/<project_id>/pipeline-runs/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        runs = list_project_pipeline_runs(
            user=request.user,
            project_id=project_id,
            stage=request.query_params.get("stage"),
        )
        return Response(
            {"runs": PipelineRunSerializer(runs, many=True).data},
            status=status.HTTP_200_OK,
        )
