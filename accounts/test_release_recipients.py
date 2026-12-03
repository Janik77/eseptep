from copy import deepcopy

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import (
    ClientProject, MasterProfile, MasterResponse, SavedWholeEstimate, ServiceRequest,
    SupplierProfile, UserProfile, WholeSupplierOffer,
)
from projects.models import ProjectUpload, WholePlanEstimate


@override_settings(
    ESEPTEP_LIVE_MARKET=True,
    ESEPTEP_DEMO_MODE=False,
    ESEPTEP_CLOSED_PILOT=False,
    ESEPTEP_LIVE_SUPPLIERS={'Шымкент': 'verified-shop@example.test'},
    ESEPTEP_LIVE_MASTERS={'Шымкент': 'verified-master@example.test'},
)
class ReleaseRecipientTests(TestCase):
    def setUp(self):
        self.owner = self.account('owner@example.test', 'client')
        self.stranger = self.account('other-owner@example.test', 'client')
        self.shop_user = self.account('verified-shop@example.test', 'supplier')
        self.other_shop = self.account('unverified-shop@example.test', 'supplier')
        self.master_user = self.account('verified-master@example.test', 'master')
        self.other_master = self.account('unverified-master@example.test', 'master')
        self.shop = SupplierProfile.objects.create(user=self.shop_user, company_name='Проверенный магазин', city='Шымкент')
        SupplierProfile.objects.create(user=self.other_shop, company_name='Другой магазин', city='Шымкент')
        self.master = MasterProfile.objects.create(user=self.master_user, full_name='Проверенный мастер', city='Шымкент')
        MasterProfile.objects.create(user=self.other_master, full_name='Другой мастер', city='Шымкент')
        self.project = ClientProject.objects.create(user=self.owner, title='Личная квартира', city='Шымкент', area_m2=20, rooms=1)
        self.client.force_login(self.owner)

    @staticmethod
    def account(username, role):
        user = get_user_model().objects.create_user(username)
        UserProfile.objects.create(user=user, role=role, city='Шымкент')
        return user

    @staticmethod
    def browser(user):
        c = Client()
        c.force_login(user)
        return c

    def save_estimate(self):
        upload = ProjectUpload.objects.create(user=self.owner, file='never-read.pdf')
        snapshot = {'version':'whole-floor-v1', 'rooms':[{'name':'Невключаемая комната', 'area':'20', 'known':True}],
                    'known_area':'20.00', 'priced_subtotal':'10000.00',
                    'procurement':[{'title':'Ламинат', 'unit':'м²', 'quantity':'20', 'purchase_quantity':'10',
                                    'purchase_unit':'pack', 'pack_coverage':'2', 'price_basis':'pack',
                                    'unit_price':'1000', 'line_total':'10000.00', 'material_key':'p1'}]}
        source = WholePlanEstimate.objects.create(upload=upload, fingerprint='b'*64, snapshot=deepcopy(snapshot))
        upload.ai_summary = {'whole_estimate_id': source.pk}
        upload.save(update_fields=['ai_summary'])
        return SavedWholeEstimate.objects.create(project=self.project, source=source, snapshot=snapshot)

    def test_store_is_named_and_can_submit_one_private_structured_answer(self):
        saved = self.save_estimate()
        path = reverse('accounts:whole_preview', args=[saved.pk])
        page = self.client.get(path, {'select':'1', 'line':['0']})
        self.assertContains(page, 'Проверенный магазин')
        self.assertFalse(page.context['snapshot']['demo'])
        token = page.context['token']
        self.assertFalse(ServiceRequest.objects.exists())
        for _ in range(2):
            response = self.client.post(path, {'token':token, 'confirm':'yes', 'supplier_id':999})
            self.assertEqual(response.status_code, 302)
        req = ServiceRequest.objects.get()
        self.assertEqual(req.target_supplier_id, self.shop.pk)
        self.assertNotIn('Невключаемая комната', str(req.request_snapshot))
        self.assertEqual(self.browser(self.other_shop).get(response.url).status_code, 404)
        self.assertEqual(self.browser(self.stranger).get(response.url).status_code, 404)
        vendor = self.browser(self.shop_user)
        vendor_panel = vendor.get(reverse('accounts:dashboard_supplier'))
        self.assertContains(vendor_panel, self.project.title)
        quote = vendor.get(response.url)
        self.assertNotContains(quote, 'Тестовый запрос')
        reply = {'token':quote.context['token'], 'availability_0':'available',
                 'offered_quantity_0':'8', 'price_0':'900', 'message':'Остальные 2 упаковки можно довезти отдельно.'}
        for _ in range(2):
            self.assertEqual(vendor.post(response.url, reply).status_code, 302)
        self.assertEqual(WholeSupplierOffer.objects.count(), 1)
        self.assertEqual(WholeSupplierOffer.objects.get().snapshot['total'], '7200.00')
        buyer = self.client.get(response.url)
        self.assertContains(buyer, 'Остальные 2 упаковки можно довезти отдельно.')
        self.shop.is_active = False
        self.shop.save(update_fields=['is_active'])
        self.assertEqual(vendor.get(response.url).status_code, 404)
        self.assertEqual(self.client.get(response.url).status_code, 200)

    @override_settings(CONTRACT_DEMO_ENABLED=True)
    def test_confirmed_split_delivery_survives_contract_and_reopen(self):
        from repairs.contract_service import initialize_contract
        from repairs.models import Agreement, PilotCity, Repair
        city = PilotCity.objects.create(name='Шымкент', enabled=True)
        Repair.objects.create(project=self.project, city=city, enabled=True)
        saved = self.save_estimate()
        path = reverse('accounts:whole_preview', args=[saved.pk])
        review = self.client.get(path, {'select': '1', 'line': ['0']})
        receipt = self.client.post(path, {'token': review.context['token'], 'confirm': 'yes'}).url
        vendor = self.browser(self.shop_user)
        page = vendor.get(receipt)
        reply = dict(token=page.context['token'], availability_0='available', price_0='900',
                     in_stock_0='8', backorder_on_0='2027-01-15', delivery_date='2027-01-12')
        for bad in ({'in_stock_0': '8.5'}, {'backorder_on_0': '2027-01-10'}, {'backorder_on_0': ''}):
            failed = vendor.post(receipt, {**reply, **bad})
            self.assertContains(failed, 'Проверьте цены')
            self.assertFalse(WholeSupplierOffer.objects.exists())
        self.assertEqual(vendor.post(receipt, reply).status_code, 302)
        received = self.client.get(receipt)
        self.assertContains(received, 'В наличии: 8')
        self.assertContains(received, 'Довоз: 2')
        action = received.context['offer_accept']
        confirm = dict(action='accept_materials', offer_token=action['offer_token'],
                       token=action['token'], confirm='yes')
        contract_path = self.client.post(receipt, confirm).url
        self.assertEqual(Agreement.objects.get().versions.get().ends_on.isoformat(), '2027-01-15')
        contract = initialize_contract(self.owner, self.project.pk, 'materials', 'ru')
        self.assertEqual(contract.confirmed_snapshot['total'], '9000.00')
        self.assertEqual(contract.confirmed_snapshot['lines'][0]['backorder_quantity'], '2')
        opened = self.browser(self.owner).get(contract_path)
        self.assertContains(opened, 'Довоз')
        self.assertContains(opened, 'Закрытый выпуск')
        self.assertNotContains(opened, 'Демонстрационный документ')
        self.assertEqual(self.browser(self.stranger).get(contract_path).status_code, 404)
        word = reverse('repairs:contract_download', args=[self.project.pk, 'materials', 1, 'docx'])
        self.assertEqual(self.browser(self.owner).get(word).status_code, 200)

    def test_unmatched_cities_do_not_create_requests_even_after_old_preview(self):
        saved = self.save_estimate()
        path = reverse('accounts:whole_preview', args=[saved.pk])
        old_page = self.client.get(path, {'select':'1', 'line':['0']})
        self.project.city = 'Павлодар'
        self.project.save(update_fields=['city'])
        result = self.client.get(path, follow=True)
        self.assertContains(result, 'В вашем городе пока нет подключённого магазина')
        self.assertContains(result, reverse('accounts:saved_whole_pdf', args=[saved.pk]))
        self.assertEqual(self.client.post(path, {'token':old_page.context['token'], 'confirm':'yes'}).status_code, 400)
        page = self.client.post(reverse('marketplace:home'), {'area':'20','city':'Астана'})
        self.assertContains(page, 'В этом городе пока нет подключённого мастера')
        self.assertFalse(ServiceRequest.objects.exists())

    def test_targeted_master_reads_and_replies_but_never_sees_broadcast(self):
        legacy = ServiceRequest.objects.create(client=self.owner, project=self.project, request_type='master')
        page = self.client.post(reverse('marketplace:home'), {'area':'20','city':'Шымкент'})
        url = page.context['results'][1]['quote_url']
        review = self.client.get(url)
        self.assertContains(review, 'Проверенный мастер')
        token = review.context['token']
        for _ in range(2):
            self.assertEqual(self.client.post(url, {'quote':token,'confirm':'yes'}).status_code, 302)
        req = ServiceRequest.objects.exclude(pk=legacy.pk).get()
        self.assertEqual(req.target_master_id, self.master.pk)
        master = self.browser(self.master_user)
        url = reverse('accounts:turnkey_reply', args=[req.pk])
        self.assertEqual(self.browser(self.other_master).get(url).status_code, 404)
        dashboard = reverse('accounts:dashboard_master')
        self.assertNotContains(master.get(dashboard), self.project.title)
        self.assertContains(master.get(dashboard), url)
        self.assertEqual(master.post(dashboard, {'request_id':legacy.pk,'price_from':'1','message':'не должно отправиться'}).status_code, 404)
        form = master.get(url)
        for _ in range(2):
            self.assertEqual(master.post(url, {'token':form.context['token'],'price_from':'777','message':'Осмотр после согласования'}).status_code, 302)
        self.assertEqual(MasterResponse.objects.count(), 1)
        read_url = reverse('accounts:turnkey_request', args=[req.pk])
        self.assertContains(self.client.get(read_url), 'Осмотр после согласования')
        self.assertEqual(self.browser(self.stranger).get(read_url).status_code, 404)
