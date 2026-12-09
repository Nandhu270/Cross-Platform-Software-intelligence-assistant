"""Relational knowledge graph models storing cross-source entities, edges, and evidence."""

import hashlib
import uuid

from django.db import models

from apps.ingestion.models import Repository
from apps.knowledge_base.models import ExternalSourceDocument
from apps.organizations.models import Organization
from apps.parsing.models import ParsedDocument
from apps.projects.models import Project


class EntityType(models.TextChoices):
    """Canonical software knowledge graph entity types."""

    ORGANIZATION = "organization", "Organization"
    PROJECT = "project", "Project"
    REPOSITORY = "repository", "Repository"
    DIRECTORY = "directory", "Directory"
    FILE = "file", "File"
    SYMBOL = "symbol", "Symbol"
    API_OPERATION = "api_operation", "API Operation"
    SCHEMA = "schema", "Schema"
    ISSUE = "issue", "Issue"
    PULL_REQUEST = "pull_request", "Pull Request"
    COMMIT = "commit", "Commit"
    TEST = "test", "Test"
    DOCUMENT = "document", "Document"


class RelationType(models.TextChoices):
    """Canonical directed relationship types across software artifacts."""

    CONTAINS = "CONTAINS", "CONTAINS"
    DEFINES = "DEFINES", "DEFINES"
    CALLS = "CALLS", "CALLS"
    IMPORTS = "IMPORTS", "IMPORTS"
    TESTS = "TESTS", "TESTS"
    DOCUMENTS = "DOCUMENTS", "DOCUMENTS"
    REFERENCES = "REFERENCES", "REFERENCES"
    MODIFIES = "MODIFIES", "MODIFIES"
    FIXES = "FIXES", "FIXES"
    USES_SCHEMA = "USES_SCHEMA", "USES_SCHEMA"


def compute_canonical_key_hash(canonical_key: str) -> str:
    """Compute fixed-length SHA-256 hash so composite MySQL unique constraints never exceed key limits."""
    return hashlib.sha256((canonical_key or "").encode("utf-8")).hexdigest()


class GraphEntity(models.Model):
    """Project-scoped knowledge graph node linked to canonical documents and Qdrant chunk IDs."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="graph_entities",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="graph_entities",
    )
    entity_type = models.CharField(
        max_length=32,
        choices=EntityType.choices,
        db_index=True,
    )
    canonical_key = models.CharField(max_length=500)
    canonical_key_hash = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=255, db_index=True)
    qualified_name = models.CharField(max_length=500, blank=True, default="")

    repository = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="graph_entities",
    )
    parsed_document = models.ForeignKey(
        ParsedDocument,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="graph_entities",
    )
    external_source = models.ForeignKey(
        ExternalSourceDocument,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="graph_entities",
    )
    source_file_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    chunk_ids = models.JSONField(default=list, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_graph_entity"
        ordering = ["entity_type", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "entity_type", "canonical_key_hash"],
                name="unique_project_entity_key_hash",
            )
        ]
        indexes = [
            models.Index(fields=["project", "entity_type", "name"]),
        ]

    def save(self, *args, **kwargs):
        self.canonical_key_hash = compute_canonical_key_hash(self.canonical_key)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.entity_type}:{self.name} ({self.project_id})"


class GraphRelationship(models.Model):
    """Directed edge between two project entities preserving evidence and inference provenance."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="graph_relationships",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="graph_relationships",
    )
    source_entity = models.ForeignKey(
        GraphEntity,
        on_delete=models.CASCADE,
        related_name="outgoing_relationships",
    )
    target_entity = models.ForeignKey(
        GraphEntity,
        on_delete=models.CASCADE,
        related_name="incoming_relationships",
    )
    relation_type = models.CharField(
        max_length=32,
        choices=RelationType.choices,
        db_index=True,
    )
    is_inferred = models.BooleanField(default=False, db_index=True)
    confidence = models.FloatField(default=1.0)
    inference_source = models.CharField(
        max_length=120,
        blank=True,
        default="deterministic_extractor",
    )
    evidence = models.JSONField(default=list, blank=True)
    chunk_ids = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_graph_relationship"
        ordering = ["-confidence", "relation_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source_entity", "relation_type", "target_entity"],
                name="unique_project_graph_edge",
            )
        ]
        indexes = [
            models.Index(fields=["project", "relation_type", "is_inferred"]),
        ]

    def __str__(self) -> str:
        tag = "inferred" if self.is_inferred else "verified"
        return f"{self.source_entity.name} -[{self.relation_type} ({tag})]-> {self.target_entity.name}"
