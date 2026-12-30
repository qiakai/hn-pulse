// Browser acceptance & performance script via Chrome DevTools Protocol (no external dependencies, Node 22+/24 native WebSocket).
// Usage: node scripts/cdp_verify.mjs --base https://qiakai.github.io/hn-pulse/ --story 51097445 --out /tmp/cdp_report.json

import { spawn } from 'node:child_process';
import { writeFileSync } from 'node:fs';

function argVal(name, def) {
  const i = process.argv.indexOf(name);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : def;
}

const BASE = argVal('--base', 'https://qiakai.github.io/hn-pulse/');
const STORY_ID = Number(argVal('--story', '51097445'));
const OUT = argVal('--out', '/tmp/cdp_report.json');
const PORT = Number(argVal('--port', '9223'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const chrome = spawn('google-chrome', [
  '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
  `--remote-debugging-port=${PORT}`, '--user-data-dir=/tmp/hn-cdp-profile-' + Date.now(),
  '--window-size=1440,1600', BASE,
], { stdio: ['ignore', 'pipe', 'pipe'] });

let ws = null;
let msgId = 0;
const pending = new Map();
const netEvents = { requests: [], finished: new Map(), responses: new Map() };
let collecting = false;

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++msgId;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) {
    throw new Error('Runtime.evaluate exception: ' + JSON.stringify(r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  }
  return r.result?.value;
}

async function waitFor(desc, expr, timeoutMs = 30000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    try {
      if (await evaluate(expr)) return Date.now() - t0;
    } catch {
      // navigation in progress
    }
    await sleep(150);
  }
  throw new Error(`Timeout waiting for ${desc} after ${timeoutMs}ms`);
}

function resetNet() {
  netEvents.requests = [];
  netEvents.finished = new Map();
  netEvents.responses = new Map();
}

function summarizeNet(historyBaseUrlPart) {
  const urls = netEvents.requests.map((r) => r.url);
  const histUrls = urls.filter((u) => u.includes(historyBaseUrlPart));
  let totalBytes = 0;
  let histBytes = 0;
  for (const [url, bytes] of netEvents.finished.entries()) {
    totalBytes += bytes;
    if (url.includes(historyBaseUrlPart)) histBytes += bytes;
  }
  const dupCounts = {};
  for (const u of urls) {
    if (u.endsWith('.json') || u.includes('.json?')) dupCounts[u] = (dupCounts[u] || 0) + 1;
  }
  const duplicatedJsonUrls = Object.entries(dupCounts).filter(([, n]) => n > 1).map(([u, n]) => ({ url: u, count: n }));
  return {
    total_requests: urls.length,
    total_bytes_encoded: totalBytes,
    history_repo_requests_count: histUrls.length,
    history_repo_bytes_encoded: histBytes,
    history_repo_urls: histUrls,
    duplicated_json_urls: duplicatedJsonUrls,
  };
}

async function main() {
  let targets = null;
  for (let i = 0; i < 40; i++) {
    try {
      targets = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      if (targets?.length) break;
    } catch {}
    await sleep(250);
  }
  const originHost = new URL(BASE).origin;
  const page = targets.find((t) => t.type === 'page' && t.url.startsWith(originHost)) || targets.find((t) => t.type === 'page');
  ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(msg.error.message));
      else resolve(msg.result);
    } else if (msg.method === 'Network.requestWillBeSent') {
      if (collecting) netEvents.requests.push({ url: msg.params.request.url, t: Date.now() });
    } else if (msg.method === 'Network.responseReceived') {
      if (collecting) netEvents.responses.set(msg.params.response.url, { status: msg.params.response.status, cache: msg.params.response.fromDiskCache || msg.params.response.fromServiceWorker, mime: msg.params.response.mimeType });
    } else if (msg.method === 'Network.loadingFinished') {
      // counted in the second listener by request URL
    }
  };

  // Track requestId->url mapping explicitly for accurate byte totals
  const idToUrl = new Map();
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.method === 'Network.requestWillBeSent' && collecting) idToUrl.set(msg.params.requestId, msg.params.request.url);
    if (msg.method === 'Network.loadingFinished' && collecting) {
      const u = idToUrl.get(msg.params.requestId);
      if (u) netEvents.finished.set(u, (netEvents.finished.get(u) || 0) + (msg.params.encodedDataLength || 0));
    }
  });

  await send('Page.enable');
  await send('Network.enable');
  await send('Runtime.enable');

  const report = { base: BASE, story_id: STORY_ID, tested_at: new Date().toISOString() };

  // 1. Cold homepage load
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  resetNet();
  collecting = true;
  const tHome0 = Date.now();
  await send('Page.navigate', { url: BASE + '?cold=' + tHome0 + '#/' });
  const homeKpiMs = await waitFor('homepage 5 KPIs', `document.querySelectorAll('.kpi-grid .kpi').length >= 5 && document.querySelectorAll('canvas').length >= 4`);
  const homeChartsMs = await waitFor('homepage 4 canvases', `document.querySelectorAll('canvas').length >= 4`);
  await sleep(800);
  collecting = false;

  const histCfgResp = await (await fetch(BASE.replace(/\/+$/, '') + '/data/history-config.json')).json();
  const histPart = 'hn-pulse-data';

  report.homepage_cold = {
    time_to_kpis_ms: homeKpiMs,
    time_to_4_charts_ms: homeChartsMs,
    wall_total_ms: Date.now() - tHome0,
    kpi_values: await evaluate(`Array.from(document.querySelectorAll('.kpi-value')).map(e => e.textContent)`),
    ...summarizeNet(histPart),
  };

  // 2. Detail page lazy loading (SPA navigation from homepage hash)
  resetNet();
  collecting = true;
  const tDet0 = Date.now();
  await send('Page.navigate', { url: BASE + `#/story/${STORY_ID}` });
  await waitFor('detail current title & KPI', `!!document.querySelector('#story-header-slot .article-title a') && document.querySelectorAll('#story-kpi-slot .kpi').length >= 5`);
  const detailSummaryMs = Date.now() - tDet0;
  await waitFor('detail history curves', `!!document.querySelector('#history-curves-body canvas') || !!document.querySelector('#history-curves-body .warn')`);
  const detailHistoryMs = Date.now() - tDet0;
  await waitFor('detail comments resolved', `document.querySelectorAll('#comment-body-slot .comment-item').length > 0 || !!document.querySelector('#comment-body-slot .warn') || !!document.getElementById('comment-sort') || document.getElementById('comment-sub')?.textContent.includes('保留期')`, 40000);
  const detailCommentsMs = Date.now() - tDet0;
  await sleep(1000);
  collecting = false;

  const detailDomFlags = await evaluate(`({
    canvases: document.querySelectorAll('#history-curves-body canvas').length,
    commentItems: document.querySelectorAll('#comment-body-slot .comment-item').length,
    curveSub: document.getElementById('history-curves-sub')?.textContent,
    commentSub: document.getElementById('comment-sub')?.textContent,
    hasErrorBox: !!document.querySelector('#view .error-box'),
    commentHeaderMeta: document.querySelector('#story-header-slot')?.textContent.slice(0, 120)
  })`);

  report.detail_lazy_load = {
    time_to_current_summary_ms: detailSummaryMs,
    time_to_history_curves_ms: detailHistoryMs,
    time_to_comments_resolved_ms: detailCommentsMs,
    total_from_nav_ms: detailCommentsMs,
    dom_flags: detailDomFlags,
    ...summarizeNet(histPart),
  };

  // 3. Repeat visit to same article in same SPA session -> should hit provider memory cache (0 history repo requests)
  resetNet();
  collecting = true;
  await send('Page.navigate', { url: BASE + '#/' });
  await waitFor('back to home', `document.querySelectorAll('.kpi-grid .kpi').length >= 5`);
  resetNet();
  await send('Page.navigate', { url: BASE + `#/story/${STORY_ID}` });
  await waitFor('second visit history cached', `!!document.querySelector('#history-curves-body canvas')`, 20000);
  await sleep(600);
  collecting = false;
  report.detail_second_visit_same_session = summarizeNet(histPart);

  // 4. Fault isolation: block ALL history data repo URLs and verify homepage still works
  await send('Network.setBlockedURLs', { urls: ['*hn-pulse-data*'] });
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  resetNet();
  collecting = true;
  await send('Page.navigate', { url: BASE + '?fault_home=' + Date.now() + '#/' });
  await waitFor('homepage KPIs while history repo blocked', `document.querySelectorAll('.kpi-grid .kpi').length >= 5 && document.querySelectorAll('canvas').length >= 4`, 30000);
  await sleep(500);
  collecting = false;
  report.fault_isolation_homepage_while_data_repo_blocked = {
    ok: true,
    kpi_values: await evaluate(`Array.from(document.querySelectorAll('.kpi-value')).map(e => e.textContent)`),
    has_error_box: await evaluate(`!!document.querySelector('#view .error-box')`),
  };

  // Detail page while history repo blocked: current main repo data shows, history area warns cleanly
  resetNet();
  collecting = true;
  await send('Page.navigate', { url: BASE + '?fault_detail=' + Date.now() + `#/story/${STORY_ID}` });
  await waitFor('detail main summary while history blocked', `!!document.querySelector('#story-header-slot .article-title a') && document.querySelectorAll('#story-kpi-slot .kpi').length >= 5`, 30000);
  await waitFor('history warning shown when blocked', `!!document.querySelector('#history-curves-body .warn')`, 20000);
  await sleep(1500);
  collecting = false;
  report.fault_isolation_detail_while_data_repo_blocked = await evaluate(`({
    current_points_kpi: document.querySelector('#story-kpi-slot .kpi-value')?.textContent,
    history_warn_text: document.querySelector('#history-curves-body .warn')?.textContent?.slice(0, 160),
    comment_area_text: document.getElementById('comment-body-slot')?.textContent?.slice(0, 120),
    page_crash: !!document.querySelector('#view .error-box')
  })`);
  await send('Network.setBlockedURLs', { urls: [] });
  await send('Network.setCacheDisabled', { cacheDisabled: false });

  // 4.5 History browsing page (#/history) interactive provider queries
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1600, screenWidth: 1440, screenHeight: 1600, deviceScaleFactor: 1, mobile: false });
  resetNet();
  collecting = true;
  const tHistPage0 = Date.now();
  await send('Page.navigate', { url: BASE + '#/history' });
  await waitFor('history page available range loaded', `document.getElementById('range-body')?.textContent.includes('快照历史覆盖')`, 20000);
  const rangeMs = Date.now() - tHistPage0;
  await evaluate(`document.getElementById('ds-load').click(); document.getElementById('rk-load').click(); true`);
  await waitFor('daily stats query rendered chart or note', `!!document.querySelector('#ds-body canvas') || !!document.querySelector('#ds-body .warn')`, 20000);
  await waitFor('ranking query rendered rows or note', `!!document.querySelector('#rk-body table') || !!document.querySelector('#rk-body .warn')`, 20000);
  const queriesMs = Date.now() - tHistPage0 - rangeMs;
  await sleep(500);
  collecting = false;
  report.history_browser_page = {
    time_to_available_range_ms: rangeMs,
    time_for_daily_and_ranking_queries_ms: queriesMs,
    daily_result_has_chart: await evaluate(`!!document.querySelector('#ds-body canvas')`),
    ranking_rows: await evaluate(`document.querySelectorAll('#rk-body table tbody tr').length`),
    ...summarizeNet(histPart),
  };

  // 5. Mobile viewport check on homepage
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, screenWidth: 390, screenHeight: 844, deviceScaleFactor: 1, mobile: true });
  await send('Page.navigate', { url: BASE + '#/' });
  await waitFor('mobile home KPIs', `document.querySelectorAll('.kpi-grid .kpi').length >= 5`, 20000);
  await sleep(800);
  report.mobile_390px = await evaluate(`({
    viewport_width: window.innerWidth,
    document_scroll_width: document.documentElement.scrollWidth,
    body_scroll_width: document.body.scrollWidth,
    kpi_grid_columns: getComputedStyle(document.querySelector('.kpi-grid')).gridTemplateColumns
  })`);

  writeFileSync(OUT, JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
}

main().catch((e) => { console.error('CDP script error:', e); process.exitCode = 1; }).finally(async () => {
  try { if (ws) ws.close(); } catch {}
  try { chrome.kill('SIGKILL'); } catch {}
  await sleep(300);
  process.exit(process.exitCode || 0);
});
