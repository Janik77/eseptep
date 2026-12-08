from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from accounts.models import ClientProject, SavedWholeEstimate, ServiceRequest, SupplierProfile, UserProfile, WholeSupplierOffer, WholeSupplierOfferRevision
from projects.models import ProjectUpload, WholePlanEstimate
from repairs.models import Agreement, DemoContract, PilotCity, Repair, city_key


@override_settings(
    ESEPTEP_DEMO_MODE=False, ESEPTEP_GUIDED_DEMO=False, ESEPTEP_CLOSED_PILOT=False,
    ESEPTEP_LIVE_MARKET=True, ESEPTEP_LIVE_SUPPLIERS={'Shymkent': 'fixture-shop'},
    PRODUCTION=False, PLAN_AI_ENABLED=False, CONTRACT_AI_ENABLED=False, CONTRACT_DEMO_ENABLED=True,
)
class MultiroomPartnerTest(TestCase):
    def test_saved_room_finishes_offer_split_contract_and_other_client_denied(self):
        buyer = User.objects.create_user('fixture-buyer')
        other = User.objects.create_user('fixture-other')
        vendor = User.objects.create_user('fixture-shop')
        for user in (buyer, other):
            UserProfile.objects.create(user=user, role='client')
        UserProfile.objects.create(user=vendor, role='supplier')
        SupplierProfile.objects.create(user=vendor, company_name='Synthetic Store', city='Shymkent', address='Synthetic', is_active=True)
        city = PilotCity.objects.create(key=city_key('Shymkent'), name='Shymkent', enabled=True)
        project = ClientProject.objects.create(user=buyer, title='Two rooms', city=city.name, area_m2=20, rooms=2)
        Repair.objects.create(project=project, city=city, enabled=True)
        upload = ProjectUpload.objects.create(user=buyer, file='synthetic-not-read.pdf')
        snapshot = {
            'version': 'multiroom-fixture', 'scope': 'room-finishes', 'known_area': '20',
            'rooms': [{'name': 'Bedroom', 'area': '12', 'finish': 'laminate', 'known': True},
                      {'name': 'Hall', 'area': '8', 'finish': 'laminate', 'known': True}],
            'priced_subtotal': '12000', 'materials_total': '12000',
            'procurement': [{'title': 'Laminate', 'unit': 'm2', 'quantity': '22',
                             'purchase_quantity': '12', 'purchase_unit': 'pack',
                             'pack_coverage': '2', 'unit_price': '1000', 'line_total': '12000'}],
        }
        source = WholePlanEstimate.objects.create(upload=upload, fingerprint='b' * 64, snapshot=deepcopy(snapshot))
        saved = SavedWholeEstimate.objects.create(project=project, source=source, snapshot=deepcopy(snapshot))

        self.client.force_login(buyer)
        preview_url = reverse('accounts:whole_preview', args=[saved.pk])
        review = self.client.get(preview_url, {'select': '1', 'line': ['0']})
        self.assertEqual(review.status_code, 200)
        sent = self.client.post(preview_url, {'token': review.context['token'], 'confirm': 'yes'})
        self.assertEqual(sent.status_code, 302)
        request = ServiceRequest.objects.get(project=project)
        self.assertEqual(request.request_snapshot['lines'][0]['purchase_quantity'], '12')
        reply_url = reverse('accounts:whole_request', args=[request.pk])

        today = timezone.localdate()
        first_date, rest_date = [(today + timedelta(days=days)).isoformat() for days in (4, 8)]
        self.client.force_login(vendor)
        partner_page = self.client.get(reply_url)
        self.assertEqual(partner_page.status_code, 200)
        self.assertEqual(self.client.post(reply_url, {
            'token': partner_page.context['token'], 'price_0': '1100', 'availability_0': 'available',
            'delivery_date': first_date, 'in_stock_0': '5', 'backorder_on_0': rest_date,
        }).status_code, 302)
        offer = WholeSupplierOffer.objects.get(request=request)
        self.assertEqual(offer.snapshot['total'], '13200.00')
        self.assertEqual(offer.snapshot['lines'][0]['backorder_quantity'], '7')

        self.client.force_login(buyer)
        buyer_page = self.client.get(reply_url)
        state = buyer_page.context['offer_accept']
        self.assertIsNotNone(state)
        self.assertEqual(state['offer_id'], offer.pk)
        payload = {'action': 'accept_materials', 'offer_token': state['offer_token'],
                   'token': state['token'], 'confirm': 'yes'}
        contract_url = reverse('repairs:contract_show', args=[project.pk, 'materials'])
        for _ in range(2):
            self.assertRedirects(self.client.post(reply_url, payload), contract_url)
        agreement = Agreement.objects.get(request=request)
        self.assertEqual(agreement.supplier_offer_id, offer.pk)
        terms = agreement.versions.get(revision=1)
        self.assertEqual(terms.total, Decimal('13200.00'))
        self.assertEqual(terms.ends_on.isoformat(), rest_date)
        self.assertEqual(terms.lines[0]['stock_now'], '5')
        self.assertEqual(terms.lines[0]['backorder_quantity'], '7')

        action = reverse('repairs:contract_action', args=[project.pk, 'materials'])
        for _ in range(2):
            self.assertEqual(self.client.post(action, {'action': 'create', 'style': 'template', 'language': 'ru'}).status_code, 302)
        contract = DemoContract.objects.get(agreement=agreement)
        self.assertEqual(contract.confirmed_snapshot['terms_revision'], 1)
        self.assertEqual(contract.confirmed_snapshot['total'], '13200.00')
        self.assertEqual(contract.confirmed_snapshot['lines'][0]['backorder_on'], rest_date)
        self.assertContains(self.client.get(contract_url), rest_date)
        export_url = reverse('repairs:contract_download', args=[project.pk, 'materials', 1, 'docx'])
        download = self.client.get(export_url)
        self.assertEqual(download.status_code, 200)
        with ZipFile(BytesIO(download.content)) as file:
            contents = file.read('word/document.xml').decode()
        self.assertIn('13200', contents.replace(' ', '').replace(chr(160), ''))
        self.assertIn(rest_date, contents)
        saved.refresh_from_db()
        self.assertEqual(saved.snapshot, snapshot)

        self.client.force_login(other)
        for url in (preview_url, reply_url, contract_url, export_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(reply_url, payload).status_code, 404)

    def test_revised_partial_reply_rejects_stale_confirmation_and_pins_exports(self):
        buyer = User.objects.create_user('fixture-buyer')
        other = User.objects.create_user('fixture-other')
        vendor = User.objects.create_user('fixture-shop')
        for user in (buyer, other):
            UserProfile.objects.create(user=user, role='client')
        UserProfile.objects.create(user=vendor, role='supplier')
        SupplierProfile.objects.create(user=vendor, company_name='Synthetic Store', city='Shymkent', address='Synthetic', is_active=True)
        city = PilotCity.objects.create(key=city_key('Shymkent'), name='Shymkent', enabled=True)
        project = ClientProject.objects.create(user=buyer, title='Two rooms', city=city.name, area_m2=20, rooms=2)
        Repair.objects.create(project=project, city=city, enabled=True)
        upload = ProjectUpload.objects.create(user=buyer, file='synthetic-not-read.pdf')
        snapshot = {
            'version': 'multiroom-fixture', 'scope': 'room-finishes', 'known_area': '20',
            'rooms': [{'name': 'Bedroom', 'area': '12', 'finish': 'laminate', 'known': True},
                      {'name': 'Hall', 'area': '8', 'finish': 'laminate', 'known': True}],
            'priced_subtotal': '12000', 'materials_total': '12000',
            'procurement': [{'title': 'Laminate', 'unit': 'm2', 'quantity': '22',
                             'purchase_quantity': '12', 'purchase_unit': 'pack',
                             'pack_coverage': '2', 'unit_price': '1000', 'line_total': '12000'},
                            {'title': 'Unavailable Underlay', 'unit': 'm2', 'quantity': '20',
                             'unit_price': None, 'line_total': None}],
        }
        source = WholePlanEstimate.objects.create(upload=upload, fingerprint='b' * 64, snapshot=deepcopy(snapshot))
        saved = SavedWholeEstimate.objects.create(project=project, source=source, snapshot=deepcopy(snapshot))

        self.client.force_login(buyer)
        preview_url = reverse('accounts:whole_preview', args=[saved.pk])
        review = self.client.get(preview_url, {'select': '1', 'line': ['0', '1']})
        self.assertEqual(review.status_code, 200)
        sent = self.client.post(preview_url, {'token': review.context['token'], 'confirm': 'yes'})
        self.assertEqual(sent.status_code, 302)
        request = ServiceRequest.objects.get(project=project)
        self.assertEqual(request.request_snapshot['lines'][0]['purchase_quantity'], '12')
        reply_url = reverse('accounts:whole_request', args=[request.pk])

        today = timezone.localdate()
        first_date, rest_date = [(today + timedelta(days=days)).isoformat() for days in (4, 8)]
        self.client.force_login(vendor)
        partner_page = self.client.get(reply_url)
        self.assertEqual(partner_page.status_code, 200)
        self.assertEqual(self.client.post(reply_url, {
            'token': partner_page.context['token'], 'price_0': '1100', 'availability_0': 'available', 'availability_1':'unavailable',
            'delivery_date': first_date, 'in_stock_0': '5', 'backorder_on_0': rest_date,
        }).status_code, 302)
        offer = WholeSupplierOffer.objects.get(request=request)
        self.assertIsNone(offer.snapshot['total'])
        self.assertEqual(offer.snapshot['confirmed_subtotal'], '13200.00')
        self.assertEqual(offer.snapshot['lines'][0]['backorder_quantity'], '7')

        def accept_payload(page):
            state = page.context['offer_accept']
            self.assertTrue(state['partial'])
            self.assertEqual(state['offer_id'], offer.pk)
            return {'action':'accept_materials', 'offer_token':state['offer_token'],
                    'token':state['token'], 'confirm':'yes', 'confirm_partial':'yes'}

        self.client.force_login(buyer)
        original_page=self.client.get(reply_url)
        self.assertContains(original_page, 'Принять подтверждённую часть')
        stale=accept_payload(original_page)
        self.client.force_login(vendor)
        revised_page=self.client.get(reply_url)
        self.assertContains(revised_page,'Отправить новую редакцию')
        revised = {'action':'revise_offer','token':revised_page.context['token'],
                   'price_0':'1150','availability_0':'available','availability_1':'unavailable',
                   'delivery_date':first_date,'in_stock_0':'5','backorder_on_0':rest_date}
        for _ in range(2):
            self.assertRedirects(self.client.post(reply_url,revised),reply_url)
        self.assertEqual(self.client.post(reply_url,{**revised,'price_0':'1200'}).status_code,400)
        offer.refresh_from_db()
        self.assertEqual(offer.revision,2)
        self.assertEqual(offer.snapshot['confirmed_subtotal'],'13800.00')
        archived=WholeSupplierOfferRevision.objects.get(offer=offer,revision=1)
        self.assertEqual(archived.snapshot['confirmed_subtotal'],'13200.00')

        self.client.force_login(buyer)
        rejected=self.client.post(reply_url,stale)
        self.assertContains(rejected,'Предложение изменилось')
        self.assertEqual(rejected.context['offer'].revision,2)
        self.assertFalse(Agreement.objects.exists())
        self.assertFalse(DemoContract.objects.exists())
        payload=accept_payload(rejected)
        self.assertContains(self.client.post(reply_url,{**payload,'confirm_partial':'no'}),'Предложение изменилось')
        self.assertFalse(Agreement.objects.exists())
        contract_url=reverse('repairs:contract_show',args=[project.pk,'materials'])
        for _ in range(2):
            self.assertRedirects(self.client.post(reply_url,payload),contract_url)
        self.assertEqual(Agreement.objects.count(),1)
        pdf_url=reverse('accounts:whole_offer_pdf',args=[request.pk])
        old_pdf_url=reverse('accounts:whole_offer_revision_pdf',args=[request.pk,1])
        for pdf_path, amount in [(pdf_url,'13800.00'),(old_pdf_url,'13200.00')]:
            response=self.client.get(pdf_path)
            self.assertEqual(response.status_code,200)
            txt=' '.join(x.extract_text() for x in PdfReader(BytesIO(response.content)).pages)
            self.assertIn(amount,txt)
            self.assertIn(rest_date,txt)
        self.client.force_login(vendor)
        self.assertEqual(self.client.post(reply_url,{**revised,'price_0':'1250'}).status_code,400)
        self.client.force_login(buyer)
        agreement = Agreement.objects.get(request=request)
        self.assertEqual(agreement.supplier_offer_id, offer.pk)
        self.assertEqual(agreement.original_offer['offer_revision'],2)
        self.assertEqual(agreement.original_offer['excluded_count'],1)
        terms = agreement.versions.get(revision=1)
        self.assertEqual(terms.total, Decimal('13800.00'))
        self.assertEqual(terms.starts_on.isoformat(), first_date)
        self.assertEqual(terms.ends_on.isoformat(), rest_date)
        self.assertEqual(len(terms.lines),1)
        self.assertEqual(terms.lines[0]['stock_now'], '5')
        self.assertEqual(terms.lines[0]['backorder_quantity'], '7')

        action = reverse('repairs:contract_action', args=[project.pk, 'materials'])
        for _ in range(2):
            self.assertEqual(self.client.post(action, {'action': 'create', 'style': 'template', 'language': 'ru'}).status_code, 302)
        contract = DemoContract.objects.get(agreement=agreement)
        self.assertEqual(contract.confirmed_snapshot['terms_revision'], 1)
        self.assertEqual(contract.confirmed_snapshot['total'], '13800.00')
        self.assertEqual(contract.confirmed_snapshot['lines'][0]['backorder_on'], rest_date)
        self.assertContains(self.client.get(contract_url), rest_date)
        export_url = reverse('repairs:contract_download', args=[project.pk, 'materials', 1, 'docx'])
        download = self.client.get(export_url)
        self.assertEqual(download.status_code, 200)
        with ZipFile(BytesIO(download.content)) as file:
            contents = file.read('word/document.xml').decode()
        self.assertNotIn('Unavailable Underlay', contents)
        self.assertIn('13800', contents.replace(' ', '').replace(chr(160), ''))
        self.assertIn(first_date, contents)
        self.assertIn(rest_date, contents)
        saved.refresh_from_db()
        self.assertEqual(saved.snapshot, snapshot)

        self.client.force_login(other)
        for url in (preview_url, reply_url, contract_url, export_url, pdf_url, old_pdf_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(reply_url, payload).status_code, 404)

    def test_admin_versions_reprice_new_estimate_without_repricing_saved_agreement(self):
        from django.test import Client
        from calculators.models import PriceBook

        buyer = User.objects.create_user('edition-fixture-buyer')
        vendor = User.objects.create_user('fixture-shop')
        admin = User.objects.create_superuser('edition-fixture-admin')
        UserProfile.objects.create(user=buyer, role='client')
        UserProfile.objects.create(user=vendor, role='supplier')
        SupplierProfile.objects.create(user=vendor, company_name='Edition fixture', city='Shymkent', address='Synthetic', is_active=True)
        city = PilotCity.objects.create(key=city_key('Shymkent'), name='Shymkent', enabled=True)
        project = ClientProject.objects.create(user=buyer, title='Edition fixture', city=city.name, area_m2=5, rooms=1)
        Repair.objects.create(project=project, city=city, enabled=True)
        uploader = ProjectUpload.objects.create(user=buyer, ai_summary={})
        admin_client = Client()
        admin_client.force_login(admin)
        slug = 'laminat-spc-parket'
        recipe = reverse('admin:calculators_recipecalculator_change', args=[slug])
        book_add = reverse('admin:calculators_pricebook_add')
        book_list = reverse('admin:calculators_pricebook_changelist')

        def publish(version, rate, reserve, coverage, price):
            created = admin_client.post(book_add, {
                'store_name': 'Synthetic Store', 'version': version, 'price_date': '2026-01-01',
                'source_note': 'Synthetic acceptance fixture',
                'entries-TOTAL_FORMS': '1', 'entries-INITIAL_FORMS': '0',
                'entries-MIN_NUM_FORMS': '0', 'entries-MAX_NUM_FORMS': '1000',
                'entries-0-calculator_slug': slug, 'entries-0-material_key': 'mat_0067',
                'entries-0-variant_key': '', 'entries-0-unit': 'м²', 'entries-0-price': price,
                'entries-0-pack_coverage': coverage, 'entries-0-price_basis': 'canonical', '_save': '1',
            })
            self.assertEqual(created.status_code, 302, getattr(created, 'context_data', {}).get('errors'))
            book = PriceBook.objects.get(version=version)
            self.assertIsNone(book.published_at)
            self.assertEqual(admin_client.post(book_list, {
                'action': 'activate', '_selected_action': str(book.pk), 'index': '0',
            }).status_code, 302)
            book.refresh_from_db()
            self.assertTrue(book.is_active and book.published_at)
            r = admin_client.post(recipe, {
                'action': 'save', 'revision': str(admin_client.get(recipe).context['entry'].draft_revision), 'material': 'mat_0067', 'variant': '', 'mode': 'area',
                'rate': rate, 'reserve': reserve, 'rounding': 'native', 'source': 'Synthetic acceptance fixture',
            })
            self.assertEqual(r.status_code, 302, getattr(r, 'context_data', {}).get('form'))
            preview = admin_client.post(recipe, {'action': 'preview', 'input_area': '5'})
            self.assertTrue(preview.context['token'])
            self.assertEqual(admin_client.post(recipe, {
                'action': 'publish', 'token': preview.context['token'],
                'revision': str(preview.context['entry'].draft_revision),
            }).status_code, 302)
            readonly = reverse('admin:calculators_pricebook_change', args=[book.pk])
            self.assertNotContains(admin_client.get(readonly), 'name="entries-0-price"')
            return book

        def estimate(expected, estimate_id=''):
            url = reverse('projects:room_scope', args=[uploader.pk]) + f'?project={project.pk}'
            result = self.client.post(url, {
                'action': 'calculate', 'estimate_id': str(estimate_id),
                'room-0-area_m2': '5', 'room-0-floor_sku': 'laminate',
            }, follow=True)
            self.assertEqual(result.status_code, 200)
            source = result.context['estimate']
            item = source.snapshot['procurement'][0]
            self.assertEqual((item['quantity'], item['purchase_quantity'], item['pack_coverage'],
                              item['unit_price'], item['line_total']), expected)
            saved_url = reverse('accounts:save_whole', args=[source.pk])
            self.assertEqual(self.client.post(saved_url, {'project_id': project.pk, 'next': 'save'}).status_code, 302)
            return SavedWholeEstimate.objects.get(project=project, source=source)

        def number_text(text):
            return ''.join(text.split()).replace(',', '.')

        def pdf_text(saved):
            pdf = self.client.get(reverse('accounts:saved_whole_pdf', args=[saved.pk]))
            self.assertEqual(pdf.status_code, 200)
            return number_text(' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages))

        def docx_text():
            response = self.client.get(reverse('repairs:contract_download', args=[project.pk, 'materials', 1, 'docx']))
            self.assertEqual(response.status_code, 200)
            with ZipFile(BytesIO(response.content)) as archive:
                return number_text(archive.read('word/document.xml').decode())

        first_book = publish('fixture-prices-r1', '1', '20', '2.4', '1999.99')
        self.client.force_login(buyer)
        first = estimate(('6', '3', '2.4', '4799.98', '14399.94'))
        first_snapshot = deepcopy(first.snapshot)
        self.assertIn('14399.94', pdf_text(first))
        review = reverse('accounts:whole_preview', args=[first.pk])
        prepared = self.client.get(review, {'select': '1', 'line': ['0']})
        self.assertEqual(self.client.post(review, {'token': prepared.context['token'], 'confirm': 'yes'}).status_code, 302)
        req = ServiceRequest.objects.get(project=project)
        reply = reverse('accounts:whole_request', args=[req.pk])
        self.client.force_login(vendor)
        partner = self.client.get(reply)
        self.assertEqual(self.client.post(reply, {
            'token': partner.context['token'], 'price_0': '5100', 'availability_0': 'available',
            'delivery_date': (timezone.localdate() + timedelta(days=5)).isoformat(),
        }).status_code, 302)
        offer = WholeSupplierOffer.objects.get(request=req)
        offer_snapshot = deepcopy(offer.snapshot)
        self.assertEqual(offer_snapshot['total'], '15300.00')
        self.client.force_login(buyer)
        offer_form = self.client.get(reply).context['offer_accept']
        self.assertEqual(self.client.post(reply, {'action': 'accept_materials', 'offer_token': offer_form['offer_token'],
                                                  'token': offer_form['token'], 'confirm': 'yes'}).status_code, 302)
        action = reverse('repairs:contract_action', args=[project.pk, 'materials'])
        self.assertEqual(self.client.post(action, {'action': 'create', 'style': 'template', 'language': 'ru'}).status_code, 302)
        contract = DemoContract.objects.get(agreement__request=req)
        self.assertEqual(contract.confirmed_snapshot['total'], '15300.00')
        self.assertIn('15300', docx_text())
        original_word_xml = docx_text()
        agreement_before = deepcopy(contract.confirmed_snapshot)
        request_before = deepcopy(req.request_snapshot)

        publish('fixture-prices-r2', '1.10', '10', '3.1', '2200')
        first_book.refresh_from_db()
        self.assertFalse(first_book.is_active)
        second = estimate(('6.05', '2', '3.1', '6820', '13640.00'), first.source_id)
        self.assertNotEqual(second.pk, first.pk)
        self.assertIn('13640', pdf_text(second))
        old = self.client.get(reverse('accounts:whole_saved', args=[first.pk]))
        self.assertEqual(old.status_code, 200)
        first.refresh_from_db()
        req.refresh_from_db()
        offer.refresh_from_db()
        contract.refresh_from_db()
        self.assertEqual((first.snapshot, req.request_snapshot, offer.snapshot, contract.confirmed_snapshot),
                         (first_snapshot, request_before, offer_snapshot, agreement_before))
        self.assertIn('14399.94', pdf_text(first))
        self.assertIn('14399.94', number_text(old.content.decode()))
        self.assertEqual(self.client.get(reply).context['offer'].snapshot, offer_snapshot)
        self.assertEqual(docx_text(), original_word_xml)
        self.assertIn('15300', docx_text())
        self.assertNotIn('13640', docx_text())
