"""
engine/assets/wikimedia.py - Rate-Limited Wikimedia Commons & Wikipedia PageImages Provider
Retrieves real archival photos & videos with automatic 429 backoff, caching, and Ken Burns motion.
"""
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Set

from engine.assets.base import VisualAssetProvider
from engine.assets.motion import animate_image_to_video

logger = logging.getLogger("assets.wikimedia")


class WikimediaCommonsProvider(VisualAssetProvider):
    def __init__(self, timeout: int = 15, width: int = 1920, height: int = 1080, fps: int = 25):
        self.timeout = timeout
        self.width = width
        self.height = height
        self.fps = fps
        self._last_req_ts = 0.0
        self._query_cache: Dict[str, List[Dict[str, str]]] = {}
        self._file_cache: Dict[str, str] = {}

    @property
    def name(self) -> str:
        return "wikimedia_commons"

    def is_available(self) -> bool:
        return True

    def _throttled_get_json(self, url: str) -> Optional[dict]:
        """Execute polite rate-limited GET with 429 exponential backoff."""
        elapsed = time.time() - self._last_req_ts
        if elapsed < 0.35:
            time.sleep(0.35 - elapsed)

        for attempt in range(3):
            self._last_req_ts = time.time()
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "AIDocEngine/2.6 (educational documentary; contact@aidocengine.invalid)"},
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    if resp.status == 200:
                        return json.loads(resp.read().decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    wait_s = 2.0 * (attempt + 1)
                    logger.debug(f"Wikimedia 429 rate-limit, backing off {wait_s}s...")
                    time.sleep(wait_s)
                    continue
                logger.debug(f"Wikimedia HTTP error {e.code} for {url}")
                return None
            except Exception as e:
                logger.debug(f"Wikimedia request note: {e}")
                return None
        return None

    def fetch_direct_url_as_video(
        self,
        media_url: str,
        target_path: str,
        duration: float,
        camera: str = "push_in",
        date_badge: str = "",
        callout_text: str = "",
        layout_theme: str = "dark_navy",
    ) -> Optional[str]:
        """Download an explicit curated photo or video URL and animate/normalize cleanly."""
        if not media_url:
            return None
        lower = media_url.lower()
        if lower.endswith((".mp4", ".webm", ".ogv")):
            if self._download_file(media_url, target_path, min_bytes=10000):
                return target_path
            return None

        ext = ".png" if ".png" in lower else ".jpg"
        cache_dir = os.path.dirname(target_path) or "."
        cached_path = self._file_cache.get(media_url)

        if not (cached_path and os.path.exists(cached_path) and os.path.getsize(cached_path) >= 10000):
            url_hash = str(abs(hash(media_url)))
            dl_path = os.path.join(cache_dir, f"cached_{url_hash}{ext}")
            if self._download_file(media_url, dl_path, min_bytes=10000):
                self._file_cache[media_url] = dl_path
                cached_path = dl_path
            else:
                if os.path.exists(dl_path):
                    os.remove(dl_path)
                return None

        return animate_image_to_video(
            cached_path,
            target_path,
            duration=duration,
            width=self.width,
            height=self.height,
            fps=self.fps,
            camera=camera,
            date_badge=date_badge,
            callout_text=callout_text,
            layout_theme=layout_theme,
        )

    def fetch_video(
        self,
        queries: List[str],
        target_path: str,
        min_duration: float = 5.0,
        used_urls: Optional[Set[str]] = None,
        camera: str = "push_in",
        date_badge: str = "",
        prefer_images: bool = False,
        callout_text: str = "",
        layout_theme: str = "dark_navy",
    ) -> Optional[str]:
        used = used_urls if used_urls is not None else set()

        if not prefer_images:
            res = self._search_media(queries, target_path, "video", used, min_duration, camera, date_badge, callout_text=callout_text, layout_theme=layout_theme)
            if res:
                return res

        # Search high-res historical & archival photos on Commons + Wikipedia pageimages
        res = self._search_media(queries, target_path, "bitmap", used, min_duration, camera, date_badge, callout_text=callout_text, layout_theme=layout_theme)
        if res:
            return res

        res = self._search_wiki_pageimages(queries, target_path, used, min_duration, camera, date_badge, callout_text=callout_text, layout_theme=layout_theme)
        if res:
            return res

        if prefer_images:
            return self._search_media(queries, target_path, "video", used, min_duration, camera, date_badge, callout_text=callout_text, layout_theme=layout_theme)
        return None

    def fetch_portrait_image(self, query: str, out_img_path: str) -> Optional[str]:
        """Download a speaker/subject portrait still from Wikipedia pageimages for quote_card cutouts."""
        if not query:
            return None
        enc = urllib.parse.quote(query[:120])
        url = (
            f"https://en.wikipedia.org/w/api.php?action=query&generator=search"
            f"&gsrsearch={enc}&gsrlimit=3&prop=pageimages&piprop=thumbnail&pithumbsize=600&format=json"
        )
        data = self._throttled_get_json(url)
        if not data:
            return None
        pages = data.get("query", {}).get("pages", {})
        for page in pages.values():
            img_url = page.get("thumbnail", {}).get("source")
            if img_url and not img_url.lower().endswith(".svg"):
                if self._download_file(img_url, out_img_path, min_bytes=4000):
                    return out_img_path
        return None

    @staticmethod
    def _is_relevant_title(query: str, title: str) -> bool:
        stop = {"the", "and", "for", "with", "from", "into", "over", "near", "file", "india", "indian", "photo", "image", "documentary", "shot", "closeup", "screen", "night", "dark"}
        q_toks = [t.lower() for t in __import__("re").findall(r"[A-Za-z]{3,}", query) if t.lower() not in stop]
        if not q_toks:
            return True
        t_low = (title or "").lower()
        return any(tok in t_low for tok in q_toks)

    def _search_wiki_pageimages(
        self,
        queries: List[str],
        target_path: str,
        used: Set[str],
        duration: float,
        camera: str,
        date_badge: str,
        callout_text: str = "",
        layout_theme: str = "dark_navy",
    ) -> Optional[str]:
        """Resolve authentic entity/topic photos via Wikipedia pageimages API."""
        for query in queries[:2]:
            enc = urllib.parse.quote(query)
            url = (
                f"https://en.wikipedia.org/w/api.php?action=query&generator=search"
                f"&gsrsearch={enc}&gsrlimit=4&prop=pageimages&piprop=original|thumbnail&pithumbsize=1400&format=json"
            )
            data = self._throttled_get_json(url)
            if not data:
                continue
            pages = data.get("query", {}).get("pages", {})
            for page in pages.values():
                page_title = str(page.get("title", ""))
                if not self._is_relevant_title(query, page_title):
                    continue
                img_url = page.get("original", {}).get("source") or page.get("thumbnail", {}).get("source")
                if not img_url or img_url in used or img_url.lower().endswith(".svg"):
                    continue
                if self.fetch_direct_url_as_video(
                    img_url, target_path, duration, camera, date_badge,
                    callout_text=callout_text, layout_theme=layout_theme,
                ):
                    used.add(img_url)
                    logger.info(f"Wikipedia pageimage animated: {img_url}")
                    return target_path
        return None

    def _search_media(
        self,
        queries: List[str],
        target_path: str,
        filetype: str,
        used: Set[str],
        duration: float,
        camera: str,
        date_badge: str,
        callout_text: str = "",
        layout_theme: str = "dark_navy",
    ) -> Optional[str]:
        for query in queries:
            cache_key = f"{filetype}:{query}"
            candidates = self._query_cache.get(cache_key)

            if candidates is None:
                encoded_q = urllib.parse.quote(f"{query} filetype:{filetype}")
                url = (
                    f"https://commons.wikimedia.org/w/api.php?action=query&generator=search"
                    f"&gsrsearch={encoded_q}&gsrnamespace=6&gsrlimit=8&prop=imageinfo"
                    f"&iiprop=url|mime|size&format=json"
                )
                data = self._throttled_get_json(url)
                candidates = []
                if data:
                    pages = data.get("query", {}).get("pages", {})
                    for page in pages.values():
                        imageinfo = page.get("imageinfo", [])
                        if not imageinfo:
                            continue
                        info = imageinfo[0]
                        candidates.append({
                            "title": str(page.get("title", "")),
                            "url": str(info.get("url", "")),
                            "mime": str(info.get("mime", "")),
                            "width": str(info.get("width", 0) or 0),
                            "height": str(info.get("height", 0) or 0),
                        })
                self._query_cache[cache_key] = candidates

            for cand in candidates:
                file_url = cand["url"]
                mime = cand["mime"]
                w = int(cand["width"])
                h = int(cand["height"])

                if not file_url or file_url in used:
                    continue
                if not self._is_relevant_title(query, cand.get("title", "") + " " + file_url):
                    continue

                if filetype == "video" and ("video" in mime or file_url.endswith((".webm", ".mp4", ".ogv"))):
                    if self._download_file(file_url, target_path, min_bytes=5000):
                        used.add(file_url)
                        logger.info(f"Wikimedia video retrieved: {file_url}")
                        return target_path

                elif filetype == "bitmap" and ("image/jpeg" in mime or "image/png" in mime):
                    if w < 640 or h < 420:
                        continue
                    if self.fetch_direct_url_as_video(
                        file_url, target_path, duration, camera, date_badge,
                        callout_text=callout_text, layout_theme=layout_theme,
                    ):
                        used.add(file_url)
                        logger.info(f"Wikimedia image animated ({w}x{h}): {file_url}")
                        return target_path
        return None

    def _download_file(self, url: str, path: str, min_bytes: int = 5000) -> bool:
        try:
            elapsed = time.time() - self._last_req_ts
            if elapsed < 0.25:
                time.sleep(0.25 - elapsed)
            self._last_req_ts = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": "AIDocEngine/2.6 (open media research)"})
            with urllib.request.urlopen(req, timeout=30) as resp, open(path, "wb") as f:
                while chunk := resp.read(65536):
                    f.write(chunk)
            return os.path.exists(path) and os.path.getsize(path) >= min_bytes
        except Exception:
            return False
