import type { RelatedItem, StoryDetailBundle } from './types';
import { loadStoryDetail } from './api';
import { COMMENT_SORT_LABELS, renderCommentTree, type CommentSortMode } from './comments';
import { renderHistoryCurve } from './charts';
import { deltaClass, esc, fmtAge, fmtDateTime, fmtDec, fmtDelta, fmtNum, safeHttpUrl, timeAgo } from './format';
import { drawCardHtml, kpiHtml, tagsHtml, bindDrawErrors } from './ui';

function relatedHtml(list: RelatedItem[], emptyText: string): string {
  if (!list.length) return `<div class="note">${esc(emptyText)}</div>`;
  return list.map((r) => `<div class="related-item">
    <div><a class="title-link" href="${esc(safeHttpUrl(r.url, r.hn_url))}" target="_blank" rel="noopener">${esc(r.title)}</a></div>
    <div class="row-sub">
      ${r.source === 'local' ? `<a href="#/story/${r.id}">站内详情</a> · ` : `<a href="${esc(r.hn_url)}" target="_blank" rel="noopener">HN 讨论</a> · `}
      Points ${fmtNum(r.points)} · Comments ${fmtNum(r.comments)} · ${esc(fmtDateTime(r.created_at))}
      ${r.reason ? `<div>关联依据：${esc(r.reason)}</div>` : ''}
      ${r.query ? `<div>检索关键词：${esc(r.query)}</div>` : ''}
    </div>
  </div>`).join('');
}

export async function renderStoryView(root: HTMLElement, storyId: number): Promise<void> {
  let bundle: StoryDetailBundle | null = null;
  let loadErr: string | null = null;
  try {
    bundle = await loadStoryDetail(storyId);
  } catch (e) {
    loadErr = e instanceof Error ? e.message : String(e);
  }

  if (!bundle) {
    root.innerHTML = `
      <div class="card">
        <div class="card-head"><h1 class="card-title">文章 #${storyId} 详情数据暂未预生成</h1></div>
        <div class="warn">本站为静态部署，详情页预生成包覆盖当前活跃追踪的重点文章。该篇可能不在最新活跃池内，或尚未被采集到。<br/>错误信息：${esc(loadErr || '未知')}</div>
        <div class="card-actions">
          <a class="btn btn-link" href="#/">← 返回首页看板</a>
          <a class="btn btn-link" href="https://news.ycombinator.com/item?id=${storyId}" target="_blank" rel="noopener">在 HN 官方查看该讨论 ↗</a>
        </div>
      </div>`;
    return;
  }

  const s = bundle.story;
  const originUrl = safeHttpUrl(s.url, s.hn_url);
  const cb = bundle.comments_bundle;

  root.innerHTML = `
    <div class="page-head" style="padding-top:18px">
      <div><a href="#/">← 返回首页看板</a></div>
      <div class="muted small">详情数据生成于 ${esc(fmtDateTime(bundle.generated_at))}</div>
    </div>

    <article class="article-head">
      <h1 class="article-title"><a href="${esc(originUrl)}" target="_blank" rel="noopener">${esc(s.title)} ↗</a></h1>
      <div class="meta-row">
        <span>作者：<strong style="color:var(--text)">${esc(s.by || '—')}</strong></span>
        <span>发布时间：${esc(fmtDateTime(s.created_at))}（${esc(timeAgo(s.created_at))}）</span>
        <span>来源域名：${esc(s.domain)}</span>
        <span>类型：${esc(s.type)}${s.deleted ? ' · [已删除]' : ''}${s.dead ? ' · [已失效]' : ''}</span>
      </div>
      <div class="card-actions" style="margin-bottom:10px">
        <a class="btn btn-link" href="${esc(originUrl)}" target="_blank" rel="noopener">阅读原文 ↗</a>
        <a class="btn btn-link" href="${esc(s.hn_url)}" target="_blank" rel="noopener">HN 讨论串 ↗</a>
        ${tagsHtml(s.categories, s.category_names, 10)}
      </div>
      ${s.matched_keywords && Object.keys(s.matched_keywords).length ? `
        <div class="small muted">命中分类关键词（规则匹配，非 AI 语义）：
          ${Object.entries(s.matched_keywords).map(([cid, kws]) => `<div style="margin-top:3px"><a href="#/category/${encodeURIComponent(cid)}">${esc(cid)}</a>：${kws.map((k) => `<code style="background:var(--panel-2);padding:1px 5px;border-radius:4px;color:#cbd5e1">${esc(k)}</code>`).join(' ')}</div>`).join('')}
        </div>` : '<div class="small muted">未命中具体领域关键词，归入 Other。</div>'}
    </article>

    <div class="kpi-grid">
      ${kpiHtml('当前 Points', fmtNum(s.points), 'HN score 最新采集值')}
      ${kpiHtml('当前 Comments', fmtNum(s.comments), 'descendants（整棵评论树总数）')}
      ${kpiHtml('一级评论数量', fmtNum(s.top_level_count), '官方一级子项 kids 列表长度')}
      ${kpiHtml('Comments / Points', fmtDec(s.comments_per_point, 3), '仅作讨论参与度参考，不代表争议结论')}
      ${kpiHtml('评论增长速度', s.comments_per_hour !== null ? `${fmtDec(s.comments_per_hour, 1)}/h` : '—', s.rate_window === 'last_6h' ? '最近 6h 快照速率' : s.rate_window === 'since_first_seen' ? `自首次追踪均值（跨度 ${fmtDec(s.rate_span_hours, 1)}h）` : '观测跨度不足 1h，暂不计算')}
    </div>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">历史 Points 与 Comments 曲线</h2>
          <div class="card-sub">共 ${bundle.series.length} 个真实历史快照点${bundle.series.length ? `（观测区间 ${esc(fmtDateTime(bundle.series[0][0]))} 至 ${esc(fmtDateTime(bundle.series[bundle.series.length - 1][0]))}）` : ''}。来源：HN Firebase API；不做插值。</div>
        </div>
      </div>
      ${bundle.series.length < 2 ? `<div class="note">当前仅有 ${bundle.series.length} 个真实快照点（图中以圆点标出真实位置）。随着每小时自动采集积累多个快照，曲线会自动延伸；1h/6h/24h 增长同理需要对应窗口基准。</div>` : ''}
      <div class="grid-2">
        <div><h3 class="small muted" style="margin:4px 0 6px">历史 Points 曲线（单位：Points）</h3><div class="chart-box" id="curve-points"></div></div>
        <div><h3 class="small muted" style="margin:4px 0 6px">历史 Comments 曲线（单位：Comments）</h3><div class="chart-box" id="curve-comments"></div></div>
      </div>
      ${bundle.draw_chart ? `<div style="margin-top:18px">${drawCardHtml(bundle.draw_chart)}</div>` : ''}
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">评论与 Points 增长速度（窗口真实增量）</h2>
          <div class="card-sub">基准快照须位于窗口起点之前，且与窗口起点偏差在容差内（1h 容差 0.5h、6h 容差 2h、24h 容差 3h）。</div>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table" style="min-width:640px">
          <thead><tr><th style="width:12%">时间窗口</th><th class="num" style="width:13%">新增 Comments</th><th class="num" style="width:13%">新增 Points</th><th style="width:25%">基准快照时间</th><th class="num" style="width:12%">实际跨度(h)</th><th>数据状态</th></tr></thead>
          <tbody>
            ${['1h', '6h', '24h'].map((w) => {
              const cw = s.windows?.[w];
              const pw = s.points_windows?.[w];
              const cv = cw ? cw.value : null;
              const pv = pw ? pw.value : null;
              return `<tr>
                <td><strong>最近 ${esc(w)}</strong></td>
                <td class="num"><span class="${deltaClass(cv)}">${esc(fmtDelta(cv))}</span></td>
                <td class="num"><span class="${deltaClass(pv)}">${esc(fmtDelta(pv))}</span></td>
                <td class="small muted">${cw?.baseline_at ? esc(fmtDateTime(cw.baseline_at)) : '—'}</td>
                <td class="num">${cw?.span_hours !== undefined ? esc(fmtDec(cw.span_hours, 2)) : '—'}</td>
                <td class="small">${cw?.value === null || cw?.value === undefined ? `<span class="muted">数据不足（已观测 ${fmtDec(cw?.observed_hours ?? s.observed_hours, 2)}h）</span>` : '<span class="pos">真实快照差值</span>'}</td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>
      <div class="note" style="margin-top:12px;margin-bottom:0">其他指标：发布时长 ${esc(fmtAge(s.age_hours))}；持续热门观测窗口数 ${s.sustained_windows_observed}（其中活跃窗口 ${s.sustained_active_windows} 个）。</div>
    </section>

    <section class="card" id="comments-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">评论区（保留父子回复上下文）</h2>
          <div class="card-sub">${cb ? `已抓取并保留 <strong>${cb.fetched_count}</strong> 条节点 / HN descendants 显示共 <strong>${fmtNum(cb.story_descendants)}</strong> 条 · 评论样本更新于 ${esc(fmtDateTime(cb.updated_at))} · 递归深度 ≤ 4、单篇采集上限 ≤ 100 条` : '该文章尚未抓取评论内容（仅重点讨论文章按规则定期抓取评论）'}</div>
        </div>
        ${cb ? `<div class="card-actions">
          <label class="small muted" for="comment-sort">排序方式：</label>
          <select class="input" id="comment-sort">
            ${(Object.keys(COMMENT_SORT_LABELS) as CommentSortMode[]).map((k) => `<option value="${k}">${esc(COMMENT_SORT_LABELS[k])}</option>`).join('')}
          </select>
        </div>` : ''}
      </div>
      <div class="note">说明：HN 官方不公开单条评论得分（Firebase 与 Algolia 接口均无评论 score），因此本站不展示虚构的“高赞数”。默认按 HN 官方一级评论 <code>kids</code> 原生顺序展示；切换其他排序仅在各自父评论的同级回复内重排，绝不打散父子关系。<code>L1</code> 为一级评论。<a href="${esc(s.hn_url)}" target="_blank" rel="noopener">在 HN 查看全部实时评论 ↗</a></div>
      ${cb?.truncated ? `<div class="warn">本评论样本受采集条数/深度限制为截断样本（已抓取 ${cb.fetched_count} 条，HN 总评论数 ${fmtNum(cb.story_descendants)}），未抓取到的回复不会虚构补齐。页面保留已抓取节点的真实父子结构。</div>` : ''}
      <div id="comment-tree-root"></div>
    </section>

    <div class="grid-2">
      <section class="card">
        <div class="card-head"><div><h2 class="card-title">站内相关历史文章</h2><div class="card-sub">按共享技术分类与标题关键词规则匹配（确定性规则）</div></div></div>
        ${relatedHtml(bundle.related_local, '暂无足够相似的历史追踪文章。')}
      </section>
      <section class="card">
        <div class="card-head"><div><h2 class="card-title">历史相关搜索（Algolia HN Search）</h2><div class="card-sub">按需调用 Algolia 搜索接口；其 Points/Comments 为索引时点数值，可能与实时值略有差异</div></div></div>
        ${relatedHtml(bundle.related_external, '暂无 Algolia 历史搜索结果（未启用在线搜索或暂无匹配结果），不影响上方站内数据。')}
      </section>
    </div>
  `;

  const sEntry = bundle.series;
  renderHistoryCurve(document.getElementById('curve-points')!, sEntry, 1, 'Points', '#38BDF8');
  renderHistoryCurve(document.getElementById('curve-comments')!, sEntry, 2, 'Comments', '#F97316');

  if (bundle.draw_chart) bindDrawErrors(root);

  const treeRoot = document.getElementById('comment-tree-root')!;
  if (cb) {
    renderCommentTree(treeRoot, cb, s.id, 'hn');
    const sel = document.getElementById('comment-sort') as HTMLSelectElement | null;
    sel?.addEventListener('change', () => {
      renderCommentTree(treeRoot, cb, s.id, sel.value as CommentSortMode);
    });
  } else {
    treeRoot.innerHTML = `<div class="note">尚未抓取该文章的评论树。可以在 GitHub Actions 手动触发采集任务，或点击上方 HN 链接查看实时讨论。</div>`;
  }
}
