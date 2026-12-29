import logging
import re

from .config import load_category_config

logger = logging.getLogger(__name__)


def _keyword_pattern(kw: str) -> str:
    kw = kw.strip().lower()
    left = r"(?<![a-z0-9])" if kw[0].isalnum() else ""
    right = r"(?![a-z0-9])" if kw[-1].isalnum() else ""
    return left + re.escape(kw) + right


class CategoryMatcher:
    def __init__(self, config: dict | None = None):
        self.config = config or load_category_config()
        self.categories = self.config["categories"]
        self.other_id = self.config["other"]["id"]
        self.names = {c["id"]: c["name"] for c in self.categories}
        self.names[self.other_id] = self.config["other"]["name"]
        self.descriptions = {c["id"]: c.get("description", "") for c in self.categories}
        self.descriptions[self.other_id] = self.config["other"].get("description", "")

        self._compiled = []
        for cat in self.categories:
            rules = []
            seen = set()
            for kw in cat.get("keywords", []):
                kw_clean = kw.strip()
                if not kw_clean or kw_clean.lower() in seen:
                    continue
                seen.add(kw_clean.lower())
                rules.append((kw_clean, re.compile(_keyword_pattern(kw_clean), re.IGNORECASE)))
            for item in cat.get("patterns", []):
                label = item.get("label") or item["pattern"]
                if label.lower() in seen:
                    continue
                seen.add(label.lower())
                rules.append((label, re.compile(item["pattern"], re.IGNORECASE)))
            self._compiled.append((cat["id"], rules))

    def classify(self, title: str | None, text: str | None = None) -> tuple[list[str], dict[str, list[str]]]:
        haystack = f"{title or ''}\n{text or ''}"
        matched_ids: list[str] = []
        matched_kw: dict[str, list[str]] = {}
        for cat_id, rules in self._compiled:
            hits = []
            for label, regex in rules:
                if regex.search(haystack):
                    hits.append(label)
            if hits:
                matched_ids.append(cat_id)
                matched_kw[cat_id] = hits
        if not matched_ids:
            matched_ids = [self.other_id]
        return matched_ids, matched_kw
