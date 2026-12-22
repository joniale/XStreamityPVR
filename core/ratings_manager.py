# -*- coding: utf-8 -*-
import base64
import difflib
import html
import json
import os
import re
import threading
import time
import unicodedata
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, quote_plus

import requests
from requests.adapters import HTTPAdapter

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

try:
    from enigma import eTimer
except ImportError:
    eTimer = None

from .pvr_config import (
    DESC_SOURCE_FA,
    DESC_SOURCE_IMDB,
    DESC_SOURCE_RT,
    DESC_SOURCE_TMDB,
    ETC_DIR,
    HDD_CACHE_DIR,
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    USB_DIR,
    format_bytes,
    get_cache_root_dir,
    get_mdblist_api_key,
    get_omdb_api_key,
    get_setting,
)
from .tv_guide_providers import GLOBAL_HOST_BREAKER

TMDB_TOKEN_OBF = "ZUp6enk4cko4ZzBKTlBMTFNxN3djd25MOHEzeU5Zak1Bdkd6S3lPTmdqSjhxeUxMSTBNOFRhUGNBMjBCVmxBTzlBPT0K"

RATING_SOURCE_LABELS = {
    RATING_SOURCE_TMDB: "TMDB",
    RATING_SOURCE_IMDB: "IMDb",
    RATING_SOURCE_RT_CRITIC: "RT Critics",
    RATING_SOURCE_RT_AUDIENCE: "RT Audience",
    RATING_SOURCE_FA: "FilmAffinity",
}

DESC_SOURCE_LABELS = {
    DESC_SOURCE_TMDB: "TMDB",
    DESC_SOURCE_IMDB: "IMDb (Cinemeta)",
    DESC_SOURCE_RT: "Rotten Tomatoes",
    DESC_SOURCE_FA: "FilmAffinity",
}

ALL_RATING_SOURCES = [
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_FA,
    RATING_SOURCE_TMDB,
]

ALL_DESC_SOURCES = [
    DESC_SOURCE_TMDB,
    DESC_SOURCE_IMDB,
    DESC_SOURCE_RT,
    DESC_SOURCE_FA,
]

# Official TMDB Movie & TV Genre taxonomy (IDs are language-independent across all TMDB locales)
STANDARD_GENRES = [
    {
        "key": "action",
        "label": "Action & Adventure",
        "movie_ids": {28, 12},
        "tv_ids": {10759},
        "keywords": ("action", "adventure", "accion", "acción", "aventura", "abenteuer"),
    },
    {
        "key": "animation",
        "label": "Animation / Cartoons",
        "movie_ids": {16},
        "tv_ids": {16},
        "keywords": ("animation", "animated", "animacion", "animación", "cartoon", "anime", "dibujos", "zeichentrick"),
    },
    {
        "key": "comedy",
        "label": "Comedy",
        "movie_ids": {35},
        "tv_ids": {35},
        "keywords": ("comedy", "comedia", "komödie", "komodie", "comédie"),
    },
    {
        "key": "crime",
        "label": "Crime",
        "movie_ids": {80},
        "tv_ids": {80},
        "keywords": ("crime", "crimen", "krimi", "policiaco", "policíaco"),
    },
    {
        "key": "documentary",
        "label": "Documentary",
        "movie_ids": {99},
        "tv_ids": {99},
        "keywords": ("documentary", "documental", "dokumentarfilm", "documentaire"),
    },
    {
        "key": "drama",
        "label": "Drama",
        "movie_ids": {18},
        "tv_ids": {18},
        "keywords": ("drama", "drame"),
    },
    {
        "key": "family",
        "label": "Family & Kids",
        "movie_ids": {10751},
        "tv_ids": {10751, 10762},
        "keywords": ("family", "kids", "familia", "familiar", "infantil", "niños", "children", "familie"),
    },
    {
        "key": "fantasy",
        "label": "Fantasy",
        "movie_ids": {14},
        "tv_ids": {10765},
        "keywords": ("fantasy", "fantasia", "fantasía", "fantastique"),
    },
    {
        "key": "history",
        "label": "History",
        "movie_ids": {36},
        "tv_ids": {36},
        "keywords": ("history", "historia", "historisch", "histoire"),
    },
    {
        "key": "horror",
        "label": "Horror",
        "movie_ids": {27},
        "tv_ids": {27},
        "keywords": ("horror", "terror", "horreur"),
    },
    {
        "key": "music",
        "label": "Music / Musical",
        "movie_ids": {10402},
        "tv_ids": {10402},
        "keywords": ("music", "musica", "música", "musical", "musik"),
    },
    {
        "key": "mystery",
        "label": "Mystery",
        "movie_ids": {9648},
        "tv_ids": {9648},
        "keywords": ("mystery", "misterio", "mystère"),
    },
    {
        "key": "romance",
        "label": "Romance",
        "movie_ids": {10749},
        "tv_ids": {10749},
        "keywords": ("romance", "romantic", "romantica", "romántica", "liebesfilm"),
    },
    {
        "key": "scifi",
        "label": "Science Fiction",
        "movie_ids": {878},
        "tv_ids": {10765},
        "keywords": ("science fiction", "sci-fi", "scifi", "ciencia ficcion", "ciencia ficción"),
    },
    {
        "key": "thriller",
        "label": "Thriller / Suspense",
        "movie_ids": {53},
        "tv_ids": {53},
        "keywords": ("thriller", "suspense", "intriga"),
    },
    {
        "key": "war",
        "label": "War & Politics",
        "movie_ids": {10752},
        "tv_ids": {10768},
        "keywords": ("war", "guerra", "belico", "bélico", "kriegsfilm", "politics", "política"),
    },
    {
        "key": "western",
        "label": "Western",
        "movie_ids": {37},
        "tv_ids": {37},
        "keywords": ("western", "oeste"),
    },
    {
        "key": "reality",
        "label": "Reality / Talk / Soap",
        "movie_ids": set(),
        "tv_ids": {10764, 10766, 10767},
        "keywords": ("reality", "talk", "soap", "telenovela"),
    },
]

_GENRE_MAP = {g["key"]: g for g in STANDARD_GENRES}


def _parse_rating_10(raw):
    if raw in (None, "", "N/A", "null"):
        return None
    try:
        val = float(str(raw).replace(",", ".").strip())
        if 0.0 < val <= 10.0:
            return round(val, 1)
    except Exception:
        pass
    return None


def _parse_percent_int(raw):
    if raw in (None, "", "N/A", "null"):
        return None
    m = re.search(r"(\d{1,3})", str(raw))
    if not m:
        return None
    try:
        val = int(m.group(1))
        if 0 <= val <= 100:
            return val
    except Exception:
        pass
    return None


def _genre_names_to_ids(genre_names, media_type="movie"):
    """Map genre text labels (e.g. from Cinemeta/OMDb) to canonical TMDB genre IDs."""
    ids = []
    seen = set()
    for gname in (genre_names or []):
        gl = str(gname or "").strip().lower()
        if not gl:
            continue
        for g in STANDARD_GENRES:
            if any(kw in gl for kw in g["keywords"]):
                pool = g["tv_ids"] if media_type == "tv" else g["movie_ids"]
                if pool:
                    gid = sorted(pool)[0]
                    if gid not in seen:
                        seen.add(gid)
                        ids.append(gid)
    return ids


def get_genres_for_media_type(media_type="movie"):
    if media_type == "tv":
        return [g for g in STANDARD_GENRES if g["tv_ids"]]
    return [g for g in STANDARD_GENRES if g["movie_ids"]]


def format_genre_filter_label(active_genres, match_mode="any"):
    labels = [_GENRE_MAP[k]["label"].split(" / ")[0].split(" & ")[0] for k in (active_genres or []) if k in _GENRE_MAP]
    if not labels:
        return ""
    sep = "+" if match_mode == "all" else ", "
    joined = sep.join(labels[:2])
    if len(labels) > 2:
        joined += " +{}".format(len(labels) - 2)
    return "GENRE: {}".format(joined)


def _item_matches_single_genre(rec, genre_key, fallback_text=""):
    gdef = _GENRE_MAP.get(genre_key)
    if not gdef:
        return False
    all_ids = gdef["movie_ids"] | gdef["tv_ids"]
    if rec and isinstance(rec.get("genre_ids"), list) and rec.get("genre_ids"):
        rec_ids = set(int(x) for x in rec["genre_ids"] if str(x).isdigit())
        if rec_ids & all_ids:
            return True
        return False

    txt_parts = []
    if rec and isinstance(rec.get("genres"), list):
        txt_parts.extend(str(x).lower() for x in rec["genres"])
    if fallback_text:
        txt_parts.append(str(fallback_text).lower())
    haystack = " ".join(txt_parts)
    if not haystack:
        return False
    return any(kw in haystack for kw in gdef["keywords"])


def record_matches_genres(rec, selected_keys, match_mode="any", fallback_text=""):
    if not selected_keys:
        return True
    if match_mode == "all":
        return all(_item_matches_single_genre(rec, k, fallback_text=fallback_text) for k in selected_keys)
    return any(_item_matches_single_genre(rec, k, fallback_text=fallback_text) for k in selected_keys)


def count_items_per_genre(items, fallback_genres_map=None):
    mgr = RatingsManager.get_instance()
    uids = [it["uid"] for it in (items or [])]
    rec_map = mgr.get_records_for_uids(uids)
    fb_map = fallback_genres_map or {}

    counts = {g["key"]: 0 for g in STANDARD_GENRES}
    cached_with_genres = 0
    for it in (items or []):
        uid = it["uid"]
        rec = rec_map.get(uid)
        fb = fb_map.get(uid, "")
        if rec and "genre_ids" in rec:
            cached_with_genres += 1
        for g in STANDARD_GENRES:
            if _item_matches_single_genre(rec, g["key"], fallback_text=fb):
                counts[g["key"]] += 1
    return counts, cached_with_genres


_BAD_SUBSTRINGS = [
    "ae|", "al|", "ar|", "at|", "ba|", "be|", "bg|", "br|", "cg|", "ch|", "cz|", "da|", "de|", "dk|",
    "ee|", "en|", "es|", "eu|", "ex-yu|", "fi|", "fr|", "gr|", "hr|", "hu|", "in|", "ir|", "it|", "lt|",
    "mk|", "mx|", "nl|", "no|", "pl|", "pt|", "ro|", "rs|", "ru|", "se|", "si|", "sk|", "sp|", "tr|",
    "uk|", "us|", "yu|",
    "1080p", "4k", "720p", "8k", "3840p", "fhd", "uhd", "hdrip", "blueray", "bluray", "webrip",
    "web-dl", "x264", "x265", "hevc", "aac", "dolby", "hdr", "50fps", "60fps", "multi-audio",
    "multi-sub", "multi-subs", "multisub", "multi:", "dual", "latino", "castellano", "hindi", "vod",
]
_RE_BAD_STRINGS = re.compile("|".join(map(re.escape, _BAD_SUBSTRINGS)), re.IGNORECASE)
_RE_PREFIX_XX_COLON = re.compile(r"^\w{2,4}:\s*", re.IGNORECASE)
_RE_PREFIX_PIPE = re.compile(r"^[\|\u2503]{1,2}.*?[\|\u2503]{1,2}\s*")
_RE_ANY_PIPE = re.compile(r"[\|\u2503].*?[\|\u2503]")
_RE_PARENS = re.compile(r"\(\(.*?\)\)|\([^()]*\)")
_RE_BRACKETS = re.compile(r"\[\[.*?\]\]|\[.*?\]")
_RE_LANG_DASH = re.compile(r"^[A-Za-z0-9\-]{1,7}\s*-\s*", re.IGNORECASE)
_RE_TRAILING_YEAR = re.compile(r"[\s\-]*(?:[\(\[\"]?\d{4}[\)\]\"]?)$")
_RE_RATING_PREFIX = re.compile(r"^\[\d+(?:\.\d+)?%?\]\s+")
_RE_END_THE = re.compile(r"\s*,\s*the$", re.IGNORECASE)

_UA_BASE = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"


def strip_rating_prefix(title):
    if not title:
        return ""
    return _RE_RATING_PREFIX.sub("", str(title)).strip()


def clean_iptv_title(raw_title):
    s = strip_rating_prefix(raw_title or "")
    s = _RE_PREFIX_PIPE.sub("", s)
    s = _RE_ANY_PIPE.sub("", s)
    s = _RE_PREFIX_XX_COLON.sub("", s)
    s = _RE_LANG_DASH.sub("", s)
    s = _RE_PARENS.sub("", s)
    s = _RE_BRACKETS.sub("", s)
    if not re.match(r"^\d{4}$", s.strip()):
        s = _RE_TRAILING_YEAR.sub("", s)
    s = _RE_BAD_STRINGS.sub("", s)
    if _RE_END_THE.search(s):
        s = "The " + _RE_END_THE.sub("", s)
    s = re.sub(r"[._\*]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -:")
    return s or strip_rating_prefix(raw_title or "")


def normalize_compare(text):
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _decode_tmdb_key():
    res = base64.b64decode(TMDB_TOKEN_OBF)
    res = zlib.decompress(base64.b64decode(res))
    return base64.b64decode(res).decode("utf-8")


def _title_similarity(a, b):
    na = normalize_compare(a)
    nb = normalize_compare(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _year_distance_score(target_year, candidate_year):
    if not target_year or not candidate_year:
        return 0.0
    try:
        diff = abs(int(str(target_year)[:4]) - int(str(candidate_year)[:4]))
    except Exception:
        return 0.0
    if diff == 0:
        return 0.35
    if diff == 1:
        return 0.20
    if diff <= 2:
        return 0.0
    return -0.45


def _strip_html(text):
    t = re.sub(r"<[^>]+>", " ", str(text or ""))
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def get_current_xstreamity_language_param():
    pref = str(get_setting("ratings_language", "auto") or "auto").strip().lower()
    if pref == "es":
        return "es-ES"
    if pref == "de":
        return "de-DE"
    if pref == "en":
        return "en-US"
    try:
        from ..plugin import cfg
        lang = str(cfg.TMDBLanguage2.value or "").strip()
        if lang:
            return lang
    except Exception:
        pass
    return "en-US"


def get_current_xstreamity_language_code():
    pref = str(get_setting("ratings_language", "auto") or "auto").strip().lower()
    if pref in ("es", "de", "en"):
        return pref
    try:
        from ..plugin import cfg
        lang = str(cfg.TMDBLanguage2.value or "").strip().lower()
        if lang:
            return lang.split("-")[0]
    except Exception:
        pass
    return "en"


class _AdaptiveHostController:
    def __init__(self, name, initial_concurrency=4, fast_interval=0.08, serial_interval=1.2, cooldown_sec=3.0, max_serial_blocks=4):
        self.name = name
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._max_conc = int(initial_concurrency)
        self._cur_conc = int(initial_concurrency)
        self._active_slots = 0
        self._fast_interval = float(fast_interval)
        self._serial_interval = float(serial_interval)
        self._cooldown_sec = float(cooldown_sec)
        self._last_ts = 0.0
        self._cooldown_until = 0.0
        self.serial_mode = False
        self._serial_blocks = 0
        self._max_serial_blocks = int(max_serial_blocks)
        self.blocked = False

    def reset_breaker(self):
        with self._cond:
            self._cur_conc = self._max_conc
            self._active_slots = 0
            self._last_ts = 0.0
            self._cooldown_until = 0.0
            self.serial_mode = False
            self._serial_blocks = 0
            self.blocked = False
            self._cond.notify_all()

    def get_mode_label(self):
        with self._lock:
            if self.blocked:
                return "BLOCKED"
            if self.serial_mode:
                return "1-by-1"
            return "Parallel"

    def force_block(self):
        with self._cond:
            self.blocked = True
            self._cond.notify_all()

    def acquire_slot(self, cancel_event=None):
        while True:
            wait_time = 0.0
            with self._cond:
                if self.blocked or (cancel_event and cancel_event.is_set()):
                    return False
                while self._active_slots >= self._cur_conc:
                    if self.blocked or (cancel_event and cancel_event.is_set()):
                        return False
                    self._cond.wait(timeout=0.25)
                if self.blocked or (cancel_event and cancel_event.is_set()):
                    return False
                interval = self._serial_interval if self.serial_mode else self._fast_interval
                now = time.monotonic()
                target = max(self._cooldown_until, self._last_ts + interval)
                if target > now:
                    wait_time = target - now
                    self._last_ts = target
                else:
                    self._last_ts = now
                self._active_slots += 1
            if wait_time > 0.0:
                if cancel_event:
                    if cancel_event.wait(wait_time):
                        self.release_slot()
                        return False
                else:
                    time.sleep(wait_time)
            return True

    def release_slot(self):
        with self._cond:
            self._active_slots = max(0, self._active_slots - 1)
            self._cond.notify_all()

    def report_ok(self):
        with self._cond:
            self._serial_blocks = 0

    def report_block(self):
        with self._cond:
            if not self.serial_mode:
                self.serial_mode = True
                self._cur_conc = 1
                self._serial_blocks = 0
                self._cooldown_until = max(self._cooldown_until, time.monotonic() + self._cooldown_sec)
                self._cond.notify_all()
                return "retry_serial"
            self._serial_blocks += 1
            if self._serial_blocks >= self._max_serial_blocks:
                self.blocked = True
                self._cond.notify_all()
                return "aborted"
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + (self._cooldown_sec * 1.5))
            return "retry_serial"


class RatingsBatchJob:
    def __init__(self, manager, items, media_type, category_name="", force_refetch=False, require_genres=False, include_scrapers=True):
        self.manager = manager
        self.items = list(items or [])
        self.media_type = media_type
        self.category_name = str(category_name or "").strip()
        self.force_refetch = bool(force_refetch)
        self.require_genres = bool(require_genres)
        self.include_scrapers = bool(include_scrapers)
        self.workers = max(1, min(24, int(get_setting("ratings_workers", 20) or 20)))
        self.total = len(self.items)
        self.done = 0
        self.cached_hits = 0
        self.fetched = 0
        self.errors = 0
        self.current_title = ""
        self.last_preview = ""
        self.finished = False
        self.cancelled = False
        self.started_at = time.monotonic()
        self.cancel_event = threading.Event()
        self._lock = threading.RLock()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def cancel(self):
        self.cancelled = True
        self.cancel_event.set()
        self.manager._rt_ctrl.reset_breaker()
        self.manager._fa_ctrl.reset_breaker()
        self.manager.flush_cache(force=True)

    def is_active(self):
        with self._lock:
            return not self.finished and not self.cancelled

    def get_snapshot(self):
        with self._lock:
            elapsed = max(0.1, time.monotonic() - self.started_at)
            processed_now = max(0, self.fetched + self.errors)
            remaining_items = max(0, self.total - self.done)
            if processed_now > 0 and self.done > self.cached_hits:
                rate = elapsed / float(max(1, self.done - self.cached_hits))
                eta = int(remaining_items * rate)
            else:
                eta = 0
            return {
                "total": self.total,
                "done": self.done,
                "cached_hits": self.cached_hits,
                "fetched": self.fetched,
                "errors": self.errors,
                "current_title": self.current_title,
                "last_preview": self.last_preview,
                "finished": self.finished,
                "cancelled": self.cancelled,
                "category_name": self.category_name,
                "media_type": self.media_type,
                "include_scrapers": self.include_scrapers,
                "workers": self.workers,
                "eta_sec": eta,
                "rt_mode": "Skipped" if (not self.include_scrapers or GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com")) else self.manager._rt_ctrl.get_mode_label(),
                "fa_mode": "Skipped" if (not self.include_scrapers or GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com")) else self.manager._fa_ctrl.get_mode_label(),
            }

    def _run(self):
        try:
            self.manager._rt_ctrl.reset_breaker()
            self.manager._fa_ctrl.reset_breaker()
            if GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com"):
                self.manager._rt_ctrl.force_block()
            if GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com"):
                self.manager._fa_ctrl.force_block()

            uids = [it["uid"] for it in self.items]
            existing = self.manager.get_records_for_uids(uids) if not self.force_refetch else {}
            to_fetch = []

            for it in self.items:
                rec = existing.get(it["uid"])
                sufficient = self.manager.is_record_sufficient(rec)
                if sufficient and self.require_genres and not self.manager.is_record_genres_sufficient(rec):
                    sufficient = False
                if sufficient and self.include_scrapers and rec.get("fast_only"):
                    sufficient = False
                if sufficient and not self.force_refetch:
                    with self._lock:
                        self.done += 1
                        self.cached_hits += 1
                else:
                    only_genres = bool(
                        rec
                        and not self.force_refetch
                        and not self.include_scrapers
                        and not self.manager.is_record_genres_sufficient(rec)
                    )
                    to_fetch.append((it, only_genres))

            if to_fetch and not self.cancel_event.is_set():
                def _worker(pair):
                    item, only_genres = pair
                    if self.cancel_event.is_set():
                        return
                    with self._lock:
                        self.current_title = item.get("title", "")
                    try:
                        rec = self.manager.fetch_and_cache_item(
                            item,
                            self.media_type,
                            cancel_event=self.cancel_event,
                            force=self.force_refetch,
                            update_genres_only=only_genres,
                            include_scrapers=self.include_scrapers,
                        )
                        if self.cancel_event.is_set():
                            return
                        preview = self.manager.format_compact_summary(rec) if rec else "No match"
                        with self._lock:
                            self.done += 1
                            if rec:
                                self.fetched += 1
                            else:
                                self.errors += 1
                            self.last_preview = "{}: {}".format(item.get("title", "")[:34], preview or "No scores")
                    except Exception as e:
                        print("[XStreamityPVR][Ratings] Worker error:", e)
                        with self._lock:
                            self.done += 1
                            self.errors += 1

                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    futures = [pool.submit(_worker, pair) for pair in to_fetch]
                    for fut in futures:
                        if self.cancel_event.is_set():
                            break
                        try:
                            fut.result()
                        except Exception:
                            pass
        finally:
            self.manager.flush_cache(force=True)
            with self._lock:
                self.finished = True


class RatingsManager:
    _instance = None
    _singleton_lock = threading.RLock()

    @classmethod
    def get_instance(cls):
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self._db_lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._tmdb_429_lock = threading.Lock()
        self._tmdb_cooldown_until = 0.0
        self._thread_local = threading.local()
        self._tmdb_key = _decode_tmdb_key()
        self._rt_ctrl = _AdaptiveHostController(
            "RT", initial_concurrency=4, fast_interval=0.08, serial_interval=1.2, cooldown_sec=3.0, max_serial_blocks=4
        )
        self._fa_ctrl = _AdaptiveHostController(
            "FilmAffinity", initial_concurrency=3, fast_interval=0.12, serial_interval=1.5, cooldown_sec=4.0, max_serial_blocks=4
        )
        self._cache_path = self._resolve_cache_path()
        self._records = {}
        self._links = {}
        self._dirty_count = 0
        self._last_flush_ts = time.monotonic()
        self.active_job = None
        self._hud_overlay = None
        self._hud_timer = None
        self._load_cache()

    def _get_http_session(self):
        sess = getattr(self._thread_local, "http_session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def _resolve_cache_path(self):
        return os.path.join(get_cache_root_dir(), "ratings_cache.json")

    def _sync_cache_path(self):
        cur = self._resolve_cache_path()
        if cur != self._cache_path:
            with self._db_lock:
                self._cache_path = cur
                self._load_cache()

    def _load_cache(self):
        with self._db_lock:
            if not os.path.isfile(self._cache_path):
                self._records = {}
                self._links = {}
                return
            try:
                with open(self._cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    recs = data.get("records", {})
                    links = data.get("links", {})
                    self._records = recs if isinstance(recs, dict) else {}
                    self._links = links if isinstance(links, dict) else {}
            except Exception as e:
                print("[XStreamityPVR][Ratings] Cache load error:", e)
                self._records = {}
                self._links = {}

    def get_cache_stats(self):
        self._sync_cache_path()
        with self._db_lock:
            rec_cnt = len(self._records)
            link_cnt = len(self._links)
            sz = os.path.getsize(self._cache_path) if os.path.isfile(self._cache_path) else 0
        return {
            "records_count": rec_cnt,
            "links_count": link_cnt,
            "size_bytes": sz,
            "size_fmt": format_bytes(sz),
            "path": self._cache_path,
        }

    def clear_cache(self):
        if self.active_job and self.active_job.is_active():
            self.cancel_active_job()
        GLOBAL_HOST_BREAKER.clear_all()
        with self._io_lock:
            with self._db_lock:
                self._records.clear()
                self._links.clear()
                self._dirty_count = 0
                for d in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
                    for fn in ("ratings_cache.json", "ratings_cache.json.tmp"):
                        p = os.path.join(d, fn)
                        if os.path.isfile(p):
                            try:
                                os.remove(p)
                            except Exception as e:
                                print("[XStreamityPVR][Ratings] Clear cache error:", e)

    def flush_cache(self, force=False):
        self._sync_cache_path()
        with self._db_lock:
            if not force and self._dirty_count <= 0:
                return
            if self._dirty_count <= 0 and os.path.isfile(self._cache_path):
                return
            snap_records = dict(self._records)
            snap_links = dict(self._links)
            self._dirty_count = 0
            self._last_flush_ts = time.monotonic()

        with self._io_lock:
            try:
                os.makedirs(os.path.dirname(self._cache_path), exist_ok=True)
                tmp_path = self._cache_path + ".tmp"
                payload = {
                    "records": snap_records,
                    "links": snap_links,
                }
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                os.replace(tmp_path, self._cache_path)
            except Exception as e:
                print("[XStreamityPVR][Ratings] Cache save error:", e)

    def get_records_for_uids(self, uids):
        self._sync_cache_path()
        uids = [str(u) for u in (uids or []) if u]
        if not uids:
            return {}
        out = {}
        with self._db_lock:
            for uid in uids:
                ck = self._links.get(uid)
                if ck and ck in self._records:
                    out[uid] = dict(self._records[ck])
        return out

    def get_record(self, uid):
        if not uid:
            return None
        return self.get_records_for_uids([uid]).get(str(uid))

    def is_record_sufficient(self, rec):
        if not rec:
            return False
        if float(rec.get("updated_at", 0) or 0) <= 0:
            return False
        return True

    def is_record_genres_sufficient(self, rec):
        if not rec:
            return False
        return "genre_ids" in rec

    def get_missing_items(self, items):
        uids = [it["uid"] for it in (items or [])]
        cached = self.get_records_for_uids(uids)
        return [it for it in (items or []) if not self.is_record_sufficient(cached.get(it["uid"]))]

    def get_missing_genre_items(self, items):
        uids = [it["uid"] for it in (items or [])]
        cached = self.get_records_for_uids(uids)
        return [
            it for it in (items or [])
            if not (self.is_record_sufficient(cached.get(it["uid"])) and self.is_record_genres_sufficient(cached.get(it["uid"])))
        ]

    def start_batch_job(self, items, media_type, category_name="", force_refetch=False, require_genres=False, include_scrapers=True):
        if self.active_job and self.active_job.is_active():
            self.active_job.cancel()
        job = RatingsBatchJob(
            self,
            items,
            media_type,
            category_name=category_name,
            force_refetch=force_refetch,
            require_genres=require_genres,
            include_scrapers=include_scrapers,
        )
        self.active_job = job
        job.start()
        return job

    def cancel_active_job(self):
        if self.active_job is not None:
            try:
                self.active_job.cancel()
            except Exception:
                pass
            self.active_job = None
        self.hide_hud()

    def ensure_hud(self, session):
        from ..screens.ratings_downloader import RatingsHUDOverlay
        if self._hud_overlay is None or getattr(self._hud_overlay, "session", None) != session:
            try:
                self._hud_overlay = session.instantiateDialog(RatingsHUDOverlay)
            except Exception as e:
                print("[XStreamityPVR][Ratings] instantiate HUD error:", e)
                self._hud_overlay = None
        return self._hud_overlay

    def show_hud(self, session, text):
        hud = self.ensure_hud(session)
        if hud is not None:
            hud.updateText(text)
            hud.show()

    def hide_hud(self):
        if self._hud_timer is not None:
            try:
                self._hud_timer.stop()
            except Exception:
                pass
        if self._hud_overlay is not None:
            try:
                self._hud_overlay.hide()
            except Exception:
                pass

    def start_background_hud(self, session):
        if eTimer is None:
            return
        if self._hud_timer is None:
            self._hud_timer = eTimer()

        def _hud_tick():
            job = self.active_job
            if job is None or not job.is_active():
                try:
                    self._hud_timer.stop()
                except Exception:
                    pass
                if job and job.finished and not job.cancelled:
                    self.show_hud(session, "★ Ratings: Done! ({})".format(job.total))
                    done_timer = eTimer()

                    def _auto_hide():
                        try:
                            done_timer.stop()
                        except Exception:
                            pass
                        self.hide_hud()

                    done_timer.callback.append(_auto_hide)
                    done_timer.start(3500, True)
                else:
                    self.hide_hud()
                return

            snap = job.get_snapshot()
            pct = int((snap["done"] * 100.0) / float(max(1, snap["total"])))
            hud_text = "★ Ratings: {}/{} ({}%) [2: Open]".format(snap["done"], snap["total"], pct)
            self.show_hud(session, hud_text)

        try:
            self._hud_timer.callback[:] = []
        except Exception:
            pass
        self._hud_timer.callback.append(_hud_tick)
        self._hud_timer.start(1000, False)

    def get_rating_value(self, rec, source):
        if not rec:
            return None
        if source == RATING_SOURCE_TMDB:
            val = rec.get("tmdb_score")
            return float(val) if val is not None and float(val) > 0.0 else None
        if source == RATING_SOURCE_IMDB:
            val = rec.get("imdb_score")
            return float(val) if val is not None and float(val) > 0.0 else None
        if source == RATING_SOURCE_RT_CRITIC:
            val = rec.get("rt_critic")
            return float(val) if val is not None and int(val) >= 0 else None
        if source == RATING_SOURCE_RT_AUDIENCE:
            val = rec.get("rt_audience")
            return float(val) if val is not None and int(val) >= 0 else None
        if source == RATING_SOURCE_FA:
            val = rec.get("fa_score")
            return float(val) if val is not None and float(val) > 0.0 else None
        return None

    def get_normalized_10(self, rec, source):
        val = self.get_rating_value(rec, source)
        if val is None:
            return None
        if source in (RATING_SOURCE_RT_CRITIC, RATING_SOURCE_RT_AUDIENCE):
            return round(val / 10.0, 1)
        return round(val, 1)

    def format_score(self, rec, source):
        val = self.get_rating_value(rec, source)
        if val is None:
            return "--"
        if source in (RATING_SOURCE_RT_CRITIC, RATING_SOURCE_RT_AUDIENCE):
            return "{}%".format(int(round(val)))
        return "{:.1f}".format(float(val))

    def format_list_prefix(self, rec, source):
        s = self.format_score(rec, source)
        if s == "--":
            return ""
        return "[{}] ".format(s)

    def format_title_with_rating(self, clean_title, rec, source):
        clean = strip_rating_prefix(clean_title)
        pref = self.format_list_prefix(rec, source)
        return pref + clean if pref else clean

    def format_compact_summary(self, rec):
        if not rec:
            return ""
        parts = []
        if self.get_rating_value(rec, RATING_SOURCE_IMDB) is not None:
            parts.append("IMDb {}".format(self.format_score(rec, RATING_SOURCE_IMDB)))
        rtc = self.format_score(rec, RATING_SOURCE_RT_CRITIC)
        rta = self.format_score(rec, RATING_SOURCE_RT_AUDIENCE)
        if rtc != "--" or rta != "--":
            parts.append("RT {}/{}".format(rtc, rta))
        if self.get_rating_value(rec, RATING_SOURCE_FA) is not None:
            parts.append("FA {}".format(self.format_score(rec, RATING_SOURCE_FA)))
        if self.get_rating_value(rec, RATING_SOURCE_TMDB) is not None:
            parts.append("TMDB {}".format(self.format_score(rec, RATING_SOURCE_TMDB)))
        return " | ".join(parts)

    def get_description(self, rec, desc_source, fallback=True):
        if not rec:
            return "", ""
        mapping = {
            DESC_SOURCE_TMDB: ("tmdb_desc", "TMDB"),
            DESC_SOURCE_IMDB: ("imdb_desc", "IMDb"),
            DESC_SOURCE_RT: ("rt_desc", "Rotten Tomatoes"),
            DESC_SOURCE_FA: ("fa_desc", "FilmAffinity"),
        }
        col, lbl = mapping.get(desc_source, ("tmdb_desc", "TMDB"))
        txt = str(rec.get(col) or "").strip()
        if txt:
            return txt, lbl
        if not fallback:
            return "", lbl
        for src in (DESC_SOURCE_TMDB, DESC_SOURCE_FA, DESC_SOURCE_IMDB, DESC_SOURCE_RT):
            c2, l2 = mapping[src]
            t2 = str(rec.get(c2) or "").strip()
            if t2:
                return t2, "{} (fallback)".format(l2)
        return "", lbl

    def sort_key_for_score(self, rec, source, title_str, descending=True):
        val = self.get_rating_value(rec, source)
        tkey = strip_rating_prefix(title_str or "").lower()
        if val is None:
            return (1, 0.0, tkey)
        return (0, -val if descending else val, tkey)

    def _headers(self, lang="en"):
        al = "es-ES,es;q=0.9,en;q=0.8" if lang == "es" else "en-US,en;q=0.9,es;q=0.7"
        return {
            "User-Agent": _UA_BASE,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": al,
        }

    def fetch_and_cache_item(self, item, media_type, cancel_event=None, force=False, update_genres_only=False, include_scrapers=True):
        uid = str(item.get("uid", "")).strip()
        raw_title = strip_rating_prefix(item.get("title", ""))
        year = str(item.get("year", "") or "").strip()
        hint_tmdb = str(item.get("tmdb_id", "") or "").strip()
        clean_title = clean_iptv_title(raw_title)

        if not year:
            m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
            if m:
                year = m.group(1)

        if cancel_event and cancel_event.is_set():
            return None

        if update_genres_only and not force:
            existing_uid_rec = self.get_record(uid)
            if existing_uid_rec and self.is_record_sufficient(existing_uid_rec):
                tmdb_hint = str(existing_uid_rec.get("tmdb_id") or hint_tmdb).strip()
                tmdb_info = self._fetch_tmdb(clean_title, year, tmdb_hint, media_type, cancel_event=cancel_event)
                if tmdb_info:
                    existing_uid_rec["genre_ids"] = list(tmdb_info.get("genre_ids", []))
                    existing_uid_rec["genres"] = list(tmdb_info.get("genres", []))
                    if not existing_uid_rec.get("tmdb_score") and tmdb_info.get("tmdb_score"):
                        existing_uid_rec["tmdb_score"] = tmdb_info["tmdb_score"]
                    if not existing_uid_rec.get("tmdb_desc") and tmdb_info.get("tmdb_desc"):
                        existing_uid_rec["tmdb_desc"] = tmdb_info["tmdb_desc"]
                    if not existing_uid_rec.get("poster_url") and tmdb_info.get("poster_url"):
                        existing_uid_rec["poster_url"] = tmdb_info["poster_url"]
                    if not existing_uid_rec.get("backdrop_url") and tmdb_info.get("backdrop_url"):
                        existing_uid_rec["backdrop_url"] = tmdb_info["backdrop_url"]
                elif not existing_uid_rec.get("genre_ids"):
                    imdb_res = self._fetch_imdb_cinemeta(
                        str(existing_uid_rec.get("imdb_id") or ""), clean_title, year, media_type, cancel_event=cancel_event
                    )
                    if imdb_res:
                        existing_uid_rec["genres"] = list(imdb_res.get("genres", []))
                        existing_uid_rec["genre_ids"] = list(imdb_res.get("genre_ids", []))
                        if not existing_uid_rec.get("imdb_score") and imdb_res.get("imdb_score"):
                            existing_uid_rec["imdb_score"] = imdb_res["imdb_score"]
                        if not existing_uid_rec.get("poster_url") and imdb_res.get("poster_url"):
                            existing_uid_rec["poster_url"] = imdb_res["poster_url"]
                        if not existing_uid_rec.get("backdrop_url") and imdb_res.get("backdrop_url"):
                            existing_uid_rec["backdrop_url"] = imdb_res["backdrop_url"]
                    else:
                        existing_uid_rec["genre_ids"] = []
                existing_uid_rec["updated_at"] = time.time()
                self._save_record(existing_uid_rec, uid)
                return existing_uid_rec

        tmdb_info = self._fetch_tmdb(clean_title, year, hint_tmdb, media_type, cancel_event=cancel_event)

        resolved_tmdb_id = tmdb_info.get("tmdb_id", "")
        resolved_imdb_id = tmdb_info.get("imdb_id", "") or (hint_tmdb if hint_tmdb.startswith("tt") else "")
        canon_title = tmdb_info.get("title") or clean_title
        orig_title = tmdb_info.get("orig_title") or canon_title
        canon_year = tmdb_info.get("year") or year

        # Fetch Cinemeta immediately when TMDB is missing/blocked so cache_key uses imdb:tt...
        fetch_imdb = bool(get_setting("ratings_fetch_imdb", True))
        imdb_res = None
        if (fetch_imdb or not tmdb_info) and not (cancel_event and cancel_event.is_set()):
            imdb_res = self._fetch_imdb_cinemeta(
                resolved_imdb_id, orig_title or canon_title, canon_year, media_type, cancel_event=cancel_event
            )
            if imdb_res:
                if imdb_res.get("imdb_id") and not resolved_imdb_id:
                    resolved_imdb_id = imdb_res["imdb_id"]
                if not tmdb_info:
                    canon_title = imdb_res.get("title") or canon_title
                    orig_title = canon_title
                    canon_year = imdb_res.get("year") or canon_year

        if resolved_tmdb_id:
            cache_key = "{}:tmdb:{}".format(media_type, resolved_tmdb_id)
        elif resolved_imdb_id and resolved_imdb_id.startswith("tt"):
            cache_key = "{}:imdb:{}".format(media_type, resolved_imdb_id)
        else:
            cache_key = "{}:name:{}:{}".format(media_type, normalize_compare(clean_title), canon_year)

        existing_shared = self._get_by_cache_key(cache_key) if not force else None
        if existing_shared and self.is_record_sufficient(existing_shared):
            if not include_scrapers or not existing_shared.get("fast_only"):
                changed = False
                if "genre_ids" not in existing_shared:
                    existing_shared["genre_ids"] = list(tmdb_info.get("genre_ids") or (imdb_res.get("genre_ids") if imdb_res else []) or [])
                    existing_shared["genres"] = list(tmdb_info.get("genres") or (imdb_res.get("genres") if imdb_res else []) or [])
                    changed = True
                if not existing_shared.get("poster_url"):
                    p_u = tmdb_info.get("poster_url") or (imdb_res.get("poster_url") if imdb_res else "")
                    if p_u:
                        existing_shared["poster_url"] = p_u
                        changed = True
                if not existing_shared.get("backdrop_url"):
                    b_u = tmdb_info.get("backdrop_url") or (imdb_res.get("backdrop_url") if imdb_res else "")
                    if b_u:
                        existing_shared["backdrop_url"] = b_u
                        changed = True
                if existing_shared.get("imdb_score") is None and imdb_res and imdb_res.get("imdb_score") is not None:
                    existing_shared["imdb_score"] = imdb_res["imdb_score"]
                    changed = True
                if changed:
                    self._save_record(existing_shared, uid)
                else:
                    self._link_uid(uid, cache_key)
                return existing_shared

        if existing_shared and include_scrapers and existing_shared.get("fast_only"):
            rec = dict(existing_shared)
            rec["fast_only"] = False
            rec["updated_at"] = time.time()
            if "genre_ids" not in rec:
                rec["genre_ids"] = list(tmdb_info.get("genre_ids") or (imdb_res.get("genre_ids") if imdb_res else []) or [])
                rec["genres"] = list(tmdb_info.get("genres") or (imdb_res.get("genres") if imdb_res else []) or [])
            if not rec.get("poster_url"):
                rec["poster_url"] = tmdb_info.get("poster_url") or (imdb_res.get("poster_url") if imdb_res else "") or ""
            if not rec.get("backdrop_url"):
                rec["backdrop_url"] = tmdb_info.get("backdrop_url") or (imdb_res.get("backdrop_url") if imdb_res else "") or ""
        else:
            rec = {
                "cache_key": cache_key,
                "media_type": media_type,
                "tmdb_id": resolved_tmdb_id,
                "imdb_id": resolved_imdb_id,
                "title": canon_title,
                "orig_title": orig_title,
                "year": canon_year,
                "genre_ids": list(tmdb_info.get("genre_ids") or (imdb_res.get("genre_ids") if imdb_res else []) or []),
                "genres": list(tmdb_info.get("genres") or (imdb_res.get("genres") if imdb_res else []) or []),
                "poster_url": tmdb_info.get("poster_url") or (imdb_res.get("poster_url") if imdb_res else "") or "",
                "backdrop_url": tmdb_info.get("backdrop_url") or (imdb_res.get("backdrop_url") if imdb_res else "") or "",
                "tmdb_score": tmdb_info.get("tmdb_score"),
                "tmdb_desc": tmdb_info.get("tmdb_desc", ""),
                "imdb_score": None,
                "imdb_votes": 0,
                "imdb_desc": "",
                "rt_critic": None,
                "rt_audience": None,
                "rt_desc": "",
                "rt_url": "",
                "fa_score": None,
                "fa_desc": "",
                "fa_url": "",
                "fast_only": not include_scrapers,
                "updated_at": time.time(),
            }

        if imdb_res:
            if imdb_res.get("imdb_id") and not rec["imdb_id"]:
                rec["imdb_id"] = imdb_res["imdb_id"]
            if rec.get("imdb_score") is None and imdb_res.get("imdb_score") is not None:
                rec["imdb_score"] = imdb_res["imdb_score"]
            if not rec.get("imdb_desc") and imdb_res.get("imdb_desc"):
                rec["imdb_desc"] = imdb_res["imdb_desc"]

        if cancel_event and cancel_event.is_set():
            return None

        # Optional VPN-friendly API enrichment (OMDb & MDBList)
        if get_omdb_api_key() and (rec.get("imdb_score") is None or rec.get("rt_critic") is None or not rec.get("poster_url")):
            omdb_res = self._fetch_omdb_item(rec["imdb_id"], canon_title, canon_year, media_type, cancel_event=cancel_event)
            if omdb_res:
                if omdb_res.get("imdb_id") and not rec["imdb_id"]:
                    rec["imdb_id"] = omdb_res["imdb_id"]
                if rec.get("imdb_score") is None and omdb_res.get("imdb_score") is not None:
                    rec["imdb_score"] = omdb_res["imdb_score"]
                if rec.get("rt_critic") is None and omdb_res.get("rt_critic") is not None:
                    rec["rt_critic"] = omdb_res["rt_critic"]
                if not rec.get("imdb_desc") and omdb_res.get("plot"):
                    rec["imdb_desc"] = omdb_res["plot"]
                if not rec.get("poster_url") and omdb_res.get("poster"):
                    rec["poster_url"] = omdb_res["poster"]
                if not rec.get("genre_ids") and omdb_res.get("genres"):
                    rec["genres"] = list(omdb_res["genres"])
                    rec["genre_ids"] = _genre_names_to_ids(omdb_res["genres"], media_type)

        if cancel_event and cancel_event.is_set():
            return None

        if get_mdblist_api_key() and (rec.get("imdb_id") or rec.get("tmdb_id")):
            mdb_res = self._fetch_mdblist_item(rec.get("imdb_id", ""), rec.get("tmdb_id", ""), media_type, cancel_event=cancel_event)
            if mdb_res:
                if rec.get("imdb_score") is None and mdb_res.get("imdb_score") is not None:
                    rec["imdb_score"] = mdb_res["imdb_score"]
                if rec.get("tmdb_score") is None and mdb_res.get("tmdb_score") is not None:
                    rec["tmdb_score"] = mdb_res["tmdb_score"]
                if rec.get("rt_critic") is None and mdb_res.get("rt_critic") is not None:
                    rec["rt_critic"] = mdb_res["rt_critic"]
                if rec.get("rt_audience") is None and mdb_res.get("rt_audience") is not None:
                    rec["rt_audience"] = mdb_res["rt_audience"]
                if not rec.get("poster_url") and mdb_res.get("poster"):
                    rec["poster_url"] = mdb_res["poster"]
                if not rec.get("backdrop_url") and mdb_res.get("backdrop"):
                    rec["backdrop_url"] = mdb_res["backdrop"]

        if cancel_event and cancel_event.is_set():
            return None

        fetch_rt = bool(include_scrapers and get_setting("ratings_fetch_rt", True))
        fetch_fa = bool(include_scrapers and get_setting("ratings_fetch_fa", True))

        if fetch_rt and not self._rt_ctrl.blocked and not GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com"):
            if rec.get("rt_critic") is None or rec.get("rt_audience") is None:
                rt_query = orig_title if re.match(r"^[\x00-\x7F]+$", orig_title or "") else canon_title
                rt_res = self._fetch_rotten_tomatoes(rt_query, canon_title, canon_year, media_type, cancel_event=cancel_event)
                if rt_res:
                    if rec.get("rt_critic") is None:
                        rec["rt_critic"] = rt_res.get("rt_critic")
                    if rec.get("rt_audience") is None:
                        rec["rt_audience"] = rt_res.get("rt_audience")
                    if not rec.get("rt_desc"):
                        rec["rt_desc"] = rt_res.get("rt_desc", "")
                    rec["rt_url"] = rt_res.get("rt_url", "")

        if cancel_event and cancel_event.is_set():
            return None

        if fetch_fa and not self._fa_ctrl.blocked and not GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com"):
            raw_fa_lang = get_current_xstreamity_language_code()
            fa_lang = "es" if raw_fa_lang == "es" else "en"
            fa_query = canon_title if fa_lang == "es" else (orig_title or canon_title)
            fa_res = self._fetch_filmaffinity(fa_query, orig_title, canon_year, media_type, fa_lang=fa_lang, cancel_event=cancel_event)
            if fa_res:
                rec["fa_score"] = fa_res.get("fa_score")
                rec["fa_desc"] = fa_res.get("fa_desc", "")
                rec["fa_url"] = fa_res.get("fa_url", "")

        self._save_record(rec, uid)
        return rec

    def _get_by_cache_key(self, cache_key):
        with self._db_lock:
            rec = self._records.get(cache_key)
            return dict(rec) if rec else None

    def _link_uid(self, uid, cache_key):
        if not uid or not cache_key:
            return
        should_flush = False
        with self._db_lock:
            self._links[str(uid)] = str(cache_key)
            self._dirty_count += 1
            if self._dirty_count >= 50 or (time.monotonic() - self._last_flush_ts) >= 15.0:
                should_flush = True
        if should_flush:
            self.flush_cache(force=True)

    def _save_record(self, rec, uid):
        should_flush = False
        with self._db_lock:
            self._records[rec["cache_key"]] = dict(rec)
            if uid:
                self._links[str(uid)] = rec["cache_key"]
            self._dirty_count += 1
            if self._dirty_count >= 50 or (time.monotonic() - self._last_flush_ts) >= 15.0:
                should_flush = True
        if should_flush:
            self.flush_cache(force=True)

    def _tmdb_get_json(self, url, hdr, timeout=(2.0, 5.5), cancel_event=None):
        host = "api.themoviedb.org"
        if GLOBAL_HOST_BREAKER.is_blocked(host):
            return None
        sess = self._get_http_session()
        for attempt in range(2):
            if cancel_event and cancel_event.is_set():
                return None
            if GLOBAL_HOST_BREAKER.is_blocked(host):
                return None
            with self._tmdb_429_lock:
                cd = self._tmdb_cooldown_until - time.monotonic()
            if cd > 0.0:
                wait_cd = min(3.5, cd)
                if cancel_event:
                    if cancel_event.wait(wait_cd):
                        return None
                else:
                    time.sleep(wait_cd)
            try:
                r = sess.get(url, headers=hdr, timeout=timeout, verify=False)
                code = r.status_code
                if code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(host)
                    data = r.json()
                    r.close()
                    return data
                if code == 429:
                    ra = r.headers.get("Retry-After", "")
                    r.close()
                    try:
                        wait_s = min(4.0, max(0.8, float(ra)))
                    except Exception:
                        wait_s = 1.0 + (0.8 * attempt)
                    with self._tmdb_429_lock:
                        self._tmdb_cooldown_until = max(self._tmdb_cooldown_until, time.monotonic() + wait_s)
                    continue
                r.close()
                return None
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
                return None
            except Exception:
                return None
        return None

    def _fetch_tmdb(self, clean_title, year, hint_tmdb, media_type, cancel_event=None):
        if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return {}

        ep = "tv" if media_type == "tv" else "movie"
        lang_param = get_current_xstreamity_language_param()
        hdr = self._headers(get_current_xstreamity_language_code())

        resolved_id = ""
        is_imdb_hint = False

        if hint_tmdb and hint_tmdb != "0":
            if hint_tmdb.startswith("tt"):
                is_imdb_hint = True
            elif hint_tmdb.isdigit():
                resolved_id = hint_tmdb

        if is_imdb_hint and not resolved_id:
            u = "https://api.themoviedb.org/3/find/{}?api_key={}&external_source=imdb_id".format(
                quote(hint_tmdb, safe=""), self._tmdb_key
            )
            data = self._tmdb_get_json(u, hdr, cancel_event=cancel_event)
            if data:
                res_list = data.get("tv_results" if ep == "tv" else "movie_results") or []
                if res_list:
                    resolved_id = str(res_list[0].get("id", ""))

        if not resolved_id and clean_title and not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            for try_year in ([year, ""] if year else [""]):
                if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                    return {}
                yr_q = ""
                if try_year:
                    yr_key = "first_air_date_year" if ep == "tv" else "primary_release_year"
                    yr_q = "&{}={}".format(yr_key, quote(str(try_year), safe=""))
                u = "https://api.themoviedb.org/3/search/{}?api_key={}&query={}{}&language={}".format(
                    ep, self._tmdb_key, quote(clean_title, safe=""), yr_q, quote(lang_param, safe="")
                )
                sdata = self._tmdb_get_json(u, hdr, cancel_event=cancel_event)
                if sdata:
                    results = sdata.get("results") or []
                    if results:
                        best = self._pick_tmdb_candidate(results, clean_title, year, ep)
                        if best:
                            resolved_id = str(best.get("id", ""))
                            break

        if not resolved_id or GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return {}

        u = "https://api.themoviedb.org/3/{}/{}?api_key={}&append_to_response=external_ids&language={}".format(
            ep, resolved_id, self._tmdb_key, quote(lang_param, safe="")
        )
        d = self._tmdb_get_json(u, hdr, cancel_event=cancel_event)
        if not d:
            return {}

        title = str(d.get("name" if ep == "tv" else "title") or "").strip()
        orig_title = str(d.get("original_name" if ep == "tv" else "original_title") or title).strip()
        rel = str(d.get("first_air_date" if ep == "tv" else "release_date") or "").strip()
        rel_year = rel[:4] if len(rel) >= 4 and rel[:4].isdigit() else year
        tmdb_score = _parse_rating_10(d.get("vote_average"))
        overview = str(d.get("overview") or "").strip()
        imdb_id = str((d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id") or "").strip()
        poster_path = d.get("poster_path") or ""
        backdrop_path = d.get("backdrop_path") or ""
        poster_url = "https://image.tmdb.org/t/p/w400{}".format(poster_path) if poster_path else ""
        backdrop_url = "https://image.tmdb.org/t/p/w780{}".format(backdrop_path) if backdrop_path else ""

        raw_genres = d.get("genres") or []
        genre_ids = [int(g["id"]) for g in raw_genres if isinstance(g, dict) and g.get("id") is not None]
        genres = [str(g["name"]).strip() for g in raw_genres if isinstance(g, dict) and g.get("name")]

        if not overview and not lang_param.startswith("en") and not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            u2 = "https://api.themoviedb.org/3/{}/{}?api_key={}&language=en-US".format(
                ep, resolved_id, self._tmdb_key
            )
            d2 = self._tmdb_get_json(u2, hdr, timeout=(2.0, 5.0), cancel_event=cancel_event)
            if d2:
                overview = str(d2.get("overview") or "").strip()

        return {
            "tmdb_id": resolved_id,
            "imdb_id": imdb_id,
            "title": title,
            "orig_title": orig_title,
            "year": rel_year,
            "genre_ids": genre_ids,
            "genres": genres,
            "poster_url": poster_url,
            "backdrop_url": backdrop_url,
            "tmdb_score": tmdb_score,
            "tmdb_desc": overview,
        }

    def _pick_tmdb_candidate(self, results, title, year, ep):
        best_item = results[0]
        best_score = -999.0
        for item in results[:8]:
            t1 = item.get("name" if ep == "tv" else "title") or ""
            t2 = item.get("original_name" if ep == "tv" else "original_title") or ""
            rel = str(item.get("first_air_date" if ep == "tv" else "release_date") or "")
            cy = rel[:4] if len(rel) >= 4 else ""
            sim = max(_title_similarity(title, t1), _title_similarity(title, t2))
            sc = sim + _year_distance_score(year, cy)
            if sc > best_score:
                best_score = sc
                best_item = item
        return best_item

    def _fetch_imdb_cinemeta(self, imdb_id, clean_title, year, media_type, cancel_event=None):
        cm_host = "v3-cinemeta.strem.io"
        if GLOBAL_HOST_BREAKER.is_blocked(cm_host):
            return None

        ep = "series" if media_type == "tv" else "movie"
        hdr = self._headers("en")
        sess = self._get_http_session()

        # 1. Primary VPN-friendly title search directly via Cinemeta catalog
        if not imdb_id and clean_title and not (cancel_event and cancel_event.is_set()):
            try:
                cu = "https://v3-cinemeta.strem.io/catalog/{}/top/search={}.json".format(
                    ep, quote(clean_title, safe="")
                )
                rc = sess.get(cu, headers=hdr, timeout=(2.5, 5.0), verify=False)
                if rc.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(cm_host)
                    metas = (rc.json() or {}).get("metas") or []
                    best_id = ""
                    best_sc = 0.0
                    for row in metas[:10]:
                        rid = str(row.get("imdb_id") or row.get("id") or "").strip()
                        if not rid.startswith("tt"):
                            continue
                        cname = str(row.get("name") or "")
                        cy = str(row.get("releaseInfo") or row.get("year") or "")[:4]
                        sim = _title_similarity(clean_title, cname)
                        sc = sim + _year_distance_score(year, cy)
                        if sim >= 0.65 and sc > best_sc:
                            best_sc = sc
                            best_id = rid
                    imdb_id = best_id
                rc.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(cm_host, immediate=True)
                return None
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed(cm_host, immediate=False)
                return None
            except Exception:
                pass

        # 2. Secondary fallback via IMDb suggestions (skipped in 0ms if HostBreaker tripped)
        if not imdb_id and clean_title and not GLOBAL_HOST_BREAKER.is_blocked("v3.sg.media-imdb.com") and not (cancel_event and cancel_event.is_set()):
            try:
                q_first = re.sub(r"[^a-z0-9]", "", clean_title.lower()[:1]) or "x"
                su = "https://v3.sg.media-imdb.com/suggestion/{}/{}.json".format(q_first, quote(clean_title, safe=""))
                rs = sess.get(su, headers=hdr, timeout=(1.8, 4.0), verify=False)
                if rs.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok("v3.sg.media-imdb.com")
                    rows = (rs.json() or {}).get("d") or []
                    best_id = ""
                    best_sc = 0.0
                    for row in rows[:8]:
                        rid = str(row.get("id") or "")
                        if not rid.startswith("tt"):
                            continue
                        qid = str(row.get("qid") or "").lower()
                        if media_type == "tv" and "series" not in qid and "tv" not in qid:
                            continue
                        if media_type == "movie" and "series" in qid:
                            continue
                        sim = _title_similarity(clean_title, row.get("l", ""))
                        sc = sim + _year_distance_score(year, row.get("y", ""))
                        if sc > best_sc and sim >= 0.60:
                            best_sc = sc
                            best_id = rid
                    imdb_id = best_id
                rs.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed("v3.sg.media-imdb.com", immediate=True)
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed("v3.sg.media-imdb.com", immediate=False)
            except Exception:
                pass

        if not imdb_id or not imdb_id.startswith("tt"):
            return None

        u = "https://v3-cinemeta.strem.io/meta/{}/{}.json".format(ep, quote(imdb_id, safe=""))
        for attempt in range(2):
            if cancel_event and cancel_event.is_set():
                return None
            if GLOBAL_HOST_BREAKER.is_blocked(cm_host):
                return None
            try:
                r = sess.get(u, headers=hdr, timeout=(2.5, 5.5), verify=False)
                if r.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(cm_host)
                    meta = (r.json() or {}).get("meta") or {}
                    r.close()
                    genres_list = [str(g).strip() for g in (meta.get("genres") or []) if g]
                    rel_y = str(meta.get("releaseInfo") or meta.get("year") or "")[:4]
                    if not rel_y.isdigit():
                        rel_y = year
                    return {
                        "imdb_id": imdb_id,
                        "title": str(meta.get("name") or "").strip(),
                        "year": rel_y,
                        "imdb_score": _parse_rating_10(meta.get("imdbRating")),
                        "imdb_desc": str(meta.get("description") or "").strip(),
                        "poster_url": str(meta.get("poster") or "").strip(),
                        "backdrop_url": str(meta.get("background") or "").strip(),
                        "genres": genres_list,
                        "genre_ids": _genre_names_to_ids(genres_list, media_type),
                    }
                code = r.status_code
                r.close()
                if code in (429, 503) and attempt == 0:
                    if cancel_event:
                        cancel_event.wait(0.8)
                    else:
                        time.sleep(0.8)
                    continue
                return None
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(cm_host, immediate=True)
                return None
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed(cm_host, immediate=False)
                return None
            except Exception:
                if attempt == 0:
                    continue
                return None
        return None

    def _fetch_omdb_item(self, imdb_id, title, year, media_type, cancel_event=None):
        api_key = get_omdb_api_key()
        host = "www.omdbapi.com"
        if not api_key or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        params = {"apikey": api_key, "plot": "short"}
        if imdb_id and str(imdb_id).startswith("tt"):
            params["i"] = str(imdb_id).strip()
        elif title:
            params["t"] = str(title).strip()
            if year and str(year).strip()[:4].isdigit():
                params["y"] = str(year).strip()[:4]
            params["type"] = "series" if media_type == "tv" else "movie"
        else:
            return None

        sess = self._get_http_session()
        try:
            r = sess.get("https://www.omdbapi.com/", params=params, headers=self._headers("en"), timeout=(2.2, 4.5), verify=False)
            code = r.status_code
            if code in (401, 403, 429):
                r.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if code != 200:
                r.close()
                return None
            data = r.json() or {}
            r.close()
            GLOBAL_HOST_BREAKER.mark_ok(host)
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
            return None
        except Exception:
            return None

        if str(data.get("Response", "")).lower() != "true":
            err = str(data.get("Error") or "").lower()
            if "limit" in err or "invalid api key" in err:
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None

        if "t" in params and not imdb_id and _title_similarity(title, data.get("Title", "")) < 0.72:
            return None

        rt_critic = None
        for r_row in (data.get("Ratings") or []):
            if isinstance(r_row, dict) and "rotten tomatoes" in str(r_row.get("Source", "")).lower():
                rt_critic = _parse_percent_int(r_row.get("Value"))
                break

        poster = str(data.get("Poster") or "").strip()
        if not poster.startswith(("http://", "https://")):
            poster = ""
        plot = str(data.get("Plot") or "").strip()
        if plot == "N/A":
            plot = ""
        raw_g = str(data.get("Genre") or "").strip()
        genres = [g.strip() for g in raw_g.split(",") if g.strip()] if (raw_g and raw_g != "N/A") else []

        return {
            "imdb_id": str(data.get("imdbID") or "").strip(),
            "imdb_score": _parse_rating_10(data.get("imdbRating")),
            "rt_critic": rt_critic,
            "plot": plot,
            "poster": poster,
            "genres": genres,
        }

    def _fetch_mdblist_item(self, imdb_id, tmdb_id, media_type, cancel_event=None):
        api_key = get_mdblist_api_key()
        host = "api.mdblist.com"
        if not api_key or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        if imdb_id and str(imdb_id).startswith("tt"):
            url = "https://api.mdblist.com/imdb/{}".format(quote(str(imdb_id).strip(), safe=""))
        elif tmdb_id and str(tmdb_id).isdigit() and str(tmdb_id) != "0":
            mdb_type = "show" if media_type == "tv" else "movie"
            url = "https://api.mdblist.com/tmdb/{}/{}".format(mdb_type, quote(str(tmdb_id).strip(), safe=""))
        else:
            return None

        sess = self._get_http_session()
        try:
            r = sess.get(url, params={"apikey": api_key}, headers=self._headers("en"), timeout=(2.2, 4.5), verify=False)
            code = r.status_code
            if code in (401, 403, 429):
                r.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if code != 200:
                r.close()
                return None
            data = r.json() or {}
            r.close()
            GLOBAL_HOST_BREAKER.mark_ok(host)
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
            return None
        except Exception:
            return None

        imdb_score = None
        tmdb_score = None
        rt_critic = None
        rt_audience = None
        for row in (data.get("ratings") or []):
            if not isinstance(row, dict):
                continue
            src = str(row.get("source") or "").lower()
            val = row.get("value")
            if src == "imdb":
                imdb_score = _parse_rating_10(val)
            elif src == "tmdb":
                v = _parse_rating_10(val)
                if v is None:
                    pct = _parse_percent_int(val)
                    if pct is not None and pct > 0:
                        v = round(pct / 10.0, 1)
                tmdb_score = v
            elif src == "tomatoes":
                rt_critic = _parse_percent_int(val)
            elif src in ("popcorn", "tomatoesaudience", "tomatoes_audience"):
                rt_audience = _parse_percent_int(val)

        poster = str(data.get("poster") or "").strip()
        if not poster.startswith(("http://", "https://")):
            poster = ""
        backdrop = str(data.get("backdrop") or "").strip()
        if not backdrop.startswith(("http://", "https://")):
            backdrop = ""

        return {
            "imdb_score": imdb_score,
            "tmdb_score": tmdb_score,
            "rt_critic": rt_critic,
            "rt_audience": rt_audience,
            "poster": poster,
            "backdrop": backdrop,
        }

    def _fetch_rotten_tomatoes(self, query_title, alt_title, year, media_type, cancel_event=None):
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com"):
            return None
        for _attempt in range(2):
            if self._rt_ctrl.blocked or GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com") or (cancel_event and cancel_event.is_set()):
                return None
            res, status = self._fetch_rt_once(query_title, alt_title, year, media_type, cancel_event=cancel_event)
            if status == "ok":
                return res
            if status == "miss":
                return None
        return None

    def _fetch_rt_once(self, query_title, alt_title, year, media_type, cancel_event=None):
        host = "www.rottentomatoes.com"
        if GLOBAL_HOST_BREAKER.is_blocked(host):
            self._rt_ctrl.force_block()
            return None, "miss"
        hdr = self._headers("en")
        sess = self._get_http_session()
        target_prefix = "/tv/" if media_type == "tv" else "/m/"

        if not self._rt_ctrl.acquire_slot(cancel_event=cancel_event):
            return None, "miss"
        try:
            su = "https://www.rottentomatoes.com/search?search={}".format(quote(query_title, safe=""))
            rs = sess.get(su, headers=hdr, timeout=(2.2, 6.0), verify=False)
            code = rs.status_code
            search_html = rs.text if code == 200 else ""
            rs.close()
            if code in (403, 429):
                act = self._rt_ctrl.report_block()
                if act == "aborted":
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None, "blocked" if act == "retry_serial" else "miss"
            if code != 200:
                return None, "miss"
            GLOBAL_HOST_BREAKER.mark_ok(host)
            self._rt_ctrl.report_ok()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            self._rt_ctrl.force_block()
            return None, "miss"
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
            return None, "miss"
        except Exception:
            return None, "miss"
        finally:
            self._rt_ctrl.release_slot()

        rows = re.findall(r"<search-page-media-row([^>]*)>(.*?)</search-page-media-row>", search_html, re.S)
        best_url = ""
        best_score = -999.0

        for attrs, body in rows[:15]:
            m_href = re.search(r'href="(https://www\.rottentomatoes\.com/(?:m|tv)/[^"]+)"', attrs + " " + body)
            if not m_href:
                continue
            href = m_href.group(1)
            if target_prefix not in href:
                continue

            m_title = re.search(r'slot="title"[^>]*>(.*?)</a>', body, re.S)
            cand_title = _strip_html(m_title.group(1)) if m_title else ""

            m_ry = re.search(r'release-year="(\d{4})"', attrs)
            m_sy = re.search(r'start-year="(\d{4})"', attrs)
            cand_year = (m_ry.group(1) if m_ry else (m_sy.group(1) if m_sy else ""))

            sim = max(_title_similarity(query_title, cand_title), _title_similarity(alt_title, cand_title))
            sc = sim + _year_distance_score(year, cand_year)
            if sim >= 0.58 and sc > best_score:
                best_score = sc
                best_url = href

        if not best_url:
            return None, "miss"

        if not self._rt_ctrl.acquire_slot(cancel_event=cancel_event):
            return None, "miss"
        try:
            rf = sess.get(best_url, headers=hdr, timeout=(2.2, 6.0), verify=False)
            code = rf.status_code
            fhtml = rf.text if code == 200 else ""
            rf.close()
            if code in (403, 429):
                act = self._rt_ctrl.report_block()
                if act == "aborted":
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None, "blocked" if act == "retry_serial" else "miss"
            if code != 200:
                return None, "miss"
            self._rt_ctrl.report_ok()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            self._rt_ctrl.force_block()
            return None, "miss"
        except Exception:
            return None, "miss"
        finally:
            self._rt_ctrl.release_slot()

        rt_critic = None
        rt_audience = None

        mc = re.search(r'criticsScore[^>]*>\s*(\d{1,3})\s*%', fhtml)
        if mc:
            rt_critic = _parse_percent_int(mc.group(1))

        ma = re.search(r'audienceScore[^>]*>\s*(\d{1,3})\s*%', fhtml)
        if ma:
            rt_audience = _parse_percent_int(ma.group(1))

        rt_desc = ""
        ms = re.search(r'data-qa=["\']synopsis-value["\'][^>]*>(.*?)</', fhtml, re.S)
        if ms:
            rt_desc = _strip_html(ms.group(1))

        return {
            "rt_critic": rt_critic,
            "rt_audience": rt_audience,
            "rt_desc": rt_desc,
            "rt_url": best_url,
        }, "ok"

    def _fetch_filmaffinity(self, query_title, alt_title, year, media_type, fa_lang="es", cancel_event=None):
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com"):
            return None
        for _attempt in range(2):
            if self._fa_ctrl.blocked or GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com") or (cancel_event and cancel_event.is_set()):
                return None
            res, status = self._fetch_fa_once(query_title, alt_title, year, media_type, fa_lang=fa_lang, cancel_event=cancel_event)
            if status == "ok":
                return res
            if status == "miss":
                return None
        return None

    def _fetch_fa_once(self, query_title, alt_title, year, media_type, fa_lang="es", cancel_event=None):
        host = "www.filmaffinity.com"
        if GLOBAL_HOST_BREAKER.is_blocked(host):
            self._fa_ctrl.force_block()
            return None, "miss"
        fa_lang = "es" if str(fa_lang).lower() == "es" else "en"
        hdr = self._headers(fa_lang)
        sess = self._get_http_session()
        base_dom = "https://www.filmaffinity.com/{}".format(fa_lang)

        if not self._fa_ctrl.acquire_slot(cancel_event=cancel_event):
            return None, "miss"
        try:
            su = "{}/search.php?stext={}".format(base_dom, quote_plus(query_title))
            rs = sess.get(su, headers=hdr, timeout=(2.5, 6.0), verify=False)
            code = rs.status_code
            final_url = rs.url
            search_html = rs.text if code == 200 else ""
            rs.close()
            if code in (403, 429):
                act = self._fa_ctrl.report_block()
                if act == "aborted":
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None, "blocked" if act == "retry_serial" else "miss"
            if code != 200:
                return None, "miss"
            GLOBAL_HOST_BREAKER.mark_ok(host)
            self._fa_ctrl.report_ok()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            self._fa_ctrl.force_block()
            return None, "miss"
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
            return None, "miss"
        except Exception:
            return None, "miss"
        finally:
            self._fa_ctrl.release_slot()

        film_html = ""
        film_url = ""

        if re.search(r"/film\d+\.html", final_url):
            film_url = final_url
            film_html = search_html
        else:
            parts = re.split(r'data-movie-id="\d+"', search_html)
            best_sc = -999.0
            for block in parts[1:16]:
                mh = re.search(r'href="(https://www\.filmaffinity\.com/' + fa_lang + r'/film\d+\.html)"[^>]*>(.*?)</a>', block, re.S)
                if not mh:
                    continue
                cand_url = mh.group(1)
                cand_title_raw = _strip_html(mh.group(2))
                is_tv_card = "(serie de tv)" in cand_title_raw.lower() or "(tv series)" in cand_title_raw.lower() or "(miniserie" in cand_title_raw.lower()
                cand_title = re.sub(r"\((?:serie de tv|tv series|miniserie.*?)\)", "", cand_title_raw, flags=re.I).strip()

                my = re.search(r'class="mc-year[^"]*"[^>]*>(\d{4})<', block)
                cand_year = my.group(1) if my else ""

                sim = max(_title_similarity(query_title, cand_title), _title_similarity(alt_title, cand_title))
                type_bonus = (0.25 if is_tv_card else -0.20) if media_type == "tv" else (-0.35 if is_tv_card else 0.10)

                sc = sim + _year_distance_score(year, cand_year) + type_bonus
                if sim >= 0.55 and sc > best_sc:
                    best_sc = sc
                    film_url = cand_url

        if not film_url:
            return None, "miss"

        if not film_html:
            if not self._fa_ctrl.acquire_slot(cancel_event=cancel_event):
                return None, "miss"
            try:
                rf = sess.get(film_url, headers=hdr, timeout=(2.5, 6.0), verify=False)
                code = rf.status_code
                film_html = rf.text if code == 200 else ""
                rf.close()
                if code in (403, 429):
                    act = self._fa_ctrl.report_block()
                    if act == "aborted":
                        GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                    return None, "blocked" if act == "retry_serial" else "miss"
                if code != 200:
                    return None, "miss"
                self._fa_ctrl.report_ok()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                self._fa_ctrl.force_block()
                return None, "miss"
            except Exception:
                return None, "miss"
            finally:
                self._fa_ctrl.release_slot()

        fa_score = None
        mr = re.search(r'id="movie-rat-avg"[^>]*>\s*([0-9]+[.,][0-9]+)', film_html)
        if not mr:
            mr = re.search(r'movie-rat-avg[^>]*>\s*([0-9]+[.,][0-9]+)', film_html)
        if mr:
            fa_score = _parse_rating_10(mr.group(1))

        fa_desc = ""
        md = re.search(r'itemprop="description"[^>]*>(.*?)</dd>', film_html, re.S)
        if not md:
            md = re.search(r'itemprop="description"[^>]*>(.*?)<', film_html, re.S)
        if md:
            fa_desc = _strip_html(md.group(1))
            fa_desc = re.sub(r"\s*\(FILMAFFINITY\)\s*$", "", fa_desc, flags=re.I).strip()

        return {
            "fa_score": fa_score,
            "fa_desc": fa_desc,
            "fa_url": film_url,
        }, "ok"


def restore_active_ratings_screen(session, on_closed=None):
    mgr = RatingsManager.get_instance()
    job = mgr.active_job
    if job is None or not job.is_active():
        return False
    from ..screens.ratings_downloader import RatingsDownloaderScreen
    if on_closed:
        session.openWithCallback(
            on_closed,
            RatingsDownloaderScreen,
            job.items,
            media_type=job.media_type,
            category_name=job.category_name,
            require_genres=job.require_genres,
            include_scrapers=job.include_scrapers,
        )
    else:
        session.open(
            RatingsDownloaderScreen,
            job.items,
            media_type=job.media_type,
            category_name=job.category_name,
            require_genres=job.require_genres,
            include_scrapers=job.include_scrapers,
        )
    return True


def _open_cache_mgmt_dialog(session, mgr):
    from ..screens.cache_manager_screen import CacheManagerScreen
    session.open(CacheManagerScreen)


def _prompt_after_crawl(session, playlist, media_type, scope_name, items):
    from Screens.ChoiceBox import ChoiceBox
    from Screens.MessageBox import MessageBox
    from ..screens.ratings_compare import RatingsCompareScreen
    from ..screens.ratings_downloader import RatingsDownloaderScreen

    mgr = RatingsManager.get_instance()
    missing = mgr.get_missing_genre_items(items)
    cached_count = len(items) - len(missing)
    missing_count = len(missing)

    if missing_count == 0:
        choices = [
            ("Open Ratings Comparison Table ({} titles)".format(len(items)), "compare"),
            ("Force re-fetch ALL (Full 4 Sources)", "force_full"),
            ("Force re-fetch ALL (Fast 20x: TMDB + IMDb + Genres)", "force_fast"),
            ("Cancel", "cancel"),
        ]

        def _on_full_choice(ans):
            if not ans or ans[1] == "cancel":
                return
            if ans[1] == "compare":
                session.open(RatingsCompareScreen, items, media_type=media_type, category_name=scope_name)
            elif ans[1] == "force_full":
                session.open(RatingsDownloaderScreen, items, media_type=media_type, category_name=scope_name, force_refetch=True, require_genres=True, include_scrapers=True)
            elif ans[1] == "force_fast":
                session.open(RatingsDownloaderScreen, items, media_type=media_type, category_name=scope_name, force_refetch=True, require_genres=True, include_scrapers=False)

        session.openWithCallback(
            _on_full_choice,
            ChoiceBox,
            title="All {} titles in '{}' are already cached!".format(len(items), scope_name[:36]),
            list=choices,
        )
        return

    title_str = "{} ({} total | {} cached | {} missing)".format(
        scope_name[:28], len(items), cached_count, missing_count
    )
    choices = [
        ("FAST (20x Parallel): TMDB + Genres + IMDb [Background]", "fast_bg"),
        ("FAST (20x Parallel): TMDB + Genres + IMDb [Maximized]", "fast_fg"),
        ("FULL (Adaptive 4 Sources + RT/FA): [Background]", "full_bg"),
        ("FULL (Adaptive 4 Sources + RT/FA): [Maximized]", "full_fg"),
        ("Force re-fetch ALL {} (Full 4 Sources)".format(len(items)), "fg_all"),
        ("Cancel", "cancel"),
    ]

    def _on_start_choice(ans):
        if not ans or ans[1] == "cancel":
            return
        act = ans[1]
        if act in ("fast_bg", "full_bg"):
            inc_scr = (act == "full_bg")
            mgr.start_batch_job(
                items, media_type, category_name=scope_name, force_refetch=False, require_genres=True, include_scrapers=inc_scr
            )
            mgr.start_background_hud(session)
            mode_txt = "FULL (Adaptive 4 Sources)" if inc_scr else "FAST (20x Parallel TMDB+IMDb+Genres)"
            session.open(
                MessageBox,
                "Background download started ({}) for {} titles in '{}'.\n\n"
                "Press key [2] anytime to restore progress view.".format(mode_txt, missing_count, scope_name),
                MessageBox.TYPE_INFO,
                timeout=5,
            )
        elif act == "fast_fg":
            session.open(RatingsDownloaderScreen, items, media_type=media_type, category_name=scope_name, force_refetch=False, require_genres=True, include_scrapers=False)
        elif act == "full_fg":
            session.open(RatingsDownloaderScreen, items, media_type=media_type, category_name=scope_name, force_refetch=False, require_genres=True, include_scrapers=True)
        elif act == "fg_all":
            session.open(RatingsDownloaderScreen, items, media_type=media_type, category_name=scope_name, force_refetch=True, require_genres=True, include_scrapers=True)

    session.openWithCallback(_on_start_choice, ChoiceBox, title=title_str, list=choices)


def open_recursive_ratings_dialog(session, playlist, media_type, category_name, category_id, all_categories=None, on_done=None):
    from Screens.ChoiceBox import ChoiceBox
    from Screens.MessageBox import MessageBox
    from ..screens.ratings_downloader import (
        RatingsCategorySelectScreen,
        RatingsCrawlerScreen,
    )

    mgr = RatingsManager.get_instance()
    if mgr.active_job and mgr.active_job.is_active():
        restore_active_ratings_screen(session)
        return

    type_lbl = "Movies" if media_type == "movie" else "Series"
    stats = mgr.get_cache_stats()

    visible_cats = []
    for c in (all_categories or []):
        try:
            if len(c) >= 4 and not c[3]:
                visible_cats.append((str(c[2]), str(c[1])))
        except Exception:
            pass

    choices = [
        ("Download ratings & genres for folder: '{}'".format(category_name[:36]), "folder"),
    ]
    if visible_cats:
        choices.append(("Select multiple folders ({} categories)...".format(len(visible_cats)), "multi"))
    choices.extend([
        ("Download ratings & genres for ALL visible folders", "all"),
        ("Cache & Artwork Manager ({} cached - {})".format(stats["records_count"], stats["size_fmt"]), "cache_mgmt"),
        ("Cancel", "cancel"),
    ])

    def _on_crawl_done(res=None):
        if not res:
            return
        if res.get("error"):
            session.open(MessageBox, "Error scanning categories:\n{}".format(res["error"]), MessageBox.TYPE_ERROR, timeout=5)
            return
        items = res.get("items") or []
        if not items:
            session.open(MessageBox, "No visible titles found in '{}'.".format(res.get("scope_name", "")), MessageBox.TYPE_INFO, timeout=4)
            return
        _prompt_after_crawl(session, playlist, media_type, res.get("scope_name", type_lbl), items)

    def _start_crawl(cat_ids, scope_name):
        session.openWithCallback(
            _on_crawl_done,
            RatingsCrawlerScreen,
            playlist,
            media_type,
            scope_name,
            cat_ids,
        )

    def _on_multi_chosen(selected=None):
        if not selected:
            return
        cat_ids = [cid for cid, _cname in selected]
        if len(selected) == 1:
            scope = selected[0][1]
        else:
            scope = "{} Selected {} Folders".format(len(selected), type_lbl)
        _start_crawl(cat_ids, scope)

    def _on_scope_choice(ans):
        if not ans or ans[1] == "cancel":
            return
        act = ans[1]
        if act == "cache_mgmt":
            _open_cache_mgmt_dialog(session, mgr)
        elif act == "multi":
            session.openWithCallback(_on_multi_chosen, RatingsCategorySelectScreen, visible_cats, media_type=media_type)
        elif act == "all" or str(category_id) == "0":
            _start_crawl(["0"], "All Visible {}".format(type_lbl))
        else:
            _start_crawl([str(category_id)], category_name)

    session.openWithCallback(
        _on_scope_choice,
        ChoiceBox,
        title="Download Ratings & Genres ({} Categories)".format(type_lbl),
        list=choices,
    )


def open_genre_filter_workflow(
    session,
    items,
    media_type,
    category_name,
    active_genres,
    active_mode,
    on_result,
    fallback_genres_map=None,
    require_selection=False,
):
    from Screens.ChoiceBox import ChoiceBox
    from ..screens.genre_filter import GenreFilterScreen
    from ..screens.ratings_downloader import RatingsDownloaderScreen

    mgr = RatingsManager.get_instance()

    def _open_picker():
        session.openWithCallback(
            on_result,
            GenreFilterScreen,
            items,
            media_type=media_type,
            category_name=category_name,
            active_genres=active_genres,
            match_mode=active_mode,
            fallback_genres_map=fallback_genres_map,
            require_selection=require_selection,
        )

    missing = mgr.get_missing_genre_items(items)
    if not missing:
        _open_picker()
        return

    choices = [
        ("FAST (20x Parallel): TMDB + Genres + IMDb ({} missing)".format(len(missing)), "fast_fg"),
        ("FAST (20x Parallel) in Background -> Filter now", "fast_bg"),
        ("FULL (Adaptive 4 Sources + RT/FA) -> Filter", "full_fg"),
        ("Open Genre Filter with cached data only ({}/{} ready)".format(len(items) - len(missing), len(items)), "cached"),
        ("Cancel", "cancel"),
    ]

    def _on_choice(ans):
        if not ans or ans[1] == "cancel":
            return
        act = ans[1]
        if act == "cached":
            _open_picker()
        elif act == "fast_bg":
            mgr.start_batch_job(
                items, media_type, category_name=category_name, force_refetch=False, require_genres=True, include_scrapers=False
            )
            mgr.start_background_hud(session)
            _open_picker()
        elif act == "fast_fg":
            session.openWithCallback(
                lambda *a: _open_picker(),
                RatingsDownloaderScreen,
                items,
                media_type=media_type,
                category_name=category_name,
                force_refetch=False,
                require_genres=True,
                include_scrapers=False,
            )
        elif act == "full_fg":
            session.openWithCallback(
                lambda *a: _open_picker(),
                RatingsDownloaderScreen,
                items,
                media_type=media_type,
                category_name=category_name,
                force_refetch=False,
                require_genres=True,
                include_scrapers=True,
            )

    session.openWithCallback(
        _on_choice,
        ChoiceBox,
        title="Genre Metadata Needed ({}/{} missing) - 0 IPTV conn".format(len(missing), len(items)),
        list=choices,
    )


def open_multi_folder_genre_workflow(session, playlist, media_type, all_categories, on_ready_list):
    from Screens.MessageBox import MessageBox
    from ..screens.ratings_downloader import (
        RatingsCategorySelectScreen,
        RatingsCrawlerScreen,
    )

    visible_cats = []
    cat_name_map = {}
    for c in (all_categories or []):
        try:
            if len(c) >= 4 and not c[3]:
                cid = str(c[2])
                cname = str(c[1])
                visible_cats.append((cid, cname))
                cat_name_map[cid] = cname
        except Exception:
            pass

    if not visible_cats:
        session.open(MessageBox, "No visible categories available to filter.", MessageBox.TYPE_INFO, timeout=4)
        return

    type_lbl = "VOD" if media_type == "movie" else "Series"

    def _on_folders_chosen(selected=None):
        if not selected:
            return
        cat_ids = [cid for cid, _cname in selected]
        if len(selected) == 1:
            scope_name = selected[0][1]
        elif len(selected) == len(visible_cats):
            scope_name = "All {} Folders".format(len(selected))
        else:
            scope_name = "{} {} Folders".format(len(selected), type_lbl)

        def _on_crawled(res=None):
            if not res:
                return
            if res.get("error"):
                session.open(MessageBox, "Error loading folders:\n{}".format(res["error"]), MessageBox.TYPE_ERROR, timeout=5)
                return
            items = res.get("items") or []
            raw_rows = res.get("raw_rows") or []
            if not items or not raw_rows:
                session.open(MessageBox, "No titles found in selected folders.", MessageBox.TYPE_INFO, timeout=4)
                return

            fb_map = {}
            if media_type == "tv":
                for row in raw_rows:
                    if isinstance(row, dict) and row.get("series_id") and row.get("genre"):
                        fb_map["series:" + str(row["series_id"])] = str(row["genre"])

            def _on_genres_chosen(gres=None):
                if not gres or not gres.get("applied") or not gres.get("genres"):
                    return
                on_ready_list(
                    raw_rows,
                    cat_name_map,
                    list(gres["genres"]),
                    gres.get("mode", "any"),
                    scope_name,
                )

            open_genre_filter_workflow(
                session,
                items,
                media_type,
                scope_name,
                [],
                "any",
                _on_genres_chosen,
                fallback_genres_map=fb_map,
                require_selection=True,
            )

        session.openWithCallback(
            _on_crawled,
            RatingsCrawlerScreen,
            playlist,
            media_type,
            scope_name,
            cat_ids,
            cat_name_map=cat_name_map,
            return_raw=True,
        )

    session.openWithCallback(
        _on_folders_chosen,
        RatingsCategorySelectScreen,
        visible_cats,
        media_type=media_type,
        title_text="Select {} Folders for Genre Filter".format(type_lbl),
        subtitle_text="OK: Mark folders (YELLOW: Select All), then GREEN to choose Genres",
        green_label="Next: Choose Genres",
    )
# EOF