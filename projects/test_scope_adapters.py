from unittest.mock import patch

from django.test import SimpleTestCase

from calculators.definitions import CALCULATORS_BY_SLUG
from calculators.services import calculate_base
from projects.scope_adapters import ADAPTERS, PRIMARY_SCOPES, category_estimate


class ScopeAdaptersTests(SimpleTestCase):
    def test_registry_covers_all_twelve_distinct_existing_categories(self):
        self.assertEqual(set(ADAPTERS) | PRIMARY_SCOPES, {item['slug'] for item in CALCULATORS_BY_SLUG.values()})
        self.assertEqual(len(ADAPTERS), 8)
        self.assertFalse(ADAPTERS.keys() & PRIMARY_SCOPES)
        self.assertEqual(category_estimate('malyarka')['status'], 'primary')
        with self.assertRaises(ValueError):
            category_estimate('other')

    def test_floor_area_does_not_invent_demolition_heated_area_or_door_count(self):
        geometry = {'floor_area': '20', 'wall_area': '44.61'}
        self.assertEqual(category_estimate('teplyy-pol', {'heating_type': 'water'}, geometry)['missing'], ['heated_area'])
        self.assertEqual(category_estimate('demontazh', {'demolition_type': 'partial'}, geometry)['missing'], ['demolition_area'])
        self.assertEqual(category_estimate('dveri', {}, geometry)['missing'], ['door_count'])
        self.assertEqual(category_estimate('santehnika', {}, geometry)['missing'], ['plumbing_floor_area', 'bathrooms'])

    def test_invalid_explicit_measurement_is_not_replaced_by_geometry(self):
        result = category_estimate('shtukaturka', {'plaster_area': '-2', 'plaster_thickness_cm': '1'},
                                   {'wall_area': '44.61'})
        self.assertEqual(result['status'], 'needs_input')
        self.assertEqual(result['sources']['plaster_area'], 'explicit')
        self.assertIn('plaster_area', result['invalid'])
        self.assertFalse(result['materials'])

    def test_all_eight_handlers_return_preview_without_reference_prices(self):
        samples = {
            'demontazh': {'demolition_area': '20', 'demolition_type': 'partial'},
            'elektrika': {'rooms': '1'},
            'santehnika': {'plumbing_floor_area': '20', 'bathrooms': '1'},
            'shtukaturka': {'plaster_thickness_cm': '1'},
            'gipsokarton-potolok': {'drywall_area': '20', 'rooms': '1', 'construction_type': 'ceiling'},
            'nalivnoy-pol': {'leveling_thickness_cm': '2'},
            'dveri': {'door_count': '2'},
            'teplyy-pol': {'heated_area': '12', 'heating_type': 'electric_mat'},
        }
        with patch('projects.scope_adapters.calculate_materials', side_effect=calculate_base), patch(
            'calculators.self_level_parameters.current_parameters',
            return_value={'consumption': '15', 'version': 'test-mix'},
        ), patch('calculators.demolition_parameters.current_parameters', return_value={'consumption': '1.25', 'version': 'test-film'}):
            for slug, values in samples.items():
                with self.subTest(slug=slug):
                    result = category_estimate(slug, values, {'floor_area': '20', 'wall_area': '44.61'})
                    self.assertEqual(result['status'], 'preliminary', result)
                    self.assertTrue(result['materials'])
                    self.assertTrue(result['review'])
                    for material in result['materials']:
                        self.assertIsNone(material['unit_price'])
                        self.assertIsNone(material['line_total'])
                        self.assertNotIn('reference_price', material)

    @patch('projects.scope_adapters.calculate_materials')
    def test_configured_rule_version_and_positive_items_are_preserved(self, calculate):
        calculate.return_value = {
            'materials': [
                {'title': 'test', 'quantity': '1.25', 'unit': 'piece', 'material_key': 'key',
                 'configured_rule': True, 'reference_price': 15, 'reference_total': 20},
                {'title': 'excluded', 'quantity': 0, 'unit': 'piece', 'reference_price': 4},
            ], 'recipe_snapshot': {'version': 'edition-2'},
        }
        result = category_estimate('dveri', {'door_count': '2'})
        self.assertEqual(result['recipe_version'], 'edition-2')
        self.assertEqual(result['inputs'], {'door_count': '2'})
        self.assertEqual(result['materials'], [{
            'title': 'test', 'unit': 'piece', 'quantity': '1.25', 'material_key': 'key', 'calculator_slug': 'dveri',
            'variant': '', 'basis': 'configured_preview', 'unit_price': None, 'line_total': None,
        }])
