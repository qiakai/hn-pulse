import type { StoryEntry } from './types';
import { loadDashboard, loadStoriesIndex } from './api';
import {
  renderCategoryTrend,
  renderDailyTrend,
  renderHighDiscussionCompare,
  renderScatter,
  type CatTrendMetric,
  type DailyMetricKey,
} from './charts';
import { esc, fmtDec, fmtNum, fmtShortTime } from './format';
import { deltaSpan, drawCardHtml, formatRatio, healthBannerHtml, kpiHtml, storyTableHtml, bindDrawErrors } from './ui';

type BoardTabKey = 'composite' | 'most_commented' | 'comment_growth' | 'points_growth' | 'high_discussion' | 'sustained';

interface DashState {
  hotSort: string;
  hotQuery: string;
  hotCat: string;
  hotLimit: number;
  growthWindow: '1h' | '6h' | '24h';
  dailyMetric: DailyMetricKey;
  catMetric: CatTrendMetric;
  selectedCats: string[];
  boardTab: BoardTabKey;
}

const state: DashState = {
  hotSort: 'composite',
  hotQuery: '',
  hotCat: '',
  hotLimit: 50,
  growthWindow: '6h',
  dailyMetric: 'story_count',
  catMetric: 'avg_points',
  selectedCats: ['ai-llm', 'linux', 'rust', 'open-source', 'developer-tools'],
  boardTab: 'composite',
};

function sortHotEntries(list: StoryEntry[], mode: string): StoryEntry[] {
  const arr = [...list];
  if (mode === 'composite') {
    arr.sort((a, b) => {
      const ra = a.topstories_rank ?? 1e9;
      const rb = b.topstories_rank ?? 1e9;
      if (ra !== rb) return ra - rb;
      return b.points - a.points || b.comments - a.comments;
    });
  } else if (mode === 'points' || mode === 'comments' || mode === 'created_at') {
    arr.sort((a, b) => ((b[mode] as number | null) ?? -1) - ((a[mode] as number | null) ?? -1) || b.points - a.points);
  } else {
    arr.sort((a, b) => {
      const va = (a as unknown as Record<string, number | null>)[mode];
      const vb = (b as unknown as Record<string, number | null>)[mode];
      if (va === null && vb === null) return b.points - a.points;
      if (va === null) return 1;
      if (vb === null) return -1;
      return vb - va;
    });
  }
  return arr;
}

export async function renderDashboardView(root: HTMLElement): Promise<void> {
  const [dash, idx] = await Promise.all([loadDashboard(), loadStoriesIndex()]);
  const ov = dash.overview;
  const m = dash.meta;

  root.innerHTML = `
    ${healthBannerHtml(dash)}

    <section class="card" style="background:linear-gradient(135deg, rgba(249,115,22,0.08), rgba(56,189,248,0.05)), var(--panel)">
      <div class="card-head">
        <div>
          <h2 class="card-title" style="font-size:20px">今日概览 · ${esc(ov.date_utc)}（UTC）</h2>
          <div class="card-sub">全部统计基于 HN Firebase 官方 API 的真实采集与历史快照，不使用 AI，不做增长估算。数据最后采集：${esc(fmtShortTime(m.last_collect_at))} UTC</div>
        </div>
        <a class="btn btn-link" href="#/about">查看指标口径与采集状态 →</a>
      </div>
      <div class="kpi-grid" style="margin-bottom:10px">
        ${kpiHtml('当前活跃追踪文章数', fmtNum(ov.story_count), `今日 UTC 累计观测 ${fmtNum(ov.today_observed_count)} 篇`)}
        ${kpiHtml('活跃池评论总量', fmtNum(ov.comments_sum), '活跃文章当前累计 Comments 之和')}
        ${kpiHtml('活跃池 Points 总量', fmtNum(ov.points_sum), '活跃文章当前 score 之和')}
        ${kpiHtml('活跃技术领域数', fmtNum(ov.active_category_count), '命中非 Other 关键词分类的领域数')}
        ${kpiHtml('正在升温领域数', ov.heating_category_count === null ? '—' : fmtNum(ov.heating_category_count), ov.heating_category_count === null ? '6h 评论增长窗口数据积累中' : `至少 1 篇 6h 增评 ≥ ${ov.heating_threshold_6h} 的分类数`)}
      </div>
    </section>

    <section class="card" id="boards-card">
      <div class="card-head">
        <div>
          <h2 class="card-title">六类核心榜单</h2>
          <div class="card-sub">每个榜单均公开排序规则；切换标签查看对应 Top 文章。</div>
        </div>
      </div>
      <div class="card-actions" id="board-tabs" style="margin-bottom:12px">
        ${boardTabBtn('composite', '综合热度榜')}
        ${boardTabBtn('most_commented', '评论最多榜')}
        ${boardTabBtn('comment_growth', '评论增长榜')}
        ${boardTabBtn('points_growth', 'Points 增长榜')}
        ${boardTabBtn('high_discussion', '高讨论候选榜')}
        ${boardTabBtn('sustained', '持续热门榜')}
      </div>
      <div id="board-tab-body"></div>
    </section>

    <section class="card" id="hot-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">B. 今日热门文章（活跃池全量可排序）</h2>
          <div class="card-sub">支持按 Points、Comments、评论增长、Points 增长、发布时间排序；点击标题进入文章详情页。</div>
        </div>
        <div class="card-actions">
          <select class="input" id="hot-sort">
            ${hotSortOpt('composite', '综合默认（HN Top 顺序）')}
            ${hotSortOpt('points', '按 Points 降序')}
            ${hotSortOpt('comments', '按 Comments 降序')}
            ${hotSortOpt('comment_growth_1h', '按 1h 评论增长')}
            ${hotSortOpt('comment_growth_6h', '按 6h 评论增长')}
            ${hotSortOpt('comment_growth_24h', '按 24h 评论增长')}
            ${hotSortOpt('points_growth_6h', '按 6h Points 增长')}
            ${hotSortOpt('created_at', '按发布时间（最新优先）')}
          </select>
          <select class="input" id="hot-cat">
            <option value="">全部领域</option>
            ${dash.meta.categories_catalog.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('')}
          </select>
          <input class="input" id="hot-query" type="search" placeholder="搜索标题 / 域名…" value="${esc(state.hotQuery)}" style="width:170px" />
        </div>
      </div>
      <div id="hot-table-wrap"></div>
      <div class="card-actions" style="margin-top:12px;justify-content:center">
        <button class="btn" id="hot-more">显示更多（当前最多显示 <span id="hot-limit-label">${state.hotLimit}</span> 条）</button>
      </div>
    </section>

    <section class="card" id="growth-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">C. 评论增长最快 & Points 增长榜</h2>
          <div class="card-sub">增长量严格等于当前快照减窗口基准快照的真实差值，不足 1h / 6h / 24h 历史时不做估算。</div>
        </div>
        <div class="card-actions" id="growth-window-btns">
          ${windowBtn('1h', '最近 1 小时')}
          ${windowBtn('6h', '最近 6 小时')}
          ${windowBtn('24h', '最近 24 小时')}
        </div>
      </div>
      <div id="growth-body"></div>
    </section>

    <div class="grid-2-wide" id="hd-section">
      <section class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">D. 高讨论候选</h2>
            <div class="card-sub">Comments 相对 Points 较高的文章</div>
          </div>
        </div>
        <div class="note">${esc(dash.rules_text.high_discussion)}</div>
        <div class="table-wrap">
          <table class="data-table" style="min-width:520px">
            <thead><tr><th>#</th><th>文章</th><th class="num">Comments</th><th class="num">Points</th><th class="num">评论/Points</th></tr></thead>
            <tbody>
              ${dash.boards.high_discussion.slice(0, 12).map((s, i) => `<tr>
                <td class="rank-col">${i + 1}</td>
                <td><a class="title-link" href="#/story/${s.id}">${esc(s.title)}</a><div class="row-sub">${s.category_names.slice(0, 2).map(esc).join(' · ')}</div></td>
                <td class="num"><strong>${fmtNum(s.comments)}</strong></td>
                <td class="num">${fmtNum(s.points)}</td>
                <td class="num pos">${formatRatio(s.comments_per_point)}</td>
              </tr>`).join('')}
            </tbody>
          </table>
        </div>
      </section>
      <section class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">高讨论文章对比（Top 10）</h2>
            <div class="card-sub">同文章 Comments 与 Points 并列对比</div>
          </div>
        </div>
        <div class="chart-box tall" id="hd-compare-chart"></div>
        <div class="note">口径：当前活跃追踪池高讨论候选前 10 篇。数据时间：${esc(fmtShortTime(dash.meta.last_collect_at))} UTC。</div>
      </section>
    </div>

    <section class="card" id="cat-trend-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">E. 技术领域趋势（近 7 天）</h2>
          <div class="card-sub">分类规则基于标题与文章正文的关键词匹配（非 AI 语义），支持多标签。当前已积累 ${dash.trends_7d.available_days}/7 天日度统计。</div>
        </div>
        <div class="card-actions">
          <select class="input" id="cat-metric">
            ${catMetricOpt('avg_points', '平均 Points（消除文章数差异）')}
            ${catMetricOpt('avg_comments', '平均 Comments')}
            ${catMetricOpt('story_count', '分类文章数量（多标签计数）')}
            ${catMetricOpt('comments_sum', '分类 Comments 总量')}
          </select>
        </div>
      </div>
      <div class="chips" id="cat-chips">
        ${dash.category_stats.filter((c) => c.id !== 'other').map((c) => {
          const sel = state.selectedCats.includes(c.id) ? ' selected' : '';
          return `<button class="chip${sel}" data-cat="${esc(c.id)}">${esc(c.name)}</button>`;
        }).join('')}
      </div>
      <div class="chart-box tall" id="cat-trend-chart"></div>
      <div style="margin-top:16px" class="table-wrap">
        <table class="data-table">
          <thead><tr>
            <th>技术领域</th><th class="num">文章数</th><th class="num">Points 总量 / 均值</th><th class="num">Comments 总量 / 均值</th>
            <th class="num">6h 增评（覆盖篇数）</th><th class="num">24h 增评（覆盖篇数）</th><th>详情</th>
          </tr></thead>
          <tbody>
            ${dash.category_stats.map((c) => `<tr>
              <td><a href="#/category/${esc(c.id)}"><strong>${esc(c.name)}</strong></a></td>
              <td class="num">${fmtNum(c.story_count)}</td>
              <td class="num">${fmtNum(c.points_sum)} / ${fmtDec(c.avg_points, 1)}</td>
              <td class="num">${fmtNum(c.comments_sum)} / ${fmtDec(c.avg_comments, 1)}</td>
              <td class="num">${c.comment_growth_6h_sum === null ? '<span class="muted">—</span>' : `<span class="${c.comment_growth_6h_sum >= 0 ? 'pos' : 'neg'}">${c.comment_growth_6h_sum >= 0 ? '+' : ''}${fmtNum(c.comment_growth_6h_sum)}</span>`} <span class="muted small">(${c.comment_growth_6h_coverage})</span></td>
              <td class="num">${c.comment_growth_24h_sum === null ? '<span class="muted">—</span>' : `<span class="${c.comment_growth_24h_sum >= 0 ? 'pos' : 'neg'}">${c.comment_growth_24h_sum >= 0 ? '+' : ''}${fmtNum(c.comment_growth_24h_sum)}</span>`} <span class="muted small">(${c.comment_growth_24h_coverage})</span></td>
              <td><a href="#/category/${esc(c.id)}">进入领域 →</a></td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </section>

    <section class="card" id="scatter-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">F. Points 与 Comments 关系图（交互散点）</h2>
          <div class="card-sub">X 轴 Points，Y 轴 Comments，每个点代表一篇当前活跃追踪文章（共 ${dash.scatter_points.length} 篇）。悬停查看标题与数值，点击圆点进入文章详情页。</div>
        </div>
      </div>
      <div class="chart-box tall" id="scatter-chart" style="height:440px"></div>
      <div class="note">读图参考：同向右上方延伸代表赞数与讨论同步增长；在同等 Points 下位于更高位置的点，说明评论参与度更高。时间范围：最近一轮活跃采集；来源：HN Firebase API；更新时间：${esc(fmtShortTime(dash.meta.last_collect_at))} UTC。</div>
    </section>

    <section class="card" id="daily-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">G. 最近 7 天趋势（UTC 日度统计）</h2>
          <div class="card-sub">直接由每日快照分片汇总：当日观测文章数、每日 Points / Comments 总量以及当日首末快照差值。已积累 ${dash.trends_7d.available_days}/7 天。</div>
        </div>
        <div class="card-actions">
          <select class="input" id="daily-metric">
            ${dailyMetricOpt('story_count', '每日观测文章数量（篇）')}
            ${dailyMetricOpt('new_story_count', '追踪到的新发文章数（篇）')}
            ${dailyMetricOpt('points_sum', '每日 Points 总量')}
            ${dailyMetricOpt('comments_sum', '每日 Comments 总量')}
            ${dailyMetricOpt('comments_delta_sum', '当日首末快照评论增量之和')}
          </select>
        </div>
      </div>
      <div class="chart-box" id="daily-trend-chart"></div>
      <div class="table-wrap" style="margin-top:12px">
        <table class="data-table" style="min-width:640px">
          <thead><tr><th>日期(UTC)</th><th class="num">观测文章数</th><th class="num">新发文章数</th><th class="num">Points 总量</th><th class="num">Comments 总量</th><th class="num">当日评论增量(首末差)</th></tr></thead>
          <tbody>
            ${dash.trends_7d.dates.map((d, i) => `<tr>
              <td>${esc(d)}</td><td class="num">${fmtNum(dash.trends_7d.story_count[i])}</td><td class="num">${fmtNum(dash.trends_7d.new_story_count[i])}</td>
              <td class="num">${fmtNum(dash.trends_7d.points_sum[i])}</td><td class="num">${fmtNum(dash.trends_7d.comments_sum[i])}</td><td class="num">${fmtNum(dash.trends_7d.comments_delta_sum[i])}</td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </section>

    <section class="card" id="draw-section">
      <div class="card-head">
        <div>
          <h2 class="card-title">x-cmd Draw 静态矢量图（含完整数据 Explore 链接）</h2>
          <div class="card-sub">以下 SVG 由 x-cmd Draw 本地 CLI 在 Actions/本地基于同一批真实数据离线渲染。Draw 输出为静态 SVG，站内悬停/点击交互由上方 ECharts 提供；点击“在 Draw Explore 交互查看”可在官方编辑器中交互查看和修改同一组数据与配置。</div>
        </div>
      </div>
      ${dash.draw_manifest.length ? `<div class="draw-grid">${dash.draw_manifest.map(drawCardHtml).join('')}</div>` : `<div class="note">Draw SVG 尚未生成（运行 daily 工作流或本地执行 <code>python3 -m pipeline.hn_pulse.cli draw</code> 生成），上方 ECharts 交互图不受影响。</div>`}
    </section>
  `;

  // Partial section renderers
  const renderHotTable = () => {
    const wrap = document.getElementById('hot-table-wrap')!;
    let list = idx.stories;
    if (state.hotCat) list = list.filter((s) => s.categories.includes(state.hotCat));
    if (state.hotQuery.trim()) {
      const q = state.hotQuery.trim().toLowerCase();
      list = list.filter((s) => s.title.toLowerCase().includes(q) || s.domain.toLowerCase().includes(q));
    }
    list = sortHotEntries(list, state.hotSort);
    const total = list.length;
    const slice = list.slice(0, state.hotLimit);
    wrap.innerHTML = `<div class="muted small" style="margin-bottom:8px">匹配 ${total} 篇，显示前 ${slice.length} 篇；增长列 “—” 表示历史窗口数据不足（非 0）。</div>` + storyTableHtml(slice);
    (document.getElementById('hot-limit-label') as HTMLElement).textContent = String(state.hotLimit);
    (document.getElementById('hot-more') as HTMLButtonElement).style.display = state.hotLimit >= total ? 'none' : '';
  };

  const renderBoardTab = () => {
    document.querySelectorAll('#board-tabs .btn').forEach((b) => {
      b.classList.toggle('active', (b as HTMLElement).dataset.tab === state.boardTab);
    });
    const body = document.getElementById('board-tab-body')!;
    let entries: StoryEntry[] = [];
    if (state.boardTab === 'composite') entries = dash.boards.composite.slice(0, 15);
    else if (state.boardTab === 'most_commented') entries = dash.boards.most_commented.slice(0, 15);
    else if (state.boardTab === 'high_discussion') entries = dash.boards.high_discussion.slice(0, 15);
    else if (state.boardTab === 'sustained') entries = dash.boards.sustained.slice(0, 15);
    else if (state.boardTab === 'comment_growth') entries = dash.boards.comment_growth[state.growthWindow].slice(0, 15);
    else if (state.boardTab === 'points_growth') entries = dash.boards.points_growth[state.growthWindow].slice(0, 15);

    let extra = '';
    if (state.boardTab === 'comment_growth' || state.boardTab === 'points_growth') {
      const cov = dash.growth_coverage[state.growthWindow];
      extra = `<div class="note">窗口覆盖情况：${esc(state.growthWindow)} 窗口满足历史基准条件的文章 <strong>${cov.eligible}</strong> 篇，历史数据不足未参与排名 <strong>${cov.insufficient}</strong> 篇。${entries.length === 0 ? `当前已积累最长观测时长约 ${fmtDec(m.max_observed_span_hours, 1)} 小时，随每小时自动采集会持续补齐窗口。` : ''}</div>`;
    } else if (state.boardTab === 'sustained') {
      extra = `<div class="note">当前追踪文章最多已覆盖完整持续窗口 <strong>${dash.sustained_max_windows_observed}</strong> 个（入榜门槛为完整窗口 ≥ ${m.rules.sustained_min_windows_observed} 且活跃窗口 ≥ ${m.rules.sustained_min_active_windows}）。</div>`;
    }
    body.innerHTML = `<div class="note">${esc(dash.rules_text[state.boardTab])}</div>${extra}${storyTableHtml(entries)}`;
  };

  const renderGrowthBody = () => {
    const w = state.growthWindow;
    const cov = dash.growth_coverage[w];
    document.querySelectorAll('#growth-window-btns .btn').forEach((b) => {
      b.classList.toggle('active', (b as HTMLElement).dataset.win === w);
    });
    const cList = dash.boards.comment_growth[w].slice(0, 8);
    const pList = dash.boards.points_growth[w].slice(0, 8);
    const growthCards = (list: StoryEntry[], kind: 'comment' | 'points') => {
      if (!list.length) {
        return `<div class="note" style="min-height:140px">最近 ${esc(w)} 增长榜暂时无满足窗口基准的文章（已积累观测时长约 ${fmtDec(m.max_observed_span_hours, 1)} 小时）。<br/>原因：窗口起点前需要存在符合容差的真实快照（${w} 容差分别为 ${w === '1h' ? '30 分钟' : w === '6h' ? '2 小时' : '3 小时'}），系统不会把发布时间到现在的总增长冒充窗口增长。</div>`;
      }
      return `<div class="table-wrap"><table class="data-table" style="min-width:360px">
        <thead><tr><th>#</th><th>文章</th><th class="num">${kind === 'comment' ? '新增评论' : '新增 Points'}</th><th class="num">当前值</th></tr></thead>
        <tbody>${list.map((s, i) => {
          const val = kind === 'comment'
            ? (w === '1h' ? s.comment_growth_1h : w === '6h' ? s.comment_growth_6h : s.comment_growth_24h)
            : (w === '1h' ? s.points_growth_1h : w === '6h' ? s.points_growth_6h : s.points_growth_24h);
          const gObj = kind === 'comment' ? s.windows?.[w] : s.points_windows?.[w];
          const cur = kind === 'comment' ? s.comments : s.points;
          return `<tr>
            <td class="rank-col">${i + 1}</td>
            <td><a class="title-link" href="#/story/${s.id}">${esc(s.title)}</a><div class="row-sub">基准快照：${esc(fmtShortTime(gObj?.baseline_at ?? null))} UTC（跨度 ${fmtDec(gObj?.span_hours ?? null, 2)}h）</div></td>
            <td class="num" style="font-size:15px">${deltaSpan(val)}</td>
            <td class="num muted">${fmtNum(cur)}</td>
          </tr>`;
        }).join('')}</tbody></table></div>`;
    };
    document.getElementById('growth-body')!.innerHTML = `
      <div class="note">统计窗口：最近 ${esc(w)}（截至最新快照 ${esc(fmtShortTime(m.last_collect_at))} UTC）· 满足窗口条件文章 ${cov.eligible}/${cov.total} 篇 · 数据不足 ${cov.insufficient} 篇。</div>
      <div class="grid-2" style="margin-bottom:0">
        <div><h3 style="margin:0 0 8px;font-size:14.5px">评论增长 Top 8（${esc(w)}）</h3>${growthCards(cList, 'comment')}</div>
        <div><h3 style="margin:0 0 8px;font-size:14.5px">Points 增长 Top 8（${esc(w)}）</h3>${growthCards(pList, 'points')}</div>
      </div>`;
  };

  // Mount charts
  const catIdsToPlot = state.selectedCats.filter((id) => dash.trends_7d.by_category[id]);
  renderCategoryTrend(document.getElementById('cat-trend-chart')!, dash.trends_7d, catIdsToPlot, state.catMetric);
  const storyMap = new Map(idx.stories.map((s) => [s.id, s]));
  renderScatter(document.getElementById('scatter-chart')!, dash.scatter_points.map((pt) => {
    const found = storyMap.get(pt.id);
    return found || ({ id: pt.id, title: `HN #${pt.id}`, points: pt.points, comments: pt.comments, comments_per_point: pt.comments / Math.max(pt.points, 1) } as StoryEntry);
  }));
  renderDailyTrend(document.getElementById('daily-trend-chart')!, dash.trends_7d, state.dailyMetric);
  renderHighDiscussionCompare(document.getElementById('hd-compare-chart')!, dash.boards.high_discussion);
  bindDrawErrors(document.getElementById('draw-section')!);

  renderHotTable();
  renderBoardTab();
  renderGrowthBody();

  // Event bindings
  document.querySelectorAll('#board-tabs .btn').forEach((b) => {
    b.addEventListener('click', () => {
      state.boardTab = (b as HTMLElement).dataset.tab as BoardTabKey;
      renderBoardTab();
    });
  });
  (document.getElementById('hot-sort') as HTMLSelectElement).value = state.hotSort;
  (document.getElementById('hot-cat') as HTMLSelectElement).value = state.hotCat;
  document.getElementById('hot-sort')!.addEventListener('change', (e) => {
    state.hotSort = (e.target as HTMLSelectElement).value;
    renderHotTable();
  });
  document.getElementById('hot-cat')!.addEventListener('change', (e) => {
    state.hotCat = (e.target as HTMLSelectElement).value;
    renderHotTable();
  });
  document.getElementById('hot-query')!.addEventListener('input', (e) => {
    state.hotQuery = (e.target as HTMLInputElement).value;
    renderHotTable();
  });
  document.getElementById('hot-more')!.addEventListener('click', () => {
    state.hotLimit += 50;
    renderHotTable();
  });
  document.querySelectorAll('#growth-window-btns .btn').forEach((b) => {
    b.addEventListener('click', () => {
      state.growthWindow = (b as HTMLElement).dataset.win as '1h' | '6h' | '24h';
      renderGrowthBody();
    });
  });
  (document.getElementById('cat-metric') as HTMLSelectElement).value = state.catMetric;
  document.getElementById('cat-metric')!.addEventListener('change', (e) => {
    state.catMetric = (e.target as HTMLSelectElement).value as CatTrendMetric;
    renderCategoryTrend(document.getElementById('cat-trend-chart')!, dash.trends_7d, state.selectedCats.filter((id) => dash.trends_7d.by_category[id]), state.catMetric);
  });
  document.querySelectorAll('#cat-chips .chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      const cid = (chip as HTMLElement).dataset.cat!;
      if (state.selectedCats.includes(cid)) {
        state.selectedCats = state.selectedCats.filter((x) => x !== cid);
        chip.classList.remove('selected');
      } else {
        state.selectedCats = [...state.selectedCats, cid];
        chip.classList.add('selected');
      }
      renderCategoryTrend(document.getElementById('cat-trend-chart')!, dash.trends_7d, state.selectedCats.filter((id) => dash.trends_7d.by_category[id]), state.catMetric);
    });
  });
  (document.getElementById('daily-metric') as HTMLSelectElement).value = state.dailyMetric;
  document.getElementById('daily-metric')!.addEventListener('change', (e) => {
    state.dailyMetric = (e.target as HTMLSelectElement).value as DailyMetricKey;
    renderDailyTrend(document.getElementById('daily-trend-chart')!, dash.trends_7d, state.dailyMetric);
  });

}

function boardTabBtn(key: BoardTabKey, label: string): string {
  return `<button class="btn" data-tab="${key}">${esc(label)}</button>`;
}

function hotSortOpt(value: string, label: string): string {
  return `<option value="${value}">${esc(label)}</option>`;
}

function windowBtn(key: string, label: string): string {
  return `<button class="btn" data-win="${key}">${esc(label)}</button>`;
}

function catMetricOpt(value: string, label: string): string {
  return `<option value="${value}">${esc(label)}</option>`;
}

function dailyMetricOpt(value: string, label: string): string {
  return `<option value="${value}">${esc(label)}</option>`;
}
