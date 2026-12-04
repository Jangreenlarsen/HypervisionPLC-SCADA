// QA-3: røgtest af hele kæden i en rigtig browser — mock-PLC → SCADA-backend → bygget frontend.
//   cd frontend && npm run build && npm run e2e
// Fem trin, der deler én browser og kører efter hinanden: login → Overview → Alarmer → Trends → log ud.
// Backend, mock-PLC og data oprettes i en midlertidig mappe (harness.mjs) og fjernes igen.
import { after, before, describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { LEVEL_TEXT, TAG_LEVEL, startEnv } from './harness.mjs';

const STEP_MS = 20000;

async function launchBrowser() {
  const channel = process.env.SCADA_E2E_CHANNEL;           // fx "msedge", hvis Playwrights egen chromium ikke er installeret
  try {
    return await chromium.launch(channel ? { channel } : {});
  } catch (e) {
    if (channel) throw e;
    return chromium.launch({ channel: 'msedge' });
  }
}

describe('SCADA røgtest', { concurrency: false }, () => {
  let env;
  let browser;
  let page;
  const pageErrors = [];

  before(async () => {
    env = await startEnv();
    browser = await launchBrowser();
    const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 }, locale: 'da-DK', timezoneId: 'Europe/Copenhagen' });
    page = await ctx.newPage();
    page.setDefaultTimeout(STEP_MS);
    page.on('pageerror', (e) => pageErrors.push(String(e).slice(0, 300)));
  });

  after(async () => {
    await browser?.close();
    await env?.stop();
  });

  const go = async (hash) => {
    await page.evaluate((h) => { location.hash = h; }, hash);
  };

  test('login: forkert adgangskode afvises, rigtig åbner appen med version i topmenuen', async () => {
    await page.goto(env.base + '/');
    await page.getByLabel('Brugernavn').fill(env.adminUser);
    await page.getByLabel('Adgangskode').fill('forkert-kode-123');
    await page.getByRole('button', { name: 'Log ind' }).click();
    await page.getByRole('alert').waitFor();                       // fejlen vises, vi er stadig på login-siden
    assert.ok(await page.getByLabel('Brugernavn').isVisible());

    await page.getByLabel('Adgangskode').fill(env.adminPass);
    await page.getByRole('button', { name: 'Log ind' }).click();
    await page.locator('.menu.user .top').waitFor();
    assert.match(await page.locator('.menu.user .top').innerText(), /admin/i);
    // installeret version yderst til højre (CLAUDE.md: "Version i UI")
    await page.getByText(/v\d+\.\d+\.\d+\s*·\s*b\d+/).first().waitFor();
  });

  test('Overview: tegningen vises, og et tag er bundet live til værdien fra mock-PLC', async () => {
    await go('overview');
    await page.locator('.canvas svg #tank').waitFor({ state: 'attached' });
    await page.waitForFunction(
      (src) => new RegExp(src).test(document.querySelector('.canvas svg #niveau_txt')?.textContent ?? ''),
      LEVEL_TEXT.source,
    );
    const live = await page.locator('.canvas svg #niveau_txt').textContent();
    assert.match(live, LEVEL_TEXT);
    assert.match(live, /%/);
  });

  test('Overview: hover-info (NY-14) vises ved siden af symbolet, aldrig over det, og skjules med Escape', async () => {
    const txt = page.locator('.canvas svg #niveau_txt');
    await txt.hover();
    const tip = page.getByRole('tooltip');
    await tip.waitFor();
    const text = await tip.innerText();
    assert.match(text, new RegExp(TAG_LEVEL));
    assert.match(text, /Kan ikke betjenes/);
    const [t, s, vp] = [await tip.boundingBox(), await txt.boundingBox(), page.viewportSize()];
    assert.ok(t.x >= 0 && t.y >= 0 && t.x + t.width <= vp.width && t.y + t.height <= vp.height, 'boksen ligger inden for vinduet');
    assert.ok(t.x >= s.x + s.width || t.x + t.width <= s.x || t.y >= s.y + s.height || t.y + t.height <= s.y, 'boksen dækker ikke symbolet');
    await page.keyboard.press('Escape');
    await tip.waitFor({ state: 'detached' });
    // hurtigknappen: fast bredde, skifter ikke størrelse ved klik
    const btn = page.locator('button.hover-toggle');
    const w1 = (await btn.boundingBox()).width;
    await btn.click();
    assert.equal((await btn.boundingBox()).width, w1);
    assert.equal(await btn.getAttribute('aria-pressed'), 'false');
    await txt.hover();
    await page.waitForTimeout(700);
    assert.equal(await page.getByRole('tooltip').count(), 0, 'slået fra: ingen boks');
    await btn.click();   // tilbage til til (valget gemmes pr. bruger i browseren)
  });

  test('Alarmer: grænsealarmen for niveauet er aktiv og vises i tabellen og i klokken', async () => {
    await go('alarms');
    const row = page.locator('.t-active tbody tr', { hasText: TAG_LEVEL }).first();
    await row.waitFor();
    assert.match(await row.innerText(), /H/);
    await page.locator('a.bell .count').filter({ hasText: /^[1-9]/ }).waitFor();
  });

  test('Trends: siden åbner, tagget kan vælges, og grafen tegnes', async () => {
    await go('trends');
    await page.getByRole('heading', { name: 'Tags' }).waitFor();
    const box = page.getByRole('checkbox', { name: /E2E niveau/ });      // listen viser tagets beskrivelse
    await box.waitFor();
    await box.check();
    await page.locator('.charts canvas, .charts .uplot').first().waitFor();
  });

  test('Rapporter (NY-6): analogt tag vælges, rapporten beregnes, og tabellen viser min/maks og alarmer', async () => {
    await go('reports');
    await page.locator('.toolbar button', { hasText: /^Drift$/ }).click();       // analoge tags (standard er Driftstid)
    const box = page.getByRole('checkbox', { name: /E2E niveau/ });
    await box.waitFor();
    await box.check();
    await page.locator('.toolbar button', { hasText: /^Beregn$/ }).click();
    const row = page.locator('table.op tbody tr.current');                         // den igangværende dag
    await row.waitFor();
    assert.match(await row.innerText(), /123,4/);                                  // min/gns./maks = niveauet fra mock-PLC'en
    assert.match(await page.locator('table.op tfoot').innerText(), /I alt/);
    const [dl] = await Promise.all([page.waitForEvent('download'), page.locator('.toolbar button', { hasText: /^CSV$/ }).click()]);
    assert.match(dl.suggestedFilename(), /^rapport-drift-day-\d{8}-\d{4}\.csv$/);
  });

  test('Fjernbetjening (NY-12): spærringen vises i topbjælken uden at flytte versionen, kan hæves på PLC-siden, og forsvinder igen', async () => {
    await go('overview');
    await page.locator('.canvas svg #tank').waitFor({ state: 'attached' });
    const ver = page.locator('header .ver');
    const right = async () => { const b = await ver.boundingBox(); return Math.round(b.x + b.width); };
    const before = await right();
    assert.equal(await page.locator('.lockchip').count(), 0, 'ingen indikator, når intet er spærret');
    await env.api.call('PUT', '/api/remote-lock/plc/plc1', { locked: true, reason: 'e2e vedligehold' });
    await page.locator('.lockchip').waitFor();
    assert.match(await page.locator('.lockchip').innerText(), /Fjern spærret|Lokal betjening/);
    assert.equal(await right(), before, 'versionen yderst til højre flytter sig ikke, når indikatoren kommer');
    // smalle topbjælker: indikatoren må heller ikke skubbe versionen ud over kanten (800 og 945 px)
    await env.api.call('PUT', '/api/remote-lock/plc/plc1', { locked: false, reason: '' });
    await page.locator('.lockchip').waitFor({ state: 'detached' });
    for (const width of [800, 945]) {
      await page.setViewportSize({ width, height: 900 });
      const free = await right();
      await env.api.call('PUT', '/api/remote-lock/plc/plc1', { locked: true, reason: 'e2e smal' });
      await page.locator('.lockchip').waitFor();
      assert.equal(await right(), free, `versionen flytter sig ved ${width} px`);
      assert.ok((await right()) <= width, `versionen ligger uden for skærmen ved ${width} px`);
      await env.api.call('PUT', '/api/remote-lock/plc/plc1', { locked: false, reason: '' });
      await page.locator('.lockchip').waitFor({ state: 'detached' });
    }
    await page.setViewportSize({ width: 1400, height: 900 });
    await env.api.call('PUT', '/api/remote-lock/plc/plc1', { locked: true, reason: 'e2e vedligehold' });
    await page.locator('.lockchip').waitFor();
    await go('plcs');
    await page.getByRole('heading', { name: /Fjernbetjening \(lokal\/fjern\)/ }).waitFor();
    await page.getByRole('button', { name: 'Ophæv spærring' }).waitFor();
    await env.api.call('PUT', '/api/remote-lock/plc/plc1', { locked: false, reason: '' });
    await page.locator('.lockchip').waitFor({ state: 'detached' });
    assert.equal(await right(), before);
  });

  test('Natvisning (NY-10): valgt i brugermenuen, gemmes pr. bruger, flytter ikke versionen og kan slås fra igen', async () => {
    await go('overview');
    await page.locator('.canvas svg #tank').waitFor({ state: 'attached' });
    const ver = page.locator('header .ver');
    const right = async () => { const b = await ver.boundingBox(); return Math.round(b.x + b.width); };
    const before = await right();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme ?? 'day'), 'day');
    await page.locator('.menu.user .top').click();
    await page.getByLabel('Visning (dag, nat eller automatisk)').selectOption('night');
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'night');
    assert.equal(await page.evaluate(() => localStorage.getItem('scada.theme.admin')), 'night');
    const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    assert.notEqual(bg, 'rgb(217, 217, 217)', 'baggrunden er stadig dagens grå');
    assert.equal(await right(), before, 'versionen yderst til højre flytter sig ved temaskift');
    await page.reload();
    await page.locator('.canvas svg #tank').waitFor({ state: 'attached' });
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'night', 'valget huskes efter genindlæsning');
    // tegningens SVG er ikke filtreret (kun laget omkring den dæmpes)
    assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.canvas svg')).filter), 'none');
    await page.locator('.menu.user .top').click();
    await page.getByLabel('Visning (dag, nat eller automatisk)').selectOption('day');
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme ?? 'day'), 'day');
    await page.keyboard.press('Escape');
  });

  test('log ud: sessionen afsluttes og login-siden vises igen', async () => {
    await page.locator('.menu.user .top').click();
    await page.getByRole('menuitem', { name: /Log ud/ }).click();
    await page.getByLabel('Brugernavn').waitFor();
    const me = await page.evaluate(async () => (await fetch('/api/auth/me')).status);
    assert.equal(me, 401);
    assert.deepEqual(pageErrors, [], `uventede sidefejl: ${pageErrors.join(' | ')}`);
  });
});
