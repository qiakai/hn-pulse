# HN Pulse — 开发者热点观察站

HN Pulse 是一个自动运行的开发者热点观察站，基于 **Hacker News 官方真实数据**，持续记录 Points / Comments 历史快照与重点评论树，用确定性统计和公开的关键词规则分析开发者正在关注什么、哪些话题正在升温、哪些讨论最活跃。

**核心承诺**：不使用 AI API，不需要 API Key，不需要云服务器/VPS/数据库服务器，不依赖本地电脑常驻。数据不足时明确显示“数据不足 / 数据积累中”，不插值、不伪造。

## 仓库与在线地址

- **主仓库（代码、配置、测试、轻量最新展示数据与 Pages）**：<https://github.com/qiakai/hn-pulse>
- **独立数据仓库（纯历史数据，无代码）**：<https://github.com/qiakai/hn-pulse-data>
- **在线网站（GitHub Pages）**：<https://qiakai.github.io/hn-pulse/>
- 文档：
  - 初版技术调研与架构：`docs/architecture.md`
  - 数据存储改造审查与迁移方案：`docs/storage-audit-and-migration-plan.md`
  - 免费额度与资源预算：`docs/resource-budget.md`
  - **数据存储架构改造报告（含实测迁移/性能/体积/增长估算）**：`docs/storage-refactor-report.md`

## 双仓数据架构与生命周期

所有数据范围、追踪池规模与保留期限统一由 **`config/data-policy.json`** 定义，不在 Python 代码里散落硬编码。

| 数据 | 主仓库 `hn-pulse` | 数据仓库 `hn-pulse-data` | 保留策略 |
|---|---|---|---|
| 文章基础信息 | 不存全量原始元数据（只在最新索引中） | `articles/YYYY/MM.json` | 长期 |
| Points/Comments 快照 | 最近 7 天临时副本 `data/recent/snapshots/` | `snapshots/YYYY/MM/DD.json` + 单篇曲线桶读模型 `article-history/YYYY/MM/bucket-XX.json` | 180 天 |
| 重点文章评论原文 | 不存（只在 `data/meta/comment-coverage.json` 存覆盖摘要） | `comments/YYYY/MM/DD.json`（全局按评论 ID 去重，只存新增） | 30 天原文；覆盖率与数量统计长期保留于 `comment-stats/` |
| 每小时排行榜 | 最新榜 `data/latest/dashboard.json` + 最近 7 天 `data/recent/hourly-rankings/` | 不存高频小时榜 | 主仓库保留 7 天 |
| 每日排行榜 | 最新展示 | `rankings/daily/YYYY/MM/DD.json` | 180 天 |
| 每日统计 | `trends_7d` 轻量摘要 | `daily/YYYY/MM.json`（按月分片） | 长期 |
| 文章索引与元信息 | `data/meta/data-repo.json`（数据仓库位置、日期范围、同步 commit SHA） | `manifest/index.json`、`manifest/files/files-YYYY-MM.json`、`manifest/articles/YYYY-MM.json` | 长期、按月拆分索引 |

### 追踪池规则
- 上限 **600 篇**（`tracking-pool.json` 持久化于主仓库 `data/meta/tracking-pool.json`），不是固定永久名单。
- 优先级综合官方 Top/Best 榜位置、新发高分、6h/1h 评论增长、持续活跃窗口与同年龄组讨论分位。
- 退出：长时间（默认 48h）无指标变化且不在官方 Top 榜、已 `deleted` 或 `dead`、或被更高优先级文章挤占超出 600 上限时退出。退出后历史文章仍保留在数据仓库文章索引与 `article-history` 中可查，不再产生新快照（`append_snapshots` 带 `allowed_ids` 强制校验）。

### 评论增量与覆盖状态
- 单篇 ≤100 条、深度 ≤4、单篇时间预算 45s；重点评论目标按多因子评分（评论总数、Points、1h/6h 增评、持续活跃、发布新鲜度、同年龄评论分位）排序，不仅凭 Comments/Points 比值。
- 全局按评论 ID 去重（兼容 HN 串合并导致 `parent` 改变的情况：`text` 只存一份，`story_ids` 记录所有所属文章）；同一文章同一秒快照幂等。
- 每条抓取记录明确区分 `ok` / `no_comments`（确认零评论）/ `partial_failed` / `fetch_failed` / `story_missing`，覆盖率在失败时为 `null` 而非 0。

## 前端读取架构

- **最新数据（主仓库 GitHub Pages 同源）**：`data/dashboard.json`、`data/stories-index.json`（构建时由主仓库已提交的 `data/latest/` 导出）。首页初始化**只读主仓库轻量数据，0 次数据仓库请求**。
- **历史数据（按需读取 `hn-pulse-data`）**：统一封装在 `src/history-provider.ts` 的 `HistoryDataProvider` 接口（`getArticleHistory` / `getComments` / `getDailyStats` / `getRankingHistory` / `getAvailableDateRange`）。数据仓库 `baseUrl` 来自主仓库生成的 `data/history-config.json`（源头为 `config/data-policy.json`）。未来若迁到 Cloudflare R2，实现同一接口或替换 `baseUrl` 即可，业务页面无需重写。
- **缓存与性能**：单篇历史曲线采用按月 64 桶聚合的 `article-history` 文件（一次请求拿整篇历史曲线，桶内多篇共享缓存）；`article_index_by_month` 按月索引并用 `min_id/max_id` 快速定位；所有请求 Promise 内存缓存，重复读取 0 重复网络请求，失败自动清除缓存允许重试。
- **故障隔离**：历史仓库 404、网络失败或 schema 版本不匹配只影响详情页的历史卡片区（显示明确提示和重试按钮），首页与当前数值不受影响。评论原文满 30 天过期后显示保留的历史覆盖统计，明确说明过期原因，不冒充“0 评论”。

## x-cmd Draw 与 ECharts

- 需要悬停、点击进详情与动态切换的图（散点、历史曲线、分类趋势、每日趋势、高讨论对比）用浏览器端 ECharts（Apache-2.0）。
- x-cmd Draw 本地 CLI（Apache-2.0）离线渲染静态 SVG 卡片（首页 Draw 专区及重点文章曲线），每张附完整数据的 Explore 交互链接（`https://x-cmd.com/draw/explore/...`）。Draw 卡片存放在主仓库 `data/latest/draw/`，由 Pages 直接分发。

## GitHub Actions 工作流

| 工作流 | 触发 | 职责 |
|---|---|---|
| `collect.yml` | 每小时 UTC 第 17 分 + `workflow_dispatch` | 校验 `HN_DATA_REPO_TOKEN` Secret → checkout 主仓与数据仓到 `.data-repo` → 采集写入数据仓库并更新主仓轻量 `data/latest`、`data/recent`、`data/meta` → **先增量推送数据仓库**（只提交变化文件）→ 记录数据仓 HEAD SHA → 提交主仓轻量数据 |
| `daily.yml` | 每天 UTC 00:27 + `workflow_dispatch` | 先跑 Python + TS 测试 → 日统计、每日排行榜、Draw SVG、Algolia 缓存与资源报告写入数据仓 → 推送数据仓与主仓轻量数据 |
| `cleanup.yml` | 每天 UTC 03:43 + `workflow_dispatch`（支持 `dry_run` 与测试用 `ref_date`） | 先输出清理计划（文件数/字节/规则）→ 删除 30 天前评论原文、180 天前快照与小时榜（主仓 >7 天临时数据）、180 天前每日排行 → 裁剪 `article-history` 过期点并更新 `manifest` → 校验 manifest 与保护数据完好 → 写资源报告并提交 |
| `deploy.yml` | `workflow_run`（collect/daily/cleanup 成功后）+ 代码 `push` + `workflow_dispatch` | Python + TS 测试 → 构建 → 校验 JSON/Draw SVG/一致性/历史索引（远端 `manifest/index.json` 可达且有效）→ 部署 Pages。构建不需要跨仓 Token |

并发保护：`collect`、`daily`、`cleanup` 共用 `concurrency: group: hn-pulse-data, cancel-in-progress: false`，`deploy` 使用 `pages` 队列组。
凭证：跨仓推送使用主仓库 Actions Secret **`HN_DATA_REPO_TOKEN`**（加密存储、日志掩码，只在 checkout 数据仓库时注入 `actions/checkout` 凭据）。缺失时工作流预检立即报明确 `::error::` 并退出，不破坏任何已有数据。绝不执行 `--force` push 或重写 Git 历史。

## 本地开发与测试

```bash
# 克隆数据仓库到 .data-repo（已在 .gitignore 忽略）
git clone git@github.com:qiakai/hn-pulse-data.git .data-repo

npm ci
python3 -m unittest discover -s tests -v

# HistoryDataProvider 的 TypeScript 测试（Node 24 直接运行或用 esbuild 打包）
node tests_ts/history_provider.test.ts

# 本地采集到数据仓库 + 生成主仓库轻量数据
python3 -m pipeline.hn_pulse.cli collect --data-repo-dir .data-repo
python3 -m pipeline.hn_pulse.cli daily --data-repo-dir .data-repo

# 离线导出构建数据（不访问网络、不需要 Token）
npm run export-data
npm run build

# 清理预演 / 执行与资源报告
python3 -m pipeline.hn_pulse.cli cleanup --data-repo-dir .data-repo --dry-run
python3 -m pipeline.hn_pulse.cli resources --data-repo-dir .data-repo

# 浏览器真实验收与性能脚本（Chrome DevTools Protocol）
node scripts/cdp_verify.mjs --base https://qiakai.github.io/hn-pulse/ --story <某活跃文章ID> --out /tmp/cdp.json
```

## GitHub Pages 部署说明

Pages 使用 `build_type=workflow`（Actions 部署）。部署只需要主仓库 `data/latest/` 中已提交的轻量数据，即使数据仓库临时不可访问也能完成构建，且线上首页照常展示最新数据。
