/** Owner-first journey acceptance. Use only on the isolated synthetic launcher. */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import fs from 'node:fs/promises';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const root = process.env.OWNER_QA_DIR;
assert(root && path.isAbsolute(root), 'OWNER_QA_DIR must be the isolated launcher directory');
const meta = JSON.parse(await fs.readFile(path.join(root, 'scenario.json'), 'utf8'));
assert.equal(meta.mode, 'guided-synthetic');
const base = new URL(meta.base);
assert.equal(base.hostname, '127.0.0.1');
assert.equal(base.protocol, 'http:');
const language = process.env.OWNER_QA_LANG || 'ru';
assert(['ru', 'kk'].includes(language));
const width = +(process.env.OWNER_QA_WIDTH || 390);
assert([390, 1440].includes(width));
const app = base.origin;
const pkey = process.env.OWNER_QA_PYTHON || 'python';
const resultDir = path.join(root, `browser-${language}-${width}`);
await fs.mkdir(resultDir, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_EXECUTABLE,
  channel: process.env.CHROMIUM_EXECUTABLE ? undefined : 'chrome',
  args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu'],
});
const copy = language === 'ru'
  ? { choose: /Выбрать готовый план|Выбрать типовую планировку/, analysis: /Рассчитать по плану/,
      noEstimates: /Смет пока нет/, manual: /Изменить вручную/, revision: /Редакции и сравнение/,
      shop: /Учебн(?:ое|ый|ые)|ДЕМО/i, missing: /Нужно уточнить/, change: 'Учебная правка: согласовать окно доставки до выезда.' }
  : { choose: /Дайын жоспарды таңдау|Үлгілік жоспарды таңдау/, analysis: /Жоспар бойынша есептеу|Жоспармен есептеу/,
      noEstimates: /Әзірге сметалар жоқ/, manual: /Қолмен өзгерту/, revision: /Нұсқалар мен салыстыру/,
      shop: /оқу|сынақ|демо/i, missing: /Нақтылау қажет/, change: 'Оқу түзетуі: жеткізу уақытын шығудан бұрын келісу.' };
const actions = [];
const captured = [];
const rejected = [];
const errors = [];
let started;
let elapsed;
const first = meta.first;
const second = meta.second;
for (const person of [first, second]) {
  assert(person.username.endsWith('@example.test'));
  assert(person.password && person.project);
}
assert.notEqual(first.username, second.username);
assert.notEqual(first.project, second.project);
const local = url => new URL(url).origin === app;
async function newContext() {
  const context = await browser.newContext({viewport: {width, height: width === 390 ? 844 : 900},
    isMobile: width === 390, hasTouch: width === 390, acceptDownloads: true});
  await context.route('**/*', route => local(route.request().url()) ? route.continue() : route.abort());
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  return [context, page];
}
async function shot(page, name, selector) {
  const actual = await page.evaluate(() => ({width: innerWidth, scroll: document.documentElement.scrollWidth}));
  assert.equal(actual.width, width, `viewport: ${name}`);
  assert(actual.scroll <= width + 1, `horizontal overflow in ${name}: ${JSON.stringify(actual)}`);
  if (selector) await page.locator(selector).first().scrollIntoViewIfNeeded();
  const file = `${String(captured.length + 1).padStart(2, '0')}-${name}.png`;
  await page.screenshot({path: path.join(resultDir, file), animations: 'disabled'});
  captured.push(file);
}
async function wait(page, regex) { await page.waitForURL(regex, {timeout: 12000}); }
async function has(locator, regex, label) {
  assert.match(await locator.innerText({timeout: 10000}), regex, label);
}
async function login(page, account) {
  const form = page.locator('form.auth-form');
  await form.locator('[name=username]').fill(account.username);
  await form.locator('[name=password]').fill(account.password);
  await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/accounts/login/'),
    form.locator('button[type=submit]').click(),
  ]);
}
async function switchLanguage(page) {
  if (language === 'ru') return;
  // Called only on the home page or a blank login form. The language POST
  // redirects back to the same URL; wait for the new document, not the URL.
  const [response] = await Promise.all([
    page.waitForNavigation({waitUntil: 'load'}),
    page.locator('[data-language-form] button[value=kk]').click(),
  ]);
  assert(response?.ok(), 'switching to KK must load a fresh document');
  assert.equal(await page.locator('html').getAttribute('lang'), 'kk');
}
const body = page => page.locator('body');
const chooseProject = page => page.locator('#whole-project');
const projectSave = page => page.locator('form:has(#whole-project) button[type=submit]');
async function saveToExplicitProject(page, name) {
  await chooseProject(page).waitFor();
  await chooseProject(page).selectOption({label:name});
  await projectSave(page).click();
  await wait(page,/\/accounts\/whole\/\d+\/$/);
}
function note(action) { actions.push(action); }
try {
  const [ownerContext, page] = await newContext();
  await page.goto(app+'/');
  await switchLanguage(page);
  started = performance.now();
  assert.equal(await page.locator('.direction-card').count(), 3);
  await shot(page,'home');
  const planCard = page.locator('.direction-card').filter({hasText:copy.analysis});
  // Main entry is intentionally tested via visible product navigation, not a hardcoded downstream path.
  await planCard.getByRole('link').click();
  await wait(page,/\/projects\/upload\//);
  await page.locator('#own-plan input[type=file]').waitFor();
  const sample = page.locator('#typical-plans form:has([value=two-room]) button');
  if (!(await sample.isVisible())) {
    const entry = page.getByRole('link',{name:copy.choose}).first();
    if (await entry.isVisible()) await entry.click();
    if (!(await sample.isVisible())) await page.locator('#typical-plans summary').click();
  }
  await sample.waitFor();
  await shot(page, 'choose-ready-plan', '#typical-plans');
  await sample.click();
  await wait(page,/\/projects\/\d+\/whole\//);
  await has(page.locator('.whole-facts'), /5.*72\s*м²/);
  assert.equal(await page.locator('.whole-room').count(), 5);
  await shot(page, 'floor-result');
  const formula = page.locator('[data-procurement-example]');
  if (!(await formula.isVisible())) await page.locator('#purchase summary').click();
  await formula.waitFor();
  const formulaText = (await formula.innerText()).replace(/\s+/g,' ');
  for (const word of language === 'ru' ? [/площад/i,/запас/i,/упаков|упак\./i,/цен[аыу]|₸/i,/=/i] :
    [/аудан/i,/қор/i,/қаптам|қапт\./i,/баға|₸/i,/=/i]) assert.match(formulaText,word);
  // Numerically verify the rendered chain; it must include every input, billing unit and output.
  for (const value of [/65[,.]4/, /69/, /32/, /2[,.]2/, /9\s?900/, /316\s?800/]) assert.match(formulaText,value);
  await shot(page, 'pack-math', '[data-procurement-example]');
  note('Guest saw prepared 72 m² floor estimate and checked laminate pack math before login.');
  await page.locator('[data-guided-save]').click();
  await wait(page,/\/accounts\/login\//);
  await login(page, first);
  if (await chooseProject(page).count()) await saveToExplicitProject(page, first.project);
  await wait(page,/\/accounts\/whole\/\d+\/$/);
  const savedURL=page.url();
  assert((await body(page).innerText()).includes(first.project));
  await shot(page, 'saved-to-named-project', '[data-project-journey]');
  note('After login the same estimate reached a named project; URL was recorded.');
  const demo = page.locator('[data-demo-answer]');
  await demo.click();
  await wait(page,/\/accounts\/whole-requests\/\d+\//);
  const offerURL=page.url();
  const openOffer = page.locator('[data-open-offer]');
  if (await openOffer.isVisible()) await openOffer.click();
  await has(body(page),copy.shop);
  await has(body(page),/₸/);
  await shot(page, 'synthetic-shop-reply');
  const accept = page.locator('form').filter({has:page.locator('[data-accept-offer]')}).or(page.locator('form[data-accept-offer]')).first();
  const confirm=accept.locator('input[type=checkbox][name=confirm]');
  if (await confirm.isVisible()) await confirm.check();
  await page.locator('button[data-accept-offer], [data-accept-offer] button[type=submit]').first().click();
  await wait(page,/\/repair\/\d+\/contracts\/materials\//);
  const contractURL = page.url().split(/[?#]/)[0];
  await page.locator('select[name=language]').selectOption(language);
  await page.locator('button[value=template]').click();
  await page.locator('#draft').waitFor();
  await has(page.locator('#draft'),copy.missing);
  await shot(page, 'created-contract', '#draft');
  const manual = page.locator('form:has([name=action][value=manual])');
  await page.getByText(copy.manual,{exact:true}).click();
  const section = manual.locator('textarea[name=clause_delivery]');
  if (!(await section.isVisible())) await manual.locator('details > summary').click();
  await section.fill(copy.change);
  await manual.locator('button[type=submit]').click();
  await has(page.locator('#draft'),new RegExp(copy.change.replace(/[.]/g,'\\.')));
  const revision = page.getByText(copy.revision,{exact:true});
  await revision.click();
  await page.locator('a[href*="version=2"][href*="compare=1"]').click();
  await wait(page,/compare=1/);
  await has(page.locator('.contract-comparison.is-after').filter({hasText:copy.change}).first(),new RegExp(copy.change.replace(/[.]/g,'\\.')));
  await shot(page, 'contract-version-history', '.contract-comparison.is-after');
  const docLink=page.locator('#download a[href$=".docx"]');
  const docURL = new URL(await docLink.getAttribute('href'), app).href;
  const [word]=await Promise.all([page.waitForEvent('download'),docLink.click()]);
  const docFile=path.join(resultDir,'synthetic-contract-v2.docx');
  await word.saveAs(docFile);
  const wordText=execFileSync(pkey,['-c','import sys,zipfile,xml.etree.ElementTree as E; t=E.fromstring(zipfile.ZipFile(sys.argv[1]).read("word/document.xml")); print(" ".join(p.text or "" for p in t.iter() if p.tag.endswith("}t")))',docFile],{encoding:'utf8'});
  assert(wordText.includes(copy.change)); assert.match(wordText,/₸/);
  note('Accepted prepared offer, created material template contract, reviewed before/after and validated revision 2 in Word.');
  await page.locator('form[action*="logout"] button').click();
  await page.goto(contractURL);
  await wait(page,/\/accounts\/login\//);
  await login(page,first);
  // A protected deep link must survive the login trampoline; this is deliberately not a test-side navigation workaround.
  await wait(page,/\/repair\/\d+\/contracts\/materials\//);
  assert.equal(page.url().split(/[?#]/)[0],contractURL);
  await has(page.locator('#draft'), new RegExp(copy.change.replace(/[.]/g,'\\.')));
  await page.goto(app+'/accounts/dashboard/client/');
  assert(!(await body(page).innerText()).match(copy.noEstimates),'saved estimate and empty-state rendered together');
  const reopen = page.locator(`a[href="${new URL(savedURL).pathname}"]`).first();
  await reopen.click(); assert.equal(page.url(),savedURL);
  await shot(page, 'same-estimate-after-relogin', '[data-project-journey]');
  elapsed = Math.round((performance.now()-started)/1000);
  const [peerContext, peer] = await newContext();
  await peer.goto(app+'/accounts/login/'); await switchLanguage(peer); await login(peer,second);
  await wait(peer,/\/accounts\/dashboard\/client\//);
  const only = await body(peer).innerText();
  assert(only.includes(second.project)); assert(!only.includes(first.project));
  for(const url of [savedURL, offerURL, contractURL, docURL]) {
    const response = await peerContext.request.get(url,{maxRedirects:0});
    assert([403,404].includes(response.status()),`ordinary role denial for ${new URL(url).pathname}`);
    rejected.push({path:new URL(url).pathname,status:response.status()});
  }
  note('A second isolated synthetic client saw its own project only; known first-client objects denied.');
  assert.deepEqual(errors,[]);
  await ownerContext.close(); await peerContext.close();
} finally {
  await browser.close();
  await fs.writeFile(path.join(resultDir,'checks.json'),JSON.stringify({mode:'guided-synthetic',language,width,elapsed,actions,captured,rejected,errors},null,2)+'\n');
}
