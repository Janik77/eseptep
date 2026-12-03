from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Calculation, ClientProject, SavedWholeEstimate, ServiceRequest, SupplierProfile, UserProfile, WholeSupplierOffer
from projects.models import ProjectUpload, WholePlanEstimate
from repairs.models import Agreement, DemoContract, PilotCity, Repair, city_key


class ProjectHubTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('hub-owner')
        self.other = User.objects.create_user('hub-other')
        self.shop_user = User.objects.create_user('hub-shop')
        for user, role in ((self.user, 'client'), (self.other, 'client'), (self.shop_user, 'supplier')):
            UserProfile.objects.create(user=user, role=role)
        self.project = ClientProject.objects.create(user=self.user, title='Квартира 17', city='Астана', area_m2=48, rooms=2)
        self.shop = SupplierProfile.objects.create(user=self.shop_user, company_name='Строймаркет', city='Астана')
        self.url = reverse('accounts:client_project', args=(self.project.pk,))
        self.client.force_login(self.user)

    def test_index_links_to_owner_hub(self):
        response = self.client.get(reverse('accounts:dashboard_client'))
        self.assertContains(response, self.url)
        self.assertContains(self.client.get(self.url), 'data-project-status="new"')

    def test_owner_only_read_only(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.shop_user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_calculation_and_assigned_request_states(self):
        calculation = Calculation.objects.create(project=self.project, calculator_slug='nalivnoy-pol',
                             area_m2=48, rooms=2, thickness=1, segment='comfort', grand_total=80000)
        response = self.client.get(self.url)
        self.assertContains(response, 'data-project-status="calculated"')
        self.assertContains(response, reverse('accounts:calculation_detail', args=(calculation.pk,)))
        req = ServiceRequest.objects.create(client=self.user, project=self.project, target_supplier=self.shop,
                           request_type='supplier', calculation=calculation)
        response = self.client.get(self.url)
        self.assertContains(response, 'data-project-status="waiting"')
        self.assertContains(response, 'Строймаркет')
        self.assertContains(response, reverse('accounts:supplier_request_detail', args=(req.pk,)))
        req.status = 'responded'
        req.save(update_fields=['status'])
        self.assertContains(self.client.get(self.url), 'Посмотреть предложение')
        kk = self.client.get(self.url, headers={'Accept-Language': 'kk'})
        self.assertContains(kk, 'Ұсынысты қарау')

    def test_unassigned_is_not_shown_as_sent(self):
        ServiceRequest.objects.create(client=self.user, project=self.project, request_type='master')
        response = self.client.get(self.url)
        self.assertContains(response, 'Получатель не указан')
        self.assertNotContains(response, 'Заявка отправлена')

    def test_plan_link_only_for_owned_plan(self):
        upload = ProjectUpload.objects.create(user=self.other, file='other-private.png')
        source = WholePlanEstimate.objects.create(upload=upload, snapshot={})
        saved = SavedWholeEstimate.objects.create(project=self.project, source=source, snapshot={})
        response = self.client.get(self.url)
        self.assertNotContains(response, reverse('projects:whole_plan', args=(upload.pk,)))
        self.assertNotContains(response, reverse('accounts:whole_saved', args=(saved.pk,)))
        upload.user = self.user
        upload.save(update_fields=['user'])
        response = self.client.get(self.url)
        self.assertContains(response, reverse('projects:whole_plan', args=(upload.pk,)) + f'?project={self.project.pk}')
        self.assertContains(response, reverse('accounts:whole_saved', args=(saved.pk,)))
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')

    @override_settings(CONTRACT_DEMO_ENABLED=True)
    def test_agreement_and_latest_document_require_enabled_repair(self):
        city = PilotCity.objects.create(name='Астана', key=city_key('Астана'), enabled=True)
        repair = Repair.objects.create(project=self.project, city=city, enabled=True)
        req = ServiceRequest.objects.create(client=self.user, project=self.project, target_supplier=self.shop,
                           request_type='supplier', status='accepted')
        offer = WholeSupplierOffer.objects.create(request=req, supplier=self.shop, snapshot={})
        agreement = Agreement.objects.create(repair=repair, request=req, supplier_offer=offer,
                                             partner=self.shop_user, kind='materials', original_offer={})
        response = self.client.get(self.url)
        self.assertContains(response, 'data-project-status="contract-create"')
        DemoContract.objects.create(agreement=agreement, language='ru', confirmed_snapshot={})
        response = self.client.get(self.url)
        self.assertContains(response, 'data-project-status="contract-open"')
        self.assertContains(response, 'data-project-document')
        self.assertContains(response, reverse('repairs:contract_show', args=(self.project.pk, 'materials')))
        repair.enabled = False
        repair.save(update_fields=['enabled'])
        self.assertNotContains(self.client.get(self.url), 'data-project-document')
