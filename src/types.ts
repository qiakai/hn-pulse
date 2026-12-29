export interface WindowGrowth {
  value: number | null;
  window_hours: number;
  baseline_at: number | null;
  current_at: number;
  span_hours?: number;
  observed_hours?: number;
  reason: string | null;
}

export interface StoryEntry {
  id: number;
  title: string;
  url: string;
  domain: string;
  hn_url: string;
  by: string;
  type: string;
  created_at: number | null;
  first_seen_at?: number | null;
  last_seen_at?: number | null;
  points: number;
  comments: number;
  top_level_count: number;
  comments_per_point: number;
  age_hours: number | null;
  categories: string[];
  category_names: string[];
  matched_keywords: Record<string, string[]>;
  comment_growth_1h: number | null;
  comment_growth_6h: number | null;
  comment_growth_24h: number | null;
  points_growth_1h: number | null;
  points_growth_6h: number | null;
  points_growth_24h: number | null;
  points_per_hour: number | null;
  comments_per_hour: number | null;
  rate_window: string | null;
  rate_span_hours: number | null;
  sustained_windows_observed: number;
  sustained_active_windows: number;
  sustained_qualifies: boolean;
  topstories_rank: number | null;
  deleted: boolean;
  dead: boolean;
  has_comments_data: boolean;
  windows?: Record<string, WindowGrowth>;
  points_windows?: Record<string, WindowGrowth>;
  observed_hours?: number;
}

export interface CategoryStat {
  id: string;
  name: string;
  description: string;
  story_count: number;
  points_sum: number;
  comments_sum: number;
  avg_points: number;
  avg_comments: number;
  comment_growth_6h_sum: number | null;
  comment_growth_6h_coverage: number;
  comment_growth_24h_sum: number | null;
  comment_growth_24h_coverage: number;
  heating_stories_count: number | null;
}

export interface CategoryCatalogItem {
  id: string;
  name: string;
  description: string;
}

export interface Trends7d {
  dates: string[];
  target_days: number;
  available_days: number;
  story_count: number[];
  new_story_count: number[];
  points_sum: number[];
  comments_sum: number[];
  comments_delta_sum: number[];
  by_category: Record<string, {
    name: string;
    story_count: number[];
    points_sum: number[];
    comments_sum: number[];
    avg_points: number[];
    avg_comments: number[];
  }>;
}

export interface DrawManifestItem {
  id: string;
  title: string;
  kind: string;
  file: string;
  explore_url: string | null;
  caption: string;
  source: string;
  updated_at: number;
  renderer: string;
  data_values?: number[];
}

export interface RulesMeta {
  high_discussion_min_comments: number;
  high_discussion_max_age_hours: number;
  sustained_window_hours: number;
  sustained_min_windows_observed: number;
  sustained_min_active_windows: number;
  sustained_min_comment_delta: number;
  sustained_min_points_delta: number;
  heating_comment_delta_6h: number;
  max_comment_depth: number;
  max_comments_per_story: number;
}

export interface MetaBlock {
  generated_at: number;
  last_collect_at: number | null;
  last_run_status: string;
  last_error: string | null;
  consecutive_failures: number;
  last_mode: string | null;
  collect_summary: Record<string, unknown> | null;
  active_pool_size: number;
  max_observed_span_hours: number;
  growth_coverage: Record<string, { eligible: number; insufficient: number; total: number }>;
  rules: RulesMeta;
  sustained_max_windows_observed: number;
  categories_catalog: CategoryCatalogItem[];
}

export interface Dashboard {
  schema_version: number;
  overview: {
    date_utc: string;
    story_count: number;
    today_observed_count: number;
    comments_sum: number;
    points_sum: number;
    active_category_count: number;
    heating_category_count: number | null;
    heating_threshold_6h: number;
    six_h_window_ready: boolean;
  };
  boards: {
    composite: StoryEntry[];
    most_commented: StoryEntry[];
    comment_growth: Record<string, StoryEntry[]>;
    points_growth: Record<string, StoryEntry[]>;
    high_discussion: StoryEntry[];
    sustained: StoryEntry[];
  };
  growth_coverage: Record<string, { eligible: number; insufficient: number; total: number }>;
  sustained_max_windows_observed: number;
  category_stats: CategoryStat[];
  trends_7d: Trends7d;
  scatter_points: { id: number; points: number; comments: number }[];
  meta: MetaBlock;
  draw_manifest: DrawManifestItem[];
  rules_text: Record<string, string>;
}

export interface StoriesIndex {
  schema_version: number;
  generated_at: number;
  categories: CategoryCatalogItem[];
  stories: StoryEntry[];
}

export interface CommentNode {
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

export interface CommentsBundle {
  updated_at: number;
  story_descendants: number;
  top_kids_order: number[];
  truncated: boolean;
  budget_exhausted: boolean;
  fetched_count: number;
  comments: CommentNode[];
}

export interface RelatedItem {
  id: number;
  title: string;
  url: string;
  hn_url: string;
  points: number;
  comments: number;
  created_at: number | null;
  source: string;
  reason?: string;
  by?: string;
  query?: string;
}

export interface StoryDetailBundle {
  schema_version: number;
  story: StoryEntry;
  series: [number, number, number][];
  comments_bundle: CommentsBundle | null;
  related_local: RelatedItem[];
  related_external: RelatedItem[];
  draw_chart: DrawManifestItem | null;
  generated_at: number;
}
