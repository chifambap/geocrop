from django.test import SimpleTestCase
from django.core.management import call_command
from django.core.management.base import CommandError
from django.contrib.auth import get_user_model
from django.test import TestCase
from django_otp.plugins.otp_totp.models import TOTPDevice
from io import StringIO

User = get_user_model()


class AddTotpCommandTests(TestCase):
    def test_enrols_admin_and_prints_url(self):
        User.objects.create_user('boss', password='pw-boss-12345', role='admin')
        out = StringIO()
        call_command('add_totp', 'boss', stdout=out)
        self.assertIn('otpauth://totp/', out.getvalue())
        self.assertTrue(TOTPDevice.objects.filter(user__username='boss', confirmed=True).exists())

    def test_refuses_non_admin(self):
        User.objects.create_user('col', password='pw-col-123456', role='collector')
        with self.assertRaises(CommandError):
            call_command('add_totp', 'col')
