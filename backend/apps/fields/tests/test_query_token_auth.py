"""Regression guards for a real auth-bypass bug found in a security review.

ExportFieldsView, MBTilesDownloadView, and TileView all authenticate by hand
(needed to support ?token=, since window.open()/tile URLs can't set an
Authorization header). Each used to hand-roll the ?token= fallback as a bare
`User.objects.get(id=token['user_id'])`, which skipped BOTH the is_active
check and the password-fingerprint check that the header path (via
JWTAuthentication.get_user()) enforced — so a deactivated account, or a
token issued before a password change, kept working via ?token= for the
rest of the access token's 12h life.

Fixed by routing both paths through the same shared
apps.accounts.auth.authenticate_header_or_query(), which uses
PasswordBoundJWTAuthentication for both header and query-param tokens.
"""
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.serializers import CustomTokenSerializer
from apps.fields.models import FieldEntry, Survey

User = get_user_model()


class QueryTokenAuthTests(APITestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username='qtoken-user', password='pw-qtoken-123', role='collector')
        cls.survey = Survey.objects.create(name='qtoken-survey', created_by=cls.user)
        FieldEntry.objects.create(
            crop_type='maize', collected_by=cls.user, survey=cls.survey,
            geom_point=Point(31.0, -17.8))

    def access_token_for(self, user):
        """A token exactly as the login endpoint issues it, carrying the pwd claim."""
        return str(CustomTokenSerializer.get_token(user).access_token)

    def export_url(self, token):
        return f'/api/fields/export/?survey={self.survey.pk}&token={token}'

    def test_valid_token_via_query_param_works(self):
        res = self.client.get(self.export_url(self.access_token_for(self.user)))
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_deactivated_users_query_token_is_rejected(self):
        token = self.access_token_for(self.user)
        # Deactivate AFTER minting — the token itself is still validly signed
        # and unexpired, so only an is_active check catches this.
        self.user.is_active = False
        self.user.save()

        res = self.client.get(self.export_url(token))
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_query_token_from_before_a_password_change_is_rejected(self):
        token = self.access_token_for(self.user)
        self.user.set_password('a-brand-new-pass-789')
        self.user.save()

        res = self.client.get(self.export_url(token))
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_header_auth_also_rejects_a_password_changed_token(self):
        """The header path used plain JWTAuthentication before the fix, which
        doesn't check the pwd claim either — confirm it now does."""
        token = self.access_token_for(self.user)
        self.user.set_password('a-brand-new-pass-000')
        self.user.save()

        res = self.client.get(
            f'/api/fields/export/?survey={self.survey.pk}',
            HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_garbage_token_is_rejected_not_500(self):
        res = self.client.get(self.export_url('not-a-real-token'))
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)
