"""Synchronous pipeline execution tracking with timing, counts, and failure persistence."""

import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.utils import timezone

from apps.operations.models import PipelineRun, PipelineStatus
from apps.organizations.permissions import resolve_organization_membership
from apps.projects.services.project_service import get_project_for_user


@dataclass
class PipelineRunTracker:
    """Mutable stats container populated by services during a tracked stage run."""

    items_processed: int = 0
    items_skipped: int = 0
    items_failed: int = 0
    metrics: dict = field(default_factory=dict)


@contextmanager
def track_pipeline_run(
    *,
    project,
    stage: str,
    repository=None,
    user=None,
):
    """Record a PipelineRun row preserving duration and failure reason even when exceptions occur."""
    run = PipelineRun.objects.create(
        organization=project.organization,
        project=project,
        repository=repository,
        triggered_by=user if (user and getattr(user, "is_authenticated", False)) else None,
        stage=stage,
        status=PipelineStatus.RUNNING,
    )
    tracker = PipelineRunTracker()
    start = time.perf_counter()
    try:
        yield tracker
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        run.status = PipelineStatus.FAILED
        run.duration_ms = round(elapsed_ms, 2)
        run.items_processed = tracker.items_processed
        run.items_skipped = tracker.items_skipped
        run.items_failed = max(1, tracker.items_failed)
        run.error_message = str(exc)[:2000]
        run.metrics = tracker.metrics
        run.finished_at = timezone.now()
        run.save()
        raise
    else:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        run.status = PipelineStatus.COMPLETED
        run.duration_ms = round(elapsed_ms, 2)
        run.items_processed = tracker.items_processed
        run.items_skipped = tracker.items_skipped
        run.items_failed = tracker.items_failed
        run.metrics = tracker.metrics
        run.finished_at = timezone.now()
        run.save()


def list_project_pipeline_runs(
    *,
    user,
    project_id,
    stage: str | None = None,
    limit: int = 50,
):
    """List pipeline execution runs for an authorized project (Viewer+ permitted)."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(user=user, organization_id=project.organization_id)
    qs = PipelineRun.objects.filter(project=project)
    if stage:
        qs = qs.filter(stage=stage.strip())
    return qs[: max(1, min(int(limit or 50), 200))]
