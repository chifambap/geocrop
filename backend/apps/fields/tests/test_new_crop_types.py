"""The crops added for orchard/land-use recording must be storable and offered."""
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from rest_framework.test import APITestCase

from apps.fields.models import CropType, FieldEntry

User = get_user_model()

NEW_CROPS = [
    'blueberry', 'mango', 'guava', 'coffee', 'lemon', 'orange', 'other_citrus',
    'pasture_fodder', 'fallow', 'other_legumes', 'vegetables', 'intercrop',
]


class NewCropTypeTests(APITestCase):

    def test_all_new_crops_are_valid_choices(self):
        valid = set(CropType.values)
        self.assertEqual([c for c in NEW_CROPS if c not in valid], [])

    def test_keys_fit_the_column(self):
        limit = FieldEntry._meta.get_field('crop_type').max_length
        too_long = [c for c in NEW_CROPS if len(c) > limit]
        self.assertEqual(too_long, [], f'keys exceed max_length={limit}')

    def test_entries_can_be_saved_and_read_back(self):
        user = User.objects.create_user(username='cropper', password='pw-crop-123',
                                        role='collector')
        for i, crop in enumerate(NEW_CROPS):
            FieldEntry.objects.create(crop_type=crop, collected_by=user,
                                      geom_point=Point(31.0 + i * 0.01, -17.8))
        self.assertEqual(FieldEntry.objects.count(), len(NEW_CROPS))
        for crop in NEW_CROPS:
            self.assertTrue(FieldEntry.objects.filter(crop_type=crop).exists(), crop)

    def test_existing_crops_are_untouched(self):
        for crop in ('maize', 'tobacco', 'wheat', 'other'):
            self.assertIn(crop, CropType.values)

    def test_other_remains_last(self):
        self.assertEqual(CropType.values[-1], 'other',
                         '"Other crop" should stay at the end of the picker')
