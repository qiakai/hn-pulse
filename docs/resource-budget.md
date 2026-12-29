# HN Pulse 免费额度与资源预算报告

编制日期：2026-12-29。适用对象：GitHub Free 个人账户（`qiakai`）下的公开仓库 `qiakai/hn-pulse`。

## 1. 各服务费用与免费额度核对

| 资源 | 是否收费 | 免费额度/限制 | 本项目预计用量 | 是否有隐藏付费依赖 |
|---|---|---|---|---|
| GitHub Actions（公开仓库，GitHub-hosted 标准 runner） | 免费 | 公开仓库标准 runner 免费（官方 Billing 文档确认）；单 job 最长 6 小时；schedule 仅在默认分支 | 每小时 1 次采集（约 1.5–4 分钟）+ 每日 1 次全量/Draw（约 3–6 分钟）+ 每次触发 Pages 部署（约 1–2 分钟） | 无。不使用私有 runner、不购买额外分钟数；不使用需要付费 Marketplace 的应用 |
| GitHub Pages | 免费（需公开仓库） | 站点 ≤ 1 GB；月带宽软上限 100 GB；自定义 Actions 部署不受每小时 10 次 branch 构建软限制；部署超时 10 分钟 | 首月站点预计 15–60 MB（远低于 1 GB）；月访问量按 1 万次、平均传输 150 KB 估算约 1.5 GB/月（约为软上限的 1.5%） | 无 |
| HN Firebase API | 免费 | 官方公开 API，无 Key、无配额计费 | 见下方“API 请求预算” | 无 |
| Algolia HN Search API | 免费 | 官方文档：单 IP 10,000 请求/小时 | 每次分析最多对 60 篇重点文章各查 1 次相关历史文章（Actions runner 出口 IP 共享但用量极小，且失败即降级） | 无 |
| x-cmd Draw | 开源 Apache-2.0 | 本地 CLI（`@x-cmd/draw`）完全本地渲染 SVG，零 API 配额、零网络依赖；在线 GET 仅浏览器 Explore 点击时按需使用 | 每日在 CI 本地渲染 4–8 张 SVG，不走托管 POST（避免限流与当前实测的 502） | 无（运行时仅可选打开 `x-cmd.com/draw/explore/...` 网页，不收费） |
| ECharts（前端交互图表） | 开源 Apache-2.0 | npm 依赖，打包进静态 JS | 构建时打包一次 | 无 |
| Python 3.11 / Node 20 | 开源免费 | runner 预装或官方 `setup-python` / `setup-node` | — | 无 |

**结论：没有任何必须付费的服务；代码与配置中不写入任何硬编码 Token。数据回写只用 Actions 内置 `GITHUB_TOKEN`（`contents: write`），Pages 部署使用 `pages: write` + `id-token: write` OIDC，不使用 PAT。**

## 2. API 请求量与执行时间预算

### 每小时采集（`collect`）
- 榜单 ID 列表：5 次请求。
- 文章详情（重点追踪池）：
  - `top[:200]` + `best[:100]` + `new[:100]` + `ask[:50]` + `show[:50]`，去重后约 380–450 篇；并入近 48 小时仍在活跃追踪的文章后封顶 **550 篇**。
  - 请求数：≤ 550 次。
- 评论抓取：每轮最多 **40 篇**重点文章，单篇最多 **100 条**评论、深度 ≤ 4。
  - 最坏情况上限：40 × 100 = 4,000 次；由于 4 层深度与 100 条上限同时作用、且多数评论无子节点，典型值约 **800–1,800 次**。
- 合计：典型 **1,400–2,400 次/小时**，硬上限约 4,555 次/小时。
- 时间估算：24 线程并发、单请求均值按 0.4s（含重试损耗）计，2,400 × 0.4 / 24 ≈ **40 秒纯抓取**；加上 Git checkout/pull/commit/push 与分析导出（约 20–40s），总 job 时间约 **1.5–3 分钟**，极端重试下 < 8 分钟（job `timeout-minutes: 15` 兜底）。

### 每日任务（`daily`）
- 文章详情封顶 900 篇；评论刷新最多 80 篇 × 100 条上限（典型 3,000–5,000 次请求）。
- Draw CLI 渲染约 6 张 SVG：首次 `npx` 下载包约 5–10s（可用 `actions/setup-node` + npm cache 缓存 `@x-cmd/draw`），本地渲染每张 < 1s。
- 总 job 时间预计 **3–7 分钟**。
- 每日请求量合计 ≈ 24 × 2,000 + 5,000 ≈ **5.3 万次/天**，分散在全天 24 次独立任务中，平均约 0.6 请求/秒，对 Firebase 属于温和负载；Algolia 每天 ≤ 1,440 次请求且单次分析峰值 ≤ 60 次/分钟（远低于 10,000 次/小时限额）。

## 3. 存储与 Git 仓库增长预算

按每小时追踪池 550 篇、每篇每小时 1 个快照点估算：
- 快照：550 点/小时 × 24 = **13,200 点/天**。每个紧凑元组 `[1767001000,752,545,165]` 约 26 字节 + 引号开销，含 JSON 分隔约 **32 字节/点** → **约 0.42 MB/天（未压缩 JSON）**，一年（若不清理）约 155 MB。
- 配置默认 `snapshot retention_days = 120`：滚动保留最近 120 天原始快照 → 快照目录稳定在 **约 50 MB** 左右。
- 文章元数据：每天新增/追踪约 800–1,200 篇（含 `newstories` 补充），每篇含标题/URL/标签等约 450 字节 → 约 0.5 MB/天 → 一年约 180 MB（Git 压缩后通常显著更小，因为 JSON 键名高度重复）。
- 评论：重点文章评论持续合并，预计每天新增约 3–8 MB 原始 JSON（Git zlib 压缩通常 4–6 倍压缩率）。一年 Git 仓库增长预计 **300–700 MB** 裸仓库远端体积；为防超出最佳实践：
  - 前端发布的 `public/data/stories/{id}.json` 仅对重点 Top 400 文章生成，且 `public/` 由构建生成、可通过 `.gitignore` 忽略（Actions 在部署前本地生成 `public/data/` 再 build，**不把生成后的详情小文件反复提交进 Git 历史**！只有 `data/` 持久化提交进 Git）。这一点能把每日 Git diff 控制在很小的范围内。
  - 若仓库体积超过 1 GB 警戒线，可在后续版本中启用月度快照压缩分片；当前 120 天滚动快照已给出明确上限。

## 4. 前端构建与 Pages 资源

- npm 依赖：仅 `vite`、`typescript`、`echarts`、`@x-cmd/draw`（dev 依赖，CI 渲染 Draw 用）。`npm ci` 约 10–20s，`vite build` 约 3–8s。
- 页面首屏只加载 `dashboard.json`（约 150–400 KB）与 `stories-index.json`（约 200–500 KB，gzip 后合计约 80–150 KB）；单篇文章详情页按需懒加载 `stories/{id}.json`（20–80 KB）。单页传输约 200 KB，Pages 100 GB/月软上限可支撑约 40 万次完整页面加载量级（即使不计 gzip 也远超预期流量）。
- Pages 构建与部署 job 在 GitHub 官方超时限制 10 分钟内完成（预计总耗时 1–2 分钟）。

## 5. 安全与隐私检查清单

- 公开仓库内容：`data/`（全部来自公开 HN 接口：标题、URL、公开用户名、公开评论文本）、Python/TS 源码、GitHub Actions YAML、公开榜单与统计结果。**不含任何密钥、个人敏感信息或私有配置。**
- `GITHUB_TOKEN` 仅由 Actions 自动注入环境，用于 `git push`（通过 `actions/checkout` 默认 credential 持久化）与 GitHub API，从不写入任何文件或日志；提交邮箱使用公开的 `github-actions[bot]@users.noreply.github.com`。
- 评论与标题文本在写入 JSON 前做 HTML → 纯文本转换，前端渲染一律通过 `textContent` 或安全转义插入 DOM，防止存储型 XSS（HN 评论含任意 HTML/链接）。
- Actions 日志只打印汇总计数、耗时、文章 ID 与错误码，不打印环境变量或 Token。

## 6. GitHub Actions 实测耗时修正（2026-12-29 线上真实运行）

在 GitHub 官方 `ubuntu-latest` runner（美东/美西机房）实测，访问 Firebase 延迟远低于本地代理网络：
- `collect` job：核心 Python 采集+快照+40 篇评论+分析脚本仅耗时 **20 秒**（3,786 次 HTTP 请求全部 200、0 失败），提交与推送 2 秒，整个 job 活跃执行约 25 秒。
- `daily` job：`npm ci` 2 秒，单测 <1 秒，宽列表采集+80 篇评论+分析+Algolia 缓存+Draw SVG 共 **62 秒**，整个 job 活跃执行约 75 秒。
- `deploy` job：构建+一致性校验+Pages 部署完整链路约 **48–68 秒**。
按每小时 1 次采集 + 每日 1 次日更 + 每次约 1 分钟 Pages 部署估算，每天累计 GitHub-hosted runner 占用约 **40–60 分钟**（公开仓库免费），Pages 部署频率约每小时 1 次，远低于平台任何限制。
