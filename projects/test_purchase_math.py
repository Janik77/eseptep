"""Exact grouped purchase math; all catalog, plan and supplier records are synthetic."""
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from accounts.models import ClientProject, SavedWholeEstimate, ServiceRequest, SupplierProfile, UserProfile
from calculators.material_keys import material_key
from calculators.models import MaterialPrice, PriceBook
from projects.models import ProjectUpload, WholePlanEstimate
from projects.whole_plan import calculate_snapshot, persist_estimate


@override_settings(ESEPTEP_DEMO_MODE=True, PRODUCTION=False, PLAN_AI_ENABLED=False)
class GroupedPurchaseMathTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('purchase-example@example.test')
        UserProfile.objects.create(user=self.owner, role='client')
        vendor = get_user_model().objects.create_user('demo-supplier@example.test')
        UserProfile.objects.create(user=vendor, role='supplier')
        SupplierProfile.objects.create(user=vendor, company_name='Учебный магазин', city='Test', address='Test')
        self.project = ClientProject.objects.create(user=self.owner, title='Synthetic floor', city='Test', area_m2=18, rooms=1)
        self.upload = ProjectUpload.objects.create(user=self.owner, file='synthetic-not-read.pdf')
        self.client.force_login(self.owner)
        self.book = PriceBook.objects.create(store_name='Training prices', version='training-purchase', source_note='Synthetic test only',
                                            price_date=timezone.localdate(), published_at=timezone.now(), is_active=True)
        self.entry = MaterialPrice.objects.create(book=self.book, calculator_slug='laminat-spc-parket', variant_key='',
                          material_key=material_key('Ламинат', 'м²'), unit='м²', price=Decimal('7500'),
                          price_basis='canonical', pack_coverage=Decimal('2.2'))

    @staticmethod
    def rooms(*areas):
        return [dict(index=i, name=f'Учебная комната {i+1}', area=value, finish='laminate',
                     finish_source='user', finish_proposed=False) for i, value in enumerate(areas)]

    @staticmethod
    def procurement(snapshot):
        return next(row for row in snapshot['procurement'] if row['title'] == 'Ламинат')

    def test_same_sku_sums_before_a_single_pack_rounding(self):
        with_settings = {'laminate': {'reserve_percent': '10', 'pack_coverage': '2.2'}}
        single = self.procurement(calculate_snapshot(self.rooms('18'), None, with_settings))
        grouped = self.procurement(calculate_snapshot(self.rooms('9', '9'), None, with_settings))
        independently = self.procurement(calculate_snapshot(self.rooms('9'), None, with_settings))
        self.assertEqual(independently['purchase_quantity'], '5')
        self.assertEqual(grouped['package_calculation']['room_count'], 2)
        self.assertEqual(grouped['package_calculation']['area_with_reserve'], '19.8')
        self.assertEqual(grouped['purchase_quantity'], '9')
        self.assertEqual(grouped['line_total'], single['line_total'])

    @patch('projects.whole_views.analyze')
    def test_revision_reprices_and_saved_supplier_request_stay_identical(self, analyze):
        first = persist_estimate(self.upload, self.rooms('18'), None)
        url = reverse('projects:whole_plan', args=[self.upload.pk])
        def change(previous, coverage):
            page = self.client.post(url, {'action':'update_purchase', 'estimate_id':previous.pk,
                                    'finish':'laminate', 'reserve_percent':'10', 'pack_coverage':coverage}, follow=True)
            self.assertEqual(page.status_code, 200)
            current = WholePlanEstimate.objects.get(pk=page.context['estimate'].pk)
            return page, current
        page, nine = change(first, '2,2')
        pane = self.procurement(nine.snapshot)
        self.assertEqual((pane['quantity'], pane['purchase_quantity'], pane['unit_price'], pane['line_total']),
                         ('19.8','9','16500.00','148500.00'))
        self.assertContains(page, 'Почему 9 коробок?')
        self.assertContains(page, '19,8 м²')
        page, ten = change(nine, '2')
        pane = self.procurement(ten.snapshot)
        self.assertEqual((pane['quantity'], pane['purchase_quantity'], pane['unit_price'], pane['line_total']),
                         ('19.8','10','15000.00','150000.00'))
        self.assertContains(page, 'Почему 10 коробок?')
        self.assertContains(page, 'Цена уточняется')
        self.assertNotEqual(nine.pk, ten.pk)
        self.client.post(reverse('accounts:save_whole', args=[ten.pk]), {'project_id':self.project.pk})
        saved = SavedWholeEstimate.objects.get()
        self.assertEqual(self.procurement(saved.snapshot), pane)
        line = next(str(i) for i, row in enumerate(saved.snapshot['procurement']) if row['title']=='Ламинат')
        preview_url = reverse('accounts:whole_preview', args=[saved.pk])
        preview = self.client.get(preview_url, {'select':'1', 'line':line})
        self.assertEqual(preview.status_code, 200)
        result = self.client.post(preview_url, {'token':preview.context['token'], 'confirm':'yes'})
        self.assertEqual(result.status_code, 302)
        request_line = ServiceRequest.objects.get().request_snapshot['lines'][0]
        self.assertEqual({k: request_line[k] for k in ('quantity','pack_coverage','purchase_quantity','unit_price','line_total')},
                         {k: pane[k] for k in ('quantity','pack_coverage','purchase_quantity','unit_price','line_total')})
        analyze.assert_not_called()

    def test_different_pack_size_without_matching_price_does_not_invent_amount(self):
        self.entry.price_basis = 'pack'
        self.entry.save(update_fields=['price_basis'])
        options = {'laminate': {'reserve_percent':'10','pack_coverage':'2'}}
        row = self.procurement(calculate_snapshot(self.rooms('18'), None, options))
        self.assertEqual(row['purchase_quantity'], '10')
        self.assertIsNone(row['unit_price'])
        self.assertIsNone(row['line_total'])
        self.assertIsNone(row['package_calculation']['line_total'])
