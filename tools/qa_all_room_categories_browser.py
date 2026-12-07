"""Opt-in Chromium acceptance for all 12 calculation categories."""
import os
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.storage import InMemoryStorage
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import ClientProject, SavedWholeEstimate, ServiceRequest, UserProfile
from projects.models import PlanAnalysis, ProjectUpload


CATEGORY_INPUTS = {
    'demontazh': {'demolition_area':'20', 'demolition_type':'partial'},
    'elektrika': {'rooms':'1'},
    'santehnika': {'plumbing_floor_area':'20', 'bathrooms':'1'},
    'shtukaturka': {'plaster_thickness_cm':'1'},
    'gipsokarton-potolok': {'drywall_area':'20', 'rooms':'1', 'construction_type':'ceiling'},
    'nalivnoy-pol': {'leveling_thickness_cm':'2'},
    'dveri': {'door_count':'2'},
    'teplyy-pol': {'heated_area':'12', 'heating_type':'electric_mat'},
}


@override_settings(PRODUCTION=False, PLAN_AI_ENABLED=False, CONTRACT_AI_ENABLED=False, ESEPTEP_LIVE_MARKET=False)
class AllCategoriesBrowserTest(StaticLiveServerTestCase):
    def test_saved_apartment_and_own_plan_all_categories_belong_to_their_projects(self):
        from playwright.sync_api import sync_playwright

        owner=User.objects.create_user('synthetic-category-owner')
        UserProfile.objects.create(user=owner,role='client',city='Шымкент')
        projects={mode:ClientProject.objects.create(user=owner,title=f'Учебный проект {mode}',city='Шымкент',area_m2=20,rooms=2)
                  for mode in ('sample','upload')}
        client=Client(); client.force_login(owner)
        cookie=client.cookies[settings.SESSION_COOKIE_NAME].value
        candidates=[Path(os.environ.get('ProgramFiles','C:/Program Files'))/'Google/Chrome/Application/chrome.exe',
                    Path(os.environ.get('ProgramFiles(x86)','C:/Program Files (x86)'))/'Microsoft/Edge/Application/msedge.exe']
        exe=next((str(p) for p in candidates if p.is_file()),None)
        pdf=(Path(settings.BASE_DIR)/'tests/fixtures/plans/typical-two-room.pdf').read_bytes()
        with patch.object(ProjectUpload._meta.get_field('file'),'storage',InMemoryStorage()), sync_playwright() as w:
            browser=w.chromium.launch(executable_path=exe,args=['--no-sandbox','--disable-gpu'])
            for mode,project in projects.items():
                ctx=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
                ctx.route('**/*',lambda route: route.continue_() if route.request.url.startswith(self.live_server_url+'/') else route.abort())
                ctx.add_cookies([{'name':settings.SESSION_COOKIE_NAME,'value':cookie,'url':self.live_server_url}])
                page=ctx.new_page(); errors=[]
                page.on('pageerror',lambda error: errors.append(str(error)))
                page.goto(self.live_server_url+reverse('projects:upload')+f'?project={project.pk}')
                if mode=='sample':
                    page.locator('#typical-plans summary').click()
                    page.locator('form:has([name=sample][value=two-room]) button').first.click()
                else:
                    assert page.locator('#own-plan [name=action]').input_value()=='save_plan'
                    page.locator('#own-plan input[type=file]').set_input_files(
                        {'name':'synthetic-own-plan.pdf','mimeType':'application/pdf','buffer':pdf})
                    page.locator('#own-plan button[type=submit]').click()
                page.locator('[data-room-scope]').click()
                if not page.locator('[name=room-1-floor_sku]').count():
                    page.locator('[name=action][value=add_room]').click()
                for idx in (0,1):
                    page.locator(f'[name=room-{idx}-length_m]').evaluate("e=>e.closest('details').open=true")
                    for f,val in {'area_m2':'','length_m':'5','width_m':'4','height_m':'2.7'}.items():
                        page.locator(f'[name=room-{idx}-{f}]').fill(val)
                page.locator('[name=room-0-floor_sku]').select_option('laminate')
                page.locator('[name=room-0-walls_sku]').select_option('wall_paint')
                page.locator('[name=room-0-ceiling_sku]').select_option('ceiling_pvc')
                page.locator('[name=room-1-floor_sku]').select_option('floor_tile')
                page.locator('[name=action][value=calculate]').click()
                page.locator('#mr-result-heading').wait_for()
                categories=page.locator('#additional-categories > details').first
                assert categories.locator('a').count()==8
                for slug,fields in CATEGORY_INPUTS.items():
                    categories.locator('summary').click()
                    categories.locator(f'a[href*="/{slug}/"]').click()
                    for field,value in fields.items():
                        element=page.locator(f'[name={field}]')
                        if element.evaluate("e=>e.tagName")== 'SELECT':
                            element.select_option(value)
                        else:
                            element.fill(value)
                    page.locator('[name=action][value=calculate]').click()
                    page.locator('.sc-report .mr-purchases li').first.wait_for()
                    assert '₸' not in page.locator('.sc-report .mr-purchases').inner_text()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                    page.locator('[name=action][value=add_to_estimate]').click()
                assert page.locator('#additional-categories > article').count()==8
                page.locator('.mr-result-cta a.mr-primary').click()
                form=page.locator('form:has(#whole-project)')
                form.locator('#whole-project').select_option(str(project.pk))
                form.locator('button[type=submit]').click()
                page.locator('#saved-estimate').wait_for()
                assert page.locator('#saved-estimate h3').count()>=8
                assert project.title in page.locator('h1').inner_text()
                page.reload()
                assert page.locator('#saved-estimate h3').count()>=8 and not errors, errors
                ctx.close()
            browser.close()
        for project in projects.values():
            saved=SavedWholeEstimate.objects.get(project=project)
            assert {block['slug'] for block in saved.snapshot['scope_categories']}==set(CATEGORY_INPUTS)
            assert {position['calculator_slug'] for position in saved.snapshot['procurement']} >= {
                'laminat-spc-parket','plitka-keramogranit','malyarka','natyazhnoy-potolok'}
            assert all(all(row['unit_price'] is None for row in block['report']['materials'])
                       for block in saved.snapshot['scope_categories'])
        assert PlanAnalysis.objects.count()==1 and PlanAnalysis.objects.get().model=='offline-fixture'
        assert not ServiceRequest.objects.exists()
