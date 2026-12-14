from django.contrib import admin

from .models import Incident, SecurityEvent


class ReadOnly(admin.ModelAdmin):
    # Read-only: the log is evidence. Triage happens in the security console.
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False


@admin.register(SecurityEvent)
class SecurityEventAdmin(ReadOnly):
    list_display = ('created_at', 'event_type', 'severity', 'ip', 'country', 'username', 'path')
    list_filter = ('severity', 'event_type')
    search_fields = ('ip', 'username', 'path')


@admin.register(Incident)
class IncidentAdmin(ReadOnly):
    list_display = ('code', 'title', 'severity', 'status', 'owner', 'alerts', 'created')
    list_filter = ('severity', 'status')
