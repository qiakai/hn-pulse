// Self-contained HistoryDataProvider (no relative imports so Node 24 native TS can execute tests directly).
// Unified interface for reading historical data from hn-pulse-data. To migrate to Cloudflare R2 in the future,
// implement this interface against R2 URLs; business views depend only on the interface + config baseUrl.

export type HistoryErrorKind = 'not_found' | 'unavailable' | 'http_error' | 'format_mismatch' | 'invalid_input';

export class HistoryDataError extends Error {
  kind: HistoryErrorKind;
  status: number | undefined;
  path: string | undefined;

  constructor(kind: HistoryErrorKind, message: string, status?: number, path?: string) {
    super(message);
    this.name = 'HistoryDataError';
    this.kind = kind;
    this.status = status;
    this.path = path;
  }
}

export interface HistoryProviderConfig {
  baseUrl: string;
  manifestPath?: string;
  maxCommentDatesPerStory?: number;
  schemaVersion?: number;
  rootManifestTtlMs?: number;
}

export interface HistoryDataProvider {
  getArticleHistory(storyId: number): Promise<ArticleHistoryResult>;
  getDailyStats(startDate: string, endDate: string): Promise<DailyStatsResult>;
  getRankingHistory(date: string): Promise<RankingHistoryResult>;
  getComments(storyId: number): Promise<CommentsHistoryResult>;
  getAvailableDateRange(): Promise<AvailableDateRangeResult>;
}

export interface ProviderFetchStats {
  fetch_calls: number;
  cache_hits: number;
  bytes_downloaded: number;
  unique_urls_requested: number;
}

export interface AvailableDateRangeResult {
  repo: string;
  branch: string;
  updated_at: number;
  retention_policy: Record<string, number | null>;
  date_ranges: Record<string, { start_date: string | null; end_date: string | null }>;
  counts: Record<string, number>;
}

export interface ArticleHistoryEntry {
  story_meta: Record<string, unknown>;
  story: Record<string, unknown> & {
    id?: number;
    title?: string;
    windows?: Record<string, { value: number | null; baseline_at?: number | null; span_hours?: number; observed_hours?: number; reason?: string | null }>;
    points_windows?: Record<string, { value: number | null }>;
  };
  series: [number, number, number][];
  snapshot_count: number;
  comment_summary: Record<string, unknown> | null;
  related_external: Array<Record<string, unknown>>;
  updated_at: number;
}

export interface ArticleHistoryResult {
  story_id: number;
  found: true;
  entry: ArticleHistoryEntry;
  source_url: string;
  updated_at: number;
  available_range: { start_date: string | null; end_date: string | null } | null;
}

export interface DailyStatsItem {
  date: string;
  story_count?: number;
  new_story_count?: number;
  points_sum?: number;
  comments_sum?: number;
  comments_delta_sum?: number;
  categories?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface DailyStatsResult {
  requested_range: { startDate: string; endDate: string };
  available_range: { start_date: string | null; end_date: string | null } | null;
  days: DailyStatsItem[];
  missing_dates: string[];
  retention_note: string;
  updated_at: number;
}

export interface RankingHistoryResult {
  date: string;
  generated_at: number;
  boards: Record<string, unknown>;
  retention_days: number | null;
  source_url: string;
}

export interface CommentHistoryItem {
  id: number;
  author: string;
  text: string;
  text_truncated?: boolean;
  time: number | null;
  parent: number;
  kids: number[];
  depth: number;
  deleted: boolean;
  dead: boolean;
}

export interface CommentsHistoryResult {
  expired: boolean;
  never_fetched?: boolean;
  bundle: {
    updated_at: number | null;
    story_descendants: number | null;
    top_kids_order: number[];
    truncated: boolean;
    fetched_count: number;
    status: string;
    coverage_ratio: number | null;
    comments: CommentHistoryItem[];
    comment_dates_loaded: string[];
    comment_dates_available: string[];
    partial_errors: string[];
    comment_stats_note?: string;
  };
  summary: Record<string, unknown> | null;
  retention_days: number;
  updated_at: number | null;
}

type FetchLike = (url: string, init?: RequestInit) => Promise<Response>;

interface MonthFileEntry {
  path: string;
  type: string;
  start_date?: string | null;
  end_date?: string | null;
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export class RawGitHubHistoryProvider implements HistoryDataProvider {
  config: HistoryProviderConfig;
  private fetchImpl: FetchLike;
  private cache = new Map<string, Promise<unknown>>();
  private rootCacheAt = 0;
  private stats: ProviderFetchStats = { fetch_calls: 0, cache_hits: 0, bytes_downloaded: 0, unique_urls_requested: 0 };
  private uniqueUrls = new Set<string>();
  private base: string;
  private schemaVer: number;
  private maxCommentDates: number;

  constructor(config: HistoryProviderConfig, fetchImpl?: FetchLike) {
    if (!config || !config.baseUrl) throw new HistoryDataError('invalid_input', 'HistoryDataProvider baseUrl missing');
    this.config = config;
    this.base = config.baseUrl.replace(/\/+$/, '');
    this.schemaVer = config.schemaVersion || 2;
    this.maxCommentDates = config.maxCommentDatesPerStory || 4;
    this.fetchImpl = fetchImpl || ((url, init) => fetch(url, init));
  }

  getFetchStats(): ProviderFetchStats {
    return { ...this.stats };
  }

  private _url(path: string): string {
    return `${this.base}/${path.replace(/^\/+/, '')}`;
  }

  private async _fetchJson<T>(path: string, isRoot = false): Promise<T> {
    const url = this._url(path);
    const ttl = this.config.rootManifestTtlMs ?? 60000;
    if (isRoot && this.rootCacheAt && Date.now() - this.rootCacheAt > ttl) {
      this.cache.delete(url);
    }
    const hit = this.cache.get(url);
    if (hit) {
      this.stats.cache_hits += 1;
      return (await hit) as T;
    }

    this.stats.fetch_calls += 1;
    if (!this.uniqueUrls.has(url)) {
      this.uniqueUrls.add(url);
      this.stats.unique_urls_requested += 1;
    }

    const p = (async () => {
      let resp: Response;
      try {
        resp = await this.fetchImpl(url, { cache: 'default' });
      } catch (e) {
        throw new HistoryDataError('unavailable', `历史数据仓库网络不可达：${(e as Error).message}`, undefined, path);
      }
      if (!resp.ok) {
        if (resp.status === 404) {
          throw new HistoryDataError('not_found', `历史数据文件不存在 (HTTP 404)：${path}`, 404, path);
        }
        throw new HistoryDataError('http_error', `历史数据请求失败 HTTP ${resp.status}：${path}`, resp.status, path);
      }
      const text = await resp.text();
      this.stats.bytes_downloaded += text.length;
      try {
        return JSON.parse(text) as T;
      } catch {
        throw new HistoryDataError('format_mismatch', `历史数据 JSON 解析失败：${path}`, resp.status, path);
      }
    })();

    this.cache.set(url, p);
    if (isRoot) this.rootCacheAt = Date.now();
    p.catch(() => {
      if (this.cache.get(url) === p) {
        this.cache.delete(url);
      }
    });
    return p;
  }

  private _checkDocSchema(doc: unknown, path: string): void {
    if (!doc || typeof doc !== 'object' || (doc as { schema_version?: number }).schema_version !== this.schemaVer) {
      throw new HistoryDataError('format_mismatch', `历史数据 schema_version 不匹配（期望 ${this.schemaVer}）：${path}`, undefined, path);
    }
  }

  private async _rootManifest(): Promise<Record<string, unknown>> {
    const p = (this.config.manifestPath || 'manifest/index.json');
    const doc = await this._fetchJson<Record<string, unknown>>(p, true);
    this._checkDocSchema(doc, p);
    return doc;
  }

  private _toArrayRange(obj: unknown): { start_date: string | null; end_date: string | null } | null {
    if (!obj || typeof obj !== 'object') return null;
    const o = obj as { start_date?: string | null; end_date?: string | null };
    return { start_date: o.start_date ?? null, end_date: o.end_date ?? null };
  }

  private async _findArticleIndexEntry(storyId: number): Promise<{ entry: Record<string, unknown>; month: string } | null> {
    if (!Number.isInteger(storyId) || storyId <= 0) {
      throw new HistoryDataError('invalid_input', `无效文章 ID：${storyId}`);
    }
    const root = await this._rootManifest();
    const byMonth = (root.article_index_by_month || {}) as Record<string, { path: string; min_id: number | null; max_id: number | null; count?: number }>;
    const candidates = Object.entries(byMonth).sort((a, b) => {
      const aMatch = a[1].min_id !== null && a[1].max_id !== null && storyId >= a[1].min_id && storyId <= a[1].max_id ? 0 : 1;
      const bMatch = b[1].min_id !== null && b[1].max_id !== null && storyId >= b[1].min_id && storyId <= b[1].max_id ? 0 : 1;
      return aMatch - bMatch;
    });

    const matching = candidates.filter(([, info]) => info.min_id !== null && info.max_id !== null && storyId >= info.min_id && storyId <= info.max_id);
    const fallbackOthers = candidates.filter(([m]) => !matching.some(([mm]) => mm === m)).slice(0, 3);
    for (const [monthKey, info] of [...matching.map((x) => [x[0], x[1]] as const), ...fallbackOthers]) {
      const ai = await this._fetchJson<Record<string, unknown>>(info.path);
      this._checkDocSchema(ai, info.path);
      const arts = (ai.articles || {}) as Record<string, Record<string, unknown>>;
      if (arts[String(storyId)]) {
        return { entry: arts[String(storyId)], month: monthKey };
      }
    }
    return null;
  }

  async getAvailableDateRange(): Promise<AvailableDateRangeResult> {
    const root = await this._rootManifest();
    const ranges = (root.date_ranges || {}) as Record<string, { start_date: string | null; end_date: string | null }>;
    return {
      repo: String(root.repo || ''),
      branch: String(root.branch || 'main'),
      updated_at: Number(root.updated_at || 0),
      retention_policy: (root.retention_policy || {}) as Record<string, number | null>,
      date_ranges: ranges,
      counts: (root.counts || {}) as Record<string, number>,
    };
  }

  async getArticleHistory(storyId: number): Promise<ArticleHistoryResult> {
    const found = await this._findArticleIndexEntry(storyId);
    if (!found) {
      throw new HistoryDataError('not_found', `文章 ${storyId} 不在历史文章索引中（可能未被追踪过）`, 404);
    }
    const historyPath = String(found.entry.history_path || '');
    if (!historyPath) {
      throw new HistoryDataError('not_found', `文章 ${storyId} 尚无历史曲线汇总文件`, 404);
    }
    const doc = await this._fetchJson<Record<string, unknown>>(historyPath);
    this._checkDocSchema(doc, historyPath);
    const stories = (doc.stories || {}) as Record<string, ArticleHistoryEntry>;
    const entry = stories[String(storyId)];
    if (!entry || !Array.isArray(entry.series)) {
      throw new HistoryDataError('format_mismatch', `历史曲线桶文件缺少文章 ${storyId} 数据`, undefined, historyPath);
    }
    const root = await this._rootManifest();
    const dr = root.date_ranges as Record<string, { start_date: string | null; end_date: string | null }> | undefined;
    return {
      story_id: storyId,
      found: true,
      entry,
      source_url: this._url(historyPath),
      updated_at: Number(entry.updated_at || root.updated_at || 0),
      available_range: this._toArrayRange(dr?.snapshots),
    };
  }

  async getComments(storyId: number): Promise<CommentsHistoryResult> {
    const root = await this._rootManifest();
    const retPolicy = (root.retention_policy || {}) as Record<string, number | null>;
    const commentDays = retPolicy.comments_days ?? 30;

    const found = await this._findArticleIndexEntry(storyId);
    if (!found) {
      throw new HistoryDataError('not_found', `文章 ${storyId} 不在历史文章索引中`, 404);
    }
    const allDates = Array.isArray(found.entry.comment_dates) ? (found.entry.comment_dates as string[]) : [];
    const summary = (found.entry.comment_summary as Record<string, unknown>) || null;

    if (allDates.length === 0) {
      if (summary) {
        return {
          expired: true,
          bundle: {
            updated_at: Number(summary.latest_fetched_at || 0) || null,
            story_descendants: summary.story_descendants !== undefined ? Number(summary.story_descendants) : null,
            top_kids_order: (summary.top_kids as number[]) || [],
            truncated: Boolean(summary.truncated),
            fetched_count: Number(summary.stored_total || 0),
            status: String(summary.status || 'expired'),
            coverage_ratio: summary.coverage_ratio !== undefined ? (summary.coverage_ratio as number | null) : null,
            comments: [],
            comment_dates_loaded: [],
            comment_dates_available: [],
            partial_errors: [],
          },
          summary,
          retention_days: commentDays,
          updated_at: Number(summary.latest_fetched_at || 0) || null,
        };
      }
      return {
        expired: false,
        never_fetched: true,
        bundle: {
          updated_at: null,
          story_descendants: null,
          top_kids_order: [],
          truncated: false,
          fetched_count: 0,
          status: 'never_fetched',
          coverage_ratio: null,
          comments: [],
          comment_dates_loaded: [],
          comment_dates_available: [],
          partial_errors: [],
          comment_stats_note: '尚未抓取该文章的评论样本。该标记不代表评论数为 0。',
        },
        summary: null,
        retention_days: commentDays,
        updated_at: null,
      };
    }

    const sortedDates = [...allDates].sort();
    const loadDates = sortedDates.slice(-this.maxCommentDates);
    const shardDocs = await Promise.allSettled(
      loadDates.map((ds) => {
        const [y, m, d] = ds.split('-');
        return this._fetchJson<Record<string, unknown>>(`comments/${y}/${m}/${d}.json`).then((doc) => {
          this._checkDocSchema(doc, `comments/${y}/${m}/${d}.json`);
          return { ds, doc };
        });
      }),
    );

    const partialErrors: string[] = [];
    const byId = new Map<number, CommentHistoryItem>();
    const fetchRecs: Array<Record<string, unknown>> = [];

    for (const res of shardDocs) {
      if (res.status === 'rejected') {
        partialErrors.push((res.reason as Error).message);
        continue;
      }
      const { ds, doc } = res.value;
      const fetches = ((doc.fetches || {}) as Record<string, Array<Record<string, unknown>>>)[String(storyId)] || [];
      for (const fr of fetches) fetchRecs.push(fr);
      const comments = (doc.comments || {}) as Record<string, Record<string, unknown>>;
      for (const rec of Object.values(comments)) {
        const sids = (Array.isArray(rec.story_ids) ? rec.story_ids : [rec.story_id]) as number[];
        if (sids.includes(storyId)) {
          const cid = Number(rec.id);
          byId.set(cid, {
            id: cid,
            author: String(rec.author || ''),
            text: String(rec.text || ''),
            text_truncated: Boolean(rec.text_truncated),
            time: rec.time === null || rec.time === undefined ? null : Number(rec.time),
            parent: Number(rec.parent),
            kids: (rec.kids as number[]) || [],
            depth: Number(rec.depth || 0),
            deleted: Boolean(rec.deleted),
            dead: Boolean(rec.dead),
          });
        }
      }
      void ds;
    }

    fetchRecs.sort((a, b) => Number(a.fetched_at || 0) - Number(b.fetched_at || 0));
    const latestFetch = fetchRecs.length ? fetchRecs[fetchRecs.length - 1] : null;

    // If all requested date shards failed to load, report unavailable instead of fake zero
    if (byId.size === 0 && partialErrors.length === loadDates.length) {
      throw new HistoryDataError('unavailable', `评论历史分片全部加载失败：${partialErrors[0] || ''}`);
    }

    return {
      expired: false,
      bundle: {
        updated_at: latestFetch ? Number(latestFetch.fetched_at || 0) : null,
        story_descendants: latestFetch && latestFetch.story_descendants !== undefined ? Number(latestFetch.story_descendants) : summary && summary.story_descendants !== undefined ? Number(summary.story_descendants) : null,
        top_kids_order: (latestFetch && Array.isArray(latestFetch.top_kids) ? latestFetch.top_kids : []) as number[],
        truncated: latestFetch ? Boolean(latestFetch.truncated) || partialErrors.length > 0 : true,
        fetched_count: byId.size,
        status: latestFetch ? String(latestFetch.status || 'ok') : 'partial_failed',
        coverage_ratio: latestFetch && latestFetch.coverage_ratio !== undefined ? (latestFetch.coverage_ratio as number | null) : null,
        comments: Array.from(byId.values()),
        comment_dates_loaded: loadDates,
        comment_dates_available: sortedDates,
        partial_errors: partialErrors,
      },
      summary,
      retention_days: commentDays,
      updated_at: latestFetch ? Number(latestFetch.fetched_at || 0) : null,
    };
  }

  async getDailyStats(startDate: string, endDate: string): Promise<DailyStatsResult> {
    this._validateRange(startDate, endDate);
    const root = await this._rootManifest();
    const filesIdx = (root.files_by_month_index || {}) as Record<string, string>;
    const months = monthsInRange(startDate.slice(0, 7), endDate.slice(0, 7));

    const dailyPaths: string[] = [];
    for (const mKey of months) {
      if (!filesIdx[mKey]) continue;
      const idxDoc = await this._fetchJson<Record<string, unknown>>(filesIdx[mKey]);
      this._checkDocSchema(idxDoc, filesIdx[mKey]);
      const files = (idxDoc.files || []) as MonthFileEntry[];
      for (const f of files) {
        if (f.type === 'daily_stats' && f.path) dailyPaths.push(f.path);
      }
    }

    const merged: Record<string, DailyStatsItem> = {};
    await Promise.all(dailyPaths.map(async (p) => {
      const doc = await this._fetchJson<Record<string, unknown>>(p);
      this._checkDocSchema(doc, p);
      const days = (doc.days || {}) as Record<string, DailyStatsItem>;
      for (const [ds, item] of Object.entries(days)) {
        if (ds >= startDate && ds <= endDate) merged[ds] = { ...item, date: ds };
      }
    }));

    const allDates = listDatesInRange(startDate, endDate);
    const missing = allDates.filter((d) => !(d in merged));
    const dr = (root.date_ranges as Record<string, { start_date: string | null; end_date: string | null }> | undefined)?.daily_stats || null;
    return {
      requested_range: { startDate, endDate },
      available_range: this._toArrayRange(dr),
      days: Object.keys(merged).sort().map((d) => merged[d]),
      missing_dates: missing,
      retention_note: '每日统计为长期保留数据（无自动删除期限）。无快照观测的日期列为缺失，不以 0 填充。',
      updated_at: Number(root.updated_at || 0),
    };
  }

  async getRankingHistory(date: string): Promise<RankingHistoryResult> {
    if (!DATE_RE.test(date)) {
      throw new HistoryDataError('invalid_input', `日期格式应为 YYYY-MM-DD：${date}`);
    }
    const root = await this._rootManifest();
    const [y, m, d] = date.split('-');
    const path = `rankings/daily/${y}/${m}/${d}.json`;
    const doc = await this._fetchJson<Record<string, unknown>>(path);
    this._checkDocSchema(doc, path);
    const retPolicy = (root.retention_policy || {}) as Record<string, number | null>;
    return {
      date,
      generated_at: Number(doc.generated_at || 0),
      boards: (doc.boards || {}) as Record<string, unknown>,
      retention_days: retPolicy.daily_rankings_days ?? null,
      source_url: this._url(path),
    };
  }

  private _validateRange(startDate: string, endDate: string): void {
    if (!DATE_RE.test(startDate) || !DATE_RE.test(endDate)) {
      throw new HistoryDataError('invalid_input', '起止日期格式应为 YYYY-MM-DD');
    }
    if (startDate > endDate) {
      throw new HistoryDataError('invalid_input', '开始日期不能晚于结束日期');
    }
    const days = listDatesInRange(startDate, endDate).length;
    if (days > 92) {
      throw new HistoryDataError('invalid_input', '单次日期范围查询最多支持 92 天，请缩小范围');
    }
  }
}

function monthsInRange(startMonth: string, endMonth: string): string[] {
  const out: string[] = [];
  let [y, m] = startMonth.split('-').map(Number);
  const [ey, em] = endMonth.split('-').map(Number);
  while (y < ey || (y === ey && m <= em)) {
    out.push(`${y}-${String(m).padStart(2, '0')}`);
    m += 1;
    if (m > 12) { m = 1; y += 1; }
    if (out.length > 24) break;
  }
  return out;
}

function listDatesInRange(startDate: string, endDate: string): string[] {
  const out: string[] = [];
  let cur = Date.parse(`${startDate}T00:00:00Z`);
  const end = Date.parse(`${endDate}T00:00:00Z`);
  while (cur <= end) {
    out.push(new Date(cur).toISOString().slice(0, 10));
    cur += 86400000;
  }
  return out;
}
