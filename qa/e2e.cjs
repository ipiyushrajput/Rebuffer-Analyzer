// StreamLens end-to-end QA against the real stack: nginx (the shipped template) -> backend
// (RBA_ENV=dev, MySQL 8 with a 256 KB sort buffer) -> SMS / OSB / channel stubs.
const { chromium, request } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = 'http://127.0.0.1:18080/streamlens';
const OUT_DIR = path.join(__dirname, 'out');
const STUBS = JSON.parse(fs.readFileSync(path.join(OUT_DIR, 'stubs.json'), 'utf8'));
const OUT = path.join(OUT_DIR, 'results.json');
const SHOTS = path.join(OUT_DIR, 'shots');
fs.mkdirSync(SHOTS, { recursive: true });
const results = [];
const record = (area, check, pass, evidence, severity = 'major') =>
  results.push({ area, check, pass, evidence: String(evidence).slice(0, 400), severity });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const smsCalls = async () => (await (await fetch('http://127.0.0.1:18098/')).json()).sms_calls;

async function step(area, check, fn, severity) {
  try {
    const [pass, evidence] = await fn();
    record(area, check, pass, evidence, severity);
  } catch (err) {
    record(area, check, false, `threw: ${err && err.stack ? err.stack.split('\n')[0] : err}`, severity);
  }
}

async function waitFor(fn, timeoutMs, everyMs = 1000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = await fn();
    if (value) return value;
    await sleep(everyMs);
  }
  return null;
}

(async () => {
  const anon = await request.newContext({ maxRedirects: 0 });
  const api = await request.newContext({
    maxRedirects: 0,
    extraHTTPHeaders: { Cookie: 'cnamet=qa-good-api' },
  });
  const j = async (res) => { try { return await res.json(); } catch { return null; } };

  // -- 1. the edge: nginx, the prefix and the login ---------------------------------------------
  await step('Edge', '/streamlens/healthz is open and answered by nginx', async () => {
    const r = await anon.get(`${BASE}/healthz`);
    return [r.status() === 200, `HTTP ${r.status()}`];
  });
  await step('Edge', '/streamlens without the slash redirects to /streamlens/', async () => {
    const r = await anon.get(BASE);
    return [r.status() === 301 && r.headers()['location'] === '/streamlens/', `HTTP ${r.status()} -> ${r.headers()['location']}`];
  });
  await step('Login', 'a page without an SMS login goes to the SMS sign-in page', async () => {
    const r = await anon.get(`${BASE}/`);
    return [r.status() === 302 && r.headers()['location'] === 'http://127.0.0.1:18099/', `HTTP ${r.status()} -> ${r.headers()['location']}`];
  });
  await step('Login', 'a refused token also goes to the sign-in page', async () => {
    const r = await anon.get(`${BASE}/`, { headers: { Cookie: 'cnamet=qa-bad' } });
    return [r.status() === 302, `HTTP ${r.status()}`];
  });
  await step('Login', 'an API call without a login answers 401 naming the sign-in page', async () => {
    const r = await anon.get(`${BASE}/api/settings`);
    const body = await j(r);
    return [r.status() === 401 && body && body.login_url === 'http://127.0.0.1:18099/', `HTTP ${r.status()} ${JSON.stringify(body)}`];
  });
  await step('Login', 'a valid login reaches the page and the API', async () => {
    const page = await api.get(`${BASE}/`);
    const health = await api.get(`${BASE}/api/health`);
    return [page.status() === 200 && health.status() === 200, `page ${page.status()}, api ${health.status()}`];
  });
  await step('Login', '/streamlens/health is behind the login (a load-balancer probe must use healthz)', async () => {
    const r = await anon.get(`${BASE}/health`);
    return [r.status() === 401, `HTTP ${r.status()}`];
  }, 'minor');
  await step('Security', 'a state-changing call from another site is refused (CSRF)', async () => {
    const r = await api.put(`${BASE}/api/settings`, { headers: { Origin: 'https://evil.example.test' }, data: { preferences: {} } });
    return [r.status() === 403, `HTTP ${r.status()}`];
  });
  await step('Load', 'SMS is asked once per token, however many requests it signs', async () => {
    const before = await smsCalls();
    for (let i = 0; i < 25; i++) await api.get(`${BASE}/api/health`);
    const after = await smsCalls();
    return [after - before === 0, `${after - before} SMS call(s) for 25 requests on an already-checked token`];
  });

  // -- 2. backend health on MySQL ------------------------------------------------------------------
  await step('Database', '/api/health states the MySQL size by table', async () => {
    const body = await j(await api.get(`${BASE}/api/health`));
    const size = body.database_size || {};
    return [size.available === true && size.total_bytes > 0, JSON.stringify(size).slice(0, 200)];
  });
  await step('Database', 'no schema drift between the migrations and the models', async () => {
    const body = await j(await api.get(`${BASE}/api/health`));
    return [!body.degraded.includes('schema'), `degraded: ${JSON.stringify(body.degraded)}`];
  });

  // -- 3. All channels (OSB) ------------------------------------------------------------------------
  await step('All channels', 'OSB lists every channel of a country', async () => {
    const body = await j(await api.get(`${BASE}/api/catalogue/channels?country=US&env=PRD&page=1&refresh=true`));
    return [body.total === 233 && body.reports_drm === true, `total ${body.total}, pages ${body.total_pages}`];
  });
  await step('All channels', 'a search finds a channel on the last page from page 1', async () => {
    const body = await j(await api.get(`${BASE}/api/catalogue/channels?country=US&env=PRD&page=1&q=QA9000229`));
    return [body.total === 1 && body.channels[0].service_id === 'QA9000229', `total ${body.total}`];
  });
  await step('All channels', 'the DRM filter returns only protected channels', async () => {
    const body = await j(await api.get(`${BASE}/api/catalogue/channels?country=US&env=PRD&page=1&drm=yes`));
    return [body.total === 1 && body.channels[0].drm === true && body.channels[0].drm_system === 'widevine', JSON.stringify(body.channels.map((c) => [c.service_id, c.drm]))];
  });
  await step('All channels', 'the playback URL has |COMPONENT=HLS removed', async () => {
    const body = await j(await api.get(`${BASE}/api/catalogue/channels?country=US&env=PRD&page=1&q=QA0000001`));
    return [!body.channels[0].playback_url.includes('COMPONENT'), body.channels[0].playback_url];
  });

  // -- 4. a realtime run end to end ------------------------------------------------------------------
  let realtimeId = null;
  await step('Realtime', 'a session starts on a clean channel and samples segments', async () => {
    const r = await api.post(`${BASE}/api/realtime/sessions`, { data: { playback_url: STUBS.clean, channel_name: 'QA Clean Channel' } });
    const body = await j(r);
    realtimeId = body && body.id;
    const running = await waitFor(async () => {
      const s = await j(await api.get(`${BASE}/api/realtime/sessions/${realtimeId}`));
      return s && s.status === 'RUNNING' ? s : null;
    }, 45000);
    const sampled = await waitFor(async () => {
      const n = Number(require('child_process').execSync(
        `docker exec qa-mysql mysql -P13306 -h127.0.0.1 -uqa -pqa-pass rba -N -e "SELECT COUNT(*) FROM samples_segment WHERE job_id='${realtimeId}'" 2>/dev/null`,
      ).toString().trim());
      return n > 0 ? n : null;
    }, 45000, 2000);
    return [Boolean(running) && Boolean(sampled), `HTTP ${r.status()}, status ${running ? running.status : 'not running'}, ${sampled || 0} segment samples in MySQL`];
  }, 'critical');
  await step('Realtime', 'stopping files the run under Analysed channels', async () => {
    await sleep(8000);
    const r = await api.delete(`${BASE}/api/realtime/sessions/${realtimeId}`);
    const listed = await waitFor(async () => {
      const list = await j(await api.get(`${BASE}/api/channels`));
      return list && (list.channels || list.items || []).some((c) => (c.id || c.job_id) === realtimeId);
    }, 20000);
    return [r.status() < 300 && Boolean(listed), `stop HTTP ${r.status()}, listed ${Boolean(listed)}`];
  }, 'critical');
  let reportId = null;
  await step('Reports', 'an HTML report renders and downloads', async () => {
    const r = await api.post(`${BASE}/api/realtime/sessions/${realtimeId}/report?format=html`);
    const body = await j(r);
    reportId = body && body.id;
    const dl = await api.get(`${BASE}/api/reports/${reportId}/download`);
    const text = (await dl.body()).slice(0, 15).toString();
    return [r.status() < 300 && dl.status() === 200 && text.toLowerCase().startsWith('<!doctype'), `render HTTP ${r.status()}, download HTTP ${dl.status()}, ${body && body.size_bytes} bytes`];
  }, 'critical');
  await step('Reports', 'outside local, report bytes go to storage and not into MySQL', async () => {
    const out = require('child_process').execSync(
      `docker exec qa-mysql mysql -P13306 -h127.0.0.1 -uqa -pqa-pass rba -N -e "SELECT content IS NULL, storage_key IS NOT NULL FROM reports WHERE id=${Number(reportId)}" 2>/dev/null`,
    ).toString().trim();
    return [out === '1\t1', `content IS NULL, storage_key set -> ${JSON.stringify(out)}`];
  });
  await step('Network log', 'the network log downloads (check, then file)', async () => {
    await sleep(3000);
    const check = await api.get(`${BASE}/api/jobs/${realtimeId}/network-log.zip?check=true`);
    const file = await api.get(`${BASE}/api/jobs/${realtimeId}/network-log.zip`);
    const head = (await file.body()).slice(0, 2).toString();
    return [check.status() === 200 && file.status() === 200 && head === 'PK', `check ${check.status()} ${await check.text()}, file ${file.status()} ${head}`];
  }, 'critical');

  // -- 5. an aging run on a broken channel names the defect -------------------------------------------
  let agingId = null;
  await step('Aging', 'a 1-minute aging run on a channel with a missing segment reports it', async () => {
    const r = await api.post(`${BASE}/api/aging/jobs`, { data: { playback_url: STUBS.broken, channel_name: 'QA Broken Channel', duration_minutes: 1 } });
    agingId = (await j(r)).id;
    const done = await waitFor(async () => {
      const list = await j(await api.get(`${BASE}/api/aging/jobs`));
      const job = (list.jobs || []).find((x) => x.id === agingId);
      return job && ['COMPLETED', 'FAILED', 'CANCELLED'].includes(job.status) ? job : null;
    }, 150000, 3000);
    const result = await j(await api.get(`${BASE}/api/aging/jobs/${agingId}/result`));
    const findings = (result && result.findings) || [];
    const http = findings.filter((f) => /404|HTTP/.test(`${f.title} ${f.detail}`));
    return [done && done.status === 'COMPLETED' && http.length > 0, `status ${done && done.status}; ${findings.length} findings; 404-related: ${http.map((f) => f.rule_id).join(',')}`];
  }, 'critical');

  // -- 6. delete -----------------------------------------------------------------------------------------
  await step('Delete', 'deleting an analysed channel answers fast and removes it', async () => {
    const t0 = Date.now();
    const r = await api.delete(`${BASE}/api/channels/${realtimeId}`);
    const ms = Date.now() - t0;
    const list = await j(await api.get(`${BASE}/api/channels`));
    const still = (list.channels || list.items || []).some((c) => (c.id || c.job_id) === realtimeId);
    return [r.status() < 300 && !still && ms < 10000, `HTTP ${r.status()} in ${ms} ms, still listed: ${still}`];
  }, 'critical');
  await step('Delete', 'deleting an aging job removes it and its rows', async () => {
    const r = await api.delete(`${BASE}/api/aging/jobs/${agingId}?purge=true`);
    const out = require('child_process').execSync(
      `docker exec qa-mysql mysql -P13306 -h127.0.0.1 -uqa -pqa-pass rba -N -e "SELECT (SELECT COUNT(*) FROM jobs WHERE id='${agingId}') + (SELECT COUNT(*) FROM manifest_polls WHERE job_id='${agingId}') + (SELECT COUNT(*) FROM samples_segment WHERE job_id='${agingId}')" 2>/dev/null`,
    ).toString().trim();
    return [r.status() < 300 && out === '0', `HTTP ${r.status()}, rows left ${out}`];
  });

  // -- 7. bulk ----------------------------------------------------------------------------------------------
  await step('Bulk', 'a bulk snapshot of two channels finishes', async () => {
    const csv = `channel_name,playback_url\nQA Clean,${STUBS.clean}\nQA Broken,${STUBS.broken}\n`;
    const r = await api.post(`${BASE}/api/bulk/jobs`, {
      multipart: { file: { name: 'qa.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) }, mode: 'snapshot', concurrency: '2' },
    });
    const id = (await j(r)).id;
    const done = await waitFor(async () => {
      const b = await j(await api.get(`${BASE}/api/bulk/jobs/${id}`));
      return b && ['COMPLETED', 'FAILED', 'CANCELLED'].includes(b.status) ? b : null;
    }, 240000, 3000);
    return [r.status() === 201 && done && done.status === 'COMPLETED', `HTTP ${r.status()}, status ${done && done.status}`];
  });

  // -- 8. settings and retention --------------------------------------------------------------------------
  await step('Settings', 'the retention preference saves and is reported', async () => {
    const r = await api.put(`${BASE}/api/settings`, { headers: { Origin: 'http://127.0.0.1:18080' }, data: { preferences: { sample_retention_days: 30 } } });
    const db = await j(await api.get(`${BASE}/api/settings/db-status`));
    return [r.status() === 200 && db.retention_days === 30, `HTTP ${r.status()}, retention_days ${db.retention_days}`];
  });

  // -- 9. the browser: every tab, console, form audit, idle requests -----------------------------------------
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.addCookies([{ name: 'cnamet', value: 'qa-good-browser', domain: '127.0.0.1', path: '/' }]);
  const page = await context.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  const apiCalls = [];
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('pageerror', (e) => pageErrors.push(String(e)));
  page.on('request', (rq) => { if (rq.url().includes('/streamlens/api/')) apiCalls.push({ t: Date.now(), url: rq.url() }); });

  await step('UI', 'the app loads under /streamlens/ with a login', async () => {
    const r = await page.goto(`${BASE}/`, { waitUntil: 'networkidle' });
    await page.screenshot({ path: path.join(SHOTS, '01-realtime.png') });
    return [r.status() === 200 && (await page.title()).length > 0, `HTTP ${r.status()}, title "${await page.title()}"`];
  }, 'critical');
  const tabs = ['All channels', 'CASCADA Data', 'Automated Batch', 'Analysed channels', 'Aging', 'Bulk analysis', 'Reports', 'Settings', 'Realtime'];
  for (const [index, name] of tabs.entries()) {
    await step('UI', `the ${name} tab renders without an error`, async () => {
      const before = pageErrors.length;
      await page.getByRole('button', { name, exact: true }).first().click();
      await page.waitForTimeout(1200);
      await page.screenshot({ path: path.join(SHOTS, `${String(index + 2).padStart(2, '0')}-${name.toLowerCase().replace(/\s+/g, '-')}.png`) });
      return [pageErrors.length === before, pageErrors.slice(before).join(' | ') || 'no page error'];
    });
  }
  await step('UI', 'All channels: search, DRM column and filter work in the page', async () => {
    await page.getByRole('button', { name: 'All channels', exact: true }).first().click();
    await page.getByRole('button', { name: /^Search$/ }).click();
    await page.waitForSelector('table:visible tbody tr', { timeout: 15000 });
    await page.fill('input[name="catalogue-filter"], #catalogue-filter', 'QA0000003');
    await page.getByRole('button', { name: 'Find' }).click();
    await page.waitForTimeout(1500);
    const rows = await page.locator('table:visible tbody tr').evaluateAll((trs) => trs.map((tr) => tr.innerText.replace(/\s+/g, ' ')));
    await page.screenshot({ path: path.join(SHOTS, '20-all-channels-search.png') });
    return [rows.length === 1 && /QA0000003/.test(rows[0]) && /yes/i.test(rows[0]), rows.join(' || ')];
  });
  await step('UI', 'no console error across every tab', async () => [consoleErrors.length === 0, consoleErrors.slice(0, 5).join(' | ') || 'none'], 'minor');
  await step('UI', 'form fields: no duplicate id, every control has an id or name, every label points at a control', async () => {
    for (const label of ['Origin, CDN and SSAI', 'Options', 'More', 'Advanced']) {
      for (const b of await page.$$(`button:has-text("${label}")`)) { try { await b.click({ timeout: 300 }); } catch {} }
    }
    const audit = await page.evaluate(() => {
      const controls = [...document.querySelectorAll('input, select, textarea')];
      const ids = {};
      document.querySelectorAll('[id]').forEach((e) => { ids[e.id] = (ids[e.id] || 0) + 1; });
      return {
        controls: controls.length,
        duplicates: Object.entries(ids).filter(([, n]) => n > 1).map(([id]) => id),
        unnamed: controls.filter((e) => !e.id && !e.name).map((e) => `${e.tagName}[${e.type}] "${e.placeholder || e.getAttribute('aria-label') || (e.closest('label, div') || {}).textContent || ''}"`.slice(0, 120)),
        orphans: [...document.querySelectorAll('label[for]')].filter((l) => !document.getElementById(l.htmlFor)).length,
      };
    });
    return [audit.duplicates.length === 0 && audit.unnamed.length === 0 && audit.orphans === 0, JSON.stringify(audit)];
  }, 'minor');
  await step('Load', 'an idle page makes no API request for 60 s (health is hourly)', async () => {
    await page.getByRole('button', { name: 'Realtime', exact: true }).first().click();
    await page.waitForTimeout(2000);
    const from = Date.now();
    await page.waitForTimeout(60000);
    const calls = apiCalls.filter((c) => c.t >= from);
    return [calls.length === 0, `${calls.length} call(s): ${[...new Set(calls.map((c) => new URL(c.url).pathname))].join(', ')}`];
  });
  await step('Load', 'the page asked for /api/health once on load', async () => {
    const health = apiCalls.filter((c) => new URL(c.url).pathname.endsWith('/api/health'));
    return [health.length === 1, `${health.length} health call(s)`];
  }, 'minor');

  await browser.close();
  record('Load', 'SMS calls for the whole QA run', true, `${await smsCalls()} call(s) to isAuthenticated in total`, 'info');
  fs.writeFileSync(OUT, JSON.stringify(results, null, 1));
  const failed = results.filter((r) => !r.pass);
  console.log(`${results.length - failed.length}/${results.length} passed`);
  for (const f of failed) console.log(`FAIL [${f.area}] ${f.check}: ${f.evidence}`);
})();
