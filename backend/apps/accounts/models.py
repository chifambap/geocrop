import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Extended user with role and organisation."""

    class Role(models.TextChoices):
        ADMIN      = 'admin',      'Admin'
        COLLECTOR  = 'collector',  'Collector'
        VALIDATOR  = 'validator',  'Validator'
        VIEWER     = 'viewer',     'Viewer'

    role         = models.CharField(max_length=20, choices=Role.choices, default=Role.COLLECTOR)
    organisation = models.CharField(max_length=200, blank=True)
    phone        = models.CharField(max_length=30, blank=True)
    created_at   = models.DateTimeField(auto_now_add=True)
    last_seen    = models.DateTimeField(null=True, blank=True)
    last_seen_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ['username']

    def __str__(self):
        return f'{self.username} ({self.role})'

    @property
    def is_admin_or_validator(self):
        return self.role in (self.Role.ADMIN, self.Role.VALIDATOR)

    def save(self, *args, **kwargs):
        # `role` is the single source of truth for Django admin access, so the
        # two are kept in sync in both directions.
        #
        # createsuperuser sets is_superuser but knows nothing about roles, and
        # `role` defaults to COLLECTOR — without this, the reconciliation below
        # would strip the flags from a superuser the moment it was created and
        # lock the operator out. Adopt the intent as role=admin instead. Limited
        # to creation so that demoting an existing admin still revokes access.
        if self._state.adding and self.is_superuser and self.role != self.Role.ADMIN:
            self.role = self.Role.ADMIN

        # Note: admin role implies is_superuser, i.e. full model access in the
        # portal. Changing a user's role to/from admin grants/revokes that.
        is_admin = self.role == self.Role.ADMIN
        self.is_staff = is_admin
        self.is_superuser = is_admin
        super().save(*args, **kwargs)


class RegistrationRequest(models.Model):
    """Pending registration awaiting admin approval."""

    user       = models.OneToOneField(User, on_delete=models.CASCADE, related_name='registration_request')
    token      = models.UUIDField(default=uuid.uuid4, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.user.username} — pending'
