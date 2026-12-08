"""Opt-in Windows mobile-size test:
.venv/Scripts/python.exe manage.py test tools.qa_supplier_revisions_browser --noinput
Uses disposable Django test data. No live AI, notifications, media or production.
"""
from datetime import timedelta
from io import BytesIO
import os
from pathlib import Path
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.conf import settings
from django.test import Client, override_settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from accounts.models import ClientProject, SavedWholeEstimate, ServiceRequest, SupplierProfile, UserProfile
from projects.models import ProjectUpload, WholePlanEstimate
from repairs.models import Agreement, DemoContract, PilotCity, Repair, city_key


@override_settings(
    ESEPTEP_DEMO_MODE=False, ESEPTEP_GUIDED_DEMO=False, ESEPTEP_CLOSED_PILOT=False,
    ESEPTEP_LIVE_MARKET=True, ESEPTEP_LIVE_SUPPLIERS={'Shymkent':'fixture-shop'},
    PRODUCTION=False, PLAN_AI_ENABLED=False, CONTRACT_AI_ENABLED=False, CONTRACT_DEMO_ENABLED=True,
)
class SupplierRevisionBrowserTest(StaticLiveServerTestCase):
    def test_phone_width_two_tabs_stale_revision_and_word(self):
        from playwright.sync_api import sync_playwright

        buyer = User.objects.create_user('fixture-buyer')
        vendor = User.objects.create_user('fixture-shop')
        UserProfile.objects.create(user=buyer, role='client')
        UserProfile.objects.create(user=vendor, role='supplier')
        shop = SupplierProfile.objects.create(user=vendor, company_name='Synthetic Store', city='Shymkent', address='Synthetic', is_active=True)
        city = PilotCity.objects.create(key=city_key('Shymkent'), name='Shymkent', enabled=True)
        project = ClientProject.objects.create(user=buyer, title='Учебная квартира', city=city.name, area_m2=20, rooms=1)
        Repair.objects.create(project=project, city=city, enabled=True)
        upload = ProjectUpload.objects.create(user=buyer, file='synthetic-not-read.pdf')
        procurement = [
            {'title':'Ламинат', 'unit':'м²', 'quantity':'22', 'purchase_quantity':'12', 'purchase_unit':'pack',
             'pack_coverage':'2', 'unit_price':'1000', 'line_total':'12000'},
            {'title':'Подложка без наличия', 'unit':'м²', 'quantity':'20', 'unit_price':None, 'line_total':None},
        ]
        snapshot = {'version':'phone-fixture','rooms':[],'known_area':'20','priced_subtotal':'12000',
                    'materials_total':None,'procurement':procurement}
        source = WholePlanEstimate.objects.create(upload=upload,fingerprint='e'*64,snapshot=snapshot)
        saved = SavedWholeEstimate.objects.create(project=project,source=source,snapshot=snapshot)
        req = ServiceRequest.objects.create(project=project,client=buyer,target_supplier=shop,whole_estimate=saved,
            request_type='supplier',request_snapshot={'schema':'whole-offer-v1','demo':False,'saved_id':saved.pk,
            'project_title':project.title,'city':city.name,'supplier_name':shop.company_name,
            'lines':[{**row,'line_id':str(i)} for i,row in enumerate(procurement)]})
        start,end=[(timezone.localdate()+timedelta(days=i)).isoformat() for i in (4,8)]
        request_url=self.live_server_url+reverse('accounts:whole_request',args=[req.pk])
        chrome_candidates = [Path(os.environ.get('ProgramFiles','C:/Program Files'))/'Google/Chrome/Application/chrome.exe',
            Path(os.environ.get('ProgramFiles(x86)','C:/Program Files (x86)'))/'Microsoft/Edge/Application/msedge.exe']
        executable = next((str(p) for p in chrome_candidates if p.is_file()),None)
        sessions={}
        for user in (buyer,vendor):
            client=Client(); client.force_login(user)
            sessions[user.pk]=client.cookies[settings.SESSION_COOKIE_NAME].value
        with sync_playwright() as w:
            browser=w.chromium.launch(executable_path=executable,args=['--no-sandbox','--disable-gpu'])
            def context(user):
                c=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True,
                                      locale='ru-RU')
                c.route('**/*', lambda route: route.continue_() if route.request.url.startswith(self.live_server_url+'/') else route.abort())
                c.add_cookies([{'name':settings.SESSION_COOKIE_NAME,'value':sessions[user.pk],
                                'url':self.live_server_url}])
                return c
            vendor_ctx=context(vendor); shop_tab=vendor_ctx.new_page()
            buyer_ctx=context(buyer); buyer_tab=buyer_ctx.new_page()
            errors=[]
            for tab in (shop_tab,buyer_tab):
                tab.on('pageerror',lambda error: errors.append(str(error)))
            shop_tab.goto(request_url)
            shop_tab.locator('#price-0').fill('1100')
            shop_tab.locator('#availability-0').select_option('available')
            shop_tab.locator('#availability-1').select_option('unavailable')
            shop_tab.locator('fieldset').first.locator('summary').click()
            shop_tab.locator('#stock-0').fill('5')
            shop_tab.locator('#backorder-0').fill(end)
            shop_tab.locator('#offer-date').fill(start)
            shop_tab.get_by_role('button',name='Отправить ответ в кабинет').click()
            buyer_tab.goto(request_url)
            assert '13 200' in buyer_tab.locator('#supplier-answer').inner_text().replace('\xa0',' ').replace('\u202f',' ')
            shop_tab.locator('#price-0').fill('1150')
            shop_tab.get_by_role('button',name='Отправить новую редакцию').click()
            buyer_tab.locator('[name=confirm_partial]').check()
            buyer_tab.locator('[data-accept-offer]').click()
            buyer_tab.locator('[role=alert]').filter(has_text='Предложение изменилось').wait_for()
            assert not buyer_tab.locator('[data-open-contract]').count()
            assert '13 800' in buyer_tab.locator('#supplier-answer').inner_text().replace('\xa0',' ').replace('\u202f',' ')
            assert buyer_tab.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            for revision, amount in ((1,'13200.00'),(2,'13800.00')):
                url=self.live_server_url+reverse('accounts:whole_offer_revision_pdf',args=[req.pk,revision])
                pdf=buyer_ctx.request.get(url)
                assert pdf.ok
                txt=' '.join(p.extract_text() for p in PdfReader(BytesIO(pdf.body())).pages)
                assert amount in txt and end in txt
            buyer_tab.locator('[name=confirm_partial]').check()
            buyer_tab.locator('[data-accept-offer]').click()
            buyer_tab.wait_for_url('**/contracts/materials/')
            # Create through the presented template button, not via paid AI.
            buyer_tab.locator('button[name=style][value=template]').click()
            word_url=self.live_server_url+reverse('repairs:contract_download',args=[project.pk,'materials',1,'docx'])
            word=buyer_ctx.request.get(word_url)
            assert word.ok
            with ZipFile(BytesIO(word.body())) as z:
                xml=z.read('word/document.xml').decode()
            assert '13800' in xml.replace(' ','').replace('\xa0','')
            assert start in xml and end in xml and 'Подложка без наличия' not in xml
            assert not errors,errors
            browser.close()

        assert Agreement.objects.count()==1
        assert DemoContract.objects.count()==1
