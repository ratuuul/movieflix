import json
import math
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote_plus, urlencode
from urllib.request import Request, urlopen

TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
REDDIT_BASE = "https://www.reddit.com"
USER_AGENT = "movieflix-mood-recommender/1.0"

MOOD_QUERIES = {
    "happy": ["best feel good movies reddit", "uplifting movies reddit"],
    "sad": ["movies to watch when sad reddit", "cathartic movies reddit"],
    "cozy": ["cozy movies reddit", "comfort movies reddit"],
    "mind-bending": ["mind bending movies reddit", "best twist movies reddit"],
    "romantic": ["romantic movies reddit", "best romantic films reddit"],
    "comfort": ["comfort movie suggestions", "comfort films for bad days reddit"],
    "dark": ["best dark movies reddit", "bleak movies reddit"],
}

STOPWORDS = {
    "I", "The", "A", "An", "And", "Or", "But", "If", "When", "What", "How",
    "You", "We", "They", "He", "She", "It", "This", "That", "These", "Those",
    "Best", "Movies", "Movie", "Reddit", "Watch", "Watching", "Feel", "Good",
    "Sad", "Happy", "Cozy", "Dark", "Comfort", "Mind", "Bending", "Suggestions",
}

FALLBACK_SEEDS = {
    "happy": ["Amélie", "The Secret Life of Walter Mitty", "Paddington 2", "Little Miss Sunshine"],
    "sad": ["Manchester by the Sea", "Her", "Eternal Sunshine of the Spotless Mind", "Atonement"],
    "cozy": ["Chef", "When Harry Met Sally", "Pride and Prejudice", "Spirited Away"],
    "mind-bending": ["Inception", "Donnie Darko", "Memento", "Arrival"],
    "romantic": ["Before Sunrise", "La La Land", "Notting Hill", "Past Lives"],
    "comfort": ["The Grand Budapest Hotel", "Ratatouille", "About Time", "Kiki's Delivery Service"],
    "dark": ["Prisoners", "No Country for Old Men", "Nightcrawler", "Se7en"],
}
FALLBACK_MOVIES = {
    "sad": [
        {"title": "Her", "year": "2013", "vote_average": 8.0, "poster_url": "", "overview": "A lonely writer develops a tender bond with an AI companion.", "why_recommended": "Emotionally resonant storytelling ideal for reflective moods."},
        {"title": "Manchester by the Sea", "year": "2016", "vote_average": 7.5, "poster_url": "", "overview": "A grieving handyman confronts family trauma after a sudden loss.", "why_recommended": "Frequently recommended for cathartic, deeply human drama."},
        {"title": "Eternal Sunshine of the Spotless Mind", "year": "2004", "vote_average": 8.3, "poster_url": "", "overview": "After a painful breakup, two exes erase each other from memory.", "why_recommended": "Combines heartbreak and hope with inventive emotional depth."},
    ],
    "happy": [
        {"title": "Amélie", "year": "2001", "vote_average": 8.3, "poster_url": "", "overview": "A whimsical Parisian quietly transforms the lives of others.", "why_recommended": "Bright, playful, and perfect for uplifting energy."},
        {"title": "Paddington 2", "year": "2017", "vote_average": 8.0, "poster_url": "", "overview": "Paddington's quest for a perfect gift leads to warmhearted chaos.", "why_recommended": "Feel-good pacing and universal charm."},
    ],
}



@dataclass
class CacheEntry:
    value: dict
    expires_at: float


class PersistentTTLCache:
    def __init__(self, cache_file: str, default_ttl_seconds: int = 21600):
        self.cache_file = Path(cache_file)
        self.default_ttl_seconds = default_ttl_seconds
        self._lock = threading.Lock()
        self._cache: Dict[str, CacheEntry] = {}
        self._load()

    def _load(self):
        if not self.cache_file.exists():
            return
        try:
            raw = json.loads(self.cache_file.read_text())
            now = time.time()
            for key, payload in raw.items():
                expires_at = payload.get("expires_at", 0)
                if expires_at > now:
                    self._cache[key] = CacheEntry(value=payload.get("value", {}), expires_at=expires_at)
        except Exception:
            self._cache = {}

    def _persist(self):
        serializable = {
            key: {"value": entry.value, "expires_at": entry.expires_at}
            for key, entry in self._cache.items()
            if entry.expires_at > time.time()
        }
        self.cache_file.write_text(json.dumps(serializable))

    def get(self, key: str) -> Optional[dict]:
        with self._lock:
            entry = self._cache.get(key)
            if not entry:
                return None
            if entry.expires_at <= time.time():
                del self._cache[key]
                self._persist()
                return None
            return entry.value

    def set(self, key: str, value: dict, ttl_seconds: Optional[int] = None):
        ttl = ttl_seconds or self.default_ttl_seconds
        with self._lock:
            self._cache[key] = CacheEntry(value=value, expires_at=time.time() + ttl)
            self._persist()


def fetch_json(url: str, params: Optional[dict] = None, timeout: int = 15) -> dict:
    final_url = url
    if params:
        final_url = f"{url}?{urlencode(params)}"
    request = Request(final_url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8")
        return json.loads(body)


class MoodRecommender:
    def __init__(self, tmdb_api_key: str):
        self.tmdb_api_key = tmdb_api_key
        self.reddit_cache = PersistentTTLCache(".cache_reddit.json", default_ttl_seconds=6 * 3600)
        self.tmdb_cache = PersistentTTLCache(".cache_tmdb.json", default_ttl_seconds=24 * 3600)

    def get_recommendations(self, mood: str, limit: int = 12) -> dict:
        if mood not in MOOD_QUERIES:
            raise ValueError("Unsupported mood")

        mention_counter = self._collect_mentions(mood)
        if not mention_counter:
            mention_counter = Counter({title: 1 for title in FALLBACK_SEEDS.get(mood, [])})
        base_movies = self._resolve_mentions_to_tmdb(mention_counter)
        expanded_movies = self._expand_with_tmdb_graph(base_movies)

        merged = self._merge_and_score(base_movies, expanded_movies)
        recommendations = merged[:limit]
        if not recommendations:
            recommendations = FALLBACK_MOVIES.get(mood, [])[:limit]

        return {
            "mood": mood,
            "recommendations": [
                {
                    "title": movie["title"],
                    "year": movie["year"],
                    "rating": round(movie.get("vote_average", 0), 1),
                    "poster": movie.get("poster_url", ""),
                    "overview": movie.get("overview", ""),
                    "why_recommended": movie.get("why_recommended", ""),
                }
                for movie in recommendations
            ],
        }

    def _collect_mentions(self, mood: str) -> Counter:
        texts = []
        for query in MOOD_QUERIES[mood]:
            cache_key = f"reddit::{query}"
            cached = self.reddit_cache.get(cache_key)
            if cached:
                texts.extend(cached.get("texts", []))
                continue

            gathered = []
            try:
                data = fetch_json(f"{REDDIT_BASE}/search.json", {"q": query, "sort": "top", "t": "all", "limit": 12})
                posts = data.get("data", {}).get("children", [])
                for post in posts:
                    pdata = post.get("data", {})
                    title = pdata.get("title", "")
                    selftext = pdata.get("selftext", "")
                    permalink = pdata.get("permalink")
                    gathered.extend([title, selftext])
                    if permalink:
                        gathered.extend(self._fetch_top_comments(permalink))
            except Exception:
                pass

            texts.extend(gathered)
            self.reddit_cache.set(cache_key, {"texts": gathered})

        mentions = Counter()
        for text in texts:
            for title in self._extract_movie_titles(text):
                mentions[title] += 1
        return mentions

    def _fetch_top_comments(self, permalink: str) -> List[str]:
        cache_key = f"reddit-comments::{permalink}"
        cached = self.reddit_cache.get(cache_key)
        if cached:
            return cached.get("comments", [])

        comments = []
        try:
            listing = fetch_json(f"{REDDIT_BASE}{permalink}.json", {"limit": 20})
            if isinstance(listing, list) and len(listing) > 1:
                children = listing[1].get("data", {}).get("children", [])
                for c in children[:20]:
                    body = c.get("data", {}).get("body", "")
                    if body:
                        comments.append(body)
        except Exception:
            pass

        self.reddit_cache.set(cache_key, {"comments": comments})
        return comments

    def _extract_movie_titles(self, text: str) -> List[str]:
        if not text:
            return []

        candidates = []
        candidates.extend(re.findall(r'"([^"\n]{2,70})"', text))
        candidates.extend(re.findall(r"'([^'\n]{2,70})'", text))
        candidates.extend(re.findall(r"([A-Z][\w'’:-]+(?:\s+[A-Z][\w'’:-]+){0,4})\s*\((?:19|20)\d{2}\)", text))
        candidates.extend(re.findall(r"\b([A-Z][\w'’:-]+(?:\s+[A-Z][\w'’:-]+){0,4})\b", text))

        cleaned = []
        for cand in candidates:
            cand = re.sub(r"\s+", " ", cand).strip(" .,!?:;[](){}")
            if len(cand) < 2 or len(cand.split()) > 6:
                continue
            if cand in STOPWORDS or cand.isupper():
                continue
            if any(token in STOPWORDS for token in cand.split()[:1]):
                continue
            cleaned.append(cand)

        unique = []
        seen = set()
        for cand in cleaned:
            key = cand.lower()
            if key not in seen:
                seen.add(key)
                unique.append(cand)
        return unique

    def _resolve_mentions_to_tmdb(self, mentions: Counter) -> List[dict]:
        top_mentions = mentions.most_common(40)
        results = []

        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {
                executor.submit(self._search_tmdb_movie, title): (title, count)
                for title, count in top_mentions
            }
            for future in as_completed(futures):
                title, count = futures[future]
                movie = future.result()
                if movie:
                    movie["reddit_mentions"] = count
                    movie["source_title"] = title
                    results.append(movie)

        return results

    def _search_tmdb_movie(self, title: str) -> Optional[dict]:
        cache_key = f"tmdb-search::{title.lower()}"
        cached = self.tmdb_cache.get(cache_key)
        if cached:
            return cached

        try:
            payload = fetch_json(f"{TMDB_BASE}/search/movie", {
                "query": title,
                "api_key": self.tmdb_api_key,
                "include_adult": "false",
            }, timeout=12)
        except Exception:
            return None

        options = payload.get("results", [])[:6]
        best = None
        best_score = -1
        for item in options:
            name = item.get("title") or ""
            similarity = SequenceMatcher(None, title.lower(), name.lower()).ratio()
            popularity = item.get("popularity", 0)
            poster_bonus = 1 if item.get("poster_path") else 0
            score = similarity * 10 + math.log1p(popularity) + poster_bonus
            if score > best_score:
                best_score = score
                best = item

        if not best:
            return None

        movie = {
            "movie_id": best.get("id"),
            "title": best.get("title"),
            "year": (best.get("release_date") or "")[:4],
            "vote_average": best.get("vote_average", 0.0),
            "vote_count": best.get("vote_count", 0),
            "overview": best.get("overview", ""),
            "popularity": best.get("popularity", 0.0),
            "poster_url": f"{TMDB_IMAGE_BASE}{best.get('poster_path')}" if best.get("poster_path") else "",
        }
        self.tmdb_cache.set(cache_key, movie)
        return movie

    def _expand_with_tmdb_graph(self, base_movies: List[dict]) -> List[dict]:
        expanded = []
        seeds = sorted(base_movies, key=lambda m: m.get("reddit_mentions", 0), reverse=True)[:8]
        for seed in seeds:
            movie_id = seed.get("movie_id")
            if not movie_id:
                continue
            for endpoint in ["similar", "recommendations"]:
                cache_key = f"tmdb-expand::{movie_id}::{endpoint}"
                cached = self.tmdb_cache.get(cache_key)
                if cached:
                    expanded.extend(cached.get("items", []))
                    continue

                try:
                    payload = fetch_json(f"{TMDB_BASE}/movie/{movie_id}/{endpoint}", {"api_key": self.tmdb_api_key}, timeout=12)
                except Exception:
                    continue

                local_items = []
                for item in payload.get("results", [])[:10]:
                    mapped = {
                        "movie_id": item.get("id"),
                        "title": item.get("title"),
                        "year": (item.get("release_date") or "")[:4],
                        "vote_average": item.get("vote_average", 0.0),
                        "vote_count": item.get("vote_count", 0),
                        "overview": item.get("overview", ""),
                        "popularity": item.get("popularity", 0.0),
                        "poster_url": f"{TMDB_IMAGE_BASE}{item.get('poster_path')}" if item.get("poster_path") else "",
                        "reddit_mentions": 0,
                        "related_to": seed.get("title"),
                    }
                    local_items.append(mapped)
                expanded.extend(local_items)
                self.tmdb_cache.set(cache_key, {"items": local_items})
        return expanded

    def _merge_and_score(self, base_movies: List[dict], expanded_movies: List[dict]) -> List[dict]:
        by_id = {}
        relation_map = defaultdict(set)

        for movie in base_movies + expanded_movies:
            mid = movie.get("movie_id")
            if not mid:
                continue
            if mid not in by_id:
                by_id[mid] = movie.copy()
            else:
                by_id[mid]["reddit_mentions"] = max(
                    by_id[mid].get("reddit_mentions", 0), movie.get("reddit_mentions", 0)
                )
            if movie.get("related_to"):
                relation_map[mid].add(movie["related_to"])

        scored = []
        for movie in by_id.values():
            if movie.get("vote_count", 0) < 50 or movie.get("vote_average", 0) < 5:
                continue
            mentions_count = movie.get("reddit_mentions", 0)
            popularity_factor = math.log1p(movie.get("popularity", 0.0))
            score = movie.get("vote_average", 0) * 2 + popularity_factor + mentions_count * 3
            related = sorted(relation_map.get(movie["movie_id"], set()))
            if mentions_count > 0:
                why = f"Frequently surfaced in mood-matching community picks ({mentions_count} mentions)."
            elif related:
                why = f"Strongly connected to acclaimed picks like {', '.join(related[:2])}."
            else:
                why = "High audience rating and relevance for this mood."

            movie["score"] = score
            movie["why_recommended"] = why
            scored.append(movie)

        scored.sort(key=lambda m: m["score"], reverse=True)
        return scored
