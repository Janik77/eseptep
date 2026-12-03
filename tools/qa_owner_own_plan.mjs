/** Own-file QA: malformed image, ordinary PDF flow, and safe manual fallback on a mock failure. */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import fs from 'node:fs/promises';
import path from 'node:path';

const {chromium} = createRequire(import.meta.url)(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const out = process.env.OWNER_QA_DIR;
assert(out && path.isAbsolute(out), 'use isolated own-file fixture launcher');
const meta = JSON.parse(await fs.readFile(path.join(out,'scenario.json'), 'utf8'));
assert(['mock-success','mock-failure'].includes(meta.mode));
assert.equal(new URL(meta.base).hostname,'127.0.0.1');
assert.equal(new URL(meta.base).protocol,'http:');
assert.equal(meta.username,'demo-client@example.test');
const base=meta.base;
const browser=await chromium.launch({executablePath:process.env.CHROMIUM_EXECUTABLE,
  channel:process.env.CHROMIUM_EXECUTABLE ? undefined : 'chrome',args:['--no-sandbox','--disable-dev-shm-usage','--disable-gpu']});
const errors=[];
const context=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
await context.route('**/*', route=>new URL(route.request().url()).origin===base ? route.continue():route.abort());
const page=await context.newPage();
page.on('pageerror', e=>errors.push(e.message));
const readCalls=async()=>JSON.parse(await fs.readFile(path.join(out,'fixture-provider.json'),'utf8'));
async function screenshot(name, selector='body'){
  await page.locator(selector).first().scrollIntoViewIfNeeded();
  assert(await page.evaluate(()=>innerWidth===390 && document.documentElement.scrollWidth<=391),name);
  await page.screenshot({path:path.join(out,name+'.png'),animations:'disabled'});
}
try {
  await page.goto(base+'/accounts/login/');
  const login=page.locator('form.auth-form');
  await login.locator('[name=username]').fill(meta.username);
  await login.locator('[name=password]').fill(meta.password);
  await login.locator('button[type=submit]').click();
  await page.waitForURL(/dashboard/);
  await page.goto(base+'/projects/upload/');
  const file=page.locator('#own-plan input[type=file]');
  const submit=page.locator('#own-plan button[type=submit]');
  await screenshot('own-plan-start');
  const picker = page.locator('#own-plan [data-file-picker]');
  assert.equal(await picker.getAttribute('data-enhanced'), 'true');
  await file.focus();
  assert.equal(await picker.locator('.journey-file__zone').evaluate(el=>getComputedStyle(el).outlineStyle), 'solid');
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), page.keyboard.press('Enter')]);
  await chooser.setFiles('repairs/fixtures/ESEPTEP_plan_demo_40m2.pdf');
  assert.equal(await picker.locator('[data-file-name]').innerText(), 'ESEPTEP_plan_demo_40m2.pdf');
  await screenshot('own-plan-picked','#own-plan');
  await picker.locator('[data-file-remove]').tap();
  assert.equal(await file.evaluate(el=>el.files.length), 0);
  assert.equal(await file.evaluate(el=>el===document.activeElement), true);
  await file.setInputFiles({name:'damaged.png',mimeType:'image/png',buffer:Buffer.from('not a PNG')});
  await submit.click();
  await page.locator('#own-plan .errorlist, #plan-file-selection-error').filter({visible:true}).first().waitFor();
  assert.deepEqual(await readCalls(),[]);
  await screenshot('own-plan-bad-image','#own-plan');
  await file.setInputFiles('repairs/fixtures/ESEPTEP_plan_demo_40m2.pdf');
  await submit.click();
  await page.waitForURL(/\/projects\/\d+\/whole\//);
  if (meta.mode==='mock-success') {
    await page.locator('.whole-facts').waitFor();
    assert.match(await page.locator('.whole-facts').innerText(),/4.*40\s*м²/);
    assert.equal(await page.locator('.whole-room').count(),4);
    await screenshot('own-plan-mock-result','.whole-facts');
    await page.locator('#details-0 summary').click();
    const room=page.locator('#details-0');
    await room.locator('[name=name]').fill('Учебная гостиная');
    await room.locator('[name=area]').fill('21');
    await room.locator("button[type=submit]").tap();
    await page.waitForFunction(() => document.querySelector('#room-0 summary')?.textContent.includes('Учебная гостиная'), undefined, {timeout:6000});
    await page.locator('#finish-0').selectOption('spc');
    await page.waitForFunction(()=>document.querySelector('#finish-0').value==='spc'
      && document.querySelector('#finish-0').dataset.previous==='spc');
    await page.reload();
    assert.equal(await page.locator('#finish-0').inputValue(),'spc');
    assert.match(await page.locator('.whole-facts').innerText(),/4.*41\s*м²/);
    await screenshot('own-plan-room-correction','#details-0');
    // Same bytes in the actual form, renamed: another provider submission would fail this check.
    const bytes=await fs.readFile('repairs/fixtures/ESEPTEP_plan_demo_40m2.pdf');
    await page.goto(base+'/projects/upload/');
    await file.setInputFiles({name:'same-qa-plan-renamed.pdf',mimeType:'application/pdf',buffer:bytes});
    await submit.click();
    await page.waitForURL(/\/projects\/\d+\/whole\//);
    await page.locator('.whole-facts').waitFor();
    assert.match(await page.locator('.whole-facts').innerText(),/4.*40\s*м²/);
  } else {
    await page.locator('.whole-error, .whole-empty').filter({visible:true}).first().waitFor();
    await page.locator('.whole-empty').waitFor();
    assert.match(await page.locator('.whole-empty').innerText(),/План сохранён|Файл сохранён/);
    await screenshot('own-plan-simulated-failure','.whole-empty');
    const manual=page.locator('#manual-room form');
    if (!(await manual.isVisible())) await page.locator('#manual-room summary').click();
    await manual.locator('[name=name]').fill('Учебная прихожая вручную');
    await manual.locator('[name=area]').fill('13,25');
    await manual.locator('[name=finish]').selectOption('spc');
    await manual.locator('button[type=submit]').click();
    await page.locator('#finish-0').waitFor();
    assert.equal(await page.locator('#finish-0').inputValue(),'spc');
    assert.match(await page.locator('.whole-facts').innerText(),/13[,.]25/);
    await screenshot('own-plan-manual-continuation','.whole-facts');
  }
  assert.deepEqual(await readCalls(),['classified_plan_rooms']);
  assert.deepEqual(errors,[]);
  await fs.writeFile(path.join(out,'own-plan-checks.json'),JSON.stringify({mode:meta.mode,width:390,paidProviderCalls:0,fixtureCalls:await readCalls(),pageErrors:errors},null,2)+'\n');
} catch (error) {
  await fs.writeFile(path.join(out,'failure-ui.txt'), await page.locator('body').innerText().catch(()=>'no body'));
  throw error;
} finally {await context.close();await browser.close();}
