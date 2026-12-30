import type { CommentSortMode } from './comments';
import { COMMENT_SORT_LABELS, renderCommentTree } from './comments';
import { loadDashboard, loadStoriesIndex, getHistoryProvider } from './api';
import type { Dashboard, StoryEntry, StoriesIndex } from './types';
import { renderHistoryCurve } from './charts';
import { esc, fmtAge, fmtDateTime, fmtDec, fmtDelta, fmtNum, safeHttpUrl, timeAgo } from './format';
import { drawCardHtml, kpiHtml, tagsHtml, bindDrawErrors } from './ui';
import { HistoryDataError, type CommentsHistoryResult, type HistoryDataProvider } from './history-provider';

function relatedLocalCompute(target: StoryEntry, candidates: StoryEntry[], limit = 6) {
  const stop = new Set(['the', 'and', 'for', 'with', 'from', 'that', 'this', 'what', 'how', 'why', 'show', 'ask', 'using', 'into', 'your', 'about']);
  const toks = (t: string) => new Set(t.toLowerCase().match(/[a-z][a-z0-9+#.-]{3,}/g)?.map((w) => w.replace(/[.-]+$/, '')).filter((w) => w.length >= 4 && !stop.has(w)) || []);
  const tCats = new Set(target.categories.filter((c) => c !== 'other'));
  const tWords = toks(target.title);
  const scored: Array<{ score: number; c: StoryEntry; reason: string }> = [];
  for (const c of candidates) {
    if (c.id === target.id || c.deleted || c.dead) continue;
    const sharedCats = c.categories.filter((x) => x !== 'other' && tCats.has(x));
    const cWords = toks(c.title);
    const sharedWords = [...tWords].filter((w) => cWords.has(w));
    const score = 2 * sharedCats.length + sharedWords.length;
    if (score >= 2) {
      const rs = [];
      if (sharedCats.length) rs.push(`共同分类 ${sharedCats.length} 个`);
      if (sharedWords.length) rs.push(`共同关键词: ${sharedWords.slice(0, 3).join(', ')}`);
      scored.push({ score, c, reason: rs.join('；') });
    }
  }
  scored.sort((a, b) => b.score - a.score || b.c.points - a.c.points);
  return scored.slice(0, limit).map(({ c, reason }) => ({ ...c, reason }));
}

function relatedExternalHtml(list: Array<Record<string, unknown>>): string {
  if (!list.length) return `<div class="note">暂无 Algolia 历史搜索结果（未在数据仓库该篇记录中收录），不影响上方本地数据。</div>`;
  return list.map((r) => {
    const id = Number(r.id || 0);
    const url = safeHttpUrl(String(r.url || ''), `https://news.ycombinator.com/item?id=${id}`);
    return `<div class="related-item">
      <div><a class="title-link" href="${esc(url)}" target="_blank" rel="noopener">${esc(String(r.title || ''))}</a></div>
      <div class="row-sub">Points ${fmtNum(Number(r.score || 0))} · Comments ${fmtNum(Number(r.descendants || 0))} · ${esc(fmtDateTime(r.created_at ? Number(r.created_at) : null))}
      ${r.query ? ` · 检索词：${esc(String(r.query))}` : ''}</div>
    </div>`;
  }).join('');
}

function relatedLocalHtml(list: Array<Record<string, unknown>>): string {
  if (!list.length) return `<div class="note">活跃追踪池内暂无足够相似的文章。</div>`;
  return list.map((r) => `<div class="related-item">
    <div><a class="title-link" href="#/story/${Number(r.id)}">${esc(String(r.title || ''))}</a></div>
    <div class="row-sub">Points ${fmtNum(Number(r.points || 0))} · Comments ${fmtNum(Number(r.comments || 0))} · ${esc(fmtDateTime(r.created_at ? Number(r.created_at) : null))}
    <div>关联依据：${esc(String(r.reason || ''))}</div></div>
  </div>`).join('');
}

function historyErrorText(e: unknown): string {
  if (e instanceof HistoryDataError) {
    if (e.kind === 'not_found') return `未找到该篇历史归档（HTTP 404 / 未收录）：${e.message}`;
    if (e.kind === 'format_mismatch') return `历史数据格式不匹配：${e.message}`;
    if (e.kind === 'unavailable') return `历史数据仓库暂时不可访问（网络错误）：${e.message}`;
  }
  return `历史数据加载失败：${e instanceof Error ? e.message : String(e)}`;
}

function growthTableHtml(s: Record<string, unknown>): string {
  const winMap = (s.windows as Record<string, Record<string, unknown>> | undefined) || {};
  const pwMap = (s.points_windows as Record<string, Record<string, unknown>> | undefined) || {};
  const cgFlat = (w: string) => s[`comment_growth_${w}`] as number | null | undefined;
  const pgFlat = (w: string) => s[`points_growth_${w}`] as number | null | undefined;
  const deltaCls = (v: number | null | undefined) => (v === null || v === undefined) ? 'muted' : v > 0 ? 'pos' : v < 0 ? 'neg' : 'muted';
  return `<div class="table-wrap"><table class="data-table" style="min-width:640px">
    <thead><tr><th style="width:12%">时间窗口</th><th class="num" style="width:13%">新增 Comments</th><th class="num" style="width:13%">新增 Points</th><th style="width:25%">基准快照时间</th><th class="num" style="width:12%">实际跨度(h)</th><th>数据状态</th></tr></thead>
    <tbody>
      ${['1h', '6h', '24h'].map((w) => {
        const cw = winMap[w] || {};
        const cv = cw.value !== undefined ? (cw.value as number | null) : (cgFlat(w) ?? null);
        const pv = (pwMap[w]?.value !== undefined ? pwMap[w].value : pgFlat(w)) as number | null;
        const baseAt = (cw.baseline_at as number | null | undefined) || null;
        const spanH = (cw.span_hours as number | undefined) ?? null;
        return `<tr>
          <td><strong>最近 ${esc(w)}</strong></td>
          <td class="num"><span class="${deltaCls(cv)}">${esc(fmtDelta(cv))}</span></td>
          <td class="num"><span class="${deltaCls(pv)}">${esc(fmtDelta(pv))}</span></td>
          <td class="small muted">${baseAt ? esc(fmtDateTime(baseAt)) : '—'}</td>
          <td class="num">${spanH !== null && spanH !== undefined ? esc(fmtDec(spanH, 2)) : '—'}</td>
          <td class="small">${cv === null || cv === undefined ? `<span class="muted">数据不足（已观测 ${fmtDec((cw.observed_hours as number) ?? (s.observed_hours as number) ?? 0, 2)}h）</span>` : '<span class="pos">真实快照差值</span>'}</td>
        </tr>`;
      }).join('')}
    </tbody></table></div>`;
}

function kpiHtmlFromStory(s: Record<string, unknown>): string {
  const rate = s.comments_per_hour as number | null | undefined;
  const rateSub = s.rate_window === 'last_6h' ? '最近 6h 快照速率' : s.rate_window === 'since_first_seen' ? `自首次追踪均值（跨度 ${fmtDec((s.rate_span_hours as number) ?? 0, 1)}h）` : '观测跨度不足 1h 或未计算';
  return `
    <div class="kpi-grid">
      ${kpiHtml('当前 Points', fmtNum(s.points as number), 'HN score 最新采集值')}
      ${kpiHtml('当前 Comments', fmtNum(s.comments as number), 'descendants（整棵评论树总数）')}
      ${kpiHtml('一级评论数量', fmtNum(s.top_level_count as number), '官方一级子项 kids 列表长度')}
      ${kpiHtml('Comments / Points', fmtDec((s.comments_per_point as number) ?? 0, 3), '仅作讨论参与度参考，不代表争议结论')}
      ${kpiHtml('评论增长速度', rate !== null && rate !== undefined ? `${fmtDec(rate, 1)}/h` : '—', rateSub)}
    </div>`;
}

export async function renderStoryView(root: HTMLElement, storyId: number): Promise<void> {
  const [idx, dash] = await Promise.all([loadStoriesIndex(), loadDashboard()]) as [StoriesIndex, Dashboard];
  let current: StoryEntry | null = idx.stories.find((s) => s.id === storyId) || null;

  root.innerHTML = `
    <div class="page-head" style="padding-top:18px">
      <div><a href="#/">← 返回首页看板</a> · <a href="#/history">浏览历史归档 →</a></div>
      <div class="muted small">最新展示数据：主仓库 GitHub Pages · 历史数据：按需从 hn-pulse-data 加载</div>
    </div>
    <article class="article-head" id="story-header-slot">
      <div class="muted">正在加载文章基本信息…</div>
    </article>
    <div id="story-kpi-slot"></div>
    <section class="card" id="history-curves-card">
      <div class="card-head">
        <div>
          <h2 class="card-title">历史 Points 与 Comments 曲线（历史数据仓库按需加载）</h2>
          <div class="card-sub" id="history-curves-sub">正在从 hn-pulse-data 按需读取该篇快照汇总…（不影响上方实时数值）</div>
        </div>
      </div>
      <div id="history-curves-body"><div class="note">历史曲线加载中…</div></div>
    </section>
    <section class="card">
      <div class="card-head"><div><h2 class="card-title">评论与 Points 增长速度（窗口真实增量）</h2><div class="card-sub">历史基准来自快照序列；容差：1h 0.5h、6h 2h、24h 3h</div></div></div>
      <div id="growth-table-slot"></div>
      <div class="note" id="story-extra-note" style="margin-top:12px;margin-bottom:0"></div>
    </section>
    <section class="card" id="comments-section">
      <div class="card-head"><div><h2 class="card-title">评论区（历史评论按需加载，保留父子上下文）</h2><div class="card-sub" id="comment-sub">正在从数据仓库加载评论分片…</div></div></div>
      <div id="comment-body-slot"><div class="note">评论数据按需加载中…</div></div>
    </section>
    <div class="grid-2">
      <section class="card">
        <div class="card-head"><div><h2 class="card-title">站内相关历史文章</h2><div class="card-sub">本地规则匹配（共享分类与标题关键词，无 AI）</div></div></div>
        <div id="related-local-slot"><div class="muted small">加载中…</div></div>
      </section>
      <section class="card">
        <div class="card-head"><div><h2 class="card-title">历史相关搜索（Algolia 历史缓存）</h2><div class="card-sub">来源：数据仓库 article-history 中缓存的 Algolia 结果（索引时点数值）</div></div></div>
        <div id="related-ext-slot"><div class="note">正在随历史数据加载…</div></div>
      </section>
    </div>
  `;

  const headerSlot = document.getElementById('story-header-slot')!;
  const kpiSlot = document.getElementById('story-kpi-slot')!;
  const growthSlot = document.getElementById('growth-table-slot')!;
  const extraNote = document.getElementById('story-extra-note')!;
  const relatedLocalSlot = document.getElementById('related-local-slot')!;
  const relatedExtSlot = document.getElementById('related-ext-slot')!;

  const drawItem = dash.draw_manifest.find((d) => d.id === `story-${storyId}-curve`) || null;

  function fillHeaderAndMeta(s: Record<string, unknown>) {
    const title = String(s.title || `HN #${storyId}`);
    const url = safeHttpUrl(String(s.url || ''), `https://news.ycombinator.com/item?id=${storyId}`);
    const hnUrl = String(s.hn_url || `https://news.ycombinator.com/item?id=${storyId}`);
    const cats = (s.categories as string[]) || [];
    const catNames = (s.category_names as string[]) || [];
    const kw = (s.matched_keywords as Record<string, string[]>) || {};
    headerSlot.innerHTML = `
      <h1 class="article-title"><a href="${esc(url)}" target="_blank" rel="noopener">${esc(title)} ↗</a></h1>
      <div class="meta-row">
        <span>作者：<strong style="color:var(--text)">${esc(String(s.by || '—'))}</strong></span>
        <span>发布时间：${esc(fmtDateTime(s.created_at as number | null))}（${esc(timeAgo(s.created_at as number | null))}）</span>
        <span>来源域名：${esc(String(s.domain || ''))}</span>
        <span>追踪状态：${s.in_tracking_pool ? '当前在追踪池中' : (s.in_tracking_pool === false ? `已退出当前追踪池${s.tracking_exit_reason ? '（' + esc(String(s.tracking_exit_reason)) + '）' : ''}，历史仍可查` : '—')}</span>
      </div>
      <div class="card-actions" style="margin-bottom:10px">
        <a class="btn btn-link" href="${esc(url)}" target="_blank" rel="noopener">阅读原文 ↗</a>
        <a class="btn btn-link" href="${esc(hnUrl)}" target="_blank" rel="noopener">HN 讨论串 ↗</a>
        ${cats.length ? tagsHtml(cats, catNames.length === cats.length ? catNames : cats, 10) : ''}
      </div>
      ${Object.keys(kw).length ? `<div class="small muted">命中关键词：${Object.entries(kw).map(([cid, list]) => `<div><a href="#/category/${encodeURIComponent(cid)}">${esc(cid)}</a>：${list.map((k) => `<code style="background:var(--panel-2);padding:1px 5px;border-radius:4px;color:#cbd5e1">${esc(k)}</code>`).join(' ')}</div>`).join('')}</div>` : ''}
    `;
    kpiSlot.innerHTML = kpiHtmlFromStory(s);
    growthSlot.innerHTML = growthTableHtml(s);
    extraNote.textContent = `发布时长 ${fmtAge((s.age_hours as number) ?? null)}；持续热门观测窗口数 ${(s.sustained_windows_observed as number) ?? 0}（活跃窗口 ${(s.sustained_active_windows as number) ?? 0} 个）。`;
  }

  if (current) {
    fillHeaderAndMeta(current as unknown as Record<string, unknown>);
    const relLocal = relatedLocalCompute(current, idx.stories, 6).map((x) => x as unknown as Record<string, unknown>);
    relatedLocalSlot.innerHTML = relatedLocalHtml(relLocal);
  }

  let provider: HistoryDataProvider | null = null;
  try {
    provider = await getHistoryProvider();
  } catch (e) {
    const msg = historyErrorText(e);
    document.getElementById('history-curves-body')!.innerHTML = `<div class="warn">历史配置读取失败：${esc(msg)}</div>`;
    document.getElementById('comment-body-slot')!.innerHTML = `<div class="warn">历史配置读取失败，评论加载跳过；上方主仓库最新数据不受影响。</div>`;
    relatedExtSlot.innerHTML = `<div class="note">历史数据不可用。</div>`;
    if (!current) {
      headerSlot.innerHTML = `<div class="warn">文章 #${storyId} 不在当前活跃池，且历史配置不可用。</div>`;
    }
    return;
  }

  async function loadHistoryCurves() {
    const body = document.getElementById('history-curves-body')!;
    const sub = document.getElementById('history-curves-sub')!;
    body.innerHTML = `<div class="note">历史曲线加载中…</div>`;
    try {
      const res = await provider!.getArticleHistory(storyId);
      const entry = res.entry;
      const mergedStory = current
        ? { ...(current as unknown as Record<string, unknown>), ...(entry.story as Record<string, unknown>) }
        : { ...entry.story_meta, ...entry.story } as Record<string, unknown>;
      fillHeaderAndMeta(mergedStory);

      const ser = entry.series || [];
      const datesLabel = ser.length ? `${fmtDateTime(ser[0][0])} 至 ${fmtDateTime(ser[ser.length - 1][0])}` : '暂无快照点';
      sub.textContent = `数据仓库 hn-pulse-data · 该篇共 ${ser.length} 个快照点（${datesLabel}）· 快照总覆盖范围 ${res.available_range?.start_date || '—'} 至 ${res.available_range?.end_date || '—'} · 数据更新时间 ${fmtDateTime(res.updated_at)}`;
      body.innerHTML = `
        ${ser.length < 2 ? `<div class="note">当前该篇在数据仓库有 ${ser.length} 个历史快照点${ser.length === 1 ? '（曲线以真实单点标出）' : ''}，随每小时采集会逐步延伸，不做插值。</div>` : ''}
        <div class="grid-2">
          <div><h3 class="small muted" style="margin:4px 0 6px">历史 Points 曲线（单位：Points）</h3><div class="chart-box" id="curve-points"></div></div>
          <div><h3 class="small muted" style="margin:4px 0 6px">历史 Comments 曲线（单位：Comments）</h3><div class="chart-box" id="curve-comments"></div></div>
        </div>
        ${drawItem ? `<div style="margin-top:16px">${drawCardHtml(drawItem)}</div>` : ''}
      `;
      renderHistoryCurve(document.getElementById('curve-points')!, ser, 1, 'Points', '#38BDF8');
      renderHistoryCurve(document.getElementById('curve-comments')!, ser, 2, 'Comments', '#F97316');
      if (drawItem) bindDrawErrors(body);
      relatedExtSlot.innerHTML = relatedExternalHtml(entry.related_external || []);
    } catch (e) {
      body.innerHTML = `<div class="warn">${esc(historyErrorText(e))}<div style="margin-top:8px" class="card-actions"><button class="btn" id="retry-history-btn">重试历史曲线</button><span class="muted small">上方当前 Points/Comments 来自主仓库最新数据，不受影响。</span></div></div>`;
      if (!current) {
        headerSlot.innerHTML = `<div class="warn">未找到文章 <code>#${storyId}</code> 的当前或历史记录（可能从未被 HN Pulse 追踪，或文章 ID 有误）。${esc(historyErrorText(e))}</div>
          <div class="card-actions"><a class="btn btn-link" href="https://news.ycombinator.com/item?id=${storyId}" target="_blank" rel="noopener">在 HN 官方查看该 ID ↗</a><a class="btn btn-link" href="#/history">去历史数据页按日期浏览 →</a></div>`;
        kpiSlot.innerHTML = '';
        growthSlot.innerHTML = `<div class="note">无历史窗口数据可计算。</div>`;
        extraNote.textContent = '';
      }
      document.getElementById('retry-history-btn')?.addEventListener('click', loadHistoryCurves);
      relatedExtSlot.innerHTML = `<div class="note">历史仓库读取失败，外部历史相关搜索暂不可用；站内相关文章仍正常展示。</div>`;
    }
  }

  async function loadCommentsHistory() {
    const body = document.getElementById('comment-body-slot')!;
    const sub = document.getElementById('comment-sub')!;
    body.innerHTML = `<div class="note">评论数据按需加载中…</div>`;
    try {
      const res: CommentsHistoryResult = await provider!.getComments(storyId);
      const b = res.bundle;
      if (res.expired) {
        sub.textContent = `评论原文保留期 ${res.retention_days} 天（已过期清理，统计保留）`;
        body.innerHTML = `<div class="note">该文章的评论原文已超过 <strong>${res.retention_days} 天</strong> 保留期并按生命周期策略清理，<strong>这里显示的是保留的历史统计而非 0 评论</strong>。最近抓取统计：曾抓取/存储评论节点 ${b.fetched_count} 条，HN 当时 descendants 为 ${fmtNum(b.story_descendants ?? 0)}，覆盖率 ${b.coverage_ratio !== null ? fmtDec(b.coverage_ratio * 100, 1) + '%' : '—'}，最近抓取时间 ${esc(fmtDateTime(b.updated_at))}。</div>
          <a class="btn btn-link" href="https://news.ycombinator.com/item?id=${storyId}" target="_blank" rel="noopener">在 HN 查看实时讨论 ↗</a>`;
        return;
      }
      if (res.never_fetched || b.status === 'never_fetched') {
        sub.textContent = `评论原文保留期 ${res.retention_days} 天`;
        body.innerHTML = `<div class="note">${esc(b.comment_stats_note || '该文章未在重点评论抓取范围内。未抓取不等于零评论。')}</div>
          <a class="btn btn-link" href="https://news.ycombinator.com/item?id=${storyId}" target="_blank" rel="noopener">在 HN 查看实时讨论 ↗</a>`;
        return;
      }

      sub.textContent = `已按评论 ID 去重合并 ${b.fetched_count} 条节点 · 加载评论分片日期 ${b.comment_dates_loaded.join('、')}（共记录 ${b.comment_dates_available.length} 天）· 原文保留 ${res.retention_days} 天 · 最近抓取 ${esc(fmtDateTime(b.updated_at))}`;
      body.innerHTML = `
        <div class="comment-toolbar">
          <div class="small muted">抓取状态：${esc(b.status)} · 覆盖率：${b.coverage_ratio !== null ? fmtDec(b.coverage_ratio * 100, 1) + '%' : '—（失败或未知时不计 0）'} · HN descendants：${b.story_descendants !== null ? fmtNum(b.story_descendants) : '—'}</div>
          <div class="card-actions"><label class="small muted" for="comment-sort">同级排序：</label>
            <select class="input" id="comment-sort">${(Object.keys(COMMENT_SORT_LABELS) as CommentSortMode[]).map((k) => `<option value="${k}">${esc(COMMENT_SORT_LABELS[k])}</option>`).join('')}</select>
          </div>
        </div>
        <div class="note">HN 官方不公开评论得分，本站按 HN 原生 kids 顺序展示或仅在同级内重排；部分早期父评论超出本次加载窗口时，其子回复会在顶层以真实 L 深度标识展示，不丢失已抓取评论。</div>
        ${b.status === 'fetch_failed' ? `<div class="warn">最近抓取评论请求失败，未将失败误计为 0；下方展示的是历史已存样本。</div>` : ''}
        ${b.truncated ? `<div class="warn">本评论样本受抓取条数/深度上限或部分请求失败影响为截断样本（覆盖率见上），未抓到的内容不虚构补齐。</div>` : ''}
        ${b.partial_errors.length ? `<div class="warn">部分日期分片加载失败（${b.partial_errors.length} 个），已加载的分片正常展示：${esc(b.partial_errors[0])}</div>` : ''}
        <div id="comment-tree-root"></div>
      `;
      const treeRoot = document.getElementById('comment-tree-root')!;
      const compatBundle = b as unknown as import('./types').CommentsBundle;
      renderCommentTree(treeRoot, compatBundle, storyId, 'hn');
      (document.getElementById('comment-sort') as HTMLSelectElement).addEventListener('change', (e) => {
        renderCommentTree(treeRoot, compatBundle, storyId, (e.target as HTMLSelectElement).value as CommentSortMode);
      });
    } catch (e) {
      sub.textContent = '历史评论加载失败（不影响上方文章数据）';
      body.innerHTML = `<div class="warn">${esc(historyErrorText(e))}<div style="margin-top:8px" class="card-actions"><button class="btn" id="retry-comments-btn">重试加载评论</button><a class="btn btn-link" href="https://news.ycombinator.com/item?id=${storyId}" target="_blank" rel="noopener">去 HN 查看讨论 ↗</a></div></div>`;
      document.getElementById('retry-comments-btn')?.addEventListener('click', loadCommentsHistory);
    }
  }

  // Independent parallel loads: neither blocks the other or main repo data
  void Promise.allSettled([loadHistoryCurves(), loadCommentsHistory()]);
}
