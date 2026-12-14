"""Exports are named after the survey they contain.

A downloaded file should say what it holds without the user renaming it, and a
free-text survey name must never be able to break — or inject into — the
Content-Disposition header.
"""
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.fields.models import FieldEntry, Survey
from apps.fields.views import export_basename

User = get_user_model()


class ExportBasenameTests(APITestCase):

    def stem(self, name):
        return export_basename(Survey(name=name))[0]

    def test_plain_name_is_used_as_is(self):
        self.assertEqual(self.stem('winter2026'), 'winter2026')

    def test_spaces_become_underscores(self):
        self.assertEqual(self.stem('Winter 2026 Masvingo'), 'Winter_2026_Masvingo')

    def test_path_separators_cannot_escape(self):
        self.assertEqual(self.stem('../../etc/passwd'), 'etc_passwd')

    def test_quotes_and_newlines_cannot_inject_a_header(self):
        stem = self.stem('a"; drop\r\nX-Evil: 1')
        for ch in ('"', '\r', '\n', ';'):
            self.assertNotIn(ch, stem)

    def test_non_ascii_is_transliterated_or_dropped(self):
        self.assertEqual(self.stem('Café 2026'), 'Cafe_2026')

    def test_name_with_no_usable_characters_falls_back(self):
        self.assertEqual(self.stem('***'), 'geocrop_export')

    def test_missing_survey_falls_back(self):
        self.assertEqual(export_basename(None)[0], 'geocrop_export')


class ExportDownloadNameTests(APITestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username='exporter', password='pw-export-123', role='admin')
        self.survey = Survey.objects.create(name='winter2026', created_by=self.user)
        FieldEntry.objects.create(crop_type='maize', collected_by=self.user,
                                  survey=self.survey, geom_point=Point(31.0, -17.8))
        token = str(RefreshToken.for_user(self.user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    def disposition(self, fmt, survey_id=None):
        url = f'/api/fields/export/?export_format={fmt}'
        if survey_id is not None:
            url += f'&survey={survey_id}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK, fmt)
        return res['Content-Disposition']

    def test_geojson_named_after_survey(self):
        self.assertIn('filename="winter2026.geojson"', self.disposition('geojson', self.survey.pk))

    def test_gpkg_named_after_survey(self):
        self.assertIn('filename="winter2026.gpkg"', self.disposition('gpkg', self.survey.pk))

    def test_kml_named_after_survey(self):
        self.assertIn('filename="winter2026.kml"', self.disposition('kml', self.survey.pk))

    def test_shapefile_zip_named_after_survey(self):
        self.assertIn('filename="winter2026.zip"', self.disposition('shp', self.survey.pk))

    def test_missing_survey_is_rejected(self):
        """Enforced in the API, not just the dashboard, so a hand-built URL or a
        script cannot produce an unlabelled dump of every survey."""
        res = self.client.get('/api/fields/export/?export_format=geojson')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('survey', res.data['error'].lower())

    def test_blank_survey_parameter_is_rejected(self):
        res = self.client.get('/api/fields/export/?export_format=geojson&survey=')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_non_numeric_survey_is_rejected(self):
        res = self.client.get('/api/fields/export/?export_format=geojson&survey=abc')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unknown_survey_is_404_not_an_empty_file(self):
        res = self.client.get('/api/fields/export/?export_format=geojson&survey=999999')
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_every_format_requires_a_survey(self):
        for fmt in ('geojson', 'kml', 'gpkg', 'shp'):
            res = self.client.get(f'/api/fields/export/?export_format={fmt}')
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST, fmt)

    def test_unicode_survey_offers_both_ascii_and_exact_name(self):
        s = Survey.objects.create(name='Café 2026', created_by=self.user)
        FieldEntry.objects.create(crop_type='maize', collected_by=self.user,
                                  survey=s, geom_point=Point(31.1, -17.9))
        disp = self.disposition('geojson', s.pk)
        self.assertIn('filename="Cafe_2026.geojson"', disp)
        self.assertIn("filename*=UTF-8''", disp)

    def test_header_is_latin1_encodable(self):
        """Django refuses to send a header it cannot encode."""
        s = Survey.objects.create(name='Ndebele ümlaut 冬', created_by=self.user)
        FieldEntry.objects.create(crop_type='maize', collected_by=self.user,
                                  survey=s, geom_point=Point(31.2, -18.0))
        self.disposition('geojson', s.pk).encode('latin-1')
