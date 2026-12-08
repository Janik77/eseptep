"""Opt-in phone-width browser check in a disposable database; no external calls."""
from io import BytesIO
from pathlib import Path
import os
import re

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from pypdf import PdfReader

from accounts.models import ClientProject, UserProfile
from projects.models import ProjectUpload


@override_settings(PRODUCTION=False, PLAN_AI_ENABLED=False, CONTRACT_AI_ENABLED=False)
class RoomOpeningsBrowserTest(StaticLiveServerTestCase):
    def test_room_openings_browser_and_saved_pdf(self):
        from playwright.sync_api import sync_playwright

        owner=User.objects.create_user('fixtures-room-owner')
        UserProfile.objects.create(user=owner,role='client',city='Шымкент')
        project=ClientProject.objects.create(user=owner,title='Учебная квартира',city='Шымкент',area_m2=20,rooms=1)
        upload=ProjectUpload.objects.create(user=owner, ai_summary={})
        client=Client(); client.force_login(owner)
        session=client.cookies[settings.SESSION_COOKIE_NAME].value
        start=self.live_server_url+reverse('projects:room_scope',args=[upload.pk])+f'?project={project.pk}'
        candidates=[Path(os.environ.get('ProgramFiles','C:/Program Files'))/'Google/Chrome/Application/chrome.exe',
                    Path(os.environ.get('ProgramFiles(x86)','C:/Program Files (x86)'))/'Microsoft/Edge/Application/msedge.exe']
        exe=next((str(p) for p in candidates if p.is_file()),None)
        with sync_playwright() as w:
            browser=w.chromium.launch(executable_path=exe,args=['--no-sandbox','--disable-gpu'])
            for locale in ('ru','kk'):
                ctx=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
                ctx.route('**/*',lambda route: route.continue_() if route.request.url.startswith(self.live_server_url+'/') else route.abort())
                ctx.add_cookies([{'name':settings.SESSION_COOKIE_NAME,'value':session,'url':self.live_server_url}])
                page=ctx.new_page(); errors=[]
                page.on('pageerror',lambda error: errors.append(str(error)))
                page.goto(start)
                if (page.locator('html').get_attribute('lang') or '')!=locale:
                    page.locator(f'[data-language-form] button[value={locale}]').click()
                assert page.locator('html').get_attribute('lang')==locale
                page.locator('[name=room-0-length_m]').evaluate("e=>{e.closest('details').open=true;}")
                for field,value in {'default_height':'2.7','room-0-length_m':'5','room-0-width_m':'4',
                    'room-0-door_width_m':'0.9','room-0-door_height_m':'2.1',
                    'room-0-window_width_m':'1.5','room-0-window_height_m':'1.4','room-0-window_count':'2'}.items():
                    page.locator(f'[name={field}]').fill(value)
                page.locator('[name=room-0-floor_sku]').select_option('laminate')
                page.locator('[name=room-0-walls_sku]').select_option('wall_paint')
                page.locator('[name=action][value=calculate]').click()
                page.locator('#mr-result-heading').wait_for()
                result=page.locator('#estimate').text_content()
                assert re.search(r'42[,.]51',result) and re.search(r'8[,.]502',result)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                pdf_url=page.get_by_role('link',name='PDF').first.get_attribute('href')
                pdf=ctx.request.get(self.live_server_url+pdf_url)
                assert pdf.ok
                txt=' '.join(p.extract_text() for p in PdfReader(BytesIO(pdf.body())).pages)
                assert '42.51' in txt.replace(',','.') and '8.502' in txt.replace(',','.')
                assert not errors,errors
                ctx.close()
            browser.close()
