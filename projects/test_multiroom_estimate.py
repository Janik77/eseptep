from copy import deepcopy
from unittest import TestCase

from .multiroom_estimate import calculate_estimate, get_catalog


class MultiroomEstimateTests(TestCase):
    def setUp(self):
        self.catalog = deepcopy(get_catalog(include_published=False))
        self.catalog['laminate'].update(unit_price='10000')
        self.catalog['floor_tile'].update(package_size='1.5', unit_price='6000')
        self.catalog['wall_tile'].update(package_size='2', unit_price='3500')
        for sku in ('wall_paint', 'ceiling_pvc'):
            self.catalog[sku]['unit_price'] = None

    def estimate(self, *rooms, **kwargs):
        return calculate_estimate(rooms, catalog=self.catalog, **kwargs)

    def test_control_room(self):
        result = self.estimate({
            'id': 'main', 'name': 'Комната', 'length_m': '5', 'width_m': '4', 'height_m': '2,7',
            'openings': [{'width_m': '.9', 'height_m': '2.1'}, {'width_m': '1.5', 'height_m': '1.4'}],
            'works': {'floor': 'laminate', 'walls': 'wall_paint', 'ceiling': 'ceiling_pvc'},
        })
        self.assertEqual(result['rooms'][0]['geometry'], {
            'floor_m2': '20', 'wall_m2': '44.61', 'ceiling_m2': '20',
            'perimeter_m': '18', 'height_m': '2.7', 'openings_m2': '3.99',
        })
        floor, wall, ceiling = result['purchase']
        self.assertEqual((floor['need'], floor['quantity'], floor['total']), ('22', '10', '100000.00'))
        self.assertEqual(wall['need'], '8.922')
        self.assertEqual(ceiling['need'], '20')
        self.assertEqual(result['known_total'], '100000.00')
        self.assertEqual(result['unpriced_count'], 2)
        self.assertIsNone(wall['total'])

    def test_area_only_proceeds_with_independent_walls_question(self):
        room = {'area_m2': '20', 'works': {'floor': 'laminate', 'walls': 'wall_paint'}}
        result = self.estimate(room)
        self.assertEqual([r['sku'] for r in result['purchase']], ['laminate'])
        self.assertEqual({i['code'] for i in result['issues']}, {'missing_height', 'missing_perimeter'})
        fixed = self.estimate({**room, 'perimeter_m': '18'}, default_height='2.7')
        self.assertEqual([r['sku'] for r in fixed['purchase']], ['laminate', 'wall_paint'])
        self.assertEqual(fixed['purchase'][0], result['purchase'][0])

    def test_tile_is_a_net_partial_wall_patch(self):
        result = self.estimate({
            'length_m': '3', 'width_m': '2', 'height_m': '2.7', 'openings_m2': '1.5',
            'works': {'floor': 'floor_tile', 'walls': {'sku': 'wall_tile', 'scope': 'partial', 'area_m2': '5'}},
        })
        floor, wall = result['purchase']
        self.assertEqual((floor['work_area_m2'], floor['need']), ('6', '6.6'))
        self.assertEqual((wall['work_area_m2'], wall['need']), ('5', '5.5'))
        self.assertNotEqual(floor['sku'], wall['sku'])
        self.assertEqual(len(result['purchase']), 2)

    def test_shared_packs_combined_before_rounding_and_grouped_by_delivery(self):
        room = {'area_m2': '1', 'works': {'floor': {'sku': 'laminate', 'reserve_percent': '0'}}}
        shared = self.estimate({**room, 'id': 'one'}, {**room, 'id': 'two'})
        self.assertEqual(shared['purchase'][0]['quantity'], '1')
        self.assertEqual(shared['purchase'][0]['need'], '2')
        self.assertEqual(len(shared['purchase'][0]['contributions']), 2)
        separated = self.estimate(room, {
            **room, 'works': {'floor': {'sku': 'laminate', 'reserve_percent': '0', 'delivery_group': 'later'}},
        })
        self.assertEqual([r['quantity'] for r in separated['purchase']], ['1', '1'])
        other_sku = self.estimate(room, {**room, 'works': {'floor': 'floor_tile'}})
        self.assertEqual([r['sku'] for r in other_sku['purchase']], ['laminate', 'floor_tile'])

    def test_paint_only_and_dimension_edit(self):
        room = {'area_m2': '20', 'length_m': '5', 'width_m': '4', 'height_m': '2.7',
                'works': {'walls': 'wall_paint'}}
        original = self.estimate(room)
        edited = self.estimate({**room, 'width_m': '3'})
        self.assertEqual([r['sku'] for r in edited['purchase']], ['wall_paint'])
        self.assertIsNone(edited['known_total'])
        self.assertEqual(original['purchase'][0]['need'], '9.72')
        self.assertEqual(edited['purchase'][0]['need'], '8.64')
        self.assertEqual(edited['rooms'][0]['geometry']['floor_m2'], '15')
        self.assertEqual(edited['issues'][0]['code'], 'missing_price')
        self.assertTrue(edited['issues'][0]['message_kk'])

    def test_impossible_openings_only_block_walls(self):
        result = self.estimate({'length_m': '5', 'width_m': '4', 'height_m': '2.7',
                                'openings_m2': '50', 'works': {'walls': 'wall_paint', 'floor': 'laminate'}})
        self.assertEqual([r['sku'] for r in result['purchase']], ['laminate'])
        self.assertEqual([i['code'] for i in result['issues']], ['openings_exceed_wall_area'])

    def test_missing_package_does_not_produce_fake_price_or_quantity(self):
        self.catalog['spc'].update(package_size=None, unit_price=None)
        result = self.estimate({'area_m2': '4', 'works': {'floor': 'spc'}})
        row = result['purchase'][0]
        self.assertEqual(row['need'], '4.4')
        self.assertIsNone(row['quantity'])
        self.assertIsNone(row['total'])
        self.assertEqual({i['code'] for i in result['issues']}, {'missing_package', 'missing_price'})


from datetime import date
from django.test import TestCase as DjangoTestCase
from django.utils import timezone


class PublishedMultiroomCatalogTests(DjangoTestCase):
    def test_published_price_coverage_and_recipe_version(self):
        from calculators.models import MaterialPrice, PriceBook, RecipeCalculator, RecipeEdition
        slug = 'laminat-spc-parket'
        book = PriceBook.objects.create(store_name='Synthetic classroom store', version='multiroom-tests-v1',
                                        source_note='Fixture only', price_date=date(2026, 1, 1),
                                        is_active=True, published_at=timezone.now())
        price = MaterialPrice.objects.create(book=book, calculator_slug=slug, variant_key='',
                                              material_key='mat_0067', unit='м²',
                                              price='1999.99', pack_coverage='2.4000', price_basis='canonical')
        recipe, _ = RecipeCalculator.objects.get_or_create(slug=slug, defaults={'title': 'Flooring'})
        edition = RecipeEdition.objects.create(calculator=recipe, author_label='Synthetic',
                                               rules={':mat_0067': {'mode': 'area', 'rate': '1', 'reserve': '20'}})
        recipe.current = edition
        recipe.save(update_fields=['current'])
        room = {'area_m2': '5', 'works': {'floor': 'laminate'}}
        first = calculate_estimate([room])
        row = first['purchase'][0]
        self.assertEqual((row['need'], row['quantity'], row['package_size']), ('6', '3', '2.4'))
        self.assertEqual(row['unit_price'], '4799.98')
        self.assertEqual(row['total'], '14399.94')
        self.assertEqual(row['source']['version'], book.version)
        self.assertTrue(row['rule_version'].endswith(f'recipe-{edition.pk}'))
        self.assertEqual(row['rule_source'], 'published_recipe')

        price.pack_coverage = None
        price.save(update_fields=['pack_coverage'])
        after = calculate_estimate([room])['purchase'][0]
        self.assertIsNone(after['unit_price'])
        self.assertIsNone(after['total'])
        self.assertEqual(row['total'], '14399.94')  # the earlier plain-data snapshot is unchanged
