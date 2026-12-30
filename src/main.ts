import './style.css';
import { loadDashboard } from './api';
import { disposeAllCharts } from './charts';
import { esc, fmtDateTime } from './format';
import { headerStatusHtml } from './ui';
import { renderDashboardView } from './view_dashboard';
import { renderStoryView } from './view_story';
import { renderCategoriesIndexView, renderCategoryDetailView } from './view_category';
import { renderHistoryView } from './view_history';

const REPO_URL = 'https://github.com/qiakai/hn-pulse';

function renderAboutView(root: HTMLElement, dashMetaHtml: string): void {
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1>指标口径、数据来源与自动化说明</h1>
        <p>HN Pulse 坚持全部使用真实数据、确定性统计和公开规则，不使用 AI API，不制造无法解释的综合热度分数。</p>
      </div>
    </div>

    <section class="card">
      <h2 class="card-title">1. 数据来源与字段</h2>
      <table class="kv-table" style="margin-top:10px">
        <tr><th>实时文章与快照</th><td>Hacker News 官方 Firebase API（<code>https://hacker-news.firebaseio.com/v0/</code>）：<code>topstories</code>、<code>newstories</code>、<code>beststories</code>、<code>askstories</code>、<code>showstories</code> 与 <code>item/{id}.json</code>。字段：id, title, url, by, time, score, descendants, kids, type, deleted, dead，自帖另取 text 做分类匹配。</td></tr>
        <tr><th>Points 与 Comments</th><td><code>score</code> 为 Points；<code>descendants</code> 为整棵评论树总条数（不等于一级评论数，也不等于独立评论人数）；一级评论数取 <code>len(kids)</code>。</td></tr>
        <tr><th>评论抓取边界</th><td>按 BFS 递归抓取重点讨论文章的评论：默认单篇最多 100 条、最大深度 4 层、单篇时间预算 45 秒；保留评论 ID、作者、纯文本内容、发布时间、父评论 ID、子评论 ID、是否删除、是否隐藏/失效（dead）、深度。超出上限如实标记截断。HN 官方不公开评论 score，故不显示评论赞数。</td></tr>
        <tr><th>Algolia HN Search</th><td>仅按需用于文章详情页的“历史相关搜索”补充；其 Points/Comments 为索引时点数值。官方限流为单 IP 10,000 次/小时。实时分数与增长一律使用 Firebase。</td></tr>
        <tr><th>历史快照</th><td>每个快照点存储 <code>[collected_at, score, descendants, kids_count]</code>，存于独立数据仓库 <a href="https://github.com/qiakai/hn-pulse-data" target="_blank" rel="noopener">hn-pulse-data</a> 的 <code>snapshots/YYYY/MM/DD.json</code>。同一秒幂等覆盖同一槽位，距上一条快照不足最小间隔不重复追加；快照保留 180 天，主仓库只保留最近 7 天临时副本。</td></tr>
        <tr><th>双仓生命周期</th><td>文章基础信息、每日统计与文章索引在数据仓库长期保留（按年/月分片，索引在 <code>manifest/</code> 按月拆分）；评论原文在数据仓库按评论 ID 全局去重、只存新增，保留 30 天后清理原文但永久保留覆盖率与数量统计；每日排行榜在数据仓库保留 180 天；每小时排行榜在主仓库保留 7 天。前端通过 HistoryDataProvider 按需读取数据仓库，首页只加载主仓库轻量最新数据。</td></tr>
      </table>
    </section>

    <section class="card">
      <h2 class="card-title">2. 基础指标计算口径</h2>
      <table class="kv-table" style="margin-top:10px">
        <tr><th>Points / Comments</th><td>最新一次成功抓取的 <code>score</code> / <code>descendants</code>。</td></tr>
        <tr><th>发布时长 age_hours</th><td><code>(最新快照时间 − HN item.time) / 3600</code>。</td></tr>
        <tr><th>每小时新增 Points / Comments</th><td>优先取最近 6h 窗口速率 <code>(当前值 − 基准值) / 实际小时跨度</code>；6h 不可得但自首次追踪跨度 ≥ 1h 时回退为“自首次追踪以来均值”，并在页面标注口径。跨度 &lt; 1h 显示数据不足。</td></tr>
        <tr><th>一级评论数量</th><td><code>len(item.kids)</code>（官方一级子评论 ID 数，可能包含已删除占位 ID）。</td></tr>
        <tr><th>Comments / Points</th><td><code>comments / max(points, 1)</code>。只描述讨论参与强度，不直接等同于争议。</td></tr>
        <tr><th>最近 1h / 6h / 24h 增长量</th><td>取快照序列中满足 <code>t ≤ t_now − W</code> 且 <code>(t_now − W) − t ≤ tolerance</code> 的最新快照作为基准，增长 = 最新值 − 基准值（保留负数）。容差：1h 为 0.5h，6h 为 2h，24h 为 3h。找不到合格基准时返回 <code>null</code>（显示“—”），绝不插值或用总增长冒充。</td></tr>
      </table>
    </section>

    <section class="card">
      <h2 class="card-title">3. 六类榜单规则</h2>
      <table class="kv-table" style="margin-top:10px">
        <tr><th>综合热度榜</th><td>默认按 HN 官方 <code>topstories</code> 当前顺序排列（未在当前 Top 列表中的活跃文章排在后面按 Points 降序），同时支持用户按 Points、Comments、评论增长、Points 增长、发布时间自由切换排序。</td></tr>
        <tr><th>评论最多榜</th><td>按活跃池文章的 <code>descendants</code> 降序。</td></tr>
        <tr><th>评论增长榜 / Points 增长榜</th><td>按对应窗口真实增长量降序，仅纳入窗口基准数据充足的文章。</td></tr>
        <tr><th>高讨论候选榜</th><td>过滤 Comments ≥ 30 且发布时长 ≤ 72h，按 <code>Comments / max(Points, 1)</code> 降序。称为“高讨论候选”，不标记为争议文章。</td></tr>
        <tr><th>持续热门榜</th><td>以 3 小时为窗口（首尾快照覆盖窗口时长 ≥ 66%、时间偏差 ≤ 1h），窗口内新增评论 ≥ 10 或新增 Points ≥ 20 记为活跃窗口；要求完整窗口 ≥ 2 且活跃窗口 ≥ 2，按活跃窗口数降序。</td></tr>
      </table>
    </section>

    <section class="card">
      <h2 class="card-title">4. 技术分类与 7 天趋势口径</h2>
      <p class="small muted">分类配置在仓库 <code>config/categories.json</code> 人工维护，支持多关键词、正则上下文、大小写归一化、多标签与匹配关键词记录；为避免误分类，Go 不匹配单独的英文单词 “go”，AI Agent 不因单独出现 “AI” 而命中。</p>
      <p class="small muted">分类统计同时给出总量和平均值；评论增长只汇总窗口数据充足的文章并给出覆盖篇数。近 7 天趋势直接由每日快照分片汇总（每日观测文章数、最后一次快照 Points/Comments 总量、首末快照评论增量等），有多少天历史就展示多少天，并标注已积累天数（N/7 天）。</p>
    </section>

    <section class="card">
      <h2 class="card-title">5. x-cmd Draw 与 ECharts 分工</h2>
      <p class="small muted">经实测 x-cmd Draw 托管端和 CLI 输出的是<strong>静态 SVG</strong>（无页面内悬停 tooltip；自带右上角角标链接到官方 Explore 交互编辑器，URL 和 <code>&lt;metadata&gt;</code> 内嵌完整数据与配置）。因此本站采用双轨方案：需要悬停、点击进详情、动态切换指标的图表（散点图、历史曲线、分类趋势、每日趋势、高讨论对比）使用开源 ECharts 在浏览器渲染；每日趋势静态图、分类平均 Points 排行、高讨论对比图与重点文章曲线额外用 <code>@x-cmd/draw</code> 本地 CLI 离线渲染 SVG 卡片，并附完整数据的 Explore 交互链接。</p>
    </section>

    ${dashMetaHtml}

    <section class="card">
      <h2 class="card-title">7. 自动化与开源仓库</h2>
      <p class="small muted">GitHub Actions 每小时自动采集快照与重点评论（<code>collect.yml</code>），每天 UTC 00:27 执行更宽列表采集、分类统计、Algolia 历史搜索缓存与 Draw SVG 生成（<code>daily.yml</code>），成功后通过 <code>workflow_run</code> 自动触发 <code>deploy.yml</code> 构建 Vite 站点并发布到 GitHub Pages。所有工作流均支持 <code>workflow_dispatch</code> 手动触发。</p>
      <p><a href="${REPO_URL}" target="_blank" rel="noopener">GitHub 仓库：${REPO_URL} ↗</a></p>
    </section>
  `;
}

function renderAboutMetaBlock(dash: Awaited<ReturnType<typeof loadDashboard>>): string {
  const m = dash.meta;
  const cs = m.collect_summary as Record<string, unknown> | null;
  const http = (cs?.http_stats as Record<string, unknown> | undefined) || {};
  const snapRes = (cs?.snapshot_result as Record<string, unknown> | undefined) || {};
  return `<section class="card">
    <h2 class="card-title">6. 当前真实采集与运行状态</h2>
    <table class="kv-table" style="margin-top:10px">
      <tr><th>最近成功采集时间</th><td>${esc(fmtDateTime(m.last_collect_at))}</td></tr>
      <tr><th>最近运行状态</th><td>${esc(m.last_run_status)}${m.last_error ? ` · ${esc(m.last_error)}` : ''}（连续失败次数：${m.consecutive_failures}）</td></tr>
      <tr><th>上轮模式与耗时</th><td>${esc(m.last_mode || '—')} · ${cs?.duration_sec !== undefined ? `${esc(String(cs.duration_sec))} 秒` : '—'}</td></tr>
      <tr><th>上轮文章抓取</th><td>请求候选 ${esc(String(cs?.candidates_requested ?? '—'))}，成功 ${esc(String(cs?.stories_fetched ?? '—'))}，失败 ${esc(String(cs?.story_fetch_failures ?? '—'))}</td></tr>
      <tr><th>上轮快照写入结果</th><td>新增 ${esc(String(snapRes.added ?? '—'))}，因最小间隔跳过 ${esc(String(snapRes.skipped_interval ?? '—'))}，同时间戳幂等更新 ${esc(String(snapRes.updated_same_ts ?? '—'))}</td></tr>
      <tr><th>HTTP 请求统计</th><td>总请求数 ${esc(String(http.requests_total ?? '—'))}，失败请求 ${esc(String(http.requests_failed ?? '—'))}，重试次数 ${esc(String(http.retries_total ?? '—'))}</td></tr>
      <tr><th>各窗口数据覆盖</th><td>1h：${m.growth_coverage['1h']?.eligible ?? 0}/${m.growth_coverage['1h']?.total ?? 0} 篇满足 · 6h：${m.growth_coverage['6h']?.eligible ?? 0}/${m.growth_coverage['6h']?.total ?? 0} 篇满足 · 24h：${m.growth_coverage['24h']?.eligible ?? 0}/${m.growth_coverage['24h']?.total ?? 0} 篇满足（当前最长已观测跨度 ${m.max_observed_span_hours} 小时）</td></tr>
    </table>
  </section>`;
}

async function updateHeaderStatus(): Promise<void> {
  try {
    const dash = await loadDashboard();
    const { html, cls } = headerStatusHtml(dash);
    const el = document.getElementById('header-status');
    if (el) {
      el.className = `status-pill ${cls}`;
      el.innerHTML = `<span class="status-dot"></span><span>${html}</span>`;
    }
  } catch {
    const el = document.getElementById('header-status');
    if (el) {
      el.className = 'status-pill err';
      el.innerHTML = '<span class="status-dot"></span><span>数据加载失败</span>';
    }
  }
}

let routeSeq = 0;

async function route(): Promise<void> {
  const seq = ++routeSeq;
  disposeAllCharts();
  window.scrollTo({ top: 0 });

  const hash = window.location.hash || '#/';
  const root = document.getElementById('view')!;
  document.querySelectorAll('.nav a[data-route]').forEach((a) => {
    const r = (a as HTMLElement).dataset.route;
    a.classList.toggle('active', (r === 'home' && hash === '#/') || (r === 'categories' && hash.startsWith('#/categor')) || (r === 'history' && hash === '#/history'));
  });

  root.innerHTML = `<div class="card"><div class="muted">正在加载真实 HN 采集与分析数据…</div></div>`;
  void updateHeaderStatus();

  try {
    if (hash === '#/' || hash === '' || hash === '#') {
      await renderDashboardView(root);
    } else if (hash.startsWith('#/story/')) {
      const id = Number(hash.slice('#/story/'.length).split('?')[0]);
      if (!Number.isInteger(id) || id <= 0) throw new Error('无效的文章 ID');
      await renderStoryView(root, id);
    } else if (hash === '#/categories') {
      await renderCategoriesIndexView(root);
    } else if (hash.startsWith('#/category/')) {
      const cid = decodeURIComponent(hash.slice('#/category/'.length).split('?')[0]);
      await renderCategoryDetailView(root, cid);
    } else if (hash === '#/history') {
      await renderHistoryView(root);
    } else if (hash === '#/about') {
      const dash = await loadDashboard();
      renderAboutView(root, renderAboutMetaBlock(dash));
    } else {
      root.innerHTML = `<div class="card"><h2 class="card-title">页面不存在</h2><p class="muted">未识别的路径：${esc(hash)}</p><a class="btn btn-link" href="#/">返回首页看板</a></div>`;
    }
  } catch (err) {
    if (seq !== routeSeq) return;
    const msg = err instanceof Error ? err.message : String(err);
    root.innerHTML = `<div class="error-box">
      <div style="font-weight:700;font-size:16px;margin-bottom:6px">数据加载失败</div>
      <div>${esc(msg)}</div>
      <div class="small" style="margin-top:8px">本站不会用虚构数据或空白页面冒充真实看板。请稍后重试，或前往 GitHub 仓库查看原始 JSON。</div>
      <div class="card-actions" style="margin-top:14px">
        <button class="btn" id="retry-btn">重新加载</button>
        <a class="btn btn-link" href="${REPO_URL}" target="_blank" rel="noopener">GitHub 仓库 ↗</a>
        <a class="btn btn-link" href="#/">返回首页</a>
      </div>
    </div>`;
    document.getElementById('retry-btn')?.addEventListener('click', () => {
      window.location.reload();
    });
  }
}

window.addEventListener('hashchange', route);
route();
