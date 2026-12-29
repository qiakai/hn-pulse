# HN Pulse — 开发者热点观察站

HN Pulse 是一个自动运行的开发者热点观察站。它基于 **Hacker News 官方真实数据**，持续记录文章的 Points、Comments 历史快照与重点评论树，用确定性的统计方法和公开的关键词规则回答：

- 开发者今天最关注什么？
- 哪些文章引发了最多讨论？哪些话题正在快速升温？
- 哪些文章评论增长迅猛，哪些评论数相对 Points 偏高（高讨论候选）？
- AI / LLM、Linux、Rust、开源、开发者工具等领域近几天有什么变化？

**核心承诺**：不使用任何 AI API，不需要任何 API Key，不需要云服务器/VPS/数据库服务器，不依赖本地电脑常驻。所有采集、分析与部署均由 GitHub Actions 自动执行，GitHub Pages 免费托管。若历史数据不足，页面明确显示“数据不足 / 数据积累中”，绝不编造或估算增长量。

![HN Pulse 架构图](docs/assets/architecture.svg)

## 在线地址与仓库

- 网站（GitHub Pages）：<https://qiakai.github.io/hn-pulse/>
- GitHub 仓库：<https://github.com/qiakai/hn-pulse>

## 数据来源

1. **HN Firebase 官方 API**（实时文章、Points、descendants、评论树主数据源）：
   - 榜单：`topstories`、`newstories`、`beststories`、`askstories`、`showstories`
   - 详情：`item/{id}.json`
   - 文章字段：`id, title, url, by, time, score, descendants, kids, type, deleted, dead`，自帖 `text`（转纯文本后截断 2000 字）用于关键词分类匹配。
   - 口径注意：`score` = Points；`descendants` = 整棵评论树总评论数（不等于一级评论数，也不等于评论人数）；一级评论数 = `len(kids)`。
2. **Algolia HN Search API**（按需补充，不用于实时分数与增长）：
   - 官方限流：单 IP 10,000 请求/小时。
   - 用途：文章详情页的“历史相关搜索”（历史文章回溯覆盖至 2006 年 HN 创立）。
   - 其 `points` / `num_comments` 为索引时点值，页面已明确标注口径。
3. **评论得分说明**：HN 官方不公开单条评论得分（Firebase 与 Algolia 的评论对象均无 `score`/`points`），因此本站评论区按 **HN 原生 `kids` 顺序**展示，并可在同级回复内按回复数/时间重排，**不展示虚构的“高赞评论数”**。

## 历史快照与持久化设计

```
data/
  stories/YYYY-MM-DD.json          # 按文章创建日 UTC 分片的元数据、标签与命中关键词
  snapshots/YYYY-MM-DD.json        # 按采集日 UTC 分片的紧凑快照 [collected_at, score, descendants, kids_count]
  comments/YYYY-MM-DD.json         # 按父文章创建日分片的评论树（含 parent/kids/depth/deleted/dead/truncated）
  analytics/latest.json            # 最近一次完整分析结果
  analytics/daily/YYYY-MM-DD.json  # 由当天真实快照计算出的每日统计与分类统计
  analytics/draw/*.svg             # x-cmd Draw 本地渲染的持久化静态 SVG
  meta/state.json                  # 追踪池、上次运行状态、错误与请求统计
```

- **不覆盖历史**：已有历史分片只做合并追加，采集失败时不写坏任何已有数据文件（采用临时文件 + `os.replace` 原子写入）。
- **快照幂等**：同一秒时间戳重复运行覆盖同一槽位；距上一条已存快照小于最小间隔（默认 900 秒，配置可调）跳过追加，重复手动触发不会产生重复点。
- **仓库体积控制**：紧凑元组、按日分片、快照默认滚动保留 120 天（`snapshot_retention_days`）；前端详情包与 `public/data/` 由构建时本地生成，不重复提交进 Git 历史。
- **并发与冲突**：`collect.yml` 与 `daily.yml` 共用 `concurrency: hn-pulse-data` 串行执行；推送前 `git pull --rebase` 并带重试。

## 指标与榜单口径（全部公开）

| 指标/榜单 | 计算规则 |
|---|---|
| Points / Comments / 发布时长 / 一级评论数 | 最新一次成功抓取的 `score` / `descendants`；发布时长 = `(最新快照时间 - item.time)/3600`；一级评论数 = `len(kids)` |
| 每小时新增 Points / Comments | 优先按最近 6h 快照差值除以实际小时跨度；6h 不可得但首次追踪以来跨度 ≥1h 时回退为“自首次追踪均值”并标明口径；跨度 <1h 显示数据不足 |
| Comments / Points | `comments / max(points, 1)`，只表示讨论参与强度 |
| 1h / 6h / 24h 增长量 | 基准快照取 `t ≤ t_now - W` 且距窗口起点偏差 ≤ 容差（1h 容差 0.5h、6h 容差 2h、24h 容差 3h）的最新快照；增量 = 最新值 − 基准值（保留负数）；无合格基准返回 `null`（显示 `—`），绝不插值 |
| 综合热度榜 | 默认按 HN 官方 `topstories` 顺序（未入当前 Top 列表的按 Points 排后），前端支持切换 Points、Comments、评论增长、Points 增长、发布时间排序 |
| 评论最多榜 | 按 `descendants` 降序 |
| 评论增长榜 / Points 增长榜 | 按真实窗口增量降序（仅纳入基准充足文章，展示覆盖篇数） |
| 高讨论候选榜 | `Comments ≥ 30` 且发布 ≤ 72h，按 `Comments / max(Points, 1)` 降序；不称为“争议文章” |
| 持续热门榜 | 3h 窗口（首尾覆盖 ≥ 66% 窗口时长、偏差 ≤ 1h），窗口内新增评论 ≥ 10 或新增 Points ≥ 20 为活跃窗口；完整窗口 ≥ 2 且活跃窗口 ≥ 2 方可入榜 |

## 技术分类规则

配置文件：`config/categories.json`（人工可维护，无需改代码即可调整关键词）。

- 包含用户要求的 16 个分类 + `Other` 兜底，支持**多标签**（一篇 Rust 数据库文章可同时归入 Rust 与 Databases）。
- 大小写不敏感、字母数字边界保护（`node.js`、`AI` 等不会截断匹配），支持自定义正则上下文模式与命中关键词记录。
- 防误分类示例：
  - 单独出现 `AI` 只会命中 `AI / LLM`，**不会**命中 `AI Agent`（`AI Agent` 需要 `agent`/`agentic`/`coding agent`/`MCP server` 等证据）。
  - 单独的英文单词 `go`（如 “let's go”）不会命中 Go 语言；`golang`、`goroutine`、`written in Go` 等会命中。
- 分类统计同时给出**总量与平均值**，评论增长附覆盖率，多标签计数口径在页面明示。

## x-cmd Draw 集成（实测结论与分工）

详见 `docs/architecture.md` §1.3 的实测记录。经源码与接口实测确认：

- Draw 托管端（`/draw/echarts?d=...`、`/draw?type=...`）与本地 CLI 生成的都是**静态 SVG**：SVG 内嵌 `<metadata>`（完整原始数据/option），右上角带 `Edit @X-CMD` 链接指向 `https://x-cmd.com/draw/explore...` 交互编辑器（URL 保留完整数据与配置）。
- 静态 SVG 本身不支持网页内悬停 tooltip 与点击跳转；`POST /draw/echarts` 实测返回 405，POST 短链在当前网络下返回 502，而本地 npm CLI 渲染稳定、无 16000 字符 URL 上限。
- 因此本项目采用：
  - **浏览器端 ECharts（Apache-2.0）**：Points×Comments 可点击散点、历史 Points/Comments 曲线、分类 7 天多线趋势、每日趋势切换图、高讨论对比条形图（全部支持悬停 tooltip、响应式缩放）。
  - **x-cmd Draw（`@x-cmd/draw` 本地 CLI 离线渲染，Apache-2.0）**：
    - 首页“x-cmd Draw 静态矢量图”专区：每日观测评论趋势（`line`/`bar`）、分类平均 Points 排行（`hbar`）、高讨论文章评论数对比（`hbar`）、Points×Comments 散点（`echarts`）；
    - 重点文章详情页：快照历史 Points/Comments 双曲线（`draw echarts`）；
    - 每张 Draw 卡片附带“在 Draw Explore 交互查看”链接（携带完整数据配置）；
    - 本 README 上方的系统架构图也由 Draw 本地 CLI（`archmap`）渲染生成。

## 自动化工作流

| 文件 | 触发方式 | 任务内容 |
|---|---|---|
| `.github/workflows/collect.yml` | 每小时 UTC 第 17 分 `17 * * * *` + `workflow_dispatch` | 拉取 5 类榜单与追踪池（封顶 550 篇）→ 并发抓文章详情 → 追加去重历史快照 → 对最多 40 篇重点文章抓有界评论树 → 本地分析更新榜单 → 提交 `data/` |
| `.github/workflows/daily.yml` | 每天 UTC 00:27 `27 0 * * *` + `workflow_dispatch` | 先跑单元测试 → 更宽口径榜单采集（封顶 900 篇）与 80 篇评论刷新 → 分类与 7 天日统计 → Algolia 相关历史缓存 → 本地 Draw CLI 生成 SVG → 提交 `data/` |
| `.github/workflows/deploy.yml` | `workflow_run`（collect/daily 成功后）+ 代码 `push` + `workflow_dispatch` | 单元测试 → 本地 `export-only` 从 `data/` 导出 `public/data/` → `tsc --noEmit` + `vite build` → 校验散点/榜单/分类/Draw SVG 数据一致性与文件完整性 → 部署 GitHub Pages |

设计要点：
- 由于 `GITHUB_TOKEN` push 不会触发其他 `push` 工作流，部署采用官方 `workflow_run` 机制触发。
- 采集失败时 Python 脚本非零退出且不提交，仓库保留上一次完好的历史 JSON；首页会显示数据新鲜度与失败告警横幅，不会变成空白页。
- 定时任务可能延迟；公开仓库若 60 天无任何仓库活动，GitHub 会停用 schedule（本项目采集成功会不断产生 commit，正常持续有活动；如被停用可在 Actions 页面手动 Enable 或手动 `workflow_dispatch` 触发一次）。
- 最小权限：采集/日更仅 `contents: write`；部署仅 `contents: read, pages: write, id-token: write`。代码和日志中不写入任何 Token。

## 本地运行与测试

前置：Python 3.10+（仅用标准库）与 Node.js 20+。

```bash
# 安装前端依赖
npm ci

# 手动执行一次真实采集 + 分析
python3 -m pipeline.hn_pulse.cli collect

# 紧邻验证第二次采集（调小快照最小间隔让第二个快照写入）
python3 -m pipeline.hn_pulse.cli collect --min-snapshot-interval 1

# 每日全量 + Draw 图表
python3 -m pipeline.hn_pulse.cli daily

# 仅离线重算并导出网站 JSON（不访问任何外部 API）
python3 -m pipeline.hn_pulse.cli export-only

# 单元测试（离线）
python3 -m unittest discover -s tests -v

# 真实 API 集成测试（访问 HN Firebase）
HN_PULSE_LIVE_TESTS=1 python3 -m unittest tests.test_integration_live -v

# 本地开发预览 / 生产构建
npm run dev
npm run build
npm run preview
```

## GitHub Pages 部署说明

1. 仓库需为 **Public**（GitHub Free 套餐的 Pages 要求）。
2. Settings → Pages → Build and deployment → Source 选择 **GitHub Actions**（也可通过 `POST /repos/{owner}/{repo}/pages` body `{"build_type":"workflow"}` 开启）。
3. Settings → Actions → General → Workflow permissions：工作流自身已在 YAML 声明 `permissions`，确保未在仓库级强制设为只读（默认 GitHub Free 公开仓库允许 workflow `permissions` 声明生效）。
4. 首次部署：在 Actions 页面手动运行 `collect`（或 `daily`）完成后会自动触发 `deploy`；也可直接手动运行 `deploy`（基于已提交的真实 `data/` 导出站点数据构建）。代码改动推送 `main` 也会自动部署。

## 文档与测试报告

- 架构与技术调研：`docs/architecture.md`
- 免费额度与资源预算报告：`docs/resource-budget.md`
