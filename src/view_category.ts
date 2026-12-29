import type { Dashboard, StoriesIndex } from './types';
import { loadDashboard, loadStoriesIndex } from './api';
import { renderCategoryTrend, type CatTrendMetric } from './charts';
import { esc, fmtDec, fmtNum } from './format';
import { drawCardHtml, kpiHtml, storyTableHtml, bindDrawErrors } from './ui';

export async function renderCategoriesIndexView(root: HTMLElement): Promise<void> {
  const dash: Dashboard = await loadDashboard();
  const stats = new Map(dash.category_stats.map((c) => [c.id, c]));
  const catDraw = dash.draw_manifest.filter((d) => d.id === 'category-avg-points');

  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1>技术领域分类</h1>
        <p>基于标题与文章正文的确定性关键词/正则规则（大小写归一化、词边界、多标签），不调用 AI。一篇文章可属于多个分类；Other 仅收录未命中任何领域规则的文章。</p>
      </div>
    </div>
    <div class="kpi-grid">
      ${dash.category_stats.map((c) => kpiHtml(c.name, `${fmtNum(c.story_count)} 篇`, `平均 Points ${fmtDec(c.avg_points, 1)} · 平均评论 ${fmtDec(c.avg_comments, 1)}`)).join('')}
    </div>
    <section class="card">
      <div class="card-head"><h2 class="card-title">领域说明与入口</h2></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>领域</th><th>口径说明</th><th class="num">文章数</th><th class="num">Points 均值</th><th class="num">Comments 均值</th></tr></thead>
          <tbody>
            ${dash.meta.categories_catalog.map((c) => {
              const st = stats.get(c.id);
              return `<tr>
                <td><a href="#/category/${esc(c.id)}"><strong>${esc(c.name)}</strong></a></td>
                <td class="small muted">${esc(c.description)}</td>
                <td class="num">${st ? fmtNum(st.story_count) : 0}</td>
                <td class="num">${st ? fmtDec(st.avg_points, 1) : '—'}</td>
                <td class="num">${st ? fmtDec(st.avg_comments, 1) : '—'}</td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>
    </section>
    ${catDraw.length ? `<div class="draw-grid">${catDraw.map(drawCardHtml).join('')}</div>` : ''}
  `;
  if (catDraw.length) bindDrawErrors(root);
}

export async function renderCategoryDetailView(root: HTMLElement, catId: string): Promise<void> {
  const [dash, idx] = await Promise.all([loadDashboard(), loadStoriesIndex()]) as [Dashboard, StoriesIndex];
  const stat = dash.category_stats.find((c) => c.id === catId);
  if (!stat) {
    root.innerHTML = `<div class="error-box">未找到分类 <code>${esc(catId)}</code>。<div style="margin-top:10px"><a class="btn btn-link" href="#/categories">返回全部分类</a></div></div>`;
    return;
  }
  const entries = idx.stories.filter((s) => s.categories.includes(catId)).sort((a, b) => b.points - a.points);

  root.innerHTML = `
    <div class="page-head">
      <div>
        <div class="small" style="margin-bottom:6px"><a href="#/categories">← 全部技术领域</a></div>
        <h1>${esc(stat.name)}</h1>
        <p>${esc(stat.description)}</p>
      </div>
      <span class="status-pill">多标签计数口径</span>
    </div>

    <div class="kpi-grid">
      ${kpiHtml('当前活跃池文章数', fmtNum(stat.story_count), '一篇文章可同时计入多个领域')}
      ${kpiHtml('平均 Points', fmtDec(stat.avg_points, 1), `Points 总量 ${fmtNum(stat.points_sum)}`)}
      ${kpiHtml('平均 Comments', fmtDec(stat.avg_comments, 1), `Comments 总量 ${fmtNum(stat.comments_sum)}`)}
      ${kpiHtml('6h 评论增长之和', stat.comment_growth_6h_sum === null ? '—' : `${stat.comment_growth_6h_sum >= 0 ? '+' : ''}${fmtNum(stat.comment_growth_6h_sum)}`, `满足 6h 窗口基准 ${stat.comment_growth_6h_coverage}/${stat.story_count} 篇`)}
      ${kpiHtml('24h 评论增长之和', stat.comment_growth_24h_sum === null ? '—' : `${stat.comment_growth_24h_sum >= 0 ? '+' : ''}${fmtNum(stat.comment_growth_24h_sum)}`, `满足 24h 窗口基准 ${stat.comment_growth_24h_coverage}/${stat.story_count} 篇`)}
    </div>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">${esc(stat.name)} 近 7 天趋势</h2>
          <div class="card-sub">按天统计当日最后一次快照的分类汇总，已积累 ${dash.trends_7d.available_days}/7 天（UTC）。</div>
        </div>
        <select class="input" id="cat-detail-metric">
          <option value="avg_points">平均 Points</option>
          <option value="avg_comments">平均 Comments</option>
          <option value="story_count">文章数量</option>
          <option value="comments_sum">Comments 总量</option>
          <option value="points_sum">Points 总量</option>
        </select>
      </div>
      <div class="chart-box" id="cat-detail-trend"></div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">该领域活跃文章（${entries.length} 篇）</h2>
          <div class="card-sub">支持切换排序规则</div>
        </div>
        <select class="input" id="cat-detail-sort">
          <option value="points">按 Points</option>
          <option value="comments">按 Comments</option>
          <option value="comment_growth_6h">按 6h 评论增长</option>
          <option value="created_at">按发布时间</option>
        </select>
      </div>
      <div id="cat-detail-table"></div>
    </section>
  `;

  renderCategoryTrend(document.getElementById('cat-detail-trend')!, dash.trends_7d, [catId], 'avg_points');

  const drawTable = (mode: string) => {
    const list = [...entries];
    if (mode === 'comment_growth_6h') {
      list.sort((a, b) => (b.comment_growth_6h ?? -1e9) - (a.comment_growth_6h ?? -1e9));
    } else {
      list.sort((a, b) => ((b[mode as 'points' | 'comments' | 'created_at'] as number | null) ?? -1) - ((a[mode as 'points' | 'comments' | 'created_at'] as number | null) ?? -1));
    }
    document.getElementById('cat-detail-table')!.innerHTML = storyTableHtml(list);
  };
  drawTable('points');

  document.getElementById('cat-detail-sort')!.addEventListener('change', (e) => {
    drawTable((e.target as HTMLSelectElement).value);
  });
  document.getElementById('cat-detail-metric')!.addEventListener('change', (e) => {
    renderCategoryTrend(document.getElementById('cat-detail-trend')!, dash.trends_7d, [catId], (e.target as HTMLSelectElement).value as CatTrendMetric);
  });
}
