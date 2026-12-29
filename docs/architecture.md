# HN Pulse — Phase 1 技术调研与架构设计

调研与实测日期：2026-12-29。以下结论均来自实际接口请求、GitHub 官方文档、`x-cmd/draw` 仓库源码（`SKILL.md`、`src/lib.ts`、`package.json`，本地提交 `22814eca`）以及本地/托管渲染实测，而非仅阅读 README。

![HN Pulse 系统架构（x-cmd Draw 本地渲染）](assets/architecture.svg)

## 1. 外部接口与平台实测结论

### 1.1 Hacker News Firebase 官方 API

- 端点：`https://hacker-news.firebaseio.com/v0/`，无需 Key。
- 实测（2026-12-29）：
  - `topstories.json` 返回 500 个 ID；`newstories.json` 500；`beststories.json` 200；`askstories.json` 107；`showstories.json` 156。单次 GET 约 0.8–0.9s（含本地代理建连）。
  - `maxitem.json` 约 51,102,208，单次 <1s。
  - 文章字段实测：`by, descendants, id, kids, score, time, title, type, url`（自帖/Ask HN 另有 `text`；删除/失效项可能出现 `deleted: true` 或 `dead: true`）。
  - 评论字段实测：`by, id, kids, parent, text, time, type`；删除评论返回 `deleted: true` 或缺失 `text`。**评论对象没有 `score` 字段**（HN 不公开单条评论得分）。
- `descendants` 为整棵评论树总数（不等于一级评论数或独立评论人数）；一级子评论数为 `len(kids)`，完整树须按 `kids` 递归。
- 接口无显式 `RateLimit-*` 响应头，返回 `Cache-Control: no-cache`。官方建议合理并发，客户端必须自带超时、重试、退避和并发上限。

### 1.2 Algolia HN Search API

- 文档与端点：`https://hn.algolia.com/api/v1/...`。
- 官方文档明确写明限流：**单 IP 10,000 请求/小时**（https://hn.algolia.com/api#rate-limits 实测页面原文确认）。
- 实测：
  - `search?tags=front_page` 返回当前首页文章，`nbHits=30`，字段含 `objectID, title, url, author, points, num_comments, created_at_i, story_text, children`。
  - `search_by_date` / `numericFilters=created_at_i<1262304000`（URL 编码后为 `created_at_i%3C1262304000`）返回 2010 年之前的故事 `nbHits=2,000,462`，样本含 2009-06-03 记录——历史覆盖回溯至 HN 创立（2006 年）。**注意：`<` 等比较符必须 URL 编码，裸传会导致请求失败。**
  - `/api/v1/items/{id}` 实测（story `51097445`）：1.46s 返回 272KB、540 个评论节点的整棵树，但**评论节点 `points` 全为 `None`**（同样拿不到评论得分）；出现过一次 SSL 握手超时，重试后正常。
- 决策：
  - 文章 Points/Comments/快照**一律以 Firebase 为准**（实时、官方一手口径）。Algolia 的 `points`/`num_comments` 是索引写入/更新时间点的快照，存在滞后，不用于实时增长计算。
  - Algolia 按需用于**文章详情页“相关历史文章”搜索**（`search?query=<提取关键词>&tags=story`），页面上明确标注来源为 Algolia 及其数值口径；调用失败不影响详情页本地相关文章展示。
  - 评论树首选 Firebase BFS 递归（保留 HN 原生 `kids` 顺序、精确 `deleted/dead` 状态），用严格的篇数/深度/单篇条数上限控制请求量；Algolia `/items/{id}` 作为评论树批量补齐的可选后备（单次请求拿整棵树但受 Algolia 索引时效约束）。第一版默认走 Firebase 有界递归。

### 1.3 x-cmd Draw 实测（源码 + 托管端点 + 本地 CLI）

核对项均经过实测，结论如下：

| 核对项 | 实测结果 | 依据 |
|---|---|---|
| 输入数据格式 | ① 扁平 query 参数（`type`, `labels`, `values`, `series`）；② `?d=<urlencode(JSON)>`；③ `/draw/echarts` 收完整 ECharts option JSON | `SKILL.md` §6、§9；实测 `GET /draw/echarts?d=...` 200 |
| 输出格式 | 默认 `image/svg+xml`（含内嵌 `<metadata>` 原始 option）；`format=png` 出 PNG（中文 PNG 字体子集仅 GB2312 一级 3755 字，生僻字可能缺字形，SVG 无此问题） | `SKILL.md` §7、§9.1；实测 SVG 200，PNG 未用于网页主图 |
| 是否支持交互 | **托管/CLI 生成的图本身是静态 SVG**（0 个 `<script>`，无 hover tooltip、无图内点击跳转）。交互在官方 Explore 编辑器：SVG 右上角自带 `Edit @X-CMD` 链接（`<a target="_blank">` 指向 `https://x-cmd.com/draw/explore/echarts?d=...`），该 Explore 页面实测返回 200 HTML + JS 交互应用 | `SKILL.md` §2 原文：“不用：需要复杂交互(图是静态 SVG,交互在 explore webapp)”；实测 SVG `<a href>` 与 Explore 200 |
| 响应式网页 | SVG 固定 `width/height/viewBox`（上限 1600×1200），网页里可用 CSS `width:100%; height:auto` 等比缩放；手机端需按窄画布（如 750 宽）+ 较大字号出图保证等效字号 | 实测 SVG 根节点属性与 `SKILL.md` 尺寸约束；踩坑记录确认画布 1600 宽时手机字号过小 |
| 嵌入 Vite / GitHub Pages | 完全支持：SVG 是纯静态文件，可放进 `public/` 由 Vite 原样拷贝部署，也可 `<img>` 引用托管 URL | GitHub Pages 静态托管性质 |
| 通过数据和配置生成 | 支持。托管 GET URL 可拼；**本地 CLI（`npx @x-cmd/draw` / `draw`）无需网络即可生成**，`draw echarts option.json` 不受 16000 字符限制 | `SKILL.md` §5.2（CI 里自动生成 SVG 推荐 npm CLI）；实测 `npx -y @x-cmd/draw` 7.3s 出 SVG 且通过 XML 解析 |
| 链接保留数据与配置 | `?d=` URL 与 `explore` URL 本身编码完整 option；SVG `<metadata>` 也内嵌 option。POST 短链 `/draw/c/<hash>` 存在，但**实测当前网络代理下 `POST /draw?type=line` 返回 502，且 `POST /draw/echarts` 返回 405**（405 由服务端确认不支持） | 实测 POST 405/502，GET 200 |
| 已知渲染限制 | `?d=` 解码后上限 16000 字符；右上角固定 `Edit @X-CMD` 角标（750 宽画布约占右上方 109×26px 区域）；`legend` 在当前线上版本已正常渲染（实测返回 SVG 含 legend 文本与图形） | 实测 SVG 源码检查 |

**图表集成决策（不牺牲可用性）**：
- **站内主交互图表**（文章 Points/Comments 历史曲线、Points×Comments 散点悬停+点击进详情、分类 7 天趋势、每日讨论量趋势、高讨论候选对比）：使用开源 **ECharts（Apache-2.0）** 在浏览器端渲染，支持真实悬停提示、点击跳详情、窗口缩放自适应、统计时间范围/来源/更新时间标注。
- **x-cmd Draw 集成场景**：
  1. 在 Actions / 本地用 `@x-cmd/draw` 本地 CLI 离线渲染一组**快照图表 SVG**（7 天每日讨论量趋势 `type=line`/`area`、Points 最高 Top 10 横向排行 `type=hbar`、分类 Points 对比 `type=bar`、以及重点文章历史曲线 ECharts SVG），作为纯静态 SVG 卡片直接嵌入页面（首屏零 JS 依赖即可见、可作为分享图）。
  2. 每张 Draw SVG 卡片同时提供“在 Draw Explore 交互查看 / 编辑数据”链接（由 option 或参数生成 `https://x-cmd.com/draw/explore/echarts?d=...` 或 `https://x-cmd.com/draw?type=...` URL，保留完整数据与配置），并提供原始 JSON 数据下载入口。
  3. README 与 `docs/` 架构图同样用 Draw 渲染（本仓库 `docs/assets/architecture.svg` 已用 Draw CLI 实测生成并通过 XML 校验）。

### 1.4 GitHub Actions 与 GitHub Pages 核实

- 当前 `gh` 登录账号：`qiakai`，套餐 `free`；目标公开仓库 `qiakai/hn-pulse` 创建前确认尚不存在。
- GitHub Actions：官方文档确认 **public 仓库使用 GitHub-hosted 标准 runner 免费**（https://docs.github.com/en/actions/concepts/billing-and-usage）。
- 定时任务：
  - `schedule` 只在默认分支生效，UTC 时间，可能延迟；必须配 `workflow_dispatch`。
  - 公开仓库若 60 天无仓库活动，GitHub 会自动停用 `schedule`（https://docs.github.com/en/actions/reference/events-that-trigger-workflows）。由于本项目的采集任务每次有数据变更都会提交 commit 到默认分支，仓库持续有活动；仍在 README 说明该规则及手动恢复方式。
- **关键机制（官方已知行为）**：用 `GITHUB_TOKEN` push commit **不会触发其他 `on: push` 工作流**（防递归）。因此 `deploy.yml` 采用 `workflow_run`（监听 `collect.yml` / `daily.yml` 成功完成）+ `push`（代码提交）+ `workflow_dispatch` 三路触发，`workflow_run` 不受 `GITHUB_TOKEN` 限制。
- GitHub Pages（Free 套餐要求 public 仓库）：
  - 项目站点地址 `https://qiakai.github.io/hn-pulse/`。
  - 发布站点体积上限 **1 GB**；月带宽软上限 **100 GB**；每小时 10 次构建的软限制**不适用于通过自定义 GitHub Actions workflow 部署 Pages 的方式**；Pages 部署超时 10 分钟（https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits）。
  - 采用官方 `actions/upload-pages-artifact` + `actions/deploy-pages`（`build_type=workflow`）发布，权限最小化为 `pages: write`、`id-token: write`、`contents: write`（数据回写需要）。

## 2. 项目目录结构

```
hn-pulse/
├── .github/workflows/
│   ├── collect.yml           # 每小时采集 + 快照 + 重点评论 + 轻量分析，回写 main
│   ├── daily.yml             # 每日全量榜单列表、深度分析、分类与 7 日统计、Draw SVG 生成，回写 main
│   └── deploy.yml            # workflow_run / push / workflow_dispatch → Vite 构建 → 部署 GitHub Pages
├── config/
│   ├── collector.json        # 采集规模、并发、超时、重试、快照最小间隔、保留天数、评论边界
│   └── categories.json       # 16 个技术分类关键词/正则规则（人工可维护，支持多标签与匹配词记录）
├── pipeline/                 # Python 数据与统计包（仅标准库，Python 3.10+）
│   ├── __init__.py
│   └── hn_pulse/
│       ├── config.py         # 配置加载与校验
│       ├── http_client.py    # 超时、指数退避重试、限流响应处理、URL 编码、请求统计
│       ├── storage.py        # 原子写 JSON、按日分片读写、schema_version、保留期清理
│       ├── categories.py     # 关键词规则引擎（大小写归一化、词边界、正则上下文、多标签、Other）
│       ├── comments.py       # Firebase 有界 BFS 评论树抓取与合并（保留 parent/kids 关系）
│       ├── collector.py      # 五类榜单采集、追踪池维护、快照写入、重点评论更新、运行状态记录
│       ├── metrics.py        # 窗口增长、速率、比值、持续活跃窗口计算（严格历史基准口径）
│       ├── analytics.py      # 六类榜单、分类总量/均值/增长、7 日趋势、相关文章、站点 JSON 导出
│       ├── algolia.py        # 按需相关历史文章查询（带超时、缓存与降级）
│       ├── draw_charts.py    # 生成 Draw SVG 与 Explore 链接（本地 CLI，失败降级为 ECharts）
│       └── cli.py            # 命令行入口 collect / analyze / build-site / daily
├── tests/                    # unittest 单元测试 + 真实 API 集成测试
├── src/                      # Vite + TypeScript 前端
│   ├── main.ts               # Hash 路由（#/、#/story/{id}、#/category/{id}）与页面渲染
│   ├── api.ts                # JSON 数据加载（带缓存与错误提示）
│   ├── charts.ts             # ECharts 封装（散点、曲线、趋势、对比图）
│   ├── format.ts             # 时间与数值格式化
│   └── style.css             # 数据产品风格样式 + 移动端媒体查询
├── data/                     # 持久化到 Git 的原始与分析数据
│   ├── stories/YYYY-MM-DD.json
│   ├── snapshots/YYYY-MM-DD.json
│   ├── comments/YYYY-MM-DD.json
│   ├── analytics/latest.json
│   ├── analytics/daily/YYYY-MM-DD.json
│   └── meta/state.json
├── public/
│   └── data/                 # 构建前由 Python 导出的网站 JSON、详情 JSON 与 Draw SVG
├── docs/
│   ├── architecture.md       # 本文档
│   ├── resource-budget.md    # 免费额度与资源预算报告
│   └── assets/architecture.svg
├── index.html
├── package.json
├── tsconfig.json
├── vite.config.ts
└── README.md
```

Python 放 `pipeline/`，前端 TypeScript 放 `src/`，互不混淆。数据采集/分析**只用 Python 标准库**（`urllib.request`、`concurrent.futures`、`json`、`re`、`unittest`），Actions 里零 pip 安装依赖，减少供应链与网络故障点。

## 3. 数据结构设计

所有 JSON 文件顶层带 `"schema_version": 1`（分片容器或状态文件），写入采用 `写临时文件 → flush → os.replace` 原子替换。字段升级时读取器同时兼容旧版本默认值。

### 3.1 `data/stories/YYYY-MM-DD.json`（按文章创建日 UTC 分片）

```json
{
  "schema_version": 1,
  "date": "2026-12-29",
  "stories": {
    "51097445": {
      "id": 51097445,
      "title": "...",
      "url": "https://...",
      "by": "author",
      "time": 1767000000,
      "story_created_at": 1767000000,
      "type": "story",
      "deleted": false,
      "dead": false,
      "text_excerpt": "自帖正文纯文本（截断 2000 字符），用于分类匹配",
      "kids_count": 165,
      "score": 752,
      "descendants": 545,
      "feeds": ["topstories", "beststories"],
      "first_seen_at": 1767001000,
      "last_seen_at": 1767004000,
      "categories": ["ai-llm"],
      "matched_keywords": {"ai-llm": ["llm"]}
    }
  }
}
```

- 按 `story_created_at`（缺失时回退首次见到的时间）的 UTC 日期分片，避免单文件无限增大；同一 `id` 若跨片冲突按固定归属分片合并。
- `score`、`descendants`、`kids_count`、`last_seen_at`、`feeds` 为可变字段，只按本次成功获取值更新；`first_seen_at` 一旦写入不覆盖。

### 3.2 `data/snapshots/YYYY-MM-DD.json`（按采集时刻 UTC 日期分片）

紧凑元组存储以控制 Git 体积：

```json
{
  "schema_version": 1,
  "date": "2026-12-29",
  "fields": ["collected_at", "score", "descendants", "kids_count"],
  "series": {
    "51097445": [
      [1767001000, 600, 400, 120],
      [1767004600, 650, 445, 132]
    ]
  }
}
```

- 每个 `series[id]` 按 `collected_at` 升序排列。
- **幂等与去重规则**：
  1. 同一 `collected_at`（秒）已存在则不重复追加（相同时间戳再次写入视为幂等覆盖同一槽位）。
  2. 距离该文章上一条已存快照间隔 `< min_snapshot_interval_sec`（默认 900 秒，即 15 分钟）时跳过追加（配置可改，测试可调小）。这样既防止手动连续触发产生重复数据，又不丢失每小时例行曲线。
- 跨 UTC 零点查找基准快照时，读取目标日期及前后相邻日期的分片。

### 3.3 `data/comments/YYYY-MM-DD.json`（按父文章创建日分片）

```json
{
  "schema_version": 1,
  "date": "2026-12-29",
  "stories": {
    "51097445": {
      "updated_at": 1767004000,
      "story_descendants": 545,
      "truncated": true,
      "fetched_count": 98,
      "comments": [
        {
          "id": 51098000,
          "author": "Chance-Device",
          "text": "纯文本（HTML 标签已转换换行并转义安全处理）",
          "time": 1767001200,
          "parent": 51097445,
          "kids": [51098111],
          "depth": 0,
          "deleted": false,
          "dead": false
        }
      ]
    }
  }
}
```

- `depth = 0` 表示一级评论；`comments` 列表保持父节点 `kids` 的 HN 原生顺序进行先序遍历（保留回复上下文，绝不打散平铺）。
- `truncated: true` 明确表示因数量/深度上限未抓全，页面如实展示“已抓取 X 条 / HN 显示共 Y 条，受采集上限限制”。

### 3.4 `data/meta/state.json`

记录：最近采集/分析时间、各数据源状态（成功/部分失败/失败及原因）、已追踪 story ID 集合（`tracked_ids`）、连续运行统计、最近运行统计（API 请求数、失败数、耗时、各接口成功数）、`snapshot_min_interval` 配置快照。供首页“数据新鲜度与采集健康状态”卡片展示，**采集失败或部分缺失直接在页面显式展示，不隐藏**。

### 3.5 网站发布数据（构建前生成到 `public/data/`）

- `dashboard.json`：今日概览、默认榜单与各排序键、高讨论候选、评论/Points 增长窗口（1h/6h/24h）值与基准时间、分类统计与近 7 日趋势、散点数据、数据新鲜度与采集状态说明。
- `stories-index.json`：用于客户端多列排序、分类筛选与相关文章计算的紧凑文章数组。
- `stories/{id}.json`：为重点文章预生成的独立详情包（元数据、快照曲线点、评论树扁平先序列表含 `depth`、相关本地文章 + Algolia 历史相关文章、Draw 静态图链接）。
- `draw/*.svg`：x-cmd Draw 本地渲染的静态 SVG。

## 4. API 接口清单

### HN Firebase（采集主源）
| 方法 | URL | 用途 | 单次规模控制 |
|---|---|---|---|
| GET | `/v0/topstories.json` | Top 500 ID | 每小时取前 200 进重点池 |
| GET | `/v0/newstories.json` | New 前 500 ID | 每小时取前 100 |
| GET | `/v0/beststories.json` | Best 前 200 ID | 每小时取前 100 |
| GET | `/v0/askstories.json` | Ask HN ID | 每小时取前 50 |
| GET | `/v0/showstories.json` | Show HN ID | 每小时取前 50 |
| GET | `/v0/item/{id}.json` | 文章详情 / 单条评论 | 并发 24，超时 10s，重试 3 次 |

### Algolia HN Search（按需）
| 方法 | URL | 用途 | 约束 |
|---|---|---|---|
| GET | `/api/v1/search?query=...&tags=story&hitsPerPage=8` | 详情页相关历史文章补充 | 仅详情包生成时对重点文章调用（每次分析上限 60 篇），失败降级；单 IP 限额 10000/h 远低于预算 |

### GitHub API（仅部署与验证）
- `POST /repos/{owner}/{repo}/pages`（`build_type: "workflow"`）开启 Pages；
- `POST /repos/{owner}/{repo}/dispatches` 或 `gh workflow run` 手动触发工作流验证。

## 5. 数据采集方案

### 5.1 每小时 `collect`（`collect.yml`）

1. 拉取 5 个榜单 ID 列表（列表接口失败属于致命错误：不修改任何已有 JSON，记录失败日志并非零退出，仓库保留上次完好数据）。
2. 计算本轮重点刷新池：`top[:200] ∪ best[:100] ∪ new[:100] ∪ ask[:50] ∪ show[:50]`，并并入 `tracked_ids` 中发布时间距今 `< 48h` 且历史上有一定热度的文章，总量封顶 `max_tracked_per_run`（默认 550）。
3. 线程池（`max_workers=24`）并发拉取池内所有文章的 `item/{id}`；对单篇请求失败仅跳过该篇并计入 `errors`（部分失败不中断全局，也不删除该篇历史数据）。
4. 对成功拿到的每篇文章：合并 `data/stories/{date}.json` 元数据 + 规则分类结果，追加 `data/snapshots/{today}.json` 快照（执行 §3.2 去重规则）。
5. 重点评论选择（默认每轮最多 40 篇，配置 `max_comment_stories_per_run`）：
   - HN Top 顺序前 15 篇；
   - 1h / 6h 评论增长最高的前 15 篇（若增长数据不足则跳过）；
   - 高讨论候选（评论/Points 比高且评论数 ≥ 30）前 10 篇。
   对上述文章执行 **BFS 有界递归**抓取 Firebase 评论：最大深度 `max_comment_depth = 4`（`depth=0` 为一级），单篇最多 `max_comments_per_story = 100` 条，单篇超时预算 45s，已抓取过的评论更新其最新文本/状态，新评论合并入库；已不在 `kids` 中但历史已存的评论保留不删除（避免历史数据丢失）。
6. 成功后立即执行轻量 `analyze`，保证 `public/data/dashboard.json` 和站点数据在同一 commit 内一致。

### 5.2 每天 `daily`（`daily.yml`）

1. 五个榜单 ID 取更宽口径入库（Top 500 全量 + New 前 300 + Best 200 + Ask 全部 + Show 全部），但详情抓取仍封顶 `daily_max_stories = 900`，使每日列表采集更完整而请求有界。
2. 对评论重点池扩大到 80 篇做评论刷新。
3. 运行完整 `analyze`（分类日统计写入 `data/analytics/daily/YYYY-MM-DD.json`，计算近 7 日趋势），生成 x-cmd Draw SVG 图表，导出全部站点数据。

### 5.3 历史数据持久化与仓库体积控制

- 所有持久化文件按“日分片 + 主键字典/有序数组合并”写入，**从不覆盖历史日期分片**；历史分片内同一 story 的已有快照序列只增不改（除同秒幂等槽位）。
- 快照保留期 `retention_days = 120` 天：超出保留期的 `data/snapshots/` 旧分片可安全清理（超过 120 天的曲线对比价值低，控制仓库长期膨胀；`stories/` 元数据与 `analytics/daily/` 日统计长期保留，体积小）。保留策略在文档与配置中公开，不偷偷删近期数据。
- 多 Action 并发冲突：`collect.yml` 与 `daily.yml` 使用**同一个 GitHub Actions `concurrency` group（`hn-pulse-data`）**串行执行；步骤内先 `git pull --rebase origin main` 再跑脚本，提交前再次检查并 rebase；`git diff --quiet` 无变更时不产生空提交。

## 6. 历史快照方案

- 每次成功采集对每篇被抓文章记录 `[collected_at, score, descendants, kids_count]`（`collected_at` 为该轮采集统一 UTC 秒时间戳）。
- 文章创建时间 `story_created_at` 取 HN `item.time`（epoch 秒），不用采集时间冒充发布时间。
- 增长量计算只从 `snapshots` 序列取值，**绝不把当前 `descendants` 或 `score` 当历史值**。
- 新站点启动初期天然缺少 6h/24h 基准点：所有窗口增长字段输出 `{value: null, reason: "insufficient_history", span_hours: ...}`，前端展示“数据积累中（已观测 X 小时）”，不输出估算值。

## 7. 热度指标计算规则（确定性、可解释）

记文章最新观测时间为 `t_now`，最新值为 `P_now`（Points）、`C_now`（Comments/`descendants`），发布时间 `T0 = story_created_at`。

| 指标 | 精确定义 | 数据不足处理 |
|---|---|---|
| Points / Comments | 最新一次成功抓取的 `score` / `descendants` | 无成功抓取则不列入本轮榜 |
| 发布时长 `age_hours` | `(t_now - T0) / 3600` | — |
| 每小时新增 Points / Comments（速率） | 优先用**最近 6h 窗口**：基准点 `s_base` 为 ≤ `t_now - 6h` 且距锚点偏差 ≤ 2h 的最新快照，速率 = `(P_now - P_base) / ((t_now - t_base)/3600)`；若 6h 不可得但自首次快照以来跨度 ≥ 2h，回退为“自首次追踪以来每小时均值”并在字段 `rate_window` 标明口径（`last_6h` 或 `since_first_seen`） | 观测跨度 < 1h 时返回 `null`（数据不足） |
| 一级评论数量 | `len(item.kids)`（官方一级子评论 ID 数，含可能已删除占位 ID），字段名 `top_level_count` | 无 `kids` 时为 0 |
| Comments / Points 比值 | `comments / max(points, 1)`（Points=0 时以 1 为分母并在口径中说明） | — |
| 最近 1h / 6h / 24h 新增 Comments / Points | 基准点选取：在快照序列中找 `t ≤ t_now - W` 的快照里**时间最大**（最接近锚点）的一个，要求 `(t_now - W) - t_base ≤ tolerance`，其中 `W=1h` 容差 30min，`W=6h` 容差 2h，`W=24h` 容差 3h。增长量 = 当前值 − 基准值（可能出现负数，如 HN 扣分/删评，保留真实负值不截断） | 不满足上述时间覆盖条件则 `value = null`，附 `reason: "insufficient_history"` 与当前已覆盖小时数，**不线性外推、不插值冒充** |
| 高讨论候选 | 过滤：`comments ≥ 30`、`age_hours ≤ 72`、`points ≥ 0`、`type == "story"`（含 Ask/Show，按 `type` 如实显示）；排序：`comments / max(points, 1)` 降序，同值按 `comments` 降序 | 只称“高讨论候选”，说明评论多可能是话题本身适合讨论，不等于争议文章 |
| 综合热度榜 | 默认采用 **HN 官方 `topstories` 榜单顺序**（HN 官方综合算法，页面附说明），并支持用户在前端切换 Points、Comments、评论增长（1h/6h/24h）、Points 增长、发布时间排序 | 切换排序时缺失增长值的文章排在最后并标注“数据不足” |
| 评论最多榜 | 活跃池内按 `descendants` 降序 | — |
| 评论增长榜 / Points 增长榜 | 分别按 `ΔC(W)` / `ΔP(W)`（默认展示 6h，可切 1h/6h/24h）降序，仅纳入窗口数据充足的文章，展示真实增量与起止观测时间 | 数据不足者不进榜或单列显示数据积累中 |
| 持续热门榜 | 将最近 24h 划分为 3h 窗口；一个窗口算“完整”需首尾均有观测且右端距窗口终点 ≤ 1h；该窗口内 `ΔComments ≥ 10` 或 `ΔPoints ≥ 20` 记为一个活跃窗口。要求**完整观测窗口 ≥ 2 个**方可入榜，按活跃窗口数降序、平均窗口评论增量降序排列 | 完整窗口 < 2 时显示“需积累至少 6 小时快照数据”，不硬凑 |

分类统计口径：
- 一篇文章可命中多个标签；分类文章数 = 命中该标签的文章数（多标签重复计入各标签，`Other` 只在无任何其他标签命中时计入），页面注明“多标签计数”。
- 每个分类计算：文章数量、Points 总量、Comments 总量、平均 Points（Points 总量 / 文章数）、平均 Comments、评论增长量（对该分类内 **24h 窗口数据充足**的文章求 `ΔC(24h)` 之和，同时给出 `growth_coverage` = 参与计算篇数 / 分类总篇数）。
- 同时展示总量与均值，避免大分类天然霸榜。
- 近 7 天分类热度变化：读取 `data/analytics/daily/YYYY-MM-DD.json` 的每日记录，画每日各分类“活跃文章数 / 评论总量 / 24h 评论增长量”折线；不足 7 天时有几天画几天并标明“已积累 N/7 天历史”。“当前正在升温的话题数量”定义 = 6h 评论增长量严格大于 0 且有充足 6h 基准的分类内文章所属分类去重数（或按主题词簇：取标题高频词组中 6h 增长 ≥ 阈值的数量——为口径清晰，定义为“6 小时评论增量 ≥ 20 的分类数”，并在卡片下直接写明公式）。

“今日概览”五项口径：
1. 今日采集文章数：当日 `stories` 活跃追踪池中 `first_seen_at` 为今日 UTC（或当日被追踪到）的文章数——明确标注为“今日观测到的不重复文章数（UTC 日期）”。
2. 今日讨论总量：上述文章最新 `descendants` 之和（标明“今日观测文章当前累计评论总和”）。
3. 今日 Points 总量：上述文章最新 `score` 之和。
4. 今日活跃技术领域：上述文章命中的非 `Other` 分类去重数。
5. 当前正在升温的话题数量：按上面定义的“6h 评论增量 ≥ 20 的分类数”（数据不足时显示 `—` 与已积累小时数）。

## 8. 页面结构草图

Hash 路由（兼容 GitHub Pages 子路径，无服务端 rewrite 依赖）：

- `#/` 首页 Dashboard（深色专业数据产品风格，桌面多栏网格，移动端单列堆叠）
  - 顶部状态条：站点标题、最后采集时间、数据新鲜度徽章（如超过 90 分钟未更新显示黄色“数据可能滞后”）、下次预计采集说明、GitHub 仓库链接。
  - A. 今日概览：5 个 KPI 卡片（各附口径 tooltip/小字）+ 采集健康摘要（本轮成功/失败请求数）。
  - B. 今日热门文章：表格（标题、来源域名、Points、Comments、评论增长 1h/6h/24h、发布时间、分类标签、HN 链接），列头支持排序切换；行点击进入详情页。
  - C. 评论增长最快：1h / 6h / 24h 三个 Tab 或并排卡片，显示实际 `+Δ` 数字与基准观测时间；数据不足时显示进度条“已积累 X.X 小时 / 需 ≥ 1h（含容差）”。
  - D. 高讨论候选：卡片/表格展示比值、Comments、Points，并带固定指标解释文案。
  - E. 技术领域趋势：分类 7 天趋势 ECharts 折线图（可切换分类）+ 分类总量/均值对比表 + 链接到 `#/category/{id}`。
  - F. Points 与 Comments 关系图：ECharts 散点图（X=Points，Y=Comments，悬停显示标题/Points/Comments/比值，点击跳转 `#/story/{id}`），附 Draw 静态散点 SVG 对照与 Explore 链接。
  - G. 最近 7 天趋势：每日文章数、每日 Points 总量、每日 Comments 总量 ECharts 组合图 + Draw `type=line` 静态 SVG 卡片。
  - 榜单专区：综合热度榜、评论最多榜、评论增长榜、Points 增长榜、高讨论候选榜、持续热门榜，每个榜单顶部固定一段口径说明。
  - x-cmd Draw 专区/卡片：展示由 Draw CLI 生成的静态 SVG（含 `<metadata>`）+ 点击查看大图 + Explore 交互编辑链接。
- `#/story/{id}` 文章详情页
  - 标题（外链原文）、来源域名、作者、发布时间、当前 Points、当前 Comments、一级评论数、评论/Points 比值、分类与命中关键词（可点击到分类页）、HN 讨论链接。
  - 历史 Points 曲线与历史 Comments 曲线（ECharts 双折线/双图，标明观测起止时间与快照点数；只有 1 个点时显示数值点并提示曲线需更多快照积累）。
  - 评论增长速度（各窗口真实增量与速率，缺数据显示原因）。
  - 评论增长 Draw 静态曲线图（若该篇已生成）。
  - 评论区：保留回复层级缩进的树状视图（基于 `parent/kids/depth`），支持“HN 原生顺序 / 回复数最多 / 最新发布”排序切换（在各自父节点内排序，绝不打散父子关系）。明确标注：“HN 官方不公开单条评论得分，故不提供虚构的高赞数；默认按 HN `kids` 原生顺序展示。”每条评论显示作者、时间、回复数、`深度`、原文 HN 链接（`https://news.ycombinator.com/item?id={comment_id}`）、`[deleted]`/`[dead]` 标识，以及“显示已抓取 X / 共 Y 条（受采集上限限制）”说明。
  - 相关历史文章：本地同分类/共享关键词文章 + Algolia 历史搜索补充（标注来源与数据时间口径），展示标题、Points、Comments、日期与链接。
- `#/category/{id}` 分类页面
  - 分类说明、当前统计（文章数、Points 总量/均值、Comments 总量/均值、24h 评论增长及覆盖率）、近 7 天趋势图、该分类文章列表（支持排序）。
- 任何数据加载失败：展示明确错误提示与重试按钮，不渲染空白页面。

## 9. Actions 自动化方案

### 权限与并发
- 仓库 Settings → Actions → Workflow permissions 设为 Read and write（或用 `GITHUB_TOKEN` + workflow 顶层 `permissions: contents: write`）。Pages 部署 workflow 权限 `pages: write`、`id-token: write`、`contents: read`。
- `collect.yml` 与 `daily.yml` 共享 `concurrency: group: hn-pulse-data, cancel-in-progress: false`；超时上限 `timeout-minutes: 15`（实测预计远低于此）。
- 推送逻辑封装在公共 bash 片段：配置 `git user.name = github-actions[bot]`、邮箱 `github-actions[bot]@users.noreply.github.com`；无变更不提交；push 失败先 `git pull --rebase` 再重试（最多 3 次）。

### `collect.yml`
- 触发：`schedule: cron '17 * * * *'`（避开整点高峰，每小时第 17 分）+ `workflow_dispatch`（支持可选输入 `force_comments` 布尔值）。
- 步骤：Checkout（`fetch-depth: 0` 或默认）→ Setup Python 3.11 → `python -m pipeline.hn_pulse.cli collect` → Commit & push 变更（仅当采集脚本退出码为 0 时执行；脚本内部已保证失败时不破坏旧文件）→ 若成功产生变更，`workflow_run` 自动触发 `deploy.yml`。

### `daily.yml`
- 触发：`schedule: cron '27 0 * * *'`（UTC 00:27，北京时间 08:27）+ `workflow_dispatch`。
- 步骤：Checkout → Setup Python 3.11 + Setup Node 20（用于 `npx @x-cmd/draw` 渲染 Draw SVG，也可全部通过 Node 环境）→ `python -m pipeline.hn_pulse.cli daily`（内含采集、分析、Draw SVG 生成、站点数据导出）→ Commit & push（变更触发 `deploy.yml`）。

### `deploy.yml`
- 触发：`workflow_run`（workflows: `["collect", "daily"]`，types: `[completed]`，且 `if: github.event.workflow_run.conclusion == 'success'`）+ `push` 到 `main`（代码变更时）+ `workflow_dispatch`。
- `concurrency: group: pages, cancel-in-progress: false`。
- 步骤：Checkout `main` → 防御性确保 `public/data/` 存在最新导出（跑 `python -m pipeline.hn_pulse.cli export-only`，纯本地计算无需外网采集，保证即使手动构建也一致）→ Setup Node 20 + `npm ci` → `npm run build`（`tsc --noEmit && vite build`）→ 校验 `dist/index.html` 和 `dist/data/dashboard.json` 存在且 JSON 可解析 → `actions/upload-pages-artifact@v3` → `actions/deploy-pages@v4`。

## 10. 免费额度和资源预算

详见 `docs/resource-budget.md`，核心结论：在公开仓库 + Free 账户下，Actions 运行、GitHub Pages、HN Firebase、Algolia（低频）、x-cmd Draw 本地 CLI（Apache-2.0，npm 包本地渲染零托管调用）全部免费，无任何隐藏付费依赖；每小时采集预计 1.5–4 分钟，远低于 runner 单次 6h 上限与 Pages 1 GB 体积限制。预算报告内含具体请求数、存储增长估算表。

## 11. 主要技术风险与缓解措施

| 风险 | 具体表现 | 缓解措施 |
|---|---|---|
| GitHub `schedule` 延迟或漏跑 | 整点拥堵导致第 17 分任务推迟甚至跳过 | cron 避开整点；所有窗口增长基于快照实际时间戳差值计算而非假定间隔为 1h；`workflow_dispatch` 支持手动补跑 |
| `GITHUB_TOKEN` push 不触发部署 | 数据已提交但网站未更新 | `deploy.yml` 用 `workflow_run` 监听采集/日更完成，并在 deploy 中再跑一次本地 `export-only` 保证数据最新 |
| 同时写仓库冲突 | 整点采集与零点日更重叠 | 共享 `concurrency` group 串行；push 前 `git pull --rebase` + 重试；原子写文件 |
| Firebase 单点请求失败或网络抖动 | 部分评论/文章超时、SSL EOF | 每请求超时 10s、指数退避重试 3 次（429/5xx 遵循 `Retry-After` 或延长退避）、24 线程池；单篇失败不拖垮全局，统计进 `meta/state.json` 并在页面显示 |
| 评论树过大导致请求爆炸 | 热帖 1000+ 评论 | 严格限制每轮评论文章数（40/80）、单篇条数（100）、递归深度（4）；超限时标记 `truncated: true` 并如实展示 |
| 启动初期无 1h/6h/24h 历史 | 上线头几小时增长榜为空 | 真实显示“数据积累中”及已观测时长，绝不伪造增长；本地/Actions 立即跑 2 次间隔采样 + 历史回填验证窗口算法正确性（测试用合成带时间戳的真实结构快照单测验证口径） |
| Draw 静态图无页面内交互 | 内嵌 SVG 不支持悬停 tooltip | 主交互图表用浏览器端 ECharts；Draw 用于静态矢量卡片 + 点击跳转官方 Explore 交互编辑器（URL 完整保留数据与配置） |
| Draw 托管 POST 502 / 16000 字上限 | 短链或超大 option 失败 | 走本地 `@x-cmd/draw` CLI 渲染（不受 URL 长度限制），不依赖 POST；Draw 生成失败时前端回退 ECharts，不影响页面可用性 |
| 仓库长期膨胀 | 每日数百篇元数据 + 快照 | 紧凑元组、日分片、快照 120 天滚动保留；元数据与每日统计长期保留，单年估算远低于 1 GB |
| Algolia 限流/字段滞后 | 相关文章接口超时或数值滞后 | Algolia 只用于相关历史文章展示并标注口径；超时 8s + 失败静默降级为本地相关文章；不用于实时指标 |
| 评论得分不可知 | 用户期望“高赞评论” | 已实测 Firebase 与 Algolia 评论均无 `points`；UI 明示原因，按 HN 原生 `kids` 顺序 / 回复数 / 时间排序 |
