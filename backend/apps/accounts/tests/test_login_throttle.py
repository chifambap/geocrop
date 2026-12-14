"""LoginView/RegisterView are ScopedRateThrottle-throttled (see views.py) to
slow credential-stuffing/registration-spam. That throttle scope MUST have a
matching entry in settings.DEFAULT_THROTTLE_RATES — DRF raises a 500 on
every request to a scoped-throttled view otherwise, which is exactly what
happened here once already (added the throttle_scope without the matching
rate, breaking login in production until caught by a live smoke test).
"""
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()


class LoginRegisterThrottleConfigTests(APITestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username='throttle-user', password='pw-throttle-123', role='collector')

    def test_login_with_bad_credentials_is_a_clean_401_not_500(self):
        res = self.client.post('/api/auth/login/', {
            'username': 'throttle-user', 'password': 'wrong-password',
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_login_with_good_credentials_succeeds(self):
        res = self.client.post('/api/auth/login/', {
            'username': 'throttle-user', 'password': 'pw-throttle-123',
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIn('access', res.data)

    def test_register_endpoint_does_not_500(self):
        res = self.client.post('/api/auth/register/', {
            'username': 'new-throttle-user',
            'email': 'new-throttle-user@example.com',
            'password': 'a-real-password-123',
            'password2': 'a-real-password-123',
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
