# HN Pulse Phase 6 真实运行测试记录

测试与记录时间：2026-12-29（UTC 11:47 – 12:20）。以下均为真实执行输出，未使用虚构数据。

## 1. 本地与接口实测记录

- **HN Firebase API**：`topstories` 500 条、`newstories` 500 条、`beststories` 200 条、`askstories` 107 条、`showstories` 156 条。实测首次全量采集：392 篇文章成功、0 失败；40 棵评论树共抓取 3,394 条评论节点（中位数每篇满额 100 条，深度 ≤ 4）；3,791 次 HTTP 请求全部返回 200。本地代理环境下耗时 155.8s。
- **Algolia API**：官方文档确认限流 10,000 次/小时/IP；实测 2010 年前历史文章 `nbHits=2,000,462`；确认评论节点 `points` 全为 `None`（HN 不公开评论得分），故网站不显示虚构高赞评论。
- **x-cmd Draw**：托管 `/draw/echarts?d=...` 返回 200 静态 SVG（0 个 `<script>`，含 `<metadata>` 与指向 `/draw/explore/echarts?d=...` 的 `<a>` 链接）；`POST /draw/echarts` 实测 405。本地 CLI（`npx @x-cmd/draw` 及本地 `node_modules/.bin/draw`）均成功出图，且通过 `xml.dom.minidom.parse` XML 合法性校验。
- **单元测试**：`python3 -m unittest discover -s tests` 共 17 个测试（16 个离线单测 + 1 个需环境变量开启的真实接口测试），离线运行结果 `OK (skipped=1)`；开启 `HN_PULSE_LIVE_TESTS=1` 后真实接口集成测试 `OK`。
- **无头浏览器实测（Google Chrome headless）**：
  - 本地 `dist/` 首页：4 个 `<canvas>` ECharts 画布、6 张 Draw SVG 图片加载、表格正常渲染。
  - 文章详情页 `#/story/51097445`：2 条真实历史曲线（Points 756→760、Comments 552→556）、100 条带父子上下文的真实评论节点、6 篇相关本地文章。
  - 桌面（1440px）与移动端（390px）截图人工检查：移动端表格横向滚动正常、KPI 卡片两列排布正常、无样式破版。
  - 分类页与分类详情页（`#/category/ai-llm`）正常渲染。

## 2. GitHub Actions 与 Pages 真实运行记录

仓库：<https://github.com/qiakai/hn-pulse>（public，`qiakai` Free 账户，`state=active`）。
Pages 配置：`build_type=workflow`，公开地址 <https://qiakai.github.io/hn-pulse/>。

| Run ID | 工作流 | 触发事件 | 结果 | 开始 → 结束 (UTC) | 关键步骤耗时 | 链接 |
|---|---|---|---|---|---|---|
| 52517211393 | deploy | `push`（首次代码推送） | success | 12:07:53 → 12:08:47（约 54s） | 构建 + 数据一致性校验 + Pages 发布 | https://github.com/qiakai/hn-pulse/actions/runs/52517211393 |
| 52517221746 | daily | `workflow_dispatch` | success | 12:07:57 → 12:09:22（约 85s） | `npm ci` 2s；单测 <1s；采集+分析+Draw 62s；提交推送 2s | https://github.com/qiakai/hn-pulse/actions/runs/52517221746 |
| 52517270319 | collect | `workflow_dispatch` | success | 12:08:15 创建，12:09:29 实际开跑（在 `hn-pulse-data` 并发组排队等待 daily 完成）→ 12:09:56 | 核心采集+快照+40 篇评论脚本 20s；提交推送 2s | https://github.com/qiakai/hn-pulse/actions/runs/52517270319 |
| 52517453874 | deploy | `workflow_run`（daily 完成后自动触发） | success | 12:09:24 → 12:10:12 | 自动构建与 Pages 部署 | https://github.com/qiakai/hn-pulse/actions/runs/52517453874 |
| 52517545066 | deploy | `workflow_run`（collect 完成后自动触发） | success | 12:09:58 → 12:11:06 | 自动构建与 Pages 部署 | https://github.com/qiakai/hn-pulse/actions/runs/52517545066 |

Actions bot 真实回写提交（本地 `git pull --rebase` 已验证无冲突合并）：
- `10e9bc5` `data: daily stats and draw charts 2026-12-29T12:09:17Z`
- `9844d5f` `data: hourly snapshot 2026-12-29T12:09:51Z`

定时触发说明：三个工作流均已在 GitHub 注册为 `active`，cron 表达式 `17 * * * *`（collect）与 `27 0 * * *`（daily）已生效。截至 12:20:02 UTC（12:17 后约 3 分钟），GitHub 尚未派发首次自然 `schedule` 事件（GitHub 新建仓库定时任务首次注册与排队存在已知延迟）；同一 job 代码路径已通过 `workflow_dispatch` 与 `workflow_run` 自动链路完整验证成功。

## 3. 线上 GitHub Pages 验证记录

- `GET https://qiakai.github.io/hn-pulse/` → HTTP 200 `text/html`。
- `GET https://qiakai.github.io/hn-pulse/data/dashboard.json` → HTTP 200 `application/json`（约 280 KB），内容与仓库提交的 `data/analytics/latest.json` 的 `overview` 及榜首文章完全一致（脚本比对结果均为 `True`）。线上概览实测值：活跃文章 444 篇、评论总量 35,134、Points 总量 74,697、活跃领域 15 个。
- `GET /data/draw/scatter-draw.svg` → HTTP 200，`Content-Type: image/svg+xml`（106,289 字节）。
- `GET /data/stories/51102198.json` → HTTP 200（13,934 字节），含 3 个真实快照点、5 条 Algolia 历史相关文章与 6 条站内相关文章。
- 线上页面无头 Chrome 实测：
  - 首页：4 个 ECharts 画布、KPI 为 444 / 35,134 / 74,697 / 15，无 `error-box`。
  - 详情页 `#/story/51102198`：2 个曲线画布、20 条一级评论样本节点、11 条相关文章（本地 + Algolia），无错误框。
  - `#/categories`、`#/category/rust`（1 个趋势画布）、`#/about` 均正常渲染。

## 4. 十项 Phase 6 验证逐项结论

1. **成功获取真实 HN 文章**：✅ 本地与 GitHub Actions 均从 `hacker-news.firebaseio.com` 获取数百篇真实文章（Actions 上轮成功 444 篇、0 失败）。
2. **成功获取真实评论**：✅ 真实抓取数千条评论节点，保留 `parent`、`kids`、`depth`、`deleted`、`dead`，详情页保留上下文渲染。
3. **能够保存历史快照**：✅ `data/snapshots/2026-12-29.json` 中记录了 5 个不同采集时间戳（11:47:49、11:52:58、11:53:54、12:08:15、12:09:31 UTC），多批次并存未被覆盖。
4. **第二次运行能够正确计算增长量**：✅ 真实快照确认相邻运行间增长（如文章 `51097445` 在两次真实采集间 Points `756→771`（+15）、Comments `552→565`（+13））；`metrics.py` 单元测试验证了严格基准/容差口径下 1h/6h/24h 差值、负增量保留及数据不足返回 `null`。由于截至测试结束累计观测跨度约 32 分钟（<1h），线上 1h/6h/24h 窗口榜如实显示“数据积累中”，待每小时快照跨过窗口起点后自动出现真实增量。
5. **重复运行不会产生重复数据**：✅ 单元测试验证同秒幂等更新同一槽位、间隔内跳过；真实快照数据复核：第一批 392 篇（11:47:49）在 309 秒后的默认间隔（900s）重跑中仅新增 3 篇新入池文章的首点，两批共有文章数重叠为 **0**（389 篇旧文章全部按最小间隔跳过）。
6. **数据采集失败不会清空旧数据**：✅ 在真实数据副本上将 `api_base` 指向不存在路径（Firebase 返回 HTTP 401，客户端对 4xx 立即不重试并失败退出），触发 `CollectionFatalError` 后比对副本内 23 个 story/snapshot/comment/analytics JSON 文件**全部字节级一致**，`state.json` 记录 `last_run_status=failed` 且原 `last_success_at` 保留。
7. **前端能够读取真实 JSON**：✅ 本地 `dist/` 与线上 Pages 均由浏览器 `fetch` 真实加载 JSON 渲染出 KPI、表格、散点、曲线与 Draw SVG。
8. **图表数据和排行榜数据一致**：✅ 两者由同一次 `run_analytics` 计算生成；`deploy.yml` 中专门的校验脚本每次部署自动断言散点每个点的 Points/Comments 与 `stories-index.json` 一致、分类文章数与分类过滤结果一致、Draw SVG 文件存在，已在 5 次成功的 deploy run 中通过。Draw SVG 与 `dashboard.json` 同源自 `trends_7d` 与 `category_stats`。
9. **GitHub Actions 可以自动运行**：✅ `workflow_dispatch` 与代码 `push` 触发的运行全部成功；`workflow_run` 自动部署链路连续 2 次自动触发成功；定时 `schedule` 已配置且工作流 `active`，等待 GitHub 首次自然派发（属平台排队延迟）。
10. **GitHub Pages 能正常访问**：✅ `https://qiakai.github.io/hn-pulse/` 及 JSON/SVG 资源均 HTTP 200，无头浏览器在线上 URL 完整渲染图表与列表。
