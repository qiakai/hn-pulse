import type { Dashboard, StoriesIndex } from './types';
import { RawGitHubHistoryProvider, type HistoryDataProvider } from './history-provider';

const DATA_BASE = `${import.meta.env.BASE_URL}data`;

async function fetchJson<T>(url: string): Promise<T> {
  const resp = await fetch(url, { cache: 'no-cache' });
  if (!resp.ok) {
    throw new Error(`请求 ${url} 失败：HTTP ${resp.status}`);
  }
  return (await resp.json()) as T;
}

let dashPromise: Promise<Dashboard> | null = null;
let indexPromise: Promise<StoriesIndex> | null = null;
let historyProviderPromise: Promise<HistoryDataProvider> | null = null;

export interface PublicHistoryConfig {
  base_url: string;
  repo: string;
  branch: string;
  manifest_path: string;
  retention_days: Record<string, number>;
  generated_at: number;
}

export function loadDashboard(): Promise<Dashboard> {
  if (!dashPromise) {
    dashPromise = fetchJson<Dashboard>(`${DATA_BASE}/dashboard.json`).catch((e) => {
      dashPromise = null;
      throw e;
    });
  }
  return dashPromise;
}

export function loadStoriesIndex(): Promise<StoriesIndex> {
  if (!indexPromise) {
    indexPromise = fetchJson<StoriesIndex>(`${DATA_BASE}/stories-index.json`).catch((e) => {
      indexPromise = null;
      throw e;
    });
  }
  return indexPromise;
}

export function getHistoryProvider(): Promise<HistoryDataProvider> {
  if (!historyProviderPromise) {
    historyProviderPromise = fetchJson<PublicHistoryConfig>(`${DATA_BASE}/history-config.json`).then((cfg) => {
      return new RawGitHubHistoryProvider({
        baseUrl: cfg.base_url,
        manifestPath: cfg.manifest_path || 'manifest/index.json',
        maxCommentDatesPerStory: 4,
        schemaVersion: 2,
      });
    }).catch((e) => {
      historyProviderPromise = null;
      throw e;
    });
  }
  return historyProviderPromise;
}

export function drawSvgUrl(file: string): string {
  return `${import.meta.env.BASE_URL}${file.replace(/^\/+/, '')}`;
}
