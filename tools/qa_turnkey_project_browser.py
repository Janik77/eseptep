"""Opt-in 390px Chromium check: existing apartment, same master scope, separate estimate."""
from pathlib import Path
import os

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import Calculation, ClientProject, ServiceRequest
from repairs.models import PilotCity, Repair


@override_settings(ESEPTEP_DEMO_MODE=True, PRODUCTION=False, ESEPTEP_LIVE_MARKET=False,
                   PLAN_AI_ENABLED=False, CONTRACT_AI_ENABLED=False)
class TurnkeyBrowserTest(StaticLiveServerTestCase):
    def test_apartment_turnkey_scope_to_master_and_back(self):
        from playwright.sync_api import sync_playwright

        call_command('seed_meeting_demo', confirm_isolated=True, verbosity=0)
        owner = User.objects.get(username='demo-client@example.test')
        master = User.objects.get(username='demo-master@example.test')
        city = PilotCity.objects.create(name='Шымкент', enabled=True)
        project = ClientProject.objects.create(user=owner, title='Учебная квартира 60', city='Шымкент', area_m2=60, rooms=3)
        Repair.objects.create(project=project, city=city, enabled=True)
        calc = Calculation.objects.create(project=project, calculator_slug='laminat-spc-parket', area_m2=60,
                                          rooms=3, thickness=0, segment='comfort', materials_total=345000, grand_total=345000)
        session_ids = []
        for user in (owner, master):
            client = Client()
            client.force_login(user)
            session_ids.append(client.cookies[settings.SESSION_COOKIE_NAME].value)
        candidates = [Path(os.environ.get('ProgramFiles','C:/Program Files'))/'Google/Chrome/Application/chrome.exe',
                      Path(os.environ.get('ProgramFiles(x86)','C:/Program Files (x86)'))/'Microsoft/Edge/Application/msedge.exe']
        exe = next((str(p) for p in candidates if p.is_file()), None)
        with sync_playwright() as w:
            browser = w.chromium.launch(executable_path=exe, args=['--no-sandbox','--disable-gpu'])
            pages = []
            errors = []
            for session in session_ids:
                ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
                ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(self.live_server_url+'/') else route.abort())
                ctx.add_cookies([{'name':settings.SESSION_COOKIE_NAME,'value':session,'url':self.live_server_url}])
                page = ctx.new_page()
                page.on('pageerror', lambda err: errors.append(str(err)))
                pages.append(page)
            buyer, worker = pages
            start = self.live_server_url + reverse('accounts:client_project', args=[project.pk])
            buyer.goto(start)
            buyer.locator('[data-project-turnkey]').click()
            buyer.locator('form[data-preview-form] button[type=submit]').click()
            assert '10 200 000' in buyer.locator('details.is-active').inner_text()
            buyer.locator('[data-language-form] button[value=kk]').click()
            assert f'project={project.pk}' in buyer.url
            assert '10 200 000' in buyer.locator('details.is-active').inner_text()
            buyer.locator('[data-turnkey-quote=standard]').click()
            assert 'Пакетке не кіреді' in buyer.locator('[data-turnkey-scope]').inner_text()
            buyer.locator('[data-language-form] button[value=ru]').click()
            contents = buyer.locator('[data-turnkey-scope]').inner_text()
            assert 'Мебель и бытовая техника' in contents
            assert buyer.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            buyer.locator('[name=confirm]').check()
            buyer.locator('form:has([name=confirm]) button[type=submit]').click()
            receipt = buyer.url
            request_pk = int(receipt.rstrip('/').rsplit('/', 1)[1])
            worker.goto(self.live_server_url + reverse('accounts:dashboard_master'))
            worker.locator(f'[data-turnkey-reply][href$="/{request_pk}/reply/"]').click()
            assert worker.locator('[data-turnkey-scope]').inner_text() == contents
            assert worker.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            worker.locator('[name=price_from]').fill('10200000')
            worker.locator('[name=message]').fill('Синтетический ответ мастера')
            worker.locator('form:has([name=price_from]) button[type=submit]').click()
            buyer.goto(receipt)
            assert 'Синтетический ответ мастера' in buyer.locator('main').inner_text()
            buyer.locator('[data-back-to-project]').click()
            assert buyer.url == start
            assert '345 000' in buyer.locator('main').inner_text()
            assert '10 545 000' not in buyer.locator('main').inner_text()
            buyer.locator('[data-project-estimate]').click()
            assert buyer.url.endswith(reverse('accounts:calculation_detail', args=[calc.pk]))
            assert '345 000' in buyer.locator('main').inner_text()
            assert not errors, errors
            browser.close()
        assert ServiceRequest.objects.get(pk=request_pk).project_id == project.pk
