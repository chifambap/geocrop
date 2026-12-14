from django.test import TestCase


class ValidationPageTests(TestCase):
    def test_page_is_served_under_dashboard(self):
        r = self.client.get('/dashboard/validation/')
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn('mt{s}.google.com/vt/lyrs=s', body)      # Google Satellite basemap
        for label in ('Unvalidated', 'Validated', 'All'):      # the three record statuses
            self.assertIn(label, body)

    def test_dashboard_links_to_the_validation_page(self):
        self.assertIn('/dashboard/validation/', self.client.get('/dashboard/').content.decode())
