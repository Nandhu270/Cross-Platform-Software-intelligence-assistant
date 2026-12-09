"""Django admin registrations for organizations and memberships."""

from django.contrib import admin

from apps.organizations.models import Membership, Organization


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    """Admin view for organizations."""

    list_display = ("name", "slug", "owner", "is_archived", "created_at")
    list_filter = ("is_archived",)
    search_fields = ("name", "slug", "owner__email")
    readonly_fields = ("created_at", "updated_at", "archived_at")


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    """Admin view for organization memberships."""

    list_display = ("organization", "user", "role", "joined_at")
    list_filter = ("role",)
    search_fields = ("organization__name", "organization__slug", "user__email")
    readonly_fields = ("joined_at", "updated_at")
