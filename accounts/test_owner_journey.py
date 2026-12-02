from copy import deepcopy

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from projects.models import PlanAnalysis, ProjectUpload, WholePlanEstimate
from repairs.models import Agreement, PilotCity, Repair

from .models import ClientProject, SavedWholeEstimate, ServiceRequest, SupplierProfile, UserProfile, WholeSupplierOffer


@override_settings(ESEPTEP_GUIDED_DEMO=True, ESEPTEP_DEMO_MODE=True, ESEPTEP_CLOSED_PILOT=False,
                   PRODUCTION=False, CONTRACT_DEMO_ENABLED=True, CONTRACT_AI_ENABLED=False, PLAN_AI_ENABLED=False)
class GuidedJourneyTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('demo-client@example.test')
        self.other = User.objects.create_user('demo-client-b@example.test')
        vendor = User.objects.create_user('demo-supplier@example.test')
        for user in (self.owner, self.other):
            UserProfile.objects.create(user=user, role='client')
        UserProfile.objects.create(user=vendor, role='supplier')
        SupplierProfile.objects.create(user=vendor, company_name='Synthetic store', city='Шымкент', address='Test')
        self.city = PilotCity.objects.create(key='шымкент', name='Шымкент', enabled=True)
        self.project = ClientProject.objects.create(user=self.owner, title='Synthetic apartment A', city='Шымкент',
                                                    area_m2=65.4, rooms=1)
        self.upload = ProjectUpload.objects.create(user=self.owner, file='synthetic-not-opened.pdf')
        self.analysis = PlanAnalysis.objects.create(upload=self.upload, model='offline-fixture', identity='a' * 64,
                                                    status='completed')
        self.snapshot = {
            'analysis_id': self.analysis.pk, 'known_area': '65.4', 'unknown_rooms': [], 'priced_subtotal': '316800',
            'procurement': [{'title': 'Ламинат', 'unit': 'м²', 'quantity': '69', 'purchase_unit': 'pack',
                             'purchase_quantity': '32', 'pack_coverage': '2.2', 'unit_price': '9900',
                             'line_total': '316800'}],
        }
        self.source = WholePlanEstimate.objects.create(upload=self.upload, fingerprint='b' * 64,
                                                       snapshot=deepcopy(self.snapshot))
        self.saved = SavedWholeEstimate.objects.create(project=self.project, source=self.source, snapshot=self.snapshot)
        self.demo_url = reverse('accounts:guided_demo_offer', args=[self.saved.pk])
        self.client.force_login(self.owner)

    def test_read_then_post_single_prepared_answer_and_accept_once(self):
        self.assertEqual(self.client.get(self.demo_url).status_code, 405)
        self.assertFalse(ServiceRequest.objects.exists())
        first = self.client.post(self.demo_url)
        self.assertEqual(first.status_code, 302)
        self.assertRedirects(self.client.post(self.demo_url), first.url)
        req = ServiceRequest.objects.get()
        self.assertTrue(req.request_snapshot['prepared_demo'])
        self.assertEqual(WholeSupplierOffer.objects.count(), 1)
        self.assertEqual(WholeSupplierOffer.objects.get().snapshot['total'], '326400.00')
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.snapshot, self.snapshot)
        page = self.client.get(first.url)
        self.assertTrue(page.context['comparison']['date_changed'])
        confirmed_date = page.context['comparison']['offered_date']
        state = page.context['offer_accept']
        data = {'action': 'accept_materials', 'offer_token': state['offer_token'],
                'token': state['token'], 'confirm': 'yes'}
        contract_url = reverse('repairs:contract_show', args=[self.project.pk, 'materials'])
        for _ in range(2):
            self.assertRedirects(self.client.post(first.url, data), contract_url)
        self.assertEqual(Agreement.objects.count(), 1)
        agreement = Agreement.objects.get()
        self.assertEqual(agreement.request_id, req.pk)
        self.assertEqual(agreement.versions.get(revision=1).ends_on.isoformat(), confirmed_date)
        from repairs.contract_service import initialize_contract
        contract = initialize_contract(self.owner, self.project.pk, 'materials', 'ru')
        self.assertEqual(contract.confirmed_snapshot['ends_on'], confirmed_date)
        self.assertContains(self.client.get(contract_url), 'Доставить не позднее: ' + confirmed_date)
        self.assertContains(self.client.get(reverse('accounts:whole_saved', args=[self.saved.pk])), 'Открыть договор')
        self.client.logout()
        self.assertIn(f'?next={contract_url}', self.client.get(contract_url).url)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(contract_url).status_code, 404)
        self.assertEqual(self.client.get(first.url).status_code, 404)
        self.assertEqual(self.client.post(self.demo_url).status_code, 404)

    def test_prepared_answer_disabled_for_real_input_disabled_repair_or_other_mode(self):
        saved = self.saved
        self.analysis.model = 'gpt-4.1-mini'
        self.analysis.save(update_fields=['model'])
        self.assertEqual(self.client.post(self.demo_url).status_code, 404)
        self.analysis.model = 'offline-fixture'
        self.analysis.save(update_fields=['model'])
        Repair.objects.create(project=self.project, city=self.city, enabled=False)
        self.assertEqual(self.client.post(self.demo_url).status_code, 404)
        with self.settings(ESEPTEP_GUIDED_DEMO=False):
            self.assertEqual(self.client.post(self.demo_url).status_code, 404)
        self.assertFalse(ServiceRequest.objects.exists())
        self.assertEqual(SavedWholeEstimate.objects.get(pk=saved.pk).snapshot, self.snapshot)
