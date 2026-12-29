import logging
import re
import time

from .http_client import HttpClient
from .storage import read_json, atomic_write_json

logger = logging.getLogger(__name__)

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "what", "how", "why", "who",
    "show", "ask", "tell", "hn", "new", "using", "use", "into", "your", "you", "our",
    "are", "was", "were", "will", "have", "has", "been", "not", "but", "all", "can",
    "its", "it's", "about", "over", "more", "less", "after", "before", "when", "why",
    "is", "in", "of", "to", "a", "an", "on", "by", "or", "as", "at", "be", "we", "my",
}


def extract_query_terms(title: str, max_terms: int = 3) -> str:
    words = re.findall(r"[A-Za-z][A-Za-z0-9+#.-]{2,}", title or "")
    picked: list[str] = []
    for w in words:
        wl = w.lower().strip(".-")
        if wl in STOPWORDS or len(wl) < 3 or wl in picked:
            continue
        picked.append(w)
        if len(picked) >= max_terms:
            break
    return " ".join(picked)


class RelatedHistoryClient:
    def __init__(self, store, cfg: dict, online: bool = True, ttl_sec: int = 6 * 3600):
        self.store = store
        self.cfg = cfg
        self.online = online
        self.ttl_sec = ttl_sec
        self.cache_path = store.meta_dir / "algolia_cache.json"
        self.cache = read_json(self.cache_path, {}) or {}
        self.dirty = False
        self.client = HttpClient(
            user_agent=cfg["user_agent"],
            timeout_sec=cfg.get("algolia_timeout_sec", 8),
            max_retries=1,
            retry_backoff_sec=1.0,
        )
        self.base = cfg["algolia_base"].rstrip("/")

    def get(self, story_id: int, title: str, limit: int = 5) -> list[dict]:
        key = str(story_id)
        now = int(time.time())
        entry = self.cache.get(key)
        if entry and (now - int(entry.get("fetched_at", 0))) < self.ttl_sec:
            return entry.get("items", [])[:limit]
        if not self.online:
            return (entry or {}).get("items", [])[:limit]

        query = extract_query_terms(title)
        if not query:
            return []
        try:
            data = self.client.get_json(
                f"{self.base}/search",
                params={"query": query, "tags": "story", "hitsPerPage": limit + 4},
            )
        except Exception as e:
            logger.info("algolia related skipped for %s: %s", story_id, e)
            return (entry or {}).get("items", [])[:limit]

        items = []
        for h in (data or {}).get("hits", []):
            oid = h.get("objectID")
            if not oid or not str(oid).isdigit() or int(oid) == int(story_id):
                continue
            oid_int = int(oid)
            items.append({
                "id": oid_int,
                "title": h.get("title") or "",
                "url": h.get("url") or f"https://news.ycombinator.com/item?id={oid_int}",
                "hn_url": f"https://news.ycombinator.com/item?id={oid_int}",
                "by": h.get("author") or "",
                "score": int(h.get("points") or 0),
                "descendants": int(h.get("num_comments") or 0),
                "created_at": h.get("created_at_i"),
                "source": "algolia",
                "query": query,
            })
            if len(items) >= limit:
                break
        self.cache[key] = {"fetched_at": now, "query": query, "items": items}
        self.dirty = True
        return items

    def flush(self) -> None:
        if self.dirty:
            atomic_write_json(self.cache_path, self.cache, pretty=False)
            self.dirty = False
