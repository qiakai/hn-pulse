from pathlib import Path

from .storage import atomic_write_json, read_json


def age_cohort(age_hours: float | None) -> str:
    a = age_hours if age_hours is not None else 9999
    if a < 6:
        return "<6h"
    if a < 24:
        return "6-24h"
    if a < 72:
        return "24-72h"
    return "72h+"


def compute_cohort_percentiles(items: list[dict]) -> dict[int, tuple[float, float]]:
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(age_cohort(it.get("age_hours")), []).append(it)
    out: dict[int, list[float]] = {}
    for _, arr in groups.items():
        n = len(arr)
        p_sorted = sorted(arr, key=lambda x: x.get("points", 0))
        c_sorted = sorted(arr, key=lambda x: x.get("comments", 0))
        for idx, it in enumerate(p_sorted):
            rank_p = idx / max(n - 1, 1) if n > 1 else 0.5
            out.setdefault(it["id"], [0.5, 0.5])[0] = rank_p
        for idx, it in enumerate(c_sorted):
            rank_c = idx / max(n - 1, 1) if n > 1 else 0.5
            out.setdefault(it["id"], [0.5, 0.5])[1] = rank_c
    return {k: (v[0], v[1]) for k, v in out.items()}


class TrackingPool:
    def __init__(self, policy: dict, path: Path):
        self.cfg = policy["tracking_pool"]
        self.policy = policy
        self.path = path
        self.data = read_json(path, {}) or {}
        if "members" not in self.data:
            self.data = {"schema_version": 1, "updated_at": None, "members": {}, "evicted_history": {}}
        self.members: dict[str, dict] = self.data["members"]

    def save(self, t_now: int) -> None:
        self.data["updated_at"] = int(t_now)
        atomic_write_json(self.path, self.data)

    def ids(self) -> set[str]:
        return set(self.members.keys())

    def update_from_candidates(self, candidate_metrics: list[dict], feed_ids: dict[str, list[int]], now_ts: int) -> dict:
        w = self.cfg["priority_weights"]
        top_rank = {int(sid): i + 1 for i, sid in enumerate(feed_ids.get("topstories", []))}
        best_set = {int(sid) for sid in feed_ids.get("beststories", [])}
        max_official = self.cfg.get("protected_min_slots_for_official", 200)
        max_size = self.cfg["max_size"]
        min_score_keep = self.cfg.get("min_score_for_inactive_keep", 15)
        inactive_horizon_sec = self.cfg["inactivity_exit_hours"] * 3600

        pool = []
        excluded_reasons: dict[str, str] = {}
        for m in candidate_metrics:
            sid_s = str(int(m["id"]))
            sid = int(sid_s)
            prev = self.members.get(sid_s)
            last_change = (prev or {}).get("last_metric_change_at", now_ts)
            if prev is None or m["points"] != prev.get("last_points") or m["comments"] != prev.get("last_comments"):
                last_change = now_ts

            if m.get("deleted") or m.get("dead"):
                excluded_reasons[sid_s] = "deleted_or_dead"
                continue
            if sid not in top_rank and (now_ts - last_change) > inactive_horizon_sec:
                excluded_reasons[sid_s] = "inactive_timeout"
                continue

            age = m.get("age_hours")
            _, c_pctl = m.get("_p_pctl", 0.5), m.get("_c_pctl", 0.5)
            score = 0.0
            reasons = []
            if sid in top_rank:
                rank = top_rank[sid]
                score += w["official_top"] * (1.0 - min(rank - 1, 500) / 500.0)
                reasons.append(f"官方Top#{rank}")
            if sid in best_set:
                score += w["best_bonus"]
                reasons.append("官方Best榜")
            if age is not None and age <= self.cfg["recent_entry_max_age_hours"] and m["points"] >= min_score_keep:
                bonus = w["recent_high_points"] * (1.0 - age / self.cfg["recent_entry_max_age_hours"])
                score += bonus * max(min(m["points"] / 100.0, 2.0), 0.2)
                reasons.append("新发高分")
            cg6 = m.get("comment_growth_6h") or 0
            cg1 = m.get("comment_growth_1h") or 0
            if cg6 > 0:
                score += w["comment_growth_6h"] * cg6
                reasons.append(f"6h增评+{cg6}")
            if cg1 > 0:
                score += w["comment_growth_1h"] * cg1
                reasons.append(f"1h增评+{cg1}")
            sw = m.get("sustained_active_windows") or 0
            if sw > 0:
                score += w["sustained_active_window"] * sw
                reasons.append(f"持续活跃{sw}窗")
            score += w["age_cohort_discussion_percentile"] * c_pctl
            if c_pctl >= 0.8 and age is not None and age <= self.cfg["high_potential_max_age_hours"]:
                reasons.append("同龄高讨论潜力")

            pool.append({
                "score": score, "points": m["points"], "comments": m["comments"], "id": sid, "sid": sid_s,
                "reasons": reasons, "last_change": last_change, "top_rank": top_rank.get(sid),
            })

        official_picks = sorted([x for x in pool if x["top_rank"] is not None], key=lambda x: x["top_rank"])[:max_official]
        official_ids = {x["sid"] for x in official_picks}
        rest = [x for x in pool if x["sid"] not in official_ids]
        rest.sort(key=lambda x: (x["score"], x["points"], x["comments"]), reverse=True)

        chosen: dict[str, dict] = {}
        for entry in official_picks + rest:
            if len(chosen) >= max_size:
                break
            sid_s = entry["sid"]
            prev = self.members.get(sid_s, {})
            chosen[sid_s] = {
                "id": entry["id"],
                "priority_score": round(entry["score"], 3),
                "priority_reasons": entry["reasons"][:4],
                "entered_at": prev.get("entered_at", now_ts),
                "last_active_at": now_ts,
                "last_metric_change_at": entry["last_change"],
                "last_points": entry["points"],
                "last_comments": entry["comments"],
                "in_tracking_pool": True,
            }

        evicted_history = dict(self.data.get("evicted_history", {}))
        evicted_counts = {"inactive_timeout": 0, "cap_or_priority": 0, "deleted_or_dead": 0}
        for sid_s, reason in excluded_reasons.items():
            if sid_s in self.members:
                evicted_counts["inactive_timeout" if reason == "inactive_timeout" else "deleted_or_dead"] = (
                    evicted_counts.get("inactive_timeout" if reason == "inactive_timeout" else "deleted_or_dead", 0) + 1
                )
                evicted_history[sid_s] = {"exited_at": now_ts, "reason": reason, "last_active_at": self.members[sid_s].get("last_active_at")}
        for sid_s, prev in self.members.items():
            if sid_s not in chosen and sid_s not in excluded_reasons:
                evicted_counts["cap_or_priority"] += 1
                evicted_history[sid_s] = {"exited_at": now_ts, "reason": "cap_or_priority_eviction", "last_active_at": prev.get("last_active_at")}

        if len(evicted_history) > 5000:
            keep = sorted(evicted_history.items(), key=lambda kv: kv[1].get("exited_at", 0), reverse=True)[:5000]
            evicted_history = dict(keep)
        self.data["evicted_history"] = evicted_history

        if len(chosen) > max_size:
            raise RuntimeError(f"tracking pool invariant violated: {len(chosen)} > {max_size}")

        self.members = chosen
        self.data["members"] = self.members
        stats = {
            "size": len(chosen),
            "max_size": max_size,
            "evicted_inactive": evicted_counts["inactive_timeout"],
            "evicted_cap_or_priority": evicted_counts["cap_or_priority"],
            "excluded_deleted_or_dead": sum(1 for r in excluded_reasons.values() if r == "deleted_or_dead"),
        }
        return {"ids": [int(k) for k in chosen.keys()], "stats": stats, "evicted_ids": [int(k) for k in evicted_history.keys() if k not in chosen][:200]}


def select_comment_targets(metric_items: list[dict], policy: dict, mode: str, feed_ids: dict[str, list[int]]) -> list[tuple[str, str]]:
    """metric_items: list of (sid_str, story_dict, metrics_dict). Returns [(sid, reason_label)] up to policy limit.
    Uses multi-factor score combining comment total, points, comment growth, sustained activity, age and age-cohort
    comment percentile; Comments/Points ratio is only a tiny auxiliary signal, never the sole criterion."""
    c_cfg = policy["comments"]
    w = c_cfg["priority_weights"]
    limit = c_cfg["max_stories_daily"] if mode == "daily" else c_cfg["max_stories_hourly"]
    items_only = [m for _, _, m in metric_items]
    c_pcts = compute_cohort_percentiles([
        {"id": m["id"], "points": m["points"], "comments": m["comments"], "age_hours": m.get("age_hours")} for m in items_only
    ])

    top_rank = {int(sid): i + 1 for i, sid in enumerate(feed_ids.get("topstories", []))}
    scored = []
    import math
    for sid_s, st, m in metric_items:
        if st.get("deleted") or st.get("dead"):
            continue
        cg1 = m["comment_growth"]["1h"]["value"] or 0
        cg6 = m["comment_growth"]["6h"]["value"] or 0
        age_h = m.get("age_hours")
        _, cpctl = c_pcts.get(m["id"], (0.5, 0.5))
        sw = m.get("sustained", {}).get("active_windows", 0)
        ratio = m.get("comments_per_point", 0)
        score = (
            w["comments_log"] * math.log1p(max(m["comments"], 0))
            + w["points_log"] * math.log1p(max(m["points"], 0))
            + w["comment_growth_6h"] * max(cg6, 0)
            + w["comment_growth_1h"] * max(cg1, 0)
            + w["sustained_active_window"] * sw
            + (w["recency_bonus_24h"] * max(0.0, 1.0 - age_h / 24.0) if age_h is not None and age_h < 24 else 0)
            + w["age_cohort_comment_percentile"] * cpctl
            + w["high_discussion_ratio_aux"] * min(ratio, 2.0)
        )
        reasons = [f"综合优先分{score:.1f}"]
        if m["comments"] >= 100:
            reasons.append("高评论总数")
        if cg6 > 0:
            reasons.append(f"6h增评+{cg6}")
        if cpctl >= 0.8:
            reasons.append("同龄评论排名前20%")
        if sw > 0:
            reasons.append("持续活跃")
        scored.append((score, top_rank.get(int(sid_s)), sid_s, reasons))

    scored.sort(key=lambda x: (x[0], -(x[1] if x[1] is not None else 10**9)), reverse=True)
    return [(sid_s, "; ".join(reasons)) for _, _, sid_s, reasons in scored[:limit]]
