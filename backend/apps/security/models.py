from django.db import models


class SecurityEvent(models.Model):
    """Append-only record of something worth a human's attention on the admin
    portal. Detection is alert-only: nothing here blocks a request."""

    class Severity(models.TextChoices):
        INFO = 'info', 'Info'
        WARNING = 'warning', 'Warning'
        HIGH = 'high', 'High'

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    event_type = models.CharField(max_length=40, db_index=True)
    severity = models.CharField(max_length=10, choices=Severity.choices, default=Severity.INFO)
    country = models.CharField(max_length=2, blank=True, db_index=True)  # CF-IPCountry
    ip = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    username = models.CharField(max_length=150, blank=True)
    path = models.CharField(max_length=300, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    # Set when an email went out for this event; also the de-duplication key.
    incident = models.ForeignKey('Incident', null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name='events')
    alert_key = models.CharField(max_length=200, blank=True, db_index=True)
    alerted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.created_at:%Y-%m-%d %H:%M} {self.event_type} {self.ip or ""}'


class Incident(models.Model):
    """Something an admin should look at. Detections open or extend one
    automatically; admins can also raise one by hand. Admins triage them:
    nothing here is ever resolved by the system itself."""

    SEVERITIES = ['Critical', 'High', 'Medium', 'Low']
    STATUSES = ['New', 'In progress', 'Resolved', 'Dismissed']

    title = models.CharField(max_length=200)
    severity = models.CharField(max_length=10, default='Medium')
    status = models.CharField(max_length=12, default='New', db_index=True)
    owner = models.CharField(max_length=150, default='Unassigned')
    alerts = models.PositiveIntegerField(default=1)
    user = models.CharField(max_length=150, blank=True)
    source = models.CharField(max_length=60, blank=True)
    notes = models.TextField(blank=True)
    # event_type + ip: repeat detections extend the open incident, not a new one
    group_key = models.CharField(max_length=200, blank=True, db_index=True)
    created = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created']

    @property
    def code(self):
        return f'INC-{1000 + self.pk}'

    def __str__(self):
        return f'{self.code} {self.title}'


class Workspace(models.Model):
    """Single shared document holding the console's analyst content (rules,
    hunts, notebooks, playbooks, posts, audit, settings). `rev` guards against
    two admins silently overwriting each other."""

    data = models.JSONField(default=dict)
    rev = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=150, blank=True)
