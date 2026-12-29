import * as echarts from 'echarts/core';
import { LineChart, ScatterChart, BarChart } from 'echarts/charts';
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { EChartsCoreOption } from 'echarts/core';
import type { StoryEntry, Trends7d } from './types';
import { esc, fmtDateTime, fmtNum } from './format';

echarts.use([
  LineChart,
  ScatterChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  CanvasRenderer,
]);

const instances: echarts.ECharts[] = [];
const observers: ResizeObserver[] = [];

const TEXT = '#E5EDF9';
const MUTED = '#94A3B8';
const GRID = 'rgba(148, 163, 184, 0.12)';

export const PALETTE = ['#38BDF8', '#F97316', '#34D399', '#A78BFA', '#F472B6', '#FACC15', '#60A5FA', '#2DD4BF'];

export function disposeAllCharts(): void {
  for (const obs of observers.splice(0)) obs.disconnect();
  for (const inst of instances.splice(0)) {
    try {
      inst.dispose();
    } catch {
      // already disposed
    }
  }
}

export function mountChart(el: HTMLElement, option: EChartsCoreOption): echarts.ECharts {
  const inst = echarts.init(el, undefined, { renderer: 'canvas' });
  inst.setOption(option);
  instances.push(inst);
  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(() => {
      if (!inst.isDisposed()) inst.resize();
    });
    ro.observe(el);
    observers.push(ro);
  }
  return inst;
}

function baseTooltip(): Record<string, unknown> {
  return {
    backgroundColor: 'rgba(15, 23, 42, 0.96)',
    borderColor: '#334155',
    textStyle: { color: TEXT, fontSize: 12 },
    confine: true,
  };
}

export function renderScatter(el: HTMLElement, stories: StoryEntry[]): void {
  const data = stories.map((s) => ({
    value: [s.points, s.comments],
    storyId: s.id,
    name: s.title,
    ratio: s.comments_per_point,
  }));
  const inst = mountChart(el, {
    color: ['#38BDF8'],
    grid: { left: 64, right: 32, top: 32, bottom: 60 },
    tooltip: {
      ...baseTooltip(),
      formatter: (params: unknown) => {
        const p = params as { data: { name: string; value: number[]; ratio: number } };
        return `<div style="max-width:300px;font-weight:600;margin-bottom:4px">${esc(p.data.name)}</div>` +
          `<div>Points：${fmtNum(p.data.value[0])}</div>` +
          `<div>Comments：${fmtNum(p.data.value[1])}</div>` +
          `<div>评论 / Points：${p.data.ratio.toFixed(3)}</div>` +
          `<div style="color:${MUTED};margin-top:4px">点击查看文章详情</div>`;
      },
    },
    xAxis: {
      type: 'value',
      name: 'Points（赞数）',
      nameLocation: 'middle',
      nameGap: 32,
      nameTextStyle: { color: MUTED },
      axisLabel: { color: MUTED },
      splitLine: { lineStyle: { color: GRID } },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    yAxis: {
      type: 'value',
      name: 'Comments（评论总数）',
      nameLocation: 'middle',
      nameGap: 46,
      nameTextStyle: { color: MUTED },
      axisLabel: { color: MUTED },
      splitLine: { lineStyle: { color: GRID } },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    series: [{
      type: 'scatter',
      data,
      symbolSize: 10,
      itemStyle: { color: '#38BDF8', opacity: 0.78, borderColor: '#0EA5E9', borderWidth: 1 },
      emphasis: { itemStyle: { color: '#F97316', opacity: 1, borderColor: '#fff', borderWidth: 2 } },
    }],
  });
  inst.on('click', (params) => {
    const d = (params as { data?: { storyId?: number } }).data;
    if (d?.storyId) window.location.hash = `#/story/${d.storyId}`;
  });
}

export function renderHistoryCurve(el: HTMLElement, series: [number, number, number][], field: 1 | 2, label: string, color: string): void {
  const data = series.map((p) => [p[0] * 1000, p[field]]);
  mountChart(el, {
    color: [color],
    grid: { left: 60, right: 24, top: 28, bottom: 56 },
    tooltip: {
      ...baseTooltip(),
      trigger: 'axis',
      formatter: (params: unknown) => {
        const arr = params as { value: number[] }[];
        if (!arr.length) return '';
        const ts = Math.floor(arr[0].value[0] / 1000);
        return `<div>${fmtDateTime(ts)}</div><div style="font-weight:700">${label}：${fmtNum(arr[0].value[1])}</div>`;
      },
    },
    xAxis: {
      type: 'time',
      axisLabel: { color: MUTED },
      splitLine: { show: false },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    yAxis: {
      type: 'value',
      scale: true,
      name: label,
      nameTextStyle: { color: MUTED },
      axisLabel: { color: MUTED },
      splitLine: { lineStyle: { color: GRID } },
    },
    series: [{
      name: label,
      type: 'line',
      data,
      showSymbol: data.length <= 40,
      symbolSize: 7,
      lineStyle: { width: 2.5, color },
      itemStyle: { color },
      areaStyle: { color, opacity: 0.1 },
    }],
  });
}

export type DailyMetricKey = 'story_count' | 'new_story_count' | 'points_sum' | 'comments_sum' | 'comments_delta_sum';

export const DAILY_METRIC_LABELS: Record<DailyMetricKey, { label: string; unit: string; color: string }> = {
  story_count: { label: '每日观测文章数量', unit: '篇', color: '#38BDF8' },
  new_story_count: { label: '追踪到的新发文章数量', unit: '篇', color: '#34D399' },
  points_sum: { label: '每日观测文章 Points 总量', unit: 'Points', color: '#F97316' },
  comments_sum: { label: '每日观测文章 Comments 总量', unit: 'Comments', color: '#A78BFA' },
  comments_delta_sum: { label: '当日首末快照评论增量之和', unit: '新增评论', color: '#F472B6' },
};

export function renderDailyTrend(el: HTMLElement, trends: Trends7d, metric: DailyMetricKey): void {
  const info = DAILY_METRIC_LABELS[metric];
  const labels = trends.dates.map((d) => d.slice(5));
  mountChart(el, {
    tooltip: {
      ...baseTooltip(),
      trigger: 'axis',
      formatter: (params: unknown) => {
        const arr = params as { axisValue: string; value: number; dataIndex: number }[];
        if (!arr.length) return '';
        const d = trends.dates[arr[0].dataIndex];
        return `<div>${esc(d)} (UTC)</div><div style="font-weight:700">${info.label}：${fmtNum(arr[0].value)} ${info.unit}</div>`;
      },
    },
    grid: { left: 64, right: 28, top: 32, bottom: 44 },
    xAxis: {
      type: 'category',
      data: labels,
      axisLabel: { color: MUTED },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    yAxis: {
      type: 'value',
      name: info.unit,
      nameTextStyle: { color: MUTED },
      axisLabel: { color: MUTED },
      splitLine: { lineStyle: { color: GRID } },
    },
    series: [{
      type: 'bar' as const,
      data: trends[metric],
      barMaxWidth: 44,
      itemStyle: { color: info.color, borderRadius: [5, 5, 0, 0], opacity: 0.85 },
    }],
  });
}

export type CatTrendMetric = 'story_count' | 'avg_points' | 'avg_comments' | 'comments_sum' | 'points_sum';

export function renderCategoryTrend(
  el: HTMLElement,
  trends: Trends7d,
  catIds: string[],
  metric: CatTrendMetric,
): void {
  const labels = trends.dates.map((d) => d.slice(5));
  const series = catIds
    .filter((cid) => trends.by_category[cid])
    .map((cid, idx) => ({
      name: trends.by_category[cid].name,
      type: 'line' as const,
      smooth: false,
      showSymbol: true,
      symbolSize: 7,
      lineStyle: { width: 2.5 },
      itemStyle: { color: PALETTE[idx % PALETTE.length] },
      data: trends.by_category[cid][metric],
      connectNulls: false,
    }));
  mountChart(el, {
    tooltip: { ...baseTooltip(), trigger: 'axis' },
    legend: { bottom: 0, textStyle: { color: MUTED, fontSize: 11 }, type: 'scroll' },
    grid: { left: 56, right: 24, top: 28, bottom: 64 },
    xAxis: {
      type: 'category',
      data: labels,
      boundaryGap: false,
      axisLabel: { color: MUTED },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    yAxis: {
      type: 'value',
      scale: true,
      axisLabel: { color: MUTED },
      splitLine: { lineStyle: { color: GRID } },
    },
    series,
  });
}

export function renderHighDiscussionCompare(el: HTMLElement, list: StoryEntry[]): void {
  const top = list.slice(0, 10).reverse();
  mountChart(el, {
    tooltip: { ...baseTooltip(), trigger: 'axis' },
    legend: { bottom: 0, textStyle: { color: MUTED } },
    grid: { left: 150, right: 32, top: 24, bottom: 52 },
    xAxis: {
      type: 'value',
      axisLabel: { color: MUTED },
      splitLine: { lineStyle: { color: GRID } },
    },
    yAxis: {
      type: 'category',
      data: top.map((s) => (s.title.length > 22 ? s.title.slice(0, 21) + '…' : s.title)),
      axisLabel: { color: TEXT, fontSize: 11 },
      axisLine: { lineStyle: { color: '#334155' } },
    },
    series: [
      { name: 'Comments', type: 'bar', data: top.map((s) => s.comments), itemStyle: { color: '#38BDF8' } },
      { name: 'Points', type: 'bar', data: top.map((s) => s.points), itemStyle: { color: '#F97316' } },
    ],
  });
}
