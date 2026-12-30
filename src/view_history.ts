import { getHistoryProvider } from './api';
import { renderDailyTrend, type DailyMetricKey } from './charts';
import { esc, fmtDateTime, fmtNum, safeHttpUrl } from './format';
import { HistoryDataError, type HistoryDataProvider } from './history-provider';

function errText(e: unknown): string {
  if (e instanceof HistoryDataError) return `[${e.kind}] ${e.message}`;
  return e instanceof Error ? e.message : String(e);
}

function shiftIso(dateStr: string, days: number): string {
  const t = Date.parse(`${dateStr}T00:00:00Z`) + days * 86400000;
  return new Date(t).toISOString().slice(0, 10);
}

export async function renderHistoryView(root: HTMLElement): Promise<void> {
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1>历史数据浏览（按需读取 hn-pulse-data）</h1>
        <p>本页所有数据通过统一 HistoryDataProvider 从独立数据仓库读取；首页不会预加载这些数据。每日统计长期保留，快照保留 180 天，评论原文保留 30 天，每日排行榜保留 180 天。</p>
      </div>
    </div>
    <section class="card" id="range-card">
      <div class="card-head"><h2 class="card-title">可用历史日期范围与索引统计</h2></div>
      <div id="range-body"><div class="note">正在读取数据仓库 manifest 索引…</div></div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">按日期范围查询每日统计</h2>
          <div class="card-sub">支持跨月范围；缺失日期明确列出而不以 0 填充（单次最多 92 天）</div>
        </div>
        <div class="card-actions">
          <input type="date" class="input" id="ds-start" />
          <span class="muted">至</span>
          <input type="date" class="input" id="ds-end" />
          <select class="input" id="ds-metric">
            <option value="story_count">观测文章数量</option>
            <option value="comments_sum">Comments 总量</option>
            <option value="points_sum">Points 总量</option>
            <option value="new_story_count">新发文章数量</option>
            <option value="comments_delta_sum">当日评论增量(首末差)</option>
          </select>
          <button class="btn btn-link" id="ds-load">查询每日统计</button>
        </div>
      </div>
      <div id="ds-body"><div class="note">设置起止日期后点击“查询每日统计”。</div></div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">查询历史每日排行榜</h2>
          <div class="card-sub">来自数据仓库 rankings/daily/YYYY/MM/DD.json，保留 180 天</div>
        </div>
        <div class="card-actions">
          <input type="date" class="input" id="rk-date" />
          <select class="input" id="rk-board">
            <option value="composite">综合热度榜</option>
            <option value="most_commented">评论最多榜</option>
            <option value="high_discussion">高讨论候选榜</option>
            <option value="sustained">持续热门榜</option>
          </select>
          <button class="btn btn-link" id="rk-load">查询排行榜</button>
        </div>
      </div>
      <div id="rk-body"><div class="note">选择日期后点击“查询排行榜”。</div></div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">查询指定文章历史曲线</h2>
          <div class="card-sub">即使文章已退出当前追踪池，只要在文章索引中也能查询历史</div>
        </div>
        <div class="card-actions">
          <input type="number" class="input" id="art-id" placeholder="输入 HN 文章 ID" style="width:180px" />
          <button class="btn btn-link" id="art-load">查询文章历史</button>
        </div>
      </div>
      <div id="art-body"><div class="note">输入文章 ID 查询其历史数据摘要，点击结果可进入完整详情页。</div></div>
    </section>
  `;

  let provider: HistoryDataProvider;
  try {
    provider = await getHistoryProvider();
  } catch (e) {
    document.getElementById('range-body')!.innerHTML = `<div class="error-box">历史数据配置加载失败：${esc(errText(e))}（首页其他内容不受影响）</div>`;
    return;
  }

  let rangeInfo: Awaited<ReturnType<HistoryDataProvider['getAvailableDateRange']>> | null = null;
  try {
    rangeInfo = await provider.getAvailableDateRange();
    const r = rangeInfo;
    const dr = (k: string) => r.date_ranges[k] ? `${r.date_ranges[k].start_date || '—'} 至 ${r.date_ranges[k].end_date || '—'}` : '暂无';
    document.getElementById('range-body')!.innerHTML = `
      <div class="kpi-grid">
        <div class="kpi"><div class="kpi-label">快照历史覆盖</div><div class="kpi-value" style="font-size:18px">${esc(dr('snapshots'))}</div><div class="kpi-sub">UTC 日期范围（保留 ${r.retention_policy.snapshots_days} 天）</div></div>
        <div class="kpi"><div class="kpi-label">评论原文分片覆盖</div><div class="kpi-value" style="font-size:18px">${esc(dr('comments'))}</div><div class="kpi-sub">原文保留 ${r.retention_policy.comments_days} 天，覆盖统计长期保留</div></div>
        <div class="kpi"><div class="kpi-label">每日统计覆盖</div><div class="kpi-value" style="font-size:18px">${esc(dr('daily_stats'))}</div><div class="kpi-sub">长期保留</div></div>
        <div class="kpi"><div class="kpi-label">索引统计</div><div class="kpi-value" style="font-size:18px">${fmtNum(r.counts.article_indexed_stories || 0)} 篇</div><div class="kpi-sub">快照点 ${fmtNum(r.counts.snapshot_points || 0)} · 唯一评论记录 ${fmtNum(r.counts.unique_comment_records || 0)}</div></div>
      </div>
      <div class="note" style="margin-bottom:0">数据来源：${esc(r.repo)}（${esc(r.branch)}） · manifest 索引更新时间：${esc(fmtDateTime(r.updated_at))}</div>
    `;

    const dsEndDefault = r.date_ranges.daily_stats?.end_date || new Date().toISOString().slice(0, 10);
    const dsStartDefault = shiftIso(dsEndDefault, -6);
    (document.getElementById('ds-start') as HTMLInputElement).value = dsStartDefault;
    (document.getElementById('ds-end') as HTMLInputElement).value = dsEndDefault;

    const rkDefault = r.date_ranges.daily_rankings?.end_date || shiftIso(new Date().toISOString().slice(0, 10), -1);
    (document.getElementById('rk-date') as HTMLInputElement).value = rkDefault;
  } catch (e) {
    document.getElementById('range-body')!.innerHTML = `<div class="warn">manifest 索引加载失败：${esc(errText(e))}<div style="margin-top:8px"><button class="btn" id="range-retry">重试</button></div></div>`;
    document.getElementById('range-retry')?.addEventListener('click', () => renderHistoryView(root));
  }

  async function runDailyStats() {
    const start = (document.getElementById('ds-start') as HTMLInputElement).value;
    const end = (document.getElementById('ds-end') as HTMLInputElement).value;
    const body = document.getElementById('ds-body')!;
    body.innerHTML = `<div class="note">查询中…</div>`;
    try {
      const res = await provider.getDailyStats(start, end);
      if (!res.days.length) {
        body.innerHTML = `<div class="warn">请求范围 ${esc(start)} 至 ${esc(end)} 内没有每日统计归档（历史可用范围：${esc(res.available_range?.start_date || '—')} 至 ${esc(res.available_range?.end_date || '—')}）。缺失天数：${res.missing_dates.length} 天。</div>`;
        return;
      }
      const metricSel = document.getElementById('ds-metric') as HTMLSelectElement;
      const mkChartData = () => {
        const dates = res.days.map((d) => d.date);
        const metric = metricSel.value as DailyMetricKey;
        void metric;
        return {
          dates,
          target_days: 7,
          available_days: dates.length,
          story_count: res.days.map((d) => Number(d.story_count || 0)),
          new_story_count: res.days.map((d) => Number(d.new_story_count || 0)),
          points_sum: res.days.map((d) => Number(d.points_sum || 0)),
          comments_sum: res.days.map((d) => Number(d.comments_sum || 0)),
          comments_delta_sum: res.days.map((d) => Number(d.comments_delta_sum || 0)),
          by_category: {},
        };
      };
      body.innerHTML = `
        <div class="note">返回 ${res.days.length} 天数据，请求范围内缺失 ${res.missing_dates.length} 天${res.missing_dates.length ? `（${esc(res.missing_dates.slice(0, 12).join('、'))}${res.missing_dates.length > 12 ? ' 等' : ''}，未以 0 填充图表）` : ''} · 可用范围 ${esc(res.available_range?.start_date || '—')} 至 ${esc(res.available_range?.end_date || '—')} · 数据仓库更新于 ${esc(fmtDateTime(res.updated_at))}</div>
        <div class="chart-box" id="ds-chart"></div>
        <div class="table-wrap" style="margin-top:12px"><table class="data-table" style="min-width:640px">
          <thead><tr><th>日期(UTC)</th><th class="num">观测文章数</th><th class="num">新发文章数</th><th class="num">Points 总量</th><th class="num">Comments 总量</th><th class="num">当日评论增量</th></tr></thead>
          <tbody>${res.days.map((d) => `<tr><td>${esc(d.date)}</td><td class="num">${fmtNum(d.story_count ?? 0)}</td><td class="num">${fmtNum(d.new_story_count ?? 0)}</td><td class="num">${fmtNum(d.points_sum ?? 0)}</td><td class="num">${fmtNum(d.comments_sum ?? 0)}</td><td class="num">${fmtNum(d.comments_delta_sum ?? 0)}</td></tr>`).join('')}</tbody>
        </table></div>
      `;
      renderDailyTrend(document.getElementById('ds-chart')!, mkChartData(), metricSel.value as DailyMetricKey);
      metricSel.onchange = () => {
        const el = document.getElementById('ds-chart');
        if (el) renderDailyTrend(el, mkChartData(), metricSel.value as DailyMetricKey);
      };
    } catch (e) {
      body.innerHTML = `<div class="warn">${esc(errText(e))}<div style="margin-top:8px"><button class="btn" id="ds-retry">重试</button></div></div>`;
      document.getElementById('ds-retry')?.addEventListener('click', runDailyStats);
    }
  }
  document.getElementById('ds-load')!.addEventListener('click', runDailyStats);

  async function runRanking() {
    const date = (document.getElementById('rk-date') as HTMLInputElement).value;
    const board = (document.getElementById('rk-board') as HTMLSelectElement).value;
    const body = document.getElementById('rk-body')!;
    body.innerHTML = `<div class="note">查询中…</div>`;
    try {
      const res = await provider.getRankingHistory(date);
      const items = (res.boards[board] as Array<Record<string, unknown>> | undefined) || [];
      body.innerHTML = `
        <div class="note">归档日期：${esc(res.date)} · 生成时间：${esc(fmtDateTime(res.generated_at))} · 每日排行榜保留 ${res.retention_days ?? '—'} 天</div>
        ${items.length ? `<div class="table-wrap"><table class="data-table">
          <thead><tr><th>#</th><th>文章</th><th class="num">Points</th><th class="num">Comments</th><th class="num">6h 增评</th><th class="num">24h 增评</th></tr></thead>
          <tbody>${items.map((it, i) => {
            const url = safeHttpUrl(String(it.url || ''), String(it.hn_url || '#'));
            return `<tr><td class="rank-col">${i + 1}</td>
              <td><a class="title-link" href="#/story/${Number(it.id)}">${esc(String(it.title || ''))}</a> <a class="muted small" href="${esc(url)}" target="_blank" rel="noopener">原文↗</a></td>
              <td class="num">${fmtNum(Number(it.points || 0))}</td><td class="num">${fmtNum(Number(it.comments || 0))}</td>
              <td class="num">${it.comment_growth_6h === null || it.comment_growth_6h === undefined ? '—' : fmtNum(Number(it.comment_growth_6h))}</td>
              <td class="num">${it.comment_growth_24h === null || it.comment_growth_24h === undefined ? '—' : fmtNum(Number(it.comment_growth_24h))}</td></tr>`;
          }).join('')}</tbody></table></div>` : `<div class="note">该日期的榜单「${esc(board)}」没有归档条目。</div>`}
      `;
    } catch (e) {
      body.innerHTML = `<div class="warn">${esc(errText(e))}（若日期超出 180 天保留期属正常过期；也可换更近日期）。<div style="margin-top:8px"><button class="btn" id="rk-retry">重试</button></div></div>`;
      document.getElementById('rk-retry')?.addEventListener('click', runRanking);
    }
  }
  document.getElementById('rk-load')!.addEventListener('click', runRanking);

  document.getElementById('art-load')!.addEventListener('click', async () => {
    const id = Number((document.getElementById('art-id') as HTMLInputElement).value);
    const body = document.getElementById('art-body')!;
    if (!Number.isInteger(id) || id <= 0) {
      body.innerHTML = `<div class="warn">请输入有效的正整数文章 ID。</div>`;
      return;
    }
    body.innerHTML = `<div class="note">查询中…</div>`;
    try {
      const res = await provider.getArticleHistory(id);
      const s = res.entry.story || res.entry.story_meta;
      const title = String((s as { title?: string }).title || `文章 ${id}`);
      body.innerHTML = `<div class="note">找到历史归档：${esc(title)} · 快照点数 ${res.entry.snapshot_count} · 历史数据更新时间 ${esc(fmtDateTime(res.updated_at))} · 评论统计 ${res.entry.comment_summary ? '有记录' : '无记录'}</div>
        <a class="btn btn-link" href="#/story/${id}">进入完整详情页（历史曲线 + 评论）→</a>`;
    } catch (e) {
      body.innerHTML = `<div class="warn">${esc(errText(e))}</div>`;
    }
  });
}
