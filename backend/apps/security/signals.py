from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from . import detection
from .utils import is_admin_path

User = get_user_model()
WATCHED = ('role', 'is_staff', 'is_superuser')


@receiver(user_login_failed)
def _failed(sender, credentials, request=None, **kw):
    if request is not None and is_admin_path(request.path):
        detection.on_login_failed(request, credentials.get('username', ''))


@receiver(user_logged_in)
def _ok(sender, request, user, **kw):
    if request is not None and is_admin_path(request.path):
        detection.on_login_success(request, user)


@receiver(pre_save, sender=User)
def _remember(sender, instance, **kw):
    instance._sec_old = None
    if instance.pk:
        instance._sec_old = (User.objects.filter(pk=instance.pk).values(*WATCHED).first())


@receiver(post_save, sender=User)
def _privilege(sender, instance, created, **kw):
    old = getattr(instance, '_sec_old', None)
    if created or not old:
        return
    changes = {f: [old[f], getattr(instance, f)] for f in WATCHED if old[f] != getattr(instance, f)}
    if changes:
        detection.on_privilege_change(instance, changes)


@receiver(post_save, sender=LogEntry)
def _deletes(sender, instance, created, **kw):
    if created and instance.action_flag == DELETION:
        from .models import SecurityEvent
        SecurityEvent.objects.create(event_type='admin_delete', severity='info',
                                     username=instance.user.get_username(),
                                     detail={'object': instance.object_repr[:100]})
        detection.on_admin_delete(instance.user)
