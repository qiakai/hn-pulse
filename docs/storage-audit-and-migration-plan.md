# HN Pulse 数据存储架构改造：审查报告与迁移方案

审查日期：2026-12-30。审查对象为实际代码与仓库数据（非 README 推测）。

## 一、现有代码与运行行为审查结论

### 1. 数据生成与读写位置（源码确认）
- **文章基础信息**（`data/stories/YYYY-MM-DD.json`）：由 `collector.py` 调用 `Store.save_stories_batch`（`storage.py`）生成，按 `story_created_at`（HN `time`）所在 UTC 日分片，键为 story ID 的 map。**更新方式为 merge 覆盖同一 story 的可变字段**（`score`、`descendants`、`kids_count`、`last_seen_at`、`feeds` 并集），永不删除旧 story。浏览器**不直接读取**这些文件，只由 Python 分析读取。
- **历史快照**（`data/snapshots/YYYY-MM-DD.json`）：由 `Store.append_snapshots` 在每次采集成功时追加，紧凑元组 `[collected_at, score, descendants, kids_count]`。同一秒幂等覆盖同槽位；距该 story 上一快照小于 `min_snapshot_interval_sec`（默认 900s，workflow_dispatch 可改）跳过。按采集日 UTC 分片，跨 UTC 零点通过同时读昨日+今日分片合并。清理函数 `cleanup_old_snapshots(retention_days=120)` 直接删除整份过期日分片，**只清理快照分片、不清评论**。
- **评论数据**（`data/comments/YYYY-MM-DD.json`）：由 `comments.py` 的 `fetch_comment_tree` + `merge_comment_bundle` 生成。按父文章 `story_created_at` 分片，**每次抓取把整棵已抓评论树与旧列表合并后整包重写该 story 的 bundle**（包括未变化评论的 `text`）。`merge_comment_bundle` 保留旧评论不删除，**没有任何评论过期清理逻辑**。只有 `fetched_count` 与 `truncated`，没有区分“评论数为 0 / 抓取失败 / 文章不存在”的细粒度状态（0 条只对应 bundle 为空，无法区分是没评论还是抓取失败）。
- **追踪池现状**：`collector.py` 按固定 feed 限额（hourly top 200 / best 100 / new 100 / ask 50 / show 50）加上“近 48h 且 score ≥15 的历史追踪文章”组成候选，硬上限 `max_tracked_per_run=550`（daily 900）。**没有独立持久化追踪池、没有 600 上限统一约束、没有明确的非活跃退出/淘汰规则，也没有保证已删除/失效文章停止抓取**。`state.json` 里的 `tracked_ids` 仅保存最近见过的 8,000 个 ID 供参考。
- **评论重点筛选现状**：`_update_comments` 分配固定名额：Top 15 + 1h 增长正的前 10 + 6h 增长正的前 10 + 高讨论候选前 10 + 按评论总数补齐。`高讨论候选` 是按 `Comments / Points` 比值排的。新要求禁止仅凭比值判断、且需结合同年龄相对排名与持续活跃等指标，因此改为显式多因子加权评分并记录评分理由。

### 2. 审计中实测发现的真实数据问题
1. **跨分片重复评论 ID（79 个）**：全库 11,205 条评论记录中唯一评论 ID 为 11,126 个。实测定位到如评论 `51110766` 同时出现在 `data/comments/2026-12-28.json` 的 story `51094394` bundle 和 `2026-12-29.json` 的 story `51104263` bundle 中，且其 `parent` 分别为两个不同 story ID —— 这是 HN 版主合并讨论串导致评论 `parent` 变更，旧代码按 story 分片整树重写，无法跨分片去重。
2. **数据仓库与代码仓库耦合导致的提交膨胀**：每次采集都在主仓库产生 commit（含 `data/comments` 合并重写大文件、`data/analytics/latest.json` 内含重复的 `all_active_entries` 全量数组 1.1 MB）。虽然单文件增量在 Git 内会 delta 压缩，但主仓库工作目录和部署上下文持续背全量原始历史。
3. **快照跨分片查找按 UTC 日 OK，但详情曲线与评论预打包进 Pages**：当前 `export-only`/`run_analytics` 在主仓库生成约 400 个 `public/data/stories/{id}.json`（含快照与评论），每次部署上传约 3 MB 详情包，且非活跃历史文章没有详情包时详情页直接无法查看。
4. **GitHub `schedule` 真实延迟**：过去 24 小时 `schedule` 事件确实自动运行过（如 collect run `52720388441` 于 UTC `09:22:39`、daily run `52698311056` 于 UTC `06:53:20`），但 daily 配置为 UTC `00:27` 却延迟至 `06:53` 才执行——所有窗口指标基于真实快照时间戳而非假定整点间隔计算，这一既有设计经受了真实验证。

### 3. 数据资产清单

当前实测：`data/` 目录 10 个子/文件类型合计 **7.9 MB**；本地 `.git` 目录 **8.6 MB**（pack `2.77 MiB` + loose `5.09 MiB`）；GitHub API 返回主仓库 `size=7893 KB`（约 7.71 MiB）。

| 数据类型 | 分类 | 文件位置 | 生成程序 | 更新频率 | 当前大小（实测） | 前端使用位置 |
|---|---|---|---|---|---|---|
| 文章基础元数据 | 原始采集 + 规则标签 | `data/stories/YYYY-MM-DD.json`（10 个文件，1,506 个唯一 story） | `collector.py` → `Store.save_stories_batch` | 每小时 / 每日 merge 更新可变字段 | 1,131,467 B（1.08 MiB） | 不直接读取；间接由分析写入 `stories-index.json`、榜单与详情包 |
| Points/Comments 快照 | 原始历史（事实） | `data/snapshots/YYYY-MM-DD.json`（2 个文件，3,971 点） | `collector.py` → `Store.append_snapshots` | 每小时（默认最小间隔 900s）追加 | 110,757 B（0.11 MiB） | 不直接读取；间接打入详情包 `series` 画曲线 |
| 评论原文树 | 原始采集（评论内容） | `data/comments/YYYY-MM-DD.json`（10 个文件，127 个 story bundle） | `comments.py` → `merge_comment_bundle` | 每小时（40 篇）/ 每日（80 篇）整 bundle 合并重写 | 5,435,651 B（5.18 MiB），11,205 条记录 / 11,126 唯一 ID | 不直接读取；预打包进详情包 `comments_bundle` → `renderCommentTree` |
| 每日统计归档 | 统计归档 | `data/analytics/daily/YYYY-MM-DD.json`（2 个文件） | `analytics.compute_daily_doc_for_date` | 每次分析覆盖最近 7 天中的对应日期文件 | 4,968 B | 聚合进 `dashboard.trends_7d` 的每日趋势图与表格 |
| 最新分析全量结果 | 中间计算数据 | `data/analytics/latest.json` | `analytics.run_analytics` | 每次分析全量覆盖（含 `all_active_entries` 冗余全表） | 1,109,728 B（1.06 MiB） | 浏览器不读它；由 `export-only` 再导出 `public/data/dashboard.json` |
| Draw 图清单 | 中间索引 | `data/analytics/draw_manifest.json` | `draw_charts.py` / `analytics.py` | 每日重算或沿用 | 18,440 B | 间接转为 `dashboard.draw_manifest` |
| Draw 静态 SVG | 最终展示资源 | `data/analytics/draw/*.svg`（6 个文件） | `draw_charts.py`（本地 Draw CLI） | 每日覆盖重渲 | 183,277 B | 首页 Draw 卡片 `<img>` 与重点文章详情页曲线卡片 |
| 主仓库运行状态 | 元信息 | `data/meta/state.json` | `collector.py` | 每次采集覆盖更新 | 35,572 B | 间接转为 `dashboard.meta` 状态条/告警 |
| Algolia 相关缓存 | 中间缓存 | `data/meta/algolia_cache.json` | `algolia.py` | 每日 TTL 6h 更新，增量键覆盖 | 113,956 B | 间接预打包进详情包 `related_external` |
| 首页 Dashboard JSON | 最终展示数据 | `public/data/dashboard.json`（gitignored，构建生成） | `export-only` / `run_analytics` 从 latest 复制 | 每次构建/部署生成 | 279,805 B | 首页 A–G、六榜、概览，`main.ts` 顶部状态栏与口径页 |
| 活跃池索引 JSON | 最终展示数据 | `public/data/stories-index.json` | `analytics.run_analytics` | 每次分析覆盖 | 699,741 B | 首页热门表/分类筛选、分类详情页文章列表 |
| 预打包详情包 | 最终展示数据（混入原始历史） | `public/data/stories/{id}.json`（本地 391 个文件） | `analytics._write_story_bundles` | 每次构建重写全部 | 2,918,516 B（本地快照） | `view_story.ts` → `loadStoryDetail` 整包读取曲线+评论 |
| 构建用 Draw SVG 拷贝 | 最终展示数据 | `public/data/draw/*.svg`（6 个文件） | `run_analytics` / `export-only` 复制 | 每次构建复制 | 177,946 B | 首页与详情页 `<img>` |

## 二、与改造任务的冲突点及解决方案（不擅自删除现有功能）

1. **迁移期间旧网站可用性 vs 主仓库最终不再存原始历史**
   - 冲突：若先删主仓库 `data/` 再改代码，旧版 `export-only`/分析器和线上页面会断。
   - 方案：严格执行七步顺序。步骤 1–6 主仓库旧 `data/` 原封不动；采集器双写期间主仓库额外写 `data/latest/` 轻量展示与 `data/recent/`（≤7 天临时快照和小时榜）。第 7 步确认线上新版验证通过后，才 `git rm` 主仓库旧 `data/stories`、`data/snapshots`、`data/comments`、`data/analytics` 目录。不重写 Git 历史。
2. **历史快照 180 天保留 vs 详情页一次查询不想拉几百个日分片**
   - 冲突：`snapshots/YYYY/MM/DD.json` 按日分片适合增量采集与范围统计，但查一篇 180 天文章的完整曲线若按日读需 180 个请求。
   - 方案：保留日分片为规范原始层；同时生成每篇一份的物化读模型 `article-history/YYYY/MM/{story_id}.json`（内嵌该篇当前元数据、完整快照序列、`related_external`、评论覆盖摘要），详情页 1 次请求拿到全部曲线数据。**清理快照时同步裁剪该读模型中 180 天前的序列点**，确保保留规则在所有副本上生效，不让物化副本绕过生命周期。
3. **评论按首次出现日只存新增 vs 树结构更新与去重**
   - 冲突：只存新增评论不能重存整棵树，但父评论后续新增回复需要知道树归属。
   - 方案：新评论记录携带 `story_id`（本次抓取所属文章）与 `parent`（HN 原生父 ID）、`depth`、`first_fetched_at`；全局按评论 ID 去重（跨所有现存评论分片检查已知 ID，HN 串合并时同一评论 ID 绝不二次落盘）；每日分片内 `fetches` 记录每次抓取的 `top_kids`（HN 一级原生顺序）、覆盖条数、`story_descendants`、`status`（`ok`/`partial_failed`/`no_comments`/`story_missing`）和覆盖率。前端组装树时以 `parent` 关联子节点、一级顺序取最新 `top_kids`，其余同级按时间稳定排序。30 天清理删除评论日分片原文时，`comment-stats` 汇总与 `article-history.comment_summary` 保留历史数量和覆盖率，不当作 0。
4. **凭证最小权限 vs 现有 gh 登录为 classic token**
   - 冲突：跨仓库 push 不能用只绑定主仓库的 `GITHUB_TOKEN`；GitHub REST 不支持程序化创建 fine-grained PAT。
   - 方案：使用 `gh auth token | gh secret set HN_DATA_REPO_TOKEN --repo qiakai/hn-pulse` 通过加密管道直接写入 Secrets（不落盘、不打印、不写代码，GitHub 日志自动掩码），仅在 checkout/push 数据仓库时使用。工作流加前置检查：Secret 为空立即报明确错误（指明 Secret 名称）退出。在“尚未解决的问题”中如实说明该凭证为账户级 classic token，若需严格限定到单仓库 fine-grained PAT，可由用户在 GitHub 网页生成后更新同名 Secret（无需改代码）。
5. **主仓库本地离线 `export-only` 与 `deploy.yml` 无数据仓库凭证**
   - 方案：采集/日更任务在能访问数据仓库时把最新轻量展示结果提交到主仓库 `data/latest/`（dashboard、stories-index、draw SVG、related-cache、history-config）；`deploy.yml` 和 `export-only` 只读主仓库已提交的 `data/latest/`，**不需要数据仓库凭证**。即使数据仓库临时不可达，Pages 仍能部署且首页正常展示主仓库最新数据。

## 三、新数据仓库（hn-pulse-data）目录与索引设计

```
hn-pulse-data/
├── articles/YYYY/MM.json                    # 文章基础信息（按创建年月，长期保留）
├── snapshots/YYYY/MM/DD.json                # 原始快照日分片（180 天，字段 fields + series）
├── article-history/YYYY/MM/{story_id}.json   # 单篇历史物化读模型（含 story/series/comment_summary/related_external）
├── comments/YYYY/MM/DD.json                 # 评论原文日分片（按首次入库日，全局按评论 ID 去重，30 天）
│                                            #   结构：fetches{sid: [抓取记录含 status/coverage]} + comments{cid: record}
├── comment-stats/YYYY/MM/DD.json            # 评论抓取与覆盖率统计归档（长期保留，原文删除后仍可查）
├── daily/YYYY/MM.json                       # 每日统计（按月分片 days{date: doc}，长期保留）
├── rankings/daily/YYYY/MM/DD.json           # 每日排行榜归档（180 天）
├── manifest/
│   ├── index.json                           # 根索引：覆盖日期范围、各月文件索引与文章索引路径、总量统计
│   ├── files-YYYY-MM.json                   # 按月文件索引：path/type/start_date/end_date/records/bytes/schema_version/updated_at/sha256
│   └── articles/YYYY-MM.json                # 按月文章索引（min_id/max_id 支持按 ID 快速定位月份文件）：story_id -> shard/history_path/comment_dates/comment_summary
└── reports/resource-latest.json             # 数据仓库资源报告（Git 工作区与 .git 历史对象体积）
```

## 四、迁移七步执行计划

1. 创建公开仓库 `qiakai/hn-pulse-data` 与 GitHub Secret `HN_DATA_REPO_TOKEN`。
2. 编写迁移脚本读取主仓库现有 `data/`（记录迁移前各文件/ID/快照/评论数与大小），转换为 schema v2 布局写入本地数据仓库 clone，构建物化读模型与索引。
3. 运行 `verify_migration` 自动比对：文章 ID 集合、唯一 `(story_id, ts)` 快照数、唯一评论 ID 集合（11,126 个）与评论 ID 全集一致性、时间起止范围、零重复检查、`manifest` 与实际磁盘文件记录数/字节数/sha256 一致性；验证通过后 commit 并 push 到 `hn-pulse-data`。主仓库旧数据保持不动。
4. 切换采集器与分析器：新增 `data-policy.json` 统一生命周期与追踪池规则、600 上限追踪池管理、多因子评论优先级、评论全局去重增量存储与状态/覆盖率记录；主仓库只写 `data/latest/`、`data/recent/`（7 天）、`data/meta/`。实现独立清理与资源监控模块及测试。
5. 前端实现 `HistoryDataProvider`（统一配置 `baseUrl`，缓存去重，处理 404/网络/格式错误），详情页当前数据先渲染、历史曲线与评论按需异步加载；新增 `#/history` 历史数据浏览页（可用日期范围、按日期范围每日统计、历史排行榜、指定 ID 文章历史查询）。更新三个工作流并新增 `cleanup.yml`。
6. 通过 Actions 运行 collect/daily/cleanup，线上验证 GitHub Pages：Chrome CDP 网络抓包验证首页 0 次数据仓库请求、历史按需加载、缓存命中与重复请求数、性能耗时，以及历史仓库请求失败时首页仍正常。同时实测主仓库旧数据仍在时旧数据完整。
7. 验证全部正常后，用 `git rm` 清理主仓库旧 `data/stories`、`data/snapshots`、`data/comments`、`data/analytics`（保留 `data/latest`、`data/recent`、`data/meta`），再次部署并用真实浏览器复验线上网站，测量迁移前后主仓库/数据仓库体积并出具改造报告。
