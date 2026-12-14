"""Sessions last until the password changes, not until a timer runs out.

Collectors work offline for days, so tokens are long-lived. The safety property
that replaces expiry is: changing a password must immediately invalidate every
token issued before it.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.auth import PWD_CLAIM, password_fingerprint
from apps.accounts.serializers import CustomTokenSerializer

User = get_user_model()


class PasswordBoundTokenTests(APITestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username='collector1', password='field-pass-123', role='collector')

    def tokens_for(self, user):
        """Tokens exactly as the login endpoint issues them."""
        refresh = CustomTokenSerializer.get_token(user)
        return str(refresh), str(refresh.access_token)

    def test_login_issues_a_token_carrying_the_fingerprint(self):
        refresh, access = self.tokens_for(self.user)
        from rest_framework_simplejwt.tokens import UntypedToken
        self.assertEqual(UntypedToken(access)[PWD_CLAIM], password_fingerprint(self.user))

    def test_token_keeps_working_across_requests(self):
        _, access = self.tokens_for(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        for _ in range(3):
            self.assertEqual(self.client.get('/api/sync/status/').status_code, status.HTTP_200_OK)

    def test_password_change_invalidates_an_existing_access_token(self):
        _, access = self.tokens_for(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        self.assertEqual(self.client.get('/api/sync/status/').status_code, status.HTTP_200_OK)

        self.user.set_password('a-brand-new-pass-456')
        self.user.save()

        self.assertEqual(self.client.get('/api/sync/status/').status_code,
                         status.HTTP_401_UNAUTHORIZED,
                         'token issued before the password change must stop working')

    def test_password_change_invalidates_the_refresh_token(self):
        refresh, _ = self.tokens_for(self.user)
        res = self.client.post('/api/auth/refresh/', {'refresh': refresh}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        self.user.set_password('a-brand-new-pass-456')
        self.user.save()

        res = self.client.post('/api/auth/refresh/', {'refresh': refresh}, format='json')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED,
                         'refreshing with a pre-change token must fail, not mint a dead access token')

    def test_setting_the_same_password_still_invalidates(self):
        """Django salts each hash, so even an unchanged password rotates it."""
        _, access = self.tokens_for(self.user)
        self.user.set_password('field-pass-123')
        self.user.save()

        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        self.assertEqual(self.client.get('/api/sync/status/').status_code,
                         status.HTTP_401_UNAUTHORIZED)

    def test_another_users_password_change_does_not_affect_this_session(self):
        other = User.objects.create_user(username='collector2', password='other-pass-123')
        _, access = self.tokens_for(self.user)

        other.set_password('changed-999')
        other.save()

        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        self.assertEqual(self.client.get('/api/sync/status/').status_code, status.HTTP_200_OK)

    def test_legacy_token_without_the_claim_is_still_accepted(self):
        """Tokens minted before this change must not log the field team out."""
        refresh = RefreshToken.for_user(self.user)     # no pwd claim
        self.assertIsNone(refresh.get(PWD_CLAIM))

        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')
        self.assertEqual(self.client.get('/api/sync/status/').status_code, status.HTTP_200_OK)

        res = self.client.post('/api/auth/refresh/', {'refresh': str(refresh)}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_refresh_reissues_a_working_access_token(self):
        refresh, _ = self.tokens_for(self.user)
        res = self.client.post('/api/auth/refresh/', {'refresh': refresh}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {res.data['access']}")
        self.assertEqual(self.client.get('/api/sync/status/').status_code, status.HTTP_200_OK)

    def test_same_refresh_token_can_be_reused(self):
        """Rotation is off, so a dropped response cannot strand the device."""
        refresh, _ = self.tokens_for(self.user)
        for _ in range(3):
            res = self.client.post('/api/auth/refresh/', {'refresh': refresh}, format='json')
            self.assertEqual(res.status_code, status.HTTP_200_OK,
                             'reusing the refresh token must keep working')

    def test_deactivated_user_cannot_refresh(self):
        refresh, _ = self.tokens_for(self.user)
        self.user.is_active = False
        self.user.save()

        res = self.client.post('/api/auth/refresh/', {'refresh': refresh}, format='json')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)


class PasswordFingerprintTests(APITestCase):

    def test_fingerprint_changes_with_the_password(self):
        user = User.objects.create_user(username='fp', password='one-pass-111')
        before = password_fingerprint(user)
        user.set_password('two-pass-222')
        user.save()
        self.assertNotEqual(before, password_fingerprint(user))

    def test_fingerprint_does_not_leak_the_hash(self):
        user = User.objects.create_user(username='fp2', password='one-pass-111')
        fp = password_fingerprint(user)
        self.assertEqual(len(fp), 16)
        self.assertNotIn(fp, user.password)
