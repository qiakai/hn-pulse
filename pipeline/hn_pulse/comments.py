import html
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .http_client import HttpFetchError

logger = logging.getLogger(__name__)

MAX_STORED_PER_STORY = 300
TAG_RE = re.compile(r"<[^>]+>")


def html_to_plain_text(raw: str | None, max_len: int = 4000) -> tuple[str, bool]:
    if not raw:
        return "", False
    s = re.sub(r"(?i)<\s*(?:p|br|div|li)\s*/?>", "\n", raw)
    s = TAG_RE.sub("", s)
    s = html.unescape(s)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in s.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_len:
        return text[:max_len] + "…", True
    return text, False


def fetch_comment_tree(
    story_id: int,
    story_kids: list[int],
    client,
    api_base: str,
    max_comments: int = 100,
    max_depth: int = 4,
    time_budget_sec: float = 45.0,
    workers: int = 12,
    semaphore: threading.BoundedSemaphore | None = None,
) -> dict:
    deadline = time.monotonic() + time_budget_sec
    fetched: dict[str, dict] = {}
    queue: list[tuple[int, int, int]] = [(int(k), int(story_id), 0) for k in (story_kids or [])]
    truncated = False
    budget_exhausted = False
    failed_count = 0
    attempted_count = 0

    def _fetch_one(item_tuple):
        cid, parent_id, depth = item_tuple
        url = f"{api_base}/item/{cid}.json"
        try:
            if semaphore is not None:
                with semaphore:
                    raw = client.get_json(url, timeout_sec=10)
            else:
                raw = client.get_json(url, timeout_sec=10)
        except HttpFetchError:
            return cid, depth, None, True
        except Exception as e:
            logger.warning("comment fetch unexpected error %s: %s", cid, e)
            return cid, depth, None, True
        if raw is None:
            return cid, depth, None, False
        if not isinstance(raw, dict) or "id" not in raw:
            return cid, depth, None, True
        deleted = bool(raw.get("deleted", False))
        dead = bool(raw.get("dead", False))
        text, text_trunc = html_to_plain_text(raw.get("text"), max_len=4000)
        if deleted and not text:
            text = ""
        rec = {
            "id": int(raw["id"]),
            "author": raw.get("by") or "",
            "text": text,
            "text_truncated": bool(text_trunc),
            "time": int(raw["time"]) if isinstance(raw.get("time"), (int, float)) else None,
            "parent": int(raw["parent"]) if isinstance(raw.get("parent"), int) else parent_id,
            "kids": [int(k) for k in (raw.get("kids") or []) if isinstance(k, int)],
            "depth": int(depth),
            "deleted": deleted,
            "dead": dead,
        }
        return cid, depth, rec, False

    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        while queue:
            if len(fetched) >= max_comments:
                truncated = True
                break
            if time.monotonic() > deadline:
                budget_exhausted = True
                truncated = True
                break
            remaining = max_comments - len(fetched)
            batch = queue[:remaining]
            attempted_count += len(batch)
            queue = queue[remaining:]
            if len(queue) > 0:
                truncated = True

            for future in [pool.submit(_fetch_one, t) for t in batch]:
                cid, depth, rec, failed = future.result()
                if failed:
                    failed_count += 1
                    truncated = True
                    continue
                if rec is None:
                    continue
                key = str(cid)
                if key in fetched:
                    continue
                fetched[key] = rec
                if depth < max_depth and rec["kids"]:
                    for k in rec["kids"]:
                        queue.append((k, cid, depth + 1))
                elif rec["kids"]:
                    truncated = True
            if time.monotonic() > deadline and queue:
                budget_exhausted = True
                truncated = True
                queue.clear()
                break
    finally:
        pool.shutdown(wait=True)

    order: list[str] = []
    visited: set[str] = set()

    def _dfs(kid_id: int):
        k = str(kid_id)
        if k in visited or k not in fetched:
            return
        visited.add(k)
        order.append(k)
        for child_k in fetched[k]["kids"]:
            _dfs(child_k)

    for root_k in story_kids or []:
        _dfs(int(root_k))
    for k in sorted(fetched.keys(), key=lambda x: int(x)):
        if k not in visited:
            order.append(k)

    return {
        "ordered_comments": [fetched[k] for k in order],
        "truncated": truncated,
        "budget_exhausted": budget_exhausted,
        "failed_count": failed_count,
        "attempted_count": attempted_count,
    }


def merge_comment_bundle(
    existing: dict | None,
    story_id: int,
    story_kids: list[int],
    story_created_at: int,
    updated_at: int,
    story_descendants: int,
    fetch_result: dict,
) -> dict:
    merged: dict[str, dict] = {}
    if existing:
        for c in existing.get("comments", []):
            merged[str(c["id"])] = dict(c)
    for c in fetch_result["ordered_comments"]:
        k = str(c["id"])
        if k in merged and c.get("text") == "" and not c.get("deleted") and merged[k].get("text"):
            keep = dict(c)
            keep["text"] = merged[k]["text"]
            merged[k] = keep
        else:
            merged[k] = dict(c)

    if len(merged) > MAX_STORED_PER_STORY:
        keep_ids = sorted(merged.values(), key=lambda c: c.get("time") or 0, reverse=True)[:MAX_STORED_PER_STORY]
        keep_set = {str(c["id"]) for c in keep_ids}
        merged = {k: v for k, v in merged.items() if k in keep_set}
        fetch_result["truncated"] = True

    prev_roots = (existing or {}).get("top_kids_order", []) or []
    roots_order: list[int] = []
    for r in list(story_kids or []) + list(prev_roots):
        rk = int(r)
        if str(rk) in merged and rk not in roots_order:
            roots_order.append(rk)

    ordered: list[dict] = []
    visited: set[str] = set()

    def _walk(kid_id: int):
        k = str(kid_id)
        if k in visited or k not in merged:
            return
        visited.add(k)
        ordered.append(merged[k])
        for ck in merged[k]["kids"]:
            _walk(ck)

    for r in roots_order:
        _walk(r)
    for k in sorted(merged.keys(), key=lambda x: int(x)):
        if k not in visited:
            ordered.append(merged[k])

    return {
        "updated_at": int(updated_at),
        "story_descendants": int(story_descendants),
        "top_kids_order": roots_order,
        "truncated": bool(fetch_result.get("truncated", False) or len(merged) < int(story_descendants or 0)),
        "budget_exhausted": bool(fetch_result.get("budget_exhausted", False)),
        "fetched_count": len(ordered),
        "comments": ordered,
    }
