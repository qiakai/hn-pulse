# HN Pulse 数据存储架构改造报告

完成日期：2026-12-30。所有数字来自本地文件系统、Git 命令、GitHub API 与真实无头 Chrome（CDP 协议网络抓包）实测。

## 1. 原有数据结构和实际问题

（详细资产清单见 `docs/storage-audit-and-migration-plan.md`，共 12 类文件，明确区分原始、中间计算、最终展示与归档数据。）

改造前实测问题：
1. **所有原始与派生数据混在主仓库 `data/`**：`data/` 总大小从初版审计时的 **7.9 MB（7,960,539 B，28 个 JSON 文件）** 增长至迁移完成前 **9,869,178 B（52 个文件）**；主仓库每次采集提交都重写大评论 bundle 和含冗余 `all_active_entries` 的 `data/analytics/latest.json`（1.11 MB）。
2. **评论整树重写且无保留期**：旧 `merge_comment_bundle` 每次重存整棵已抓评论树（含未变化 `text`），`data/comments` 占 5.18 MB 且没有任何过期清理。
3. **跨分片重复评论 ID（79 个）**：因 HN 版主合并讨论串导致评论 `parent` 变更，旧按 story 分片存储让同一评论 ID 出现在不同文章 bundle 中（11,205 条存储记录仅 11,126 个唯一 ID）。
4. **评论状态口径粗糙**：空 bundle 无法区分“文章真 0 评论”“文章被删/不存在”与“评论接口请求失败”。
5. **追踪池只是每次临时候选集合**：没有持久化池、没有严格统一 600 上限与非活跃淘汰机制，也未排除已知 deleted/dead 文章继续抓取。
6. **详情预打包把历史混入 Pages**：每次构建生成 ~400 个详情 JSON（约 2.9 MB），非当前活跃池的历史文章详情页打不开。

## 2. 新旧架构对比

| 维度 | 旧架构（单仓库） | 新架构（双仓库解耦） |
|---|---|---|
| 原始与长期数据存放 | 主仓库 `data/stories`、`data/snapshots`、`data/comments` | 数据仓库 `hn-pulse-data`（主仓已 `git rm` 移除旧目录并加 `.gitignore` 防回写） |
| 主仓库保留内容 | 全量原始快照、评论、文章元数据 + 全量分析结果 | 代码、配置、测试；最新轻量榜 `data/latest/`；最近 7 天临时数据 `data/recent/`；元信息与数据仓库索引 `data/meta/` |
| 快照写入 | 写主仓库按采集日分片（120 天） | 写数据仓库 `snapshots/YYYY/MM/DD.json`（180 天，最小间隔去重 + `allowed_ids` 限定仅当前追踪池产生新点） |
| 评论写入 | 整棵 bundle 合并重写（5.18 MB） | 全局按评论 ID 去重**只写新增**；`fetches` 单独记录每次抓取元信息；30 天原文过期后只保留 `comment-stats` 统计 |
| 历史曲线读取 | 预打包进 400 个详情 JSON（每篇部署上传） | 按需读取数据仓库按月 64 桶聚合的 `article-history` 文件（**1 个文件/篇**，桶级缓存） |
| 前端加载 | 首页只读 Pages 数据；详情整包读本地详情 JSON | 首页**0 次**数据仓库请求；详情当前值来自主仓库秒开，历史曲线/评论通过 `HistoryDataProvider` 并行按需读取 |
| 故障隔离 | 采集失败保护旧文件（已有） | 采集失败保护数据仓库与主仓文件；**数据仓库网络故障时首页与当前数据照常**，历史卡片区独立提示并可重试 |

## 3. 新数据仓库目录结构

仓库：`https://github.com/qiakai/hn-pulse-data`（Public，`main` 分支，`schema_version: 2`，无前端与采集代码，仅数据文件、索引、报告和说明 schema 的 README）。

```
hn-pulse-data/
├── articles/YYYY/MM.json                     # 文章基础信息（长期）
├── snapshots/YYYY/MM/DD.json                 # 原始快照日分片（180 天）
├── article-history/YYYY/MM/bucket-00..63.json # 按 sid%64 分桶的单篇曲线物化读模型（随快照保留期同步裁剪）
├── comments/YYYY/MM/DD.json                  # 新增评论原文（按评论 ID 全局去重）+ 每次抓取记录（覆盖率/状态/top_kids）（30 天）
├── comment-stats/YYYY/MM/DD.json             # 评论数量与覆盖率统计（长期）
├── daily/YYYY/MM.json                        # 每日统计按月分片 days{date: doc}（长期）
├── rankings/daily/YYYY/MM/DD.json            # 每日排行榜（180 天）
├── manifest/
│   ├── index.json                            # 根索引：日期范围、保留策略、月度子索引映射、文章索引 min_id/max_id、计数
│   ├── files/files-YYYY-MM.json              # 按月文件索引（path/type/start/end/records/bytes/schema_version/updated_at/sha256）
│   └── articles/YYYY-MM.json                 # 按月文章索引（history_path、comment_dates、comment_summary）
└── reports/                                  # resource-latest.json、cleanup-latest.json
```

索引按月拆分、永不无限增长；`verify_manifest` 在每次采集/分析/清理后核验文件集合、`records`、`bytes`、`sha256`、`schema_version` 完全一致及零重复。

## 4. 数据采集范围

- 五类榜单（HN Top / New / Best / Ask / Show）：小时模式拉取榜单前 200/100/100/50/50，日模式更宽；加上现有池成员与候选构成并集抓取详情。
- **持久化追踪池上限 600 篇**（实测线上首页当前追踪池恰好 `600` 篇），优先级综合官方 Top 位置、Best、新发高分、1h/6h 评论增量、持续活跃窗口与同年龄评论分位。
- 退出机制：48 小时无 Points/Comments 变化且不在官方 Top（`inactive_timeout`）、`deleted`/`dead` 立即退出（已知失效文章连详情请求也跳过，本轮实测 `skipped_known_deleted_or_dead` 计数记录于摘要）、或超池上限按分数淘汰。
- 只有当前在池文章才写入新快照（`append_snapshots(..., allowed_ids=pool_ids)` 强制拦截非池文章并统计 `skipped_not_in_pool`）；退出文章历史保留在文章索引与 `article-history` 中（实测 1,054 篇非活跃历史文章仍可查询，线上非活跃文章 `50993391` 详情页正常渲染 2 条历史曲线）。

## 5. 每种数据的保留期限（全部来自 `config/data-policy.json`）

| 数据 | 采集/更新频率 | 保留期限 | 存放位置 |
|---|---|---|---|
| 文章基础信息 | 每小时采集时 merge 更新可变字段 | 长期（null） | 数据仓库 `articles/` |
| Points/Comments 快照 | 每小时（最小间隔默认 900s） | 180 天（主仓库临时副本 7 天） | 数据仓库 `snapshots/` + 同步裁剪的 `article-history/`；主仓 `data/recent/snapshots/` |
| 重点评论原文 | 按需（小时 ≤40 篇 / 日 ≤80 篇，多因子优先级） | 30 天原文；覆盖与数量统计长期 | 数据仓库 `comments/`、`comment-stats/` |
| 每日统计 | 每次分析更新当天，每日归档 | 长期 | 数据仓库 `daily/YYYY/MM.json` |
| 每小时排行榜 | 每小时 | 主仓库 7 天 | 主仓 `data/latest/dashboard.json` 与 `data/recent/hourly-rankings/` |
| 每日排行榜 | 每天 | 180 天 | 数据仓库 `rankings/daily/` |
| 文章详情索引 | 每小时更新 | 长期 | 数据仓库 `manifest/articles/YYYY-MM.json` + `article-history` |

## 6. 迁移的数据文件数量

- 迁移源：主仓库旧 `data/` 中 **28 个 JSON 文件，共 7,960,539 字节**（审计前基线；后续定时任务在迁移前又增加了部分提交，正式运行迁移时读取的是当时最新磁盘内容，计数同样为 1,506 文章等快照一致口径——以 `data/meta/migration-report.json` 为准）。
- 迁移后（经桶聚合优化后的正式提交 `dc8faa6`）：数据仓库生成 **89 个被索引数据文件**（1 个 `articles`、2 个 `snapshots`、64 个 `article-history` 桶文件、10 个 `comments`、10 个 `comment-stats`、1 个 `daily`、1 个 `rankings/daily` 和 3 个 `manifest` 文件，后又在增量更新中变化）。
- 主仓库旧数据直到第 6 步线上验收通过后才于第 7 步通过 `git rm` 清理，迁移全程未提前删除、未重写 Git 历史。

## 7. 迁移前后的文章、快照、评论记录数量

（记录于 `data/meta/migration-report.json` 与 `verify_migration()` 10 项布尔检查全为 `true`）

| 核对项 | 迁移前（旧主仓库） | 迁移后（数据仓库 v2） | 结论 |
|---|---|---|---|
| 唯一文章 ID 数 / ID 集合 | 1,506 | 1,506（集合逐一相等） | 完全一致 |
| 快照点数（按 `(story_id, ts)` 去重后） | 3,971（1,506 篇有快照） | 3,971 | 完全一致、无重复 |
| 快照日期范围（UTC） | 2026-12-29 至 2026-12-30 | 2026-12-29 至 2026-12-30 | 完全一致 |
| 唯一评论 ID 数（集合比对） | **11,126**（原始记录条目 11,205） | **11,126**（存储记录 11,126，ID 全集逐一相等） | 唯一 ID 零丢失、重复消除 |
| 跨分片重复评论条目 | 79 条（HN 合并串所致） | 0 条重复（`verify_manifest` 强制检查通过） | 主动修复了旧数据缺陷并在迁移摘要中披露 |
| Manifest 与实际文件一致性 | — | 路径、记录数、字节数、sha256 全部相等 | 通过 |

迁移后数据仓库在真实采集下继续增长：截至最后统计唯一评论记录已达约 11,700+（每次真实采集仅新增数百条，跳过数千条重复——例如一次本地实测仅新增 455 条而跳过 3,496 条重复评论，节省约 **88%** 评论写入）。

## 8. 迁移前后的仓库体积

| 指标 | 改造前主仓库 | 改造后主仓库 | 数据仓库 `hn-pulse-data`（新建） |
|---|---|---|---|
| 工作区 `data/` 数据文件大小 | 7.9 MB → 清理前 **9,869,178 B（52 文件）** | **1,874,890 ~ 1,935,003 B（20 文件）**（约 1.8 MB，较删除前减少 **~80%**） | **13,591,363 B（94 个数据文件）**，含 README 的工作树 **13,592,049 B（约 12.96 MiB）** |
| 项目工作树（不含 `.git`/`node_modules`/`dist`/`.data-repo`） | 约 10 MB+（`data/` 近 10 MB） | **3,713,633 B（3.54 MiB，92 文件）** | — |
| 本地 `.git` 目录原始大小 | 8.6 MB | 约 8.7 MB（含未 gc 松散对象） | 约 13.88 MB（本地 `.data-repo/.git` 未打包松散对象） |
| 全量 Git 历史打包对象 `size-pack`（临时复制后 `git gc` 实测压缩 pack） | 初版 pack 2.77 MiB（早期小提交少） | **3,608,576 B（3.44 MB）** | **4,413,440 B（4.21 MB）** |
| GitHub API `.size` 字段 | 审计时 7,893 KB | 7,893 KB（GitHub 异步 housekeeping 更新滞后） | 0 KB（API 尚未完成首次体积统计，实际远端已含完整提交与数据） |

**重要说明**：GitHub API `.size` 字段是异步延迟更新的（数据仓已有 13.6 MB 文件而 API 显示 0），因此用本地临时副本 `git gc` 的 `size-pack` 测量全量历史对象压缩体积。按规则未重写 Git 历史，主仓库旧提交中的历史 blob 仍保留在 `.git` pack（3.44 MB）中，只是当前工作目录不再保留原始大分片。

## 9. 主仓库和数据仓库实际体积分解

数据仓库 94 个数据文件的构成（最后一次资源报告实测）：
- `articles`：1 个文件，1,411,879 B（约 1.35 MB）
- `snapshots`：2 个文件，140,276 B（约 0.13 MB）
- `article-history`（64 桶读模型）：64 个文件，3,642,260 B（约 3.47 MB）
- `comments`（30 天内新增评论原文）：10 个文件，7,660,591 B（约 7.31 MB）
- `comment-stats`（覆盖统计，长期）：10 个文件，207,453 B
- `daily`（长期）：1 个文件，5,052 B
- `rankings/daily`：1 个文件，61,662 B
- `manifest`（按月索引）：3 个文件，458,339 B（约 0.44 MB，含 sha256 字段，非无限增长）

主仓库 `data/`（20 个文件）仅含 `data/latest/`（dashboard、stories-index、history-config 与 6 张 Draw SVG）、`data/meta/`（state、tracking-pool、comment-coverage、data-repo 同步信息、resource-report 等）和 `data/recent/`（7 天内临时快照和小时榜）。当前两项体积均**远低于预警阈值**（主仓 200 MB、数据仓 500 MB / 1 GB，资源报告 `warnings: []`）。独立 `cleanup.yml` 每天 UTC 03:43 自动清理并刷新资源报告。

## 10. GitHub Actions 执行结果

跨仓凭证使用主仓 Secret `HN_DATA_REPO_TOKEN`（通过加密管道从 `gh auth token` 写入，从未打印或写入代码；日志由 GitHub 自动掩码）。`collect`/`daily`/`cleanup` 预检 Secret 缺失立即报明确 `::error::` 并退出（单测已验证 `cli.py check-auth` 无 token 时非零退出且报错包含 `HN_DATA_REPO_TOKEN`）。

真实线上运行记录（GitHub `actions/runs/<id>`）：
| Run ID | 工作流 | 事件 | 结果 | 说明 |
|---|---|---|---|---|
| 52748262407 | collect | `workflow_dispatch` | success | 新架构首次在 Actions 上跨仓 checkout、写数据仓并推送成功，并触发自动部署 |
| 52748275355 | cleanup | `workflow_dispatch`（dry_run=false） | success | 单测 + 清理计划 + 执行 + manifest 校验 + 资源报告 + 两仓增量提交成功 |
| 52749003946 | daily | `workflow_dispatch`（单独触发） | success | 日统计、每日排行榜、Draw SVG、Algolia 缓存与资源报告写入数据仓成功（回写 `daily` 文件与 6 张 Draw SVG） |
| 52749274213 | cleanup | `workflow_dispatch`（`dry_run=true, ref_date=2027-06-01`） | success | 未来日期预演计划列出 10 个文件（7,582,929 B）与主仓 2 个临时文件将删，实际 `executed: false` 且 0 删除、0 提交 |
| 52749662063 | collect | `workflow_dispatch`（主仓旧目录删除后） | success | 主仓旧目录删除后采集照常成功，且**没有重新生成** `data/stories|snapshots|comments|analytics`（本地 pull 验证 4 个目录均 absent） |
| 52748244677 / 52749641529 / 52749991771 / a9e2413 对应 deploy | deploy | `push` / `workflow_run` | 全部 success | 单测、TS Provider 测试、构建、JSON/Draw 一致性检查、远端 manifest 可达性验证、Pages 发布均通过 |

同时说明两个真实平台现象（非代码缺陷）：
1. **并发组替换排队任务**：连续同时派发 collect、daily、cleanup 时，三者因共享 `concurrency: group: hn-pulse-data, cancel-in-progress: false` 串行运行（并发保护有效），但 GitHub 并发组最多保留 1 个运行 + 1 个 pending，导致最早排队中的 `daily`（run `52748268797`）被后来的 `cleanup` 替换而 `cancelled`；其对应的 `deploy` 因 `conclusion == 'success'` 条件不满足正确 `skipped`（未部署无效数据）。随后单独触发 `daily` 立即成功。
2. **定时调度延迟**：改造前 GitHub `schedule` 已多次真实自动执行（如 collect `52720388441`、daily `52698311056`），但 daily 从 UTC 00:27 延迟到 06:53 才派发；窗口指标基于真实快照时间戳差值计算，不受延迟影响。

增量写入证据（`hn-pulse-data` 提交历史实测）：
- `acda0f4`（cleanup）仅修改 **4 个文件**；
- `6ee7607`（hourly）修改 **80 个文件**（全是当日变化的快照/文章/评论/桶/索引，不含全量历史重传）；
- `504b4d2` 仅修改 **3 个文件**；
- `140ec50`（资源报告刷新）仅修改 **1 个文件**。
重复运行无数据变化时 `_write_if_changed` 跳过写盘、push 脚本检测 `git diff --cached --quiet` 直接跳过提交，支持重复执行安全与断点续传（重跑幂等，推送失败保留本地提交并 rebase 重试，绝不 force push 或清空历史）。

## 11. 网站真实浏览器验收结果

使用自研 `scripts/cdp_verify.mjs`（Chrome DevTools Protocol，原生 WebSocket 抓包）对线上 `https://qiakai.github.io/hn-pulse/` 实测：

- 首页 KPI 真实值：600 篇当前追踪文章、63,542 评论总量、130,642 Points 总量、15 个活跃领域；6 张 Draw SVG 与 ECharts 正常渲染。
- 详情页 `#/story/51080837`（真实热门讨论文章）：历史曲线 2 个 ECharts 画布、9 个真实快照点（2026-12-29 11:47 至 2026-12-30 12:26 UTC）、108 条去重评论树节点、最新抓取覆盖摘要与更新时间正常显示，无 `error-box`。
- **非当前池历史文章** `#/story/50993391`（已不在 600 池中）：线上正常显示标题 `Pi Roam` 与从数据仓库拉取的 2 个历史曲线画布。
- **不存在文章 ID** `#/story/99999999`：显示明确的“未找到文章 #99999999 的当前或历史记录”横幅与 HN 官方链接，无卡死加载、无整页崩溃。
- **历史仓库故障隔离**：用 CDP `Network.setBlockedURLs` 屏蔽所有含 `hn-pulse-data` 的请求后冷加载线上网站——首页完整渲染全部 KPI 且无 `error-box`；详情页当前 Points KPI（3,079）仍正常显示，历史曲线与评论卡片区各自显示明确网络失败原因、重试按钮和 HN 跳转链接，`page_crash: false`。
- 移动端 390×844 视口：`viewport_width = 390`、`document_scroll_width = 390`（修复了改造中发现的 grid `1fr` 最小内容宽度撑宽问题，零页面横向溢出）。

## 12. 首页加载性能（线上实测，禁用浏览器缓存冷加载）

- KPI 内容出现耗时：**1,805 ms**（通过本地代理出口访问 GitHub Pages 的网络环境；页面无外部字体/CDN 依赖），4 个 ECharts 图表紧随 KPI 渲染。
- 首页请求总数（不含浏览器缓存命中）：**6 个请求**，传输编码后字节合计 **362,944 B（约 354 KB）**（HTML + CSS + JS + `dashboard.json` + `stories-index.json` + Draw SVG 懒加载部分）。
- 首页对数据仓库 `hn-pulse-data` 的请求次数：**0**（`history_repo_requests_count = 0`）；重复请求的 JSON URL 数：**0**。

## 13. 历史数据加载性能（线上实测）

- **文章详情页历史部分**（从主仓库当前摘要出现后开始计时）：
  - 当前标题/KPI 摘要（主仓库 Pages 数据）：从导航起 **575 ms** 可见。
  - 历史曲线加载完成（数据仓库）：从导航起 **2,239 ms**。
  - 历史评论加载完成（数据仓库）：从导航起 **2,392 ms**。
  - 数据仓库请求文件数：**仅 5 个**（`manifest/index.json` + 对应月 `manifest/articles/2026-12.json` + 1 个 `article-history` 桶文件 + 2 个评论日分片），合计传输 **738,266 B（约 721 KB，主要为当日全量评论分片）**；总详情页请求 12 个，**无任何重复 JSON 请求**（对比若按 180 个日快照文件逐日拉取需几百个请求）。
  - **缓存命中实测**：同一 SPA 会话内离开详情再进入同一文章详情页，数据仓库请求数 **0**（Provider 内存缓存命中，0 字节重传）。Node 单元测试中多次重复调用 Provider 亦实测 `fetch_calls` 增量为 0（整体测试 10 次 fetch、27 次缓存命中）。
- **历史数据浏览页 `#/history`**（新增页面，支持按日期范围与日期交互查询）：
  - 可用日期范围与索引统计加载：**161 ms**。
  - 跨日期每日统计（成功渲染折线图）+ 每日排行榜（成功渲染 30 行榜单表）查询耗时：**921 ms**。
  - 这两项查询的数据仓库网络请求：仅 **4 个文件**，合计 **18,052 B（约 17.6 KB）**，重复 JSON 请求为 0。

## 14. 未来一年数据增长估算（基于真实采集文件，非拍脑袋理论值）

- 估算输入取自 `data/meta/resource-report.json`（`growth_observed`）：日均增量只按**有快照分片的 2 个真实采集日**（2026-12-29、2026-12-30）计算，排除 8 个迁移回填的旧日期评论分片（已在报告中单列说明，不混入每日速率）：
  - 快照原始分片日均：**70,138 B/天**（约 68.5 KiB/天；当前受 GitHub cron 实际触发次数与 900s 间隔影响，样本仅 2 天）；
  - 评论原文日均新增：**1,418,932.5 B/天**（约 1.35 MiB/天）；
  - 原始快照 + 评论合计日均新增：**1,489,070.5 B/天**（约 1.42 MiB/天）。

| 时间跨度（按每月 30 天） | 数据仓工作区数据文件（稳态模型：评论 ≤30 天、快照 ≤180 天） | 数据仓工作区（不清理线性上界） | 数据仓 Git 历史对象累计估算（不清理/不重写历史） |
|---|---|---|---|
| 未来 3 个月（90 天） | **91,832,799 B（约 87.6 MiB）** | 147.6 MB | **152,234,329 B（约 145 MiB）** |
| 未来 6 个月（180 天） | **137,455,363 B（约 131 MiB）** | 281.6 MB | **286,250,674 B（约 273 MiB）** |
| 未来 1 年（360 天） | **212,433,391 B（约 203 MiB）** | 549.7 MB | **554,283,364 B（约 529 MiB）** |

结论与监控含义：
- 稳态工作区受 30 天评论/180 天快照上限约束，一年后预计约 **200 MB** 数据文件（若滚动压缩索引和桶重排会产生小幅额外写放大），低于数据仓 500 MB 工作区预警阈值。
- **Git 历史对象只增不减**：若不清理历史 blob，一年历史对象约 **0.5–0.6 GB**（pack 压缩后通常还会更小，估算按未压缩新增速率给出保守上界），一年内大概率低于 1 GB 评估线；按当前项目内部阈值（500 MB 警告、1 GB 评估）需要持续靠 `cleanup.yml` 自动记录的资源报告监控，若未来触发 1 GB 预警再评估按月归档分片或冷归档分支（第一版不擅自重写 Git 历史）。
- 主仓库每天只提交轻量 `data/latest`、`data/recent`（7 天）和 `data/meta` 的 diff，一年增量预计在几十 MB 级别，远低于 200 MB 预警阈值。

## 15. 尚未解决的问题

1. **凭证权限粒度**：当前 GitHub Secret `HN_DATA_REPO_TOKEN` 的值来自本机 `gh` 登录的 classic PAT（具备该账户 `repo` 等权限，而非仅 `hn-pulse-data` 的 fine-grained token）。凭证已通过 GitHub Secrets 加密存储且日志掩码，未写入代码或文件，但仍建议日后在 GitHub 网页生成“仅限 `qiakai/hn-pulse-data` 仓库 Contents: Read/Write”的 fine-grained PAT 覆盖同名 Secret（工作流无需任何改动）。
2. **GitHub API `.size` 滞后与 cron 调度延迟**：GitHub 仓库体积字段更新慢（数小时级），新仓库当天显示 0 KB；GitHub `schedule` 存在数十分钟至数小时排队延迟（实测 daily 延迟约 6.5 小时），这不是代码能强制的，当前用真实时间戳差值口径容忍了它。建议未来如需更高时效可在 README 提醒用户偶尔手动触发或降低对精确整点的预期。
3. **并发组最多 1 个排队任务**：手动同时连续点多个任务时，中间 pending 任务会被后来者替换取消（GitHub 平台语义）。如需杜绝手动排队被取消，可在未来增加单入口调度或队列 orchestrator；目前 cron 与 `workflow_run` 链路不受影响，数据仓库从无并发写冲突。
4. **评论树部分父节点跨日期缺失**：评论只存首次入库日分片，前端单篇最多加载最近 4 个评论日期分片。若某篇评论分布在 >4 个采集日或早期父评论已超出加载日期窗口，子回复会被放在顶层并保留真实 `L` 深度标识（不丢失已加载评论，但跨窗口层级缩进不完整），页面已明确说明。
5. **样本期较短的体积估算**：日均新增评论/快照速率只基于上线后 2 个完整/部分采集日实测，季节波动（周末、大事件）会带来偏差；`cleanup.yml` 每天生成资源报告并累积长期观测后预测会更准。
6. **主仓库 Git 历史中的旧原始 blob**：按用户要求未重写 Git 历史，主仓库历史提交里的旧 `data/` 文件仍存在于旧 pack 中（约 3.44 MB，体积很小）；未来如确实需要彻底清除，可在仓库备份后由用户主动决定一次性 `git filter-repo`（本次明确未做）。
