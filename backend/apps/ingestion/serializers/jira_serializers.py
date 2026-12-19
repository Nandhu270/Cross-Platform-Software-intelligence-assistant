"""DRF validation serializers for Jira connections and project Jira source sync."""

from rest_framework import serializers

from apps.ingestion.models import JiraConnection


class JiraConnectionCreateSerializer(serializers.Serializer):
    """Validate Jira site credentials payload."""

    base_url = serializers.CharField(max_length=255)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    api_token = serializers.CharField(required=False, allow_blank=True, default="", write_only=True)
    auth_type = serializers.ChoiceField(
        choices=JiraConnection.AuthType.choices,
        required=False,
        default=JiraConnection.AuthType.AUTO,
    )
    verify = serializers.BooleanField(required=False, default=True)


class JiraSyncSourceSerializer(serializers.Serializer):
    """Validate project Jira link ingestion payload (issue URL, project URL, JQL URL, or issue key)."""

    jira_url = serializers.CharField(max_length=1000)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    api_token = serializers.CharField(required=False, allow_blank=True, default="", write_only=True)
    auth_type = serializers.ChoiceField(
        choices=JiraConnection.AuthType.choices,
        required=False,
        default="",
    )
    save_credentials = serializers.BooleanField(required=False, default=True)
    max_issues = serializers.IntegerField(required=False, min_value=1, max_value=100)
