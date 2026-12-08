from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import (
    Calculation, ClientProject, MasterProfile, MasterResponse, SavedWholeEstimate, ServiceRequest,
    SupplierProfile, UserProfile, WholeSupplierOffer,
)
from accounts.turnkey_views import DEMO_MASTER, SCHEMA
from projects.models import ProjectUpload, WholePlanEstimate
from repairs.models import Agreement, DemoContract, PilotCity, Repair


class CabinTests(TestCase):
    def user(self, username, role):
        user = User.objects.create_user(username)
        UserProfile.objects.create(user=user, role=role)
        return user

    def setUp(self):
        self.owner = self.user('cabin-client', 'client')
        self.shop = SupplierProfile.objects.create(
            user=self.user('cabin-shop', 'supplier'), company_name='Партнёрский магазин', city='Шымкент',
        )
        self.master = MasterProfile.objects.create(
            user=self.user(DEMO_MASTER, 'master'), full_name='Учебный мастер', city='Шымкент',
        )
        self.project = ClientProject.objects.create(user=self.owner, title='Квартира 60', city='Шымкент',
                                                   area_m2=60, rooms=3)
        self.dashboard = reverse('accounts:dashboard_client')
        self.client.force_login(self.owner)

    def targeted(self, status='new'):
        return ServiceRequest.objects.create(project=self.project, client=self.owner,
            request_type='full_repair', status=status, target_master=self.master,
            request_snapshot={'schema': SCHEMA, 'city': 'Шымкент', 'area': '60'})

    def test_one_project_action_and_reply_precedes_newer_waiting_in_both_views(self):
        answer = ServiceRequest.objects.create(project=self.project, client=self.owner,
            request_type='supplier', target_supplier=self.shop, status='responded')
        waiting = self.targeted()
        url = reverse('accounts:supplier_request_detail', args=[answer.pk])
        response = self.client.get(self.dashboard)
        self.assertContains(response, 'data-project-next', count=1)
        self.assertContains(response, url)
        self.assertContains(response, 'data-project-status="answered"')
        self.assertNotContains(response, '₸</strong>')
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
        hub = self.client.get(reverse('accounts:client_project', args=[self.project.pk]))
        self.assertContains(hub, url)
        self.assertContains(hub, reverse('accounts:turnkey_request', args=[waiting.pk]))
        kk = self.client.get(self.dashboard, headers={'Accept-Language': 'kk'})
        self.assertContains(kk, 'Ұсынысты қарау')
        self.assertNotContains(kk, 'Посмотреть предложение')

    @override_settings(CONTRACT_DEMO_ENABLED=True)
    def test_contract_action_and_reopen_same_estimate(self):
        upload = ProjectUpload.objects.create(user=self.owner, file='training-private.pdf')
        source = WholePlanEstimate.objects.create(upload=upload, snapshot={})
        receipt = SavedWholeEstimate.objects.create(project=self.project, source=source,
                                                        snapshot={'priced_subtotal': '12345'})
        req = ServiceRequest.objects.create(project=self.project, client=self.owner,
             request_type='supplier', whole_estimate=receipt, target_supplier=self.shop, status='accepted')
        offer = WholeSupplierOffer.objects.create(request=req, supplier=self.shop, snapshot={})
        city = PilotCity.objects.create(name='Шымкент', enabled=True)
        repair = Repair.objects.create(project=self.project, city=city, enabled=True)
        agreement = Agreement.objects.create(repair=repair, request=req, supplier_offer=offer,
            partner=self.shop.user, kind='materials', original_offer={})
        DemoContract.objects.create(agreement=agreement, language='ru', confirmed_snapshot={})
        response = self.client.get(self.dashboard)
        self.assertContains(response, 'data-open-contract')
        self.assertContains(response, 'data-reopen-estimate')
        self.assertContains(response, reverse('accounts:whole_saved', args=[receipt.pk]))
        self.assertContains(response, reverse('repairs:contract_show', args=[self.project.pk, 'materials']))
        self.assertNotContains(response, 'Смет пока нет')
        with self.settings(CONTRACT_DEMO_ENABLED=False):
            self.assertNotContains(self.client.get(self.dashboard), 'data-open-contract')

    def test_legacy_request_link_focuses_owned_request_and_opens_history(self):
        req = ServiceRequest.objects.create(client=self.owner, project=self.project, request_type='master')
        another = ServiceRequest.objects.create(client=self.owner, project=self.project, request_type='master')
        MasterResponse.objects.create(request=req, master=self.master, price_from=1234, message='Ответ по ремонту')
        deep = self.dashboard + f'?request={req.pk}#client-requests'
        self.assertContains(self.client.get(self.dashboard), deep)
        detail = self.client.get(deep.split('#')[0])
        self.assertEqual(detail.context['focused_request'], req)
        self.assertEqual(list(detail.context['service_requests']), [req])
        self.assertContains(detail, 'id="client-requests" open')
        self.assertContains(detail, 'Ответ по ремонту')
        self.client.force_login(self.user('outsider-client', 'client'))
        outside = self.client.get(self.dashboard, {'request': another.pk})
        self.assertIsNone(outside.context['focused_request'])
        self.assertNotContains(outside, 'Ответ по ремонту')

    def test_estimate_archive_keeps_older_versions_and_deep_page(self):
        upload = ProjectUpload.objects.create(user=self.owner, file='training-private.pdf')
        oldest_source = WholePlanEstimate.objects.create(upload=upload, fingerprint='a' * 64, snapshot={})
        oldest = SavedWholeEstimate.objects.create(project=self.project, source=oldest_source, snapshot={})
        for _ in range(8):
            Calculation.objects.create(project=self.project, calculator_slug='nalivnoy-pol',
                area_m2=60, rooms=3, thickness=1, segment='comfort', grand_total=1000)
        response = self.client.get(self.dashboard)
        self.assertContains(response, 'estimates=2#client-estimates')
        second = self.client.get(self.dashboard, {'estimates': 2})
        self.assertContains(second, 'id="client-estimates" open')
        self.assertContains(second, reverse('accounts:whole_saved', args=[oldest.pk]))
        self.assertEqual(len(second.context['estimates']), 1)

    def test_saved_plan_archive_does_not_promise_a_supplier_reply(self):
        self.project.city = 'Павлодар'
        self.project.save(update_fields=['city'])
        upload = ProjectUpload.objects.create(user=self.owner, file='cabinet-no-store.pdf')
        source = WholePlanEstimate.objects.create(upload=upload, snapshot={})
        saved = SavedWholeEstimate.objects.create(project=self.project, source=source, snapshot={})
        self.assertFalse(ServiceRequest.objects.filter(project=self.project).exists())
        self.assertFalse(SupplierProfile.objects.filter(city=self.project.city).exists())
        url = reverse('accounts:whole_saved', args=[saved.pk])
        for language, label, misleading in (
            ('ru', 'Открыть сохранённую смету', 'Смета и ответ магазина'),
            ('kk', 'Сақталған сметаны ашу', 'Смета және дүкеннің жауабы'),
        ):
            with self.subTest(language=language):
                response = self.client.get(self.dashboard, headers={'Accept-Language': language})
                self.assertContains(response, f'<a href="{url}">{label}</a>', html=True)
                self.assertNotContains(response, misleading)

    def test_older_pending_reply_keeps_action_and_is_reachable_in_project_history(self):
        answer = ServiceRequest.objects.create(project=self.project, client=self.owner,
            request_type='master', status='viewed')
        MasterResponse.objects.create(request=answer, master=self.master, price_from=1234, message='Старый ответ')
        for _ in range(20):
            self.targeted(status='closed')
        project_url = reverse('accounts:client_project', args=[self.project.pk])
        answer_url = self.dashboard + f'?request={answer.pk}#client-requests'
        for url in (self.dashboard, project_url, project_url + '?requests=2'):
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, 'data-project-status="answered"')
                self.assertContains(page, answer_url)
        first = self.client.get(project_url)
        self.assertEqual(len(first.context['requests']), 20)
        self.assertContains(first, '?requests=2#project-requests')
        second = self.client.get(project_url, {'requests': 2}, headers={'Accept-Language': 'kk'})
        self.assertEqual(second.context['requests'], [answer])
        self.assertContains(second, 'id="project-requests" open')
        self.assertContains(second, 'Өтінімдер беттері')
        self.assertContains(second, '?requests=1#project-requests')
        self.assertEqual(list(self.client.get(answer_url.split('#')[0]).context['service_requests']), [answer])

    def test_empty_and_cross_role(self):
        other = self.user('empty-customer', 'client')
        self.client.force_login(other)
        response = self.client.get(self.dashboard)
        self.assertContains(response, 'Начните с первой сметы')
        self.assertNotContains(response, self.project.title)
        self.assertEqual(self.client.get(reverse('accounts:client_project', args=[self.project.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('accounts:dashboard_master')).status_code, 403)

    @override_settings(ESEPTEP_DEMO_MODE=True, PRODUCTION=False)
    def test_master_moves_to_sent_and_accepted_and_never_sees_other_assignments(self):
        req = self.targeted()
        other = self.user('an-unassigned-master', 'master')
        other_browser = Client(); other_browser.force_login(other)
        dashboard = reverse('accounts:dashboard_master')
        reply = reverse('accounts:turnkey_reply', args=[req.pk])
        self.assertNotContains(other_browser.get(dashboard), reply)
        self.assertEqual(other_browser.get(reply).status_code, 404)
        self.client.force_login(self.master.user)
        response = self.client.get(dashboard)
        self.assertContains(response, 'data-master-inbox')
        self.assertContains(response, reply)
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
        request_page = self.client.get(reply)
        self.assertEqual(self.client.post(reply, {'token': request_page.context['token'], 'price_from': '120000'}).status_code, 302)
        sent = self.client.get(dashboard, headers={'Accept-Language': 'kk'})
        self.assertNotContains(sent, 'data-master-inbox')
        self.assertContains(sent, 'data-master-offer="waiting"')
        self.assertContains(sent, 'Енді клиенттің шешімін күтеміз')
        MasterResponse.objects.filter(request=req).update(status='accepted')
        ServiceRequest.objects.filter(pk=req.pk).update(status='accepted')
        response = self.client.get(dashboard)
        self.assertContains(response, 'data-master-offer="accepted"')
        self.assertNotContains(response, 'data-master-offer="waiting"')
