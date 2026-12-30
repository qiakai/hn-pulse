import assert from 'node:assert/strict';
import { RawGitHubHistoryProvider, HistoryDataError } from '../src/history-provider.ts';

const BASE = 'https://raw.githubusercontent.com/qiakai/hn-pulse-data/main';

const files: Record<string, unknown> = {
  'manifest/index.json': {
    schema_version: 2, updated_at: 1798600000, repo: 'qiakai/hn-pulse-data', branch: 'main',
    retention_policy: { comments_days: 30, snapshots_days: 180, daily_rankings_days: 180, daily_stats_days: null },
    date_ranges: {
      snapshots: { start_date: '2026-12-29', end_date: '2026-12-30' },
      comments: { start_date: '2026-12-29', end_date: '2026-12-30' },
      daily_stats: { start_date: '2026-11-30', end_date: '2026-12-29' },
      daily_rankings: { start_date: '2026-12-29', end_date: '2026-12-29' },
    },
    counts: { article_indexed_stories: 3, snapshot_points: 10, unique_comment_records: 2, indexed_files: 10 },
    files_by_month_index: {
      '2026-11': 'manifest/files/files-2026-11.json',
      '2026-12': 'manifest/files/files-2026-12.json',
    },
    article_index_by_month: {
      '2026-12': { path: 'manifest/articles/2026-12.json', min_id: 100, max_id: 105, count: 3 },
    },
  },
  'manifest/files/files-2026-11.json': {
    schema_version: 2, month: '2026-11',
    files: [{ path: 'daily/2026/11.json', type: 'daily_stats' }],
  },
  'manifest/files/files-2026-12.json': {
    schema_version: 2, month: '2026-12',
    files: [{ path: 'daily/2026/12.json', type: 'daily_stats' }],
  },
  'manifest/articles/2026-12.json': {
    schema_version: 2, month: '2026-12', min_id: 100, max_id: 105,
    articles: {
      '100': {
        history_path: 'article-history/2026/12/bucket-36.json',
        comment_dates: ['2026-12-29', '2026-12-30'],
        comment_summary: { stored_total: 2, status: 'ok' },
      },
      '101': {
        history_path: 'article-history/2026/12/bucket-37.json',
        comment_dates: [],
        comment_summary: { stored_total: 42, status: 'ok', latest_fetched_at: 1798500000, story_descendants: 100, coverage_ratio: 0.42 },
      },
    },
  },
  'article-history/2026/12/bucket-36.json': {
    schema_version: 2, bucket: 36,
    stories: {
      '100': {
        story_meta: { id: 100, title: 'Test Article 100' },
        story: { id: 100, title: 'Test Article 100', windows: {} },
        series: [[1798500000, 50, 10], [1798503600, 60, 15]],
        snapshot_count: 2, comment_summary: null, related_external: [{ id: 77, title: 'Rel' }], updated_at: 1798503600,
      },
    },
  },
  'comments/2026/12/29.json': {
    schema_version: 2, date: '2026-12-29',
    fetches: { '100': [{ fetched_at: 1798500100, status: 'partial_failed', story_descendants: 10, top_kids: [501], coverage_ratio: 0.4, truncated: true, failed_count: 2 }] },
    comments: {
      '500': { id: 500, story_id: 100, parent: 100, text: 'parent', author: 'a', time: 1798490000, depth: 0, kids: [501], deleted: false, dead: false, story_ids: [100] },
      '501': { id: 501, story_id: 100, parent: 500, text: 'child', author: 'b', time: 1798490100, depth: 1, kids: [], deleted: false, dead: false, story_ids: [100] },
    },
  },
  'comments/2026/12/30.json': {
    schema_version: 2, date: '2026-12-30',
    fetches: { '100': [{ fetched_at: 1798590000, status: 'ok', story_descendants: 10, top_kids: [501], coverage_ratio: 0.5, truncated: true, failed_count: 0 }] },
    comments: {
      // Deliberate cross-shard repeat of 501 must be deduped in provider
      '501': { id: 501, story_id: 100, parent: 500, text: 'child', author: 'b', time: 1798490100, depth: 1, kids: [], deleted: false, dead: false, story_ids: [100] },
      '502': { id: 502, story_id: 100, parent: 100, text: 'another', author: 'c', time: 1798590000, depth: 0, kids: [], deleted: false, dead: false, story_ids: [100] },
    },
  },
  'daily/2026/11.json': {
    schema_version: 2, month: '2026-11',
    days: { '2026-11-30': { date: '2026-11-30', story_count: 11, comments_sum: 100, points_sum: 200 } },
  },
  'daily/2026/12.json': {
    schema_version: 2, month: '2026-12',
    days: {
      '2026-12-29': { date: '2026-12-29', story_count: 29, comments_sum: 290, points_sum: 580 },
      '2026-12-30': { date: '2026-12-30', story_count: 30, comments_sum: 300, points_sum: 600 },
    },
  },
  'rankings/daily/2026/12/29.json': {
    schema_version: 2, date: '2026-12-29', generated_at: 1798550000,
    boards: { composite: [{ id: 100, title: 'Test Article 100', points: 60, comments: 15 }] },
  },
};

const callLog: string[] = [];

function makeMockFetch(overrides?: Record<string, '404' | 'network' | 'bad_schema'>) {
  const map = { ...files };
  if (overrides) {
    for (const [k, mode] of Object.entries(overrides)) {
      if (mode === 'bad_schema') map[k] = { ...(map[k] as object), schema_version: 99 };
    }
  }
  return async (url: string): Promise<Response> => {
    callLog.push(url);
    const rel = url.replace(`${BASE}/`, '');
    if (overrides?.[rel] === 'network') {
      throw new TypeError('simulated network down');
    }
    if (overrides?.[rel] === '404' || !(rel in map)) {
      return new Response('not found', { status: 404 });
    }
    return new Response(JSON.stringify(map[rel]), { status: 200 });
  };
}

function countRelCalls(relSubstr: string): number {
  return callLog.filter((u) => u.includes(relSubstr)).length;
}

async function main() {
  // 1. Cache & repeated calls dedup
  const p = new RawGitHubHistoryProvider({ baseUrl: BASE }, makeMockFetch());
  await p.getAvailableDateRange();
  await p.getAvailableDateRange();
  assert.equal(countRelCalls('manifest/index.json'), 1, 'root manifest cached');

  const h1 = await p.getArticleHistory(100);
  assert.equal(h1.entry.series.length, 2);
  const callsBeforeSecondH = callLog.length;
  await p.getArticleHistory(100);
  assert.equal(callLog.length - callsBeforeSecondH, 0, 'second getArticleHistory makes zero network calls (index + bucket cached)');

  const c1 = await p.getComments(100);
  assert.equal(c1.expired, false);
  assert.equal(c1.bundle.fetched_count, 3, 'comments 500, 501, 502 deduped across shards');
  assert.equal(c1.bundle.status, 'ok', 'latest fetch status used');
  assert.equal(c1.bundle.coverage_ratio, 0.5);
  const callsBeforeSecondC = callLog.length;
  await p.getComments(100);
  assert.equal(callLog.length - callsBeforeSecondC, 0, 'repeated getComments cached');
  assert.equal(countRelCalls('comments/2026/12/'), 2, 'only 2 comment shard files fetched for article, reused from cache');

  // 2. Expired comments must not be reported as zero
  const expiredRes = await p.getComments(101);
  assert.equal(expiredRes.expired, true);
  assert.equal(expiredRes.bundle.fetched_count, 42, 'expired summary preserves stored_total=42, not 0');
  assert.equal(countRelCalls('comments/'), 2, 'expired check did not fetch extra comment files');

  // 3. Multi-date query across months: bounded file count + missing dates explicit
  callLog.length = 0;
  const ds = await p.getDailyStats('2026-11-29', '2026-12-30');
  assert.equal(ds.days.length, 3);
  assert.ok(ds.missing_dates.includes('2026-11-29') && ds.missing_dates.includes('2026-12-28'), 'missing days listed explicitly');
  const dailyFileCalls = callLog.filter((u) => u.includes('/daily/2026/')).length;
  assert.equal(dailyFileCalls, 2, 'cross-month range fetched exactly 2 monthly daily files');
  const beforeRepeatDs = callLog.length;
  await p.getDailyStats('2026-11-29', '2026-12-30');
  assert.equal(callLog.length - beforeRepeatDs, 0, 'repeat range query hits cache with 0 new requests');

  // 4. Ranking history + 404 kind + rejection not cached permanently
  const rk = await p.getRankingHistory('2026-12-29');
  assert.equal(rk.retention_days, 180);
  assert.equal(rk.boards.composite.length, 1);

  const p404 = new RawGitHubHistoryProvider({ baseUrl: BASE }, makeMockFetch({ 'rankings/daily/2020/01/01.json': '404' }));
  let errKind = '';
  try { await p404.getRankingHistory('2020-01-01'); } catch (e) { errKind = (e as HistoryDataError).kind; }
  assert.equal(errKind, 'not_found');
  const c404First = p404.getFetchStats().fetch_calls;
  try { await p404.getRankingHistory('2026-12-29'); } catch {}
  assert.ok(p404.getFetchStats().fetch_calls > c404First, 'successful request after 404 works');

  // Missing article id -> not_found, bounded probes
  try {
    await p.getArticleHistory(999999);
    assert.fail('expected not_found');
  } catch (e) {
    assert.equal((e as HistoryDataError).kind, 'not_found');
  }

  // 5. Fault injection: format mismatch, network unavailable, and homepage independence (allSettled)
  const pBad = new RawGitHubHistoryProvider({ baseUrl: BASE }, makeMockFetch({ 'article-history/2026/12/bucket-36.json': 'bad_schema' }));
  try {
    await pBad.getArticleHistory(100);
    assert.fail('expected format_mismatch');
  } catch (e) {
    assert.equal((e as HistoryDataError).kind, 'format_mismatch');
  }

  const pNet = new RawGitHubHistoryProvider({ baseUrl: BASE }, makeMockFetch({ 'manifest/index.json': 'network' }));
  let netKind = '';
  try { await pNet.getAvailableDateRange(); } catch (e) { netKind = (e as HistoryDataError).kind; }
  assert.equal(netKind, 'unavailable');

  const dashboardSimulated = Promise.resolve({ stories: [1, 2, 3] });
  const settled = await Promise.allSettled([dashboardSimulated, pNet.getArticleHistory(100)]);
  assert.equal(settled[0].status, 'fulfilled', 'latest main-repo dashboard resolves independently of history repo failure');
  assert.equal(settled[1].status, 'rejected');

  // Invalid inputs
  try {
    await p.getDailyStats('2026-12-30', '2026-12-01');
    assert.fail('expected invalid_input');
  } catch (e) {
    assert.equal((e as HistoryDataError).kind, 'invalid_input');
  }

  const stats = p.getFetchStats();
  console.log('HistoryDataProvider tests ALL PASSED');
  console.log('Provider fetch metrics:', JSON.stringify(stats));
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
