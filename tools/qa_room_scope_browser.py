import json, os, re
from pathlib import Path
from playwright.sync_api import sync_playwright
from pypdf import PdfReader
from io import BytesIO

root = Path(__file__).resolve().parents[1]
artifacts = root / 'eseptep-review'
assert artifacts.is_dir()
BASE = 'http://127.0.0.1:8003'
env = root / 'meeting-demo-data' / 'interactive-apartment'
profile = json.loads((env/'scenario.json').read_text(encoding='utf-8'))
assert profile['mode']=='guided-synthetic'
person = profile['first']
assert person['username'].endswith('@example.test')
exe = next((str(p) for p in [
    Path(os.environ.get('ProgramFiles','C:/Program Files'))/'Google/Chrome/Application/chrome.exe',
    Path(os.environ.get('ProgramFiles(x86)','C:/Program Files (x86)'))/'Microsoft/Edge/Application/msedge.exe'
] if p.is_file()), None)

with sync_playwright() as w:
    browser = w.chromium.launch(executable_path=exe, args=['--no-sandbox','--disable-gpu'])
    for width, locale in [(390,'ru'),(390,'kk'),(320,'ru'),(1440,'ru')]:
        context = browser.new_context(viewport={'width':width,'height':844 if width<800 else 950},
            is_mobile=width<800, has_touch=width<800, device_scale_factor=1)
        context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(BASE+'/') else route.abort())
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.goto(BASE+'/projects/upload/',wait_until='domcontentloaded')
        if locale=='kk':
            page.locator('[data-language-form] button[value=kk]').click()
            page.wait_for_load_state('domcontentloaded')
            assert page.locator('html').get_attribute('lang')=='kk'
        sample=page.locator('form:has([name=sample][value=two-room]) button').first
        if not sample.is_visible():
            details=page.locator('#typical-plans')
            if not details.get_attribute('open'):
                details.locator('summary').click()
        sample.click()
        page.locator('[data-room-scope]').click()
        page.wait_for_url('**/whole/scope/**')
        assert page.locator('[name="room-1-floor_sku"]').count(), 'expected several template rooms'
        def fill(k, v):
            obj=page.locator(f'[name="{k}"]')
            obj.evaluate("e=>{const d=e.closest('details');if(d)d.open=true;}")
            obj.fill(v)
        def fit():
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), width
        # Use confirmation dimensions, not inferred room shape; independent choices.
        for k,v in {'default_height':'2.7','room-0-area_m2':'','room-0-length_m':'5','room-0-width_m':'4',
                    'room-0-door_width_m':'0.9','room-0-door_height_m':'2.1','room-0-window_width_m':'1.5',
                    'room-0-window_height_m':'1.4'}.items():
            fill(k,v)
        page.locator('[name="room-0-floor_sku"]').select_option('laminate')
        page.locator('[name="room-0-walls_sku"]').select_option('wall_paint')
        page.locator('[name="room-1-ceiling_sku"]').select_option('ceiling_pvc')
        fit()
        if (width,locale)==(390,'ru'):
            page.locator('[name="room-0-floor_sku"]').scroll_into_view_if_needed()
            page.screenshot(path=artifacts/'ESeptep_Mobile_01_Room_Select.png')
        page.locator('[name=action][value=calculate]').click()
        page.locator('#mr-result-heading').wait_for()
        fit()
        result=page.locator('#estimate').text_content()
        assert re.search(r'44[,.]61',result), result[:650]
        assert re.search(r'8[,.]922',result), result[:650]
        assert len(result)>100
        before = page.locator('[name=estimate_id]').input_value()
        if (width,locale)==(390,'ru'):
            page.locator('#estimate details').evaluate_all('els=>els.forEach((d,i)=>{if(i===0||i===3)d.open=true;})')
            page.locator('#estimate').scroll_into_view_if_needed()
            page.screenshot(path=artifacts/'ESeptep_Mobile_02_Estimate.png')
        fill('room-0-width_m','4.5')
        page.locator('[name=action][value=calculate]').click()
        page.locator('#mr-result-heading').wait_for()
        assert page.locator('[name=estimate_id]').input_value()!=before
        updated=page.locator('#estimate').text_content()
        assert re.search(r'22[,.]5',updated), updated[:650]
        pdf_href = page.get_by_role('link',name='PDF').first.get_attribute('href')
        pdf = context.request.get(BASE+pdf_href)
        assert pdf.ok and pdf.body().startswith(b'%PDF')
        txt=' '.join(p.extract_text() or '' for p in PdfReader(BytesIO(pdf.body())).pages)
        assert re.search(r'22[,.]5',txt), txt[:650]
        if (width,locale)==(390,'ru'):
            page.locator('#estimate details').evaluate_all('els=>els.forEach((d,i)=>{if(i===0||i===3)d.open=true;})')
            page.locator('#estimate').scroll_into_view_if_needed()
            page.screenshot(path=artifacts/'ESeptep_Mobile_03_After_Width.png')
            page.locator('form[action*="guest-save"] button').click()
            form=page.locator('form.auth-form')
            form.locator('[name=username]').fill(person['username'])
            form.locator('[name=password]').fill(person['password'])
            form.locator('button[type=submit]').click()
            page.wait_for_url('**/accounts/whole/*/')
            assert re.search(r'22[,.]5',page.locator('#saved-estimate').inner_text())
            page.locator('#saved-estimate').scroll_into_view_if_needed()
            page.screenshot(path=artifacts/'ESeptep_Mobile_04_Saved.png')
        assert not errors, errors
        print(f'{width}px {locale}: 20 → 22.5 m²; wall 44.61; three groups and PDF',flush=True)
        context.close()
    browser.close()
