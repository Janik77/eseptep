from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import ClientProject, SavedWholeEstimate, UserProfile
from .models import ProjectUpload, WholePlanEstimate
from .room_scope_views import CURRENT_KEY


class UnifiedRoomJourney(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_user('scope-owner', password='Local-example-not-real')
        cls.other = User.objects.create_user('scope-other')
        UserProfile.objects.create(user=cls.owner, role='client', city='Шымкент')
        UserProfile.objects.create(user=cls.other, role='client')
        cls.project = ClientProject.objects.create(user=cls.owner, title='Учебная квартира', city='Шымкент', area_m2='20.00', rooms=1)
        cls.upload = ProjectUpload.objects.create(user=cls.owner, ai_summary={})

    def input(self, revision='', width='4'):
        values = {'name': 'Кухня', 'length_m': '5', 'width_m': width,
                  'door_width_m': '0.9', 'door_height_m': '2.1',
                  'window_width_m': '1.5', 'window_height_m': '1.4',
                  'floor_sku': 'laminate', 'walls_sku': 'wall_paint', 'ceiling_sku': 'ceiling_pvc'}
        return {'action': 'calculate', 'estimate_id': revision, 'default_height': '2.7',
                **{f'room-0-{key}': value for key, value in values.items()}}

    def test_correct_size_results_in_same_project_and_old_revision_stays_intact(self):
        self.client.force_login(self.owner)
        url = reverse('projects:room_scope', args=[self.upload.pk]) + f'?project={self.project.pk}'
        self.assertEqual(self.client.post(url, self.input()).status_code, 302)
        self.upload.refresh_from_db()
        estimate = WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        snapshot = estimate.snapshot
        room = snapshot['scope_result']['rooms'][0]
        from decimal import Decimal
        self.assertEqual(Decimal(room['geometry']['floor_m2']), Decimal('20'))
        self.assertEqual(Decimal(room['geometry']['wall_m2']), Decimal('44.61'))
        self.assertEqual(Decimal(room['geometry']['ceiling_m2']), Decimal('20'))
        response = self.client.get(url)
        self.assertContains(response, '44.61')
        save = reverse('accounts:save_whole', args=[estimate.pk])
        self.assertEqual(self.client.post(save, {'project_id': self.project.pk, 'next': 'save'}).status_code, 302)
        saved = SavedWholeEstimate.objects.get(project=self.project, source=estimate)
        self.assertEqual(saved.snapshot, snapshot)
        self.assertContains(self.client.get(reverse('accounts:whole_saved', args=[saved.pk])), self.project.title)
        pdf = self.client.get(reverse('projects:whole_pdf', args=[self.upload.pk, estimate.pk]))
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertEqual(self.client.post(url, self.input(str(estimate.pk), '4.5')).status_code, 302)
        self.upload.refresh_from_db()
        new = WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        self.assertNotEqual(new.pk, estimate.pk)
        self.assertEqual(Decimal(new.snapshot['scope_result']['rooms'][0]['geometry']['floor_m2']), Decimal('22.5'))
        self.assertEqual(self.client.post(url, self.input(str(estimate.pk))).status_code, 400)
        saved.refresh_from_db()
        self.assertEqual(saved.snapshot, snapshot)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(reverse('accounts:whole_saved', args=[saved.pk])).status_code, 404)

    def test_no_wall_dimensions_does_not_drop_floor(self):
        self.client.force_login(self.owner)
        url = reverse('projects:room_scope', args=[self.upload.pk])
        data = self.input()
        for key in ('length_m','width_m','door_width_m','door_height_m','window_width_m','window_height_m'):
            data.pop(f'room-0-{key}', None)
        data['room-0-area_m2'] = '20'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.upload.refresh_from_db()
        result = WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY]).snapshot['scope_result']
        self.assertTrue(any(row['category'] == 'floor' for row in result['purchase']))
        self.assertFalse(any(row['category'] == 'walls' for row in result['purchase']))
        self.assertTrue(any(row['category'] == 'walls' for row in result['issues']))



    def test_additional_category_is_retained_but_not_sent_as_confirmed(self):
        self.client.force_login(self.owner)
        url = reverse('projects:room_scope', args=[self.upload.pk])
        self.assertEqual(self.client.post(url, self.input()).status_code, 302)
        self.upload.refresh_from_db()
        initial = WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        dst = reverse('projects:scope_category', args=[self.upload.pk, 0, 'demontazh'])
        self.assertEqual(self.client.get(dst).status_code, 200)
        fields = {'scope_id': initial.pk, 'demolition_area': '3', 'demolition_type': 'partial'}
        checked = self.client.post(dst, {**fields, 'action': 'calculate'})
        self.assertEqual(checked.status_code, 200)
        self.assertTrue(checked.context['report']['materials'])
        self.assertEqual(self.client.post(dst, {**fields, 'action': 'add_to_estimate'}).status_code, 302)
        self.upload.refresh_from_db()
        added = WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        self.assertEqual(added.snapshot['procurement'], initial.snapshot['procurement'])
        self.assertEqual(added.snapshot['scope_categories'][0]['slug'], 'demontazh')
        self.assertFalse(added.snapshot['scope_categories'][0]['stale'])
        self.assertEqual(self.client.post(url, self.input(str(added.pk), '4.5')).status_code, 302)
        self.upload.refresh_from_db()
        changed = WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        self.assertTrue(changed.snapshot['scope_categories'][0]['stale'])

    def test_two_windows_deduct_once_and_preserve_existing_estimate(self):
        from decimal import Decimal
        from io import BytesIO
        from pypdf import PdfReader

        self.client.force_login(self.owner)
        url=reverse('projects:room_scope',args=[self.upload.pk]) + f'?project={self.project.pk}'
        self.assertEqual(self.client.post(url,self.input()).status_code,302)
        self.upload.refresh_from_db()
        baseline=WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        first_save=reverse('accounts:save_whole',args=[baseline.pk])
        self.assertEqual(self.client.post(first_save,{'project_id':self.project.pk,'next':'save'}).status_code,302)
        self.assertEqual(self.client.post(url,{**self.input(str(baseline.pk)),'room-0-window_count':'2'}).status_code,302)
        self.upload.refresh_from_db()
        revised=WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        result=revised.snapshot['scope_result']
        geometry=result['rooms'][0]['geometry']
        self.assertEqual(Decimal(geometry['floor_m2']),Decimal('20'))
        self.assertEqual(Decimal(geometry['wall_m2']),Decimal('42.51'))
        paint=next(row for row in result['purchase'] if row['sku']=='wall_paint')
        laminate=next(row for row in result['purchase'] if row['sku']=='laminate' and row['sale_unit']=='pack')
        self.assertEqual(Decimal(paint['need']),Decimal('8.502'))
        self.assertEqual(Decimal(laminate['quantity']),10)
        save=reverse('accounts:save_whole',args=[revised.pk])
        self.assertEqual(self.client.post(save,{'project_id':self.project.pk,'next':'save'}).status_code,302)
        saved=SavedWholeEstimate.objects.get(source=revised)
        self.assertContains(self.client.get(reverse('accounts:whole_saved',args=[saved.pk])),'42.51')
        pdf=self.client.get(reverse('accounts:saved_whole_pdf',args=[saved.pk]))
        self.assertEqual(pdf.status_code,200)
        extracted=' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        self.assertIn('42.51',extracted.replace(',','.'))
        self.assertIn('8.502',extracted.replace(',','.'))
        old=SavedWholeEstimate.objects.get(source=baseline)
        self.assertEqual(Decimal(old.snapshot['scope_result']['rooms'][0]['geometry']['wall_m2']),Decimal('44.61'))

        values={**self.input(str(revised.pk)),'room-0-window_count':'2','room-0-openings_m2':'6.09'}
        self.assertEqual(self.client.post(url,values).status_code,302)
        self.upload.refresh_from_db()
        replacement=WholePlanEstimate.objects.get(pk=self.upload.ai_summary[CURRENT_KEY])
        self.assertEqual(Decimal(replacement.snapshot['scope_result']['rooms'][0]['geometry']['wall_m2']),Decimal('42.51'))
