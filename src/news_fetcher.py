"""
news_fetcher.py

Fetches and caches financial/crypto news from free RSS feeds.
Used by SignalEngine to boost confidence for markets with recent news coverage.

Public API:
    fetcher = NewsFetcher()
    items   = await fetcher.get_recent_news(max_age_minutes=30)
    matches = match_news_to_signal(signal, items)  # top 3 by overlap score

NewsItem fields: headline, summary, published_at, source, url, keywords
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

import aiohttp
from loguru import logger

if TYPE_CHECKING:
    from src.signals import Signal


# ---------------------------------------------------------------------------
# Feed list — free, no API key required
# ---------------------------------------------------------------------------

_FEEDS: list[tuple[str, str]] = [
    ("Reuters Top News", "https://feeds.reuters.com/reuters/topNews"),
    ("AP News",          "https://rsshub.app/apnews/topics/apf-topnews"),
    ("BBC News",         "http://feeds.bbci.co.uk/news/rss.xml"),
    ("CoinTelegraph",    "https://cointelegraph.com/rss"),
    ("Reuters Business", "https://feeds.reuters.com/reuters/businessNews"),
]

# ---------------------------------------------------------------------------
# Keyword helpers
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "as", "is", "was", "are", "were", "be",
    "been", "being", "have", "has", "had", "do", "does", "did", "will",
    "would", "could", "should", "may", "might", "shall", "can", "its",
    "it", "this", "that", "these", "those", "i", "we", "you", "he", "she",
    "they", "up", "down", "over", "under", "not", "no", "so", "if", "than",
    "then", "now", "new", "first", "last", "more", "most", "also", "after",
    "before", "into", "out", "about", "amid", "says", "said", "say",
})

_WORD_RE = re.compile(r"[^\w]+")


def _extract_keywords(text: str) -> set[str]:
    """
    Return lowercase words from text that are >= 4 chars, alphabetic,
    and not in the stopword list.  Used for both feed headlines and
    market questions.
    """
    words = _WORD_RE.split(text.lower())
    return {w for w in words if len(w) >= 4 and w.isalpha() and w not in _STOPWORDS}


# ---------------------------------------------------------------------------
# Data class
# ---------------------------------------------------------------------------

@dataclass
class NewsItem:
    headline:     str
    summary:      str
    published_at: datetime
    source:       str
    url:          str
    keywords:     set[str] = field(default_factory=set)

    def age_minutes(self) -> int:
        """Minutes elapsed since published_at (UTC)."""
        delta = datetime.now(timezone.utc) - self.published_at
        return max(0, int(delta.total_seconds() / 60))


# ---------------------------------------------------------------------------
# NewsFetcher
# ---------------------------------------------------------------------------

class NewsFetcher:
    """
    Async RSS fetcher with in-memory cache.  Refreshes every
    NEWS_CACHE_TTL_MINUTES (default 5).  get_recent_news() is the
    main call site; it triggers a lazy refresh when the cache is stale.
    """

    def __init__(self):
        self._cache:    list[NewsItem]    = []
        self._cache_at: Optional[datetime] = None
        self._ttl       = int(os.getenv("NEWS_CACHE_TTL_MINUTES", "5")) * 60
        self._timeout   = int(os.getenv("NEWS_FETCH_TIMEOUT", "10"))

    async def get_recent_news(self, max_age_minutes: int = 30) -> list[NewsItem]:
        """
        Return news items published within the last max_age_minutes.
        Transparently refreshes the cache if it is stale.
        """
        now = datetime.now(timezone.utc)
        if self._cache_at is None or (now - self._cache_at).total_seconds() >= self._ttl:
            items = await self._fetch_all()
            if items:  # keep stale cache on total network failure (all feeds 0)
                self._cache    = items
                self._cache_at = now

        return [item for item in self._cache if item.age_minutes() <= max_age_minutes]

    async def _fetch_all(self) -> list[NewsItem]:
        """Fetch all configured feeds concurrently; silently skip failures."""
        tasks   = [self._fetch_feed(name, url) for name, url in _FEEDS]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        items: list[NewsItem] = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                logger.debug(f"[NewsFetcher] {_FEEDS[i][0]} failed: {result}")
            else:
                items.extend(result)
        items.sort(key=lambda x: x.published_at, reverse=True)
        logger.debug(f"[NewsFetcher] Fetched {len(items)} items from {len(_FEEDS)} feeds")
        return items

    async def _fetch_feed(self, name: str, url: str) -> list[NewsItem]:
        """Fetch one RSS/Atom feed and parse it with feedparser."""
        try:
            import feedparser  # noqa: PLC0415 — optional dependency
            timeout = aiohttp.ClientTimeout(total=self._timeout)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    url,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; polymarket-bot/1.0)"},
                ) as resp:
                    if resp.status != 200:
                        return []
                    content = await resp.text()

            feed = feedparser.parse(content)
            items: list[NewsItem] = []
            for entry in feed.entries[:20]:  # cap per feed to limit memory
                headline = (entry.get("title") or "").strip()
                if not headline:
                    continue
                summary  = (entry.get("summary") or "").strip()
                link     = entry.get("link") or url

                pub = entry.get("published_parsed") or entry.get("updated_parsed")
                if pub:
                    import time as _time  # noqa: PLC0415
                    published_at = datetime.fromtimestamp(_time.mktime(pub), tz=timezone.utc)
                else:
                    published_at = datetime.now(timezone.utc)

                kw = _extract_keywords(headline) | _extract_keywords(summary[:300])
                items.append(NewsItem(
                    headline=headline,
                    summary=summary,
                    published_at=published_at,
                    source=name,
                    url=link,
                    keywords=kw,
                ))
            return items
        except Exception as exc:
            logger.debug(f"[NewsFetcher] Error parsing {name}: {exc}")
            return []


# ---------------------------------------------------------------------------
# Signal matching
# ---------------------------------------------------------------------------

def match_news_to_signal(signal: Signal, news_items: list[NewsItem]) -> list[NewsItem]:
    """
    Return up to 3 news items most relevant to the signal's market question,
    sorted by keyword-overlap score (descending).

    A news item is considered relevant if it shares >= 2 keywords with the
    question text (keywords extracted the same way as the feed headlines).

    Parameters
    ----------
    signal     : Signal — the market signal being evaluated
    news_items : list of NewsItem — pre-filtered by age (caller decides window)

    Returns
    -------
    list of up to 3 matching NewsItem objects, best match first.
    """
    if not news_items:
        return []

    q_keywords = _extract_keywords(signal.question)
    if len(q_keywords) < 2:
        return []

    scored: list[tuple[int, NewsItem]] = []
    for item in news_items:
        overlap = len(q_keywords & item.keywords)
        if overlap >= 2:
            scored.append((overlap, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:3]]
