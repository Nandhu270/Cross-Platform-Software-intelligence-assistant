"""Admin registration for knowledge graph entities and relationships."""

from django.contrib import admin

from apps.knowledge_graph.models import GraphEntity, GraphRelationship


@admin.register(GraphEntity)
class GraphEntityAdmin(admin.ModelAdmin):
    list_display = ("name", "entity_type", "project", "source_file_id", "updated_at")
    list_filter = ("entity_type",)
    search_fields = ("name", "qualified_name", "canonical_key")


@admin.register(GraphRelationship)
class GraphRelationshipAdmin(admin.ModelAdmin):
    list_display = (
        "source_entity",
        "relation_type",
        "target_entity",
        "is_inferred",
        "confidence",
        "inference_source",
    )
    list_filter = ("relation_type", "is_inferred")
