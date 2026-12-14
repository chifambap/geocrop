from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django_otp.plugins.otp_totp.models import TOTPDevice


class Command(BaseCommand):
    help = 'Enrol an admin for 2FA: creates a TOTP device and prints the otpauth URL for an authenticator app.'

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, username, **opts):
        try:
            user = get_user_model().objects.get(username=username)
        except get_user_model().DoesNotExist:
            raise CommandError(f'No such user: {username}')
        if not user.is_staff:
            raise CommandError(f'{username} is not an admin (is_staff is false)')
        if TOTPDevice.objects.filter(user=user, confirmed=True).exists():
            raise CommandError(f'{username} already has a 2FA device')
        dev = TOTPDevice.objects.create(user=user, name='authenticator', confirmed=True)
        self.stdout.write('Add this to an authenticator app (shown once; treat as a secret):')
        self.stdout.write(dev.config_url)
