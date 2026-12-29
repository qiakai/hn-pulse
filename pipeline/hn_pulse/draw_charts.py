import json
import logging
import os
import shutil
import subprocess
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import xml.dom.minidom

from .config import ROOT

logger = logging.getLogger(__name__)

EXPLORE_BASE = "https://x-cmd.com/draw/explore"


def _draw_base_cmd() -> list[str]:
    local_bin = ROOT / "node_modules" / ".bin" / "draw"
    if local_bin.exists():
        return [str(local_bin)]
    found = shutil.which("draw")
    if found:
        return [found]
    return ["npx", "-y", "@x-cmd/draw"]


def _run_cli(args: list[str]) -> bool:
    cmd = _draw_base_cmd() + args
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90, env={**os.environ, "TZ": "UTC"})
        if proc.returncode != 0:
            logger.warning("draw cli failed (%s): %s", proc.returncode, (proc.stderr or proc.stdout)[:300])
            return False
        return True
    except Exception as e:
        logger.warning("draw cli exception: %s", e)
        return False


def _flat_explore_url(params: list[tuple[str, str]]) -> str:
    qs = urllib.parse.urlencode(params, doseq=True)
    return f"{EXPLORE_BASE}?{qs}"


def _echarts_explore_url(option: dict) -> str | None:
    raw = json.dumps(option, ensure_ascii=False, separators=(",", ":"))
    if len(raw) > 15500:
        return None
    return f"{EXPLORE_BASE}/echarts?d={urllib.parse.quote(raw, safe='')}"


def _validate_svg(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 200:
        return False
    try:
        xml.dom.minidom.parse(str(path))
        return True
    except Exception as e:
        logger.warning("generated draw SVG failed XML validation %s: %s", path.name, e)
        return False


def _fmt_day_short(date_str: str) -> str:
    return date_str[5:]


def _short_title(title: str, n: int = 14) -> str:
    t = (title or "").replace("\n", " ").strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def generate_draw_charts(
    out_dir: Path,
    daily_series: dict,
    category_stats: list[dict],
    high_discussion: list[dict],
    scatter_rows: list[dict],
    top_story_series: list[tuple[dict, list[list[int]]]],
    generated_at: int,
) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.svg"):
        old.unlink()

    generated_iso = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(generated_at))
    manifest: list[dict] = []

    def _record(fid, title, kind, params_for_explore, caption, echarts_opt=None, flat=True, values_preview=None):
        path = out_dir / f"{fid}.svg"
        if not _validate_svg(path):
            return
        if flat:
            explore_url = _flat_explore_url(params_for_explore)
        else:
            explore_url = _echarts_explore_url(echarts_opt or {})
        manifest.append({
            "id": fid,
            "title": title,
            "kind": kind,
            "file": f"data/draw/{fid}.svg",
            "explore_url": explore_url,
            "caption": caption,
            "source": "HN Firebase API（真实采集快照/统计）",
            "updated_at": generated_at,
            "renderer": "x-cmd Draw（本地 CLI 渲染 SVG）",
            "data_values": values_preview,
        })

    dates = daily_series.get("dates", [])
    if len(dates) >= 1 and daily_series.get("comments_sum"):
        d_labels = [_fmt_day_short(d) for d in dates]
        vals = daily_series["comments_sum"]
        title = f"HN Pulse 每日观测文章评论总量（{_fmt_day_short(dates[0])} 至 {_fmt_day_short(dates[-1])} UTC）"
        chart_type = "line" if len(d_labels) >= 2 else "bar"
        params = [
            ("type", chart_type),
            ("title", title),
            ("unit", "comments"),
            ("source", "HN Firebase API"),
            ("w", "750"),
            ("h", "400"),
        ]
        for lb in d_labels:
            params.append(("labels", lb))
        params.append(("series", "评论总量:" + ",".join(str(v) for v in vals)))
        fid = "daily-comments"
        if _run_cli(_params_to_args(params) + ["--out", str(out_dir / f"{fid}.svg")]):
            _record(fid, title, chart_type, params, f"统计时间范围：{dates[0]} 至 {dates[-1]}（UTC）；每日最后一次快照评论总量之和。生成于 {generated_iso}", params, values_preview=list(vals))

    cat_rows = [c for c in category_stats if c["id"] != "other" and c["story_count"] > 0]
    cat_rows.sort(key=lambda c: c["avg_points"], reverse=True)
    cat_top = cat_rows[:8]
    if cat_top:
        title = f"HN Pulse 技术分类平均 Points 排行（截至 {generated_iso}）"
        params = [
            ("type", "hbar"),
            ("title", title),
            ("unit", "avg Points"),
            ("source", "HN Firebase API"),
            ("w", "750"),
            ("h", "420"),
        ]
        for c in cat_top:
            params.append(("labels", c["name"]))
        params.append(("values", ",".join(str(round(c["avg_points"], 1)) for c in cat_top)))
        fid = "category-avg-points"
        if _run_cli(_params_to_args(params) + ["--out", str(out_dir / f"{fid}.svg")]):
            _record(fid, title, "hbar", params, f"口径：当前活跃追踪池内各分类平均 Points（多标签分类）；生成于 {generated_iso}", params, values_preview=[round(c["avg_points"], 1) for c in cat_top])

    if high_discussion:
        hd_top = high_discussion[:8]
        title = f"HN Pulse 高讨论候选文章评论数对比（截至 {generated_iso}）"
        params = [
            ("type", "hbar"),
            ("title", title),
            ("unit", "comments"),
            ("source", "HN Firebase API"),
            ("w", "750"),
            ("h", "420"),
        ]
        for h in hd_top:
            params.append(("labels", _short_title(h["title"], 12)))
        params.append(("values", ",".join(str(h["comments"]) for h in hd_top)))
        fid = "high-discussion-comments"
        if _run_cli(_params_to_args(params) + ["--out", str(out_dir / f"{fid}.svg")]):
            _record(fid, title, "hbar", params, f"口径：高讨论候选 Top {len(hd_top)} 文章当前评论总数（评论/Points 比值高）；生成于 {generated_iso}", params, values_preview=[h["comments"] for h in hd_top])

    dark_axis = {
        "axisLabel": {"color": "#374151"},
        "axisLine": {"lineStyle": {"color": "#9CA3AF"}},
        "splitLine": {"lineStyle": {"color": "#E5E7EB"}},
        "nameTextStyle": {"color": "#1F2937", "fontSize": 12},
    }

    if scatter_rows:
        opt = {
            "backgroundColor": "#FFFFFF",
            "textStyle": {"color": "#1F2937"},
            "color": ["#2563EB"],
            "title": {
                "text": f"活跃文章 Points × Comments 散点分布（{len(scatter_rows)} 篇）",
                "left": 24,
                "top": 18,
                "textStyle": {"fontSize": 15, "color": "#111827"},
            },
            "grid": {"left": 76, "right": 36, "top": 84, "bottom": 92},
            "xAxis": {"type": "value", "name": "Points（赞数）", "nameLocation": "middle", "nameGap": 30, **dark_axis},
            "yAxis": {"type": "value", "name": "Comments（评论数）", "nameLocation": "middle", "nameGap": 50, **dark_axis},
            "series": [{
                "type": "scatter",
                "symbolSize": 9,
                "itemStyle": {"color": "#2563EB", "opacity": 0.72},
                "data": [[r["points"], r["comments"]] for r in scatter_rows[:350]],
            }],
            "graphic": [{
                "type": "text",
                "left": 24,
                "bottom": 14,
                "style": {
                    "text": f"来源：HN Firebase API · 生成于 {generated_iso} · 每点代表一篇活跃追踪文章",
                    "fontSize": 11,
                    "fill": "#4B5563",
                    "fontFamily": "Inter, 'Noto Sans SC', sans-serif",
                },
            }],
        }
        fid = "scatter-draw"
        tmp_opt = out_dir / f"{fid}.option.json"
        tmp_opt.write_text(json.dumps(opt, ensure_ascii=False), encoding="utf-8")
        ok = _run_cli(["echarts", str(tmp_opt), "--width", "750", "--height", "470", "--out", str(out_dir / f"{fid}.svg")])
        tmp_opt.unlink(missing_ok=True)
        if ok:
            _record(
                fid,
                f"活跃文章 Points × Comments 散点分布（{len(scatter_rows)} 篇）",
                "echarts",
                [],
                f"统计时间范围：当前活跃追踪池；生成于 {generated_iso}（静态 SVG，悬停与点击请使用上方 ECharts 交互版）",
                echarts_opt=opt,
                flat=False,
            )

    for st, series in top_story_series:
        if len(series) < 2:
            continue
        sid = int(st["id"])
        t0 = time.strftime("%m-%d %H:%M", time.gmtime(series[0][0]))
        t1 = time.strftime("%m-%d %H:%M", time.gmtime(series[-1][0]))
        opt = {
            "backgroundColor": "#FFFFFF",
            "textStyle": {"color": "#1F2937"},
            "color": ["#2563EB", "#EA580C"],
            "title": {"text": f"文章 {sid} 快照曲线（{_short_title(st['title'], 18)}）", "left": 20, "top": 16, "textStyle": {"fontSize": 14, "color": "#111827"}},
            "legend": {"bottom": 40, "left": 20, "orient": "horizontal", "textStyle": {"color": "#1F2937", "fontSize": 12}, "data": ["Points", "Comments"]},
            "grid": {"left": 60, "right": 68, "top": 76, "bottom": 108},
            "xAxis": {
                "type": "time",
                **dark_axis,
            },
            "yAxis": [
                {"type": "value", "name": "Points", **dark_axis},
                {"type": "value", "name": "Comments", **{**dark_axis, "splitLine": {"show": False}}},
            ],
            "series": [
                {"name": "Points", "type": "line", "showSymbol": True, "lineStyle": {"color": "#2563EB", "width": 2.5}, "itemStyle": {"color": "#2563EB"}, "data": [[p[0] * 1000, p[1]] for p in series]},
                {"name": "Comments", "type": "line", "yAxisIndex": 1, "showSymbol": True, "lineStyle": {"color": "#EA580C", "width": 2.5}, "itemStyle": {"color": "#EA580C"}, "data": [[p[0] * 1000, p[2]] for p in series]},
            ],
            "graphic": [{
                "type": "text",
                "left": 20,
                "bottom": 12,
                "style": {
                    "text": f"来源：HN Firebase API · 观测区间 {t0} 至 {t1} UTC · {len(series)} 个真实快照点",
                    "fontSize": 11,
                    "fill": "#4B5563",
                    "fontFamily": "Inter, 'Noto Sans SC', sans-serif",
                },
            }],
        }
        fid = f"story-{sid}-curve"
        tmp_opt = out_dir / f"{fid}.option.json"
        tmp_opt.write_text(json.dumps(opt, ensure_ascii=False), encoding="utf-8")
        ok = _run_cli(["echarts", str(tmp_opt), "--width", "750", "--height", "450", "--out", str(out_dir / f"{fid}.svg")])
        tmp_opt.unlink(missing_ok=True)
        if ok:
            _record(
                fid,
                f"{st['title']} — 快照历史曲线",
                "echarts",
                [],
                f"统计时间范围：{t0} 至 {t1} UTC；共 {len(series)} 个真实快照；生成于 {generated_iso}",
                echarts_opt=opt,
                flat=False,
            )

    logger.info("draw charts generated: %d SVG files", len(manifest))
    return manifest


def _params_to_args(params: list[tuple[str, str]]) -> list[str]:
    out = []
    i = 0
    while i < len(params):
        k, v = params[i]
        if k == "w":
            out += ["--width", v]
        elif k == "h":
            out += ["--height", v]
        else:
            out += [f"--{k}", v]
        i += 1
    return out
