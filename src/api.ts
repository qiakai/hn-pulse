import type { Dashboard, StoriesIndex, StoryDetailBundle } from './types';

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
const detailCache = new Map<number, Promise<StoryDetailBundle>>();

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

export function loadStoryDetail(id: number): Promise<StoryDetailBundle> {
  let p = detailCache.get(id);
  if (!p) {
    p = fetchJson<StoryDetailBundle>(`${DATA_BASE}/stories/${id}.json`).catch((e) => {
      detailCache.delete(id);
      throw e;
    });
    detailCache.set(id, p);
  }
  return p;
}

export function drawSvgUrl(file: string): string {
  return `${import.meta.env.BASE_URL}${file.replace(/^\/+/, '')}`;
}
