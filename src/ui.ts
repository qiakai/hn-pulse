import type { Dashboard, DrawManifestItem, StoryEntry } from './types';
import { drawSvgUrl } from './api';
import { deltaClass, esc, fmtDateTime, fmtDec, fmtDelta, fmtNum, fmtShortTime, safeHttpUrl, timeAgo } from './format';

export function kpiHtml(label: string, value: string, sub: string): string {
  return `<div class="kpi">
    <div class="kpi-label">${esc(label)}</div>
    <div class="kpi-value">${esc(value)}</div>
    <div class="kpi-sub">${esc(sub)}</div>
  </div>`;
}

export function tagsHtml(cats: string[], names: string[], limit = 3): string {
  const items = cats.slice(0, limit).map((c, i) => {
    const name = names[i] || c;
    return `<a class="tag ${c === 'other' ? 'other' : ''}" href="#/category/${encodeURIComponent(c)}">${esc(name)}</a>`;
  });
  if (cats.length > limit) {
    items.push(`<span class="tag other">+${cats.length - limit}</span>`);
  }
  return `<span class="tags">${items.join('')}</span>`;
}

export function deltaSpan(v: number | null | undefined, suffix = ''): string {
  const reasonAttr = v === null || v === undefined ? ' title="历史快照数据不足（窗口起点缺少符合容差的基准快照），不做估算"' : '';
  return `<span class="${deltaClass(v)}"${reasonAttr}>${esc(fmtDelta(v, suffix))}</span>`;
}

export function storyTableHtml(entries: StoryEntry[], rankOffset = 0): string {
  if (!entries.length) {
    return `<div class="note">当前筛选或窗口条件下没有可展示的文章。</div>`;
  }
  const rows = entries.map((s, idx) => {
    const originUrl = safeHttpUrl(s.url, s.hn_url);
    const titleInner = `<a class="title-link" href="#/story/${s.id}">${esc(s.title)}</a>`;
    return `<tr>
      <td class="rank-col">${rankOffset + idx + 1}</td>
      <td style="min-width:270px">
        <div>${titleInner} <a class="muted small" href="${esc(originUrl)}" target="_blank" rel="noopener" title="打开原文链接">↗</a></div>
        <div class="row-sub"><a href="${esc(s.hn_url)}" target="_blank" rel="noopener">HN 讨论</a> · 作者 ${esc(s.by || '—')} · 一级评论 ${fmtNum(s.top_level_count)}${s.has_comments_data ? ' · 已抓评论样本' : ''}</div>
      </td>
      <td class="muted small">${esc(s.domain)}</td>
      <td class="num"><strong>${fmtNum(s.points)}</strong></td>
      <td class="num"><strong>${fmtNum(s.comments)}</strong></td>
      <td class="num">${deltaSpan(s.comment_growth_1h)}</td>
      <td class="num">${deltaSpan(s.comment_growth_6h)}</td>
      <td class="num">${deltaSpan(s.comment_growth_24h)}</td>
      <td class="small muted" title="${esc(fmtDateTime(s.created_at))}">${esc(fmtShortTime(s.created_at))}</td>
      <td>${tagsHtml(s.categories, s.category_names, 2)}</td>
    </tr>`;
  });
  return `<div class="table-wrap"><table class="data-table">
    <thead><tr>
      <th>#</th><th>文章（点击标题进详情）</th><th>来源</th>
      <th class="num">Points</th><th class="num">Comments</th>
      <th class="num" title="最近 1 小时评论增量（数据不足显示 —）">1h 增评</th>
      <th class="num" title="最近 6 小时评论增量（数据不足显示 —）">6h 增评</th>
      <th class="num" title="最近 24 小时评论增量（数据不足显示 —）">24h 增评</th>
      <th>发布(UTC)</th><th>分类</th>
    </tr></thead>
    <tbody>${rows.join('')}</tbody>
  </table></div>`;
}

export function drawCardHtml(item: DrawManifestItem): string {
  const exploreBtn = item.explore_url
    ? `<a class="btn btn-link" href="${esc(item.explore_url)}" target="_blank" rel="noopener">在 Draw Explore 交互查看 ↗</a>`
    : '';
  return `<div class="card draw-item" data-draw-id="${esc(item.id)}">
    <div class="card-head">
      <div>
        <h3 class="card-title" style="font-size:15px">${esc(item.title)}</h3>
        <div class="card-sub">${esc(item.renderer)} · 静态矢量 SVG（右上角角标可进编辑器）</div>
      </div>
      ${exploreBtn}
    </div>
    <div class="draw-box">
      <img src="${esc(drawSvgUrl(item.file))}" alt="${esc(item.title)}" loading="lazy" />
    </div>
    <div class="draw-err warn" style="display:none">静态 SVG 暂未加载成功，上方交互图表或 Explore 链接仍可查看同一批数据。</div>
    <div class="draw-meta">
      <span>${esc(item.caption)}</span>
      <span>来源：${esc(item.source)} · 图更新于 ${esc(fmtDateTime(item.updated_at))}</span>
    </div>
  </div>`;
}

export function bindDrawErrors(root: HTMLElement): void {
  root.querySelectorAll<HTMLImageElement>('.draw-box img').forEach((img) => {
    const showErr = () => {
      const card = img.closest('.draw-item');
      const err = card?.querySelector<HTMLElement>('.draw-err');
      if (err) err.style.display = 'block';
    };
    img.addEventListener('error', showErr);
    if (img.complete && img.naturalWidth === 0 && img.getAttribute('src')) showErr();
  });
}

export function healthBannerHtml(dash: Dashboard): string {
  const m = dash.meta;
  const nowSec = Math.floor(Date.now() / 1000);
  const staleSec = m.last_collect_at ? nowSec - m.last_collect_at : Infinity;
  const summary = m.collect_summary as Record<string, unknown> | null;
  const feedsFailed = (summary?.feeds_failed as string[] | undefined) || [];
  const warnings: string[] = [];
  if (m.last_run_status === 'failed') {
    warnings.push(`最近一次采集失败（${fmtDateTime(m.last_collect_at)}），页面展示的是最近一次成功采集的完整数据，历史数据未被清空。${m.last_error ? '错误：' + m.last_error : ''}`);
  } else if (m.last_run_status === 'partial' || feedsFailed.length > 0) {
    warnings.push(`部分榜单接口采集异常（${feedsFailed.join(', ') || m.last_error || '部分失败'}），页面使用已成功抓取的数据并保留全部历史记录。`);
  }
  if (staleSec > 90 * 60) {
    warnings.push(`数据更新时间为 ${timeAgo(m.last_collect_at)}（${fmtDateTime(m.last_collect_at)}），超过 90 分钟未刷新；GitHub Actions 定时任务可能延迟或尚未执行下一轮。`);
  }
  if (!warnings.length) return '';
  return `<div class="warn">${warnings.map((w) => `<div>${esc(w)}</div>`).join('')}</div>`;
}

export function headerStatusHtml(dash: Dashboard): { html: string; cls: string } {
  const m = dash.meta;
  const nowSec = Math.floor(Date.now() / 1000);
  const diff = m.last_collect_at ? nowSec - m.last_collect_at : Infinity;
  let cls = '';
  if (m.last_run_status === 'failed' || diff > 3 * 3600) cls = 'err';
  else if (m.last_run_status === 'partial' || diff > 90 * 60) cls = 'warn';
  const label = m.last_collect_at ? `数据更新于 ${timeAgo(m.last_collect_at)}` : '尚未有成功采集记录';
  return { html: `${esc(label)}`, cls };
}

export function formatRatio(v: number): string {
  return fmtDec(v, 2);
}
