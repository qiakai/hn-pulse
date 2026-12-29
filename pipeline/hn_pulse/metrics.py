import math

WINDOW_TOLERANCE_HOURS = {
    1: 0.5,
    6: 2.0,
    24: 3.0,
}

WINDOWS = (1, 6, 24)


def clean_series(series: list[list[int]], extra_point: list[int] | None = None) -> list[list[int]]:
    dedup = {}
    for p in series or []:
        if not p or len(p) < 3 or not isinstance(p[0], (int, float)):
            continue
        dedup[int(p[0])] = [int(p[0]), int(p[1] or 0), int(p[2] or 0), int(p[3] if len(p) > 3 and p[3] is not None else 0)]
    if extra_point is not None:
        dedup[int(extra_point[0])] = list(extra_point)
    return [dedup[k] for k in sorted(dedup.keys())]


def _baseline_point(series: list[list[int]], anchor_ts: int, window_hours: int):
    target = anchor_ts - window_hours * 3600
    tolerance = WINDOW_TOLERANCE_HOURS[window_hours] * 3600
    best = None
    for p in series:
        if p[0] <= target and (target - p[0]) <= tolerance:
            if best is None or p[0] > best[0]:
                best = p
        if p[0] > target:
            break
    return best


def compute_window_delta(series: list[list[int]], anchor_ts: int, window_hours: int, index: int) -> dict:
    target = anchor_ts - window_hours * 3600
    base = _baseline_point(series, anchor_ts, window_hours)
    observed_span = max(0.0, (anchor_ts - series[0][0]) / 3600.0) if series else 0.0
    if base is None:
        return {
            "value": None,
            "window_hours": window_hours,
            "baseline_at": None,
            "current_at": anchor_ts,
            "observed_hours": round(observed_span, 2),
            "reason": "insufficient_history",
        }
    delta = series[-1][index] - base[index]
    return {
        "value": int(delta),
        "window_hours": window_hours,
        "baseline_at": base[0],
        "current_at": anchor_ts,
        "span_hours": round((anchor_ts - base[0]) / 3600.0, 2),
        "reason": None,
    }


def compute_rates(series: list[list[int]]) -> dict:
    if len(series) < 2:
        return {"points_per_hour": None, "comments_per_hour": None, "rate_window": None, "rate_span_hours": round(len(series) and 0.0, 2)}
    anchor_ts = series[-1][0]
    span_h = (anchor_ts - series[0][0]) / 3600.0

    base = _baseline_point(series, anchor_ts, 6)
    if base is not None and (anchor_ts - base[0]) >= 3600:
        s_base = base
        rate_window = "last_6h"
    elif span_h >= 1.0:
        s_base = series[0]
        rate_window = "since_first_seen"
    else:
        return {
            "points_per_hour": None,
            "comments_per_hour": None,
            "rate_window": None,
            "rate_span_hours": round(span_h, 2),
            "reason": "insufficient_history",
        }
    hours = (anchor_ts - s_base[0]) / 3600.0
    return {
        "points_per_hour": round((series[-1][1] - s_base[1]) / hours, 2),
        "comments_per_hour": round((series[-1][2] - s_base[2]) / hours, 2),
        "rate_window": rate_window,
        "rate_span_hours": round(hours, 2),
        "rate_baseline_at": s_base[0],
        "reason": None,
    }


def compute_sustained(series: list[list[int]], cfg: dict) -> dict:
    wh = cfg.get("sustained_window_hours", 3)
    win_sec = wh * 3600
    tol_sec = 3600
    min_span_ratio = 0.66
    if not series:
        return {"windows_observed": 0, "active_windows": 0, "qualifies": False, "window_hours": wh, "active_windows_list": []}
    anchor_ts = series[-1][0]
    active_list = []
    observed = 0
    window_details = []
    for k in range(1, 9):
        ws = anchor_ts - k * win_sec
        we = anchor_ts - (k - 1) * win_sec
        s_l = None
        s_r = None
        for p in series:
            if p[0] <= ws and (ws - p[0]) <= tol_sec:
                s_l = p
            if p[0] <= we and (we - p[0]) <= tol_sec:
                s_r = p
            if p[0] > we:
                break
        if not s_l or not s_r:
            continue
        span = s_r[0] - s_l[0]
        if span < win_sec * min_span_ratio:
            continue
        observed += 1
        dc = s_r[2] - s_l[2]
        dp = s_r[1] - s_l[1]
        active = dc >= cfg.get("sustained_min_comment_delta", 10) or dp >= cfg.get("sustained_min_points_delta", 20)
        if active:
            active_list.append(k)
        window_details.append({"start": s_l[0], "end": s_r[0], "comment_delta": dc, "points_delta": dp, "active": active})
    return {
        "windows_observed": observed,
        "active_windows": len(active_list),
        "qualifies": observed >= cfg.get("sustained_min_windows_observed", 2),
        "window_hours": wh,
        "windows": window_details,
    }


def compute_story_metrics(story: dict, series: list[list[int]], cfg: dict) -> dict:
    clean = clean_series(series)
    points = int(story.get("score", 0) or 0)
    comments = int(story.get("descendants", 0) or 0)
    kids_count = int(story.get("kids_count", 0) or 0)
    if clean:
        anchor_ts = clean[-1][0]
        points = clean[-1][1]
        comments = clean[-1][2]
        kids_count = clean[-1][3]
        s_for_calc = clean
    else:
        anchor_ts = int(story.get("last_seen_at") or 0)
        s_for_calc = []

    created = int(story.get("story_created_at") or story.get("time") or anchor_ts)
    age_hours = max(0.0, (anchor_ts - created) / 3600.0)

    comment_growth = {}
    points_growth = {}
    for w in WINDOWS:
        comment_growth[f"{w}h"] = compute_window_delta(s_for_calc, anchor_ts, w, 2) if s_for_calc else _empty_delta(w, anchor_ts)
        points_growth[f"{w}h"] = compute_window_delta(s_for_calc, anchor_ts, w, 1) if s_for_calc else _empty_delta(w, anchor_ts)

    rates = compute_rates(s_for_calc)
    sustained = compute_sustained(s_for_calc, cfg)

    return {
        "id": int(story["id"]),
        "points": points,
        "comments": comments,
        "top_level_count": kids_count,
        "age_hours": round(age_hours, 2),
        "comments_per_point": round(comments / max(points, 1), 4),
        "comment_growth": comment_growth,
        "points_growth": points_growth,
        **rates,
        "sustained": sustained,
        "anchor_at": anchor_ts,
        "snapshot_count": len(s_for_calc),
        "first_snapshot_at": s_for_calc[0][0] if s_for_calc else None,
        "last_snapshot_at": s_for_calc[-1][0] if s_for_calc else None,
    }


def _empty_delta(w: int, anchor_ts: int) -> dict:
    return {
        "value": None,
        "window_hours": w,
        "baseline_at": None,
        "current_at": anchor_ts,
        "observed_hours": 0.0,
        "reason": "insufficient_history",
    }


def is_high_discussion(metrics: dict, cfg: dict) -> bool:
    return (
        metrics["comments"] >= cfg.get("high_discussion_min_comments", 30)
        and metrics["age_hours"] <= cfg.get("high_discussion_max_age_hours", 72)
    )


def _sort_val(v):
    if v is None:
        return float("-inf")
    if isinstance(v, float) and math.isnan(v):
        return float("-inf")
    return v
