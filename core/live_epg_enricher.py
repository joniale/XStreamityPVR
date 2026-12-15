# -*- coding: utf-8 -*-
import difflib
import html
import json
import os
import re
import socket
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, quote_plus

import requests
from requests.adapters import HTTPAdapter
import urllib3.util.connection as urllib3_cn

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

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
    get_setting,
)
from .ratings_manager import (
    _decode_tmdb_key,
    clean_iptv_title,
    get_current_xstreamity_language_code,
    get_current_xstreamity_language_param,
    normalize_compare,
)
from .tv_guide_providers import GLOBAL_HOST_BREAKER, TVGuideRepository, infer_channel_region

try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"

CACHE_VERSION = 4
LIVE_INFO_CACHE_MAX = 400
LIVE_INFO_TTL_SHOW = 2 * 86400
LIVE_INFO_TTL_PARTIAL = 900

_RE_EPG_MOVIE_PREFIX = re.compile(
    r"^(?:cine(?:\s+\w+){0,3}|pel[ií]cula|estreno|spielfilm|film|movie|kinofilm|cinema|telefilme)\s*:\s*",
    re.IGNORECASE,
)
_RE_EPG_SERIES_PREFIX = re.compile(
    r"^(?:serie|series|telenovela|sitcom|miniserie)\s*:\s*",
    re.IGNORECASE,
)
_RE_EPG_DOC_PREFIX = re.compile(
    r"^(?:documental|doku|reportaje|reportage)\s*:\s*",
    re.IGNORECASE,
)
_RE_EPG_SPORTS_PREFIX = re.compile(
    r"^(?:f[uú]tbol|fu[sß]ball|deporte|sports?|tenis|tennis|baloncesto|basketball|motor|f[oó]rmula\s*1|motogp|ciclismo)\s*:\s*",
    re.IGNORECASE,
)

_EP_PATTERNS = [
    re.compile(r"\bS(\d{1,2})\s*[.\-_x]?\s*E(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bT(\d{1,2})\s*[.\-_x]?\s*[EC](\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,2})\s*[x×]\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\b(?:temporada|season|staffel)\s*(\d{1,2})\s*[,.\-]?\s*(?:episodio|cap[ií]tulo|cap\.?|ep\.?|folge)\s*(\d{1,3})\b", re.IGNORECASE),
]
_RE_EP_ONLY = re.compile(
    r"\b(?:episodio|cap[ií]tulo|cap\.?|ep\.?|folge)\s*(\d{1,4})\b",
    re.IGNORECASE,
)
_RE_XMLTV_NS = re.compile(r"^\s*(\d+)\s*\.\s*(\d+)\s*(?:\.\s*\d*(?:/\d+)?)?\s*$")

_RE_NEWS_KEYWORDS = re.compile(
    r"\b(?:telediario|informativo[s]?|noticias|tagesschau|tagesthemen|heute\s*journal|heute\b|nachtmagazin|"
    r"al rojo vivo|la hora de la 1|espejo p[uú]blico|el programa de|las ma[ñn]anas|zdf[- ]mittagsmagazin|"
    r"ard[- ]morgenmagazin|morgenmagazin|el tiempo|wetter|sportstudio|el chiringuito|deporteplus)\b",
    re.IGNORECASE,
)
_RE_SPORTS_KEYWORDS = re.compile(
    r"\b(?:f[uú]tbol|fu[sß]ball|bundesliga|champions league|la\s*liga|liga\s+(?:ea|hypermotion|endesa)|"
    r"copa del rey|dfb[- ]pokal|grand prix|f[oó]rmula\s*1|motogp|roland garros|wimbledon|nba|acb)\b",
    re.IGNORECASE,
)


def parse_live_epg_context(epg_title, epg_desc="", epg_genre="", ep_num_hint=""):
    raw_title = str(epg_title or "").strip()
    raw_desc = str(epg_desc or "").strip()
    raw_genre = str(epg_genre or "").strip()

    kind = "unknown"
    work_title = raw_title

    if _RE_EPG_MOVIE_PREFIX.match(work_title):
        kind = "movie"
        work_title = _RE_EPG_MOVIE_PREFIX.sub("", work_title).strip()
    elif _RE_EPG_SERIES_PREFIX.match(work_title):
        kind = "episode"
        work_title = _RE_EPG_SERIES_PREFIX.sub("", work_title).strip()
    elif _RE_EPG_DOC_PREFIX.match(work_title):
        kind = "documentary"
        work_title = _RE_EPG_DOC_PREFIX.sub("", work_title).strip()
    elif _RE_EPG_SPORTS_PREFIX.match(work_title) or _RE_SPORTS_KEYWORDS.search(raw_title):
        kind = "sports"
        work_title = _RE_EPG_SPORTS_PREFIX.sub("", work_title).strip()
    elif _RE_NEWS_KEYWORDS.search(raw_title):
        kind = "news"

    if kind == "unknown" and raw_genre:
        gl = raw_genre.lower()
        if any(w in gl for w in ("movie", "film", "cine", "spielfilm")):
            kind = "movie"
        elif any(w in gl for w in ("series", "serie", "sitcom", "soap")):
            kind = "episode"
        elif any(w in gl for w in ("news", "noticias", "nachrichten", "info")):
            kind = "news"
        elif any(w in gl for w in ("sport", "fútbol", "fußball")):
            kind = "sports"
        elif any(w in gl for w in ("doc", "doku")):
            kind = "documentary"

    season = None
    episode = None
    combined_search = "{}\n{}\n{}".format(work_title, ep_num_hint or "", raw_desc[:400])
    for pat in _EP_PATTERNS:
        m = pat.search(combined_search)
        if m:
            try:
                season = int(m.group(1))
                episode = int(m.group(2))
                if kind == "unknown":
                    kind = "episode"
                break
            except Exception:
                pass

    if season is None and episode is None and ep_num_hint:
        m_ns = _RE_XMLTV_NS.match(str(ep_num_hint))
        if m_ns:
            try:
                season = int(m_ns.group(1)) + 1
                episode = int(m_ns.group(2)) + 1
                if kind == "unknown":
                    kind = "episode"
            except Exception:
                pass

    if episode is None:
        m_ep = _RE_EP_ONLY.search(combined_search)
        if m_ep:
            try:
                episode = int(m_ep.group(1))
                if kind == "unknown":
                    kind = "episode"
            except Exception:
                pass

    show_title = work_title
    for pat in _EP_PATTERNS:
        show_title = pat.sub("", show_title)
    show_title = _RE_EP_ONLY.sub("", show_title)

    episode_title = ""
    prefix_title = ""
    m_split = re.match(r"^(.{3,42}?)\s*(?::|\s-\s)\s*(.{3,80})$", show_title.strip(" -:"))
    if m_split:
        left = m_split.group(1).strip()
        right = m_split.group(2).strip()
        prefix_title = clean_iptv_title(left)
        if season is not None or episode is not None or kind == "episode":
            show_title = left
            episode_title = right

    year = ""
    for txt in (raw_title, raw_desc[:450]):
        ym = re.search(r"\b(19\d{2}|20\d{2})\b", txt)
        if ym:
            year = ym.group(1)
            break

    orig_title = ""
    om = re.search(r"(?:t[ií]tulo original|originaltitel|original title)\s*:\s*([^\n\.;]+)", raw_desc, re.IGNORECASE)
    if om:
        orig_title = om.group(1).strip()

    director = ""
    dm = re.search(r"(?:director|direcci[oó]n|dir\.?|regie)\s*:\s*([^\n\.]+)", raw_desc, re.IGNORECASE)
    if dm:
        director = dm.group(1).strip()[:120]

    cast = ""
    cm = re.search(r"(?:reparto|int[eé]rpretes|actores|darsteller|mit)\s*:\s*([^\n]+)", raw_desc, re.IGNORECASE)
    if cm:
        cast = cm.group(1).strip()[:220]

    clean_title = clean_iptv_title(show_title)
    if not clean_title:
        clean_title = show_title.strip() or raw_title

    return {
        "raw_title": raw_title,
        "clean_title": clean_title,
        "prefix_title": prefix_title if (prefix_title and prefix_title.lower() != clean_title.lower()) else "",
        "episode_title": clean_iptv_title(episode_title) if episode_title else "",
        "raw_episode_title": episode_title,
        "original_title": orig_title,
        "kind": kind,
        "season": season,
        "episode": episode,
        "year": year,
        "director": director,
        "cast": cast,
    }


def _is_alt_epg_better(orig_title, orig_desc, guide_hit):
    if not guide_hit or not guide_hit.get("title"):
        return False
    ot = str(orig_title or "").strip()
    od = str(orig_desc or "").strip()
    at = str(guide_hit.get("title") or "").strip()
    ast = str(guide_hit.get("subtitle") or "").strip()
    ad = str(guide_hit.get("desc") or "").strip()

    if not ot:
        return True

    not_n = normalize_compare(clean_iptv_title(ot))
    nat_n = normalize_compare(clean_iptv_title(at))
    same_show = (
        not_n == nat_n
        or (len(not_n) >= 4 and (not_n in nat_n or nat_n in not_n))
        or difflib.SequenceMatcher(None, not_n, nat_n).ratio() >= 0.62
    )
    if not same_show:
        return False

    orig_score = (1 if ot else 0) + len(od)
    alt_score = (
        (1 if at else 0)
        + len(ad)
        + (40 if ast and ast.lower() not in ot.lower() else 0)
        + (30 if guide_hit.get("ep_num") else 0)
        + (20 if guide_hit.get("icon") else 0)
    )
    if len(ad) >= len(od) + 15:
        return True
    if not od and (ad or ast or guide_hit.get("ep_num")):
        return True
    if alt_score > orig_score + 35:
        return True
    return False


def _strip_html(text):
    t = re.sub(r"<[^>]+>", " ", str(text or ""))
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


class LiveEPGEnricher:
    _instance = None
    _singleton_lock = threading.RLock()

    @classmethod
    def get_instance(cls):
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self._lock = threading.RLock()
        self._thread_local = threading.local()
        self._tmdb_key = _decode_tmdb_key()
        self._guide_repo = TVGuideRepository.get_instance()
        self._cache_path = self._resolve_cache_path()
        self._cache = OrderedDict()
        self._bg_lock = threading.Lock()
        self._bg_queue = []
        self._bg_worker_running = False
        self._load_cache()

    def _resolve_cache_path(self):
        return os.path.join(get_cache_root_dir(), "live_info_cache.json")

    def _sync_cache_path(self):
        cur = self._resolve_cache_path()
        if cur != self._cache_path:
            with self._lock:
                self._cache_path = cur
                self._load_cache()

    def _load_cache(self):
        with self._lock:
            if not os.path.isfile(self._cache_path):
                self._cache = OrderedDict()
                return
            try:
                now = time.time()
                with open(self._cache_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    self._cache = OrderedDict(
                        (k, v) for k, v in raw.items()
                        if isinstance(v, dict)
                        and int(v.get("_v", 1)) >= CACHE_VERSION
                        and (now - float(v.get("_cached_at", 0))) < float(v.get("_ttl", LIVE_INFO_TTL_SHOW))
                    )
            except Exception:
                self._cache = OrderedDict()

    def _save_cache(self):
        with self._lock:
            try:
                while len(self._cache) > LIVE_INFO_CACHE_MAX:
                    self._cache.popitem(last=False)
                os.makedirs(os.path.dirname(self._cache_path), exist_ok=True)
                tmp = self._cache_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._cache, f, ensure_ascii=False)
                os.replace(tmp, self._cache_path)
            except Exception as e:
                print("[XStreamityPVR][LiveEnricher] Cache save error:", e)

    def get_cache_stats(self):
        self._sync_cache_path()
        with self._lock:
            cnt = len(self._cache)
            sz = os.path.getsize(self._cache_path) if os.path.isfile(self._cache_path) else 0
        return {"count": cnt, "size_bytes": sz, "size_fmt": format_bytes(sz), "path": self._cache_path}

    def clear_cache(self):
        with self._bg_lock:
            self._bg_queue.clear()
        with self._lock:
            self._cache.clear()
            for root in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
                for fn in ("live_info_cache.json", "live_info_cache.json.tmp"):
                    p = os.path.join(root, fn)
                    if os.path.isfile(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass

    def enqueue_background_precache(self, context):
        """
        Silently pre-fetch and cache Extra EPG metadata in the background when a user
        visits a channel (0 IPTV video connections, bounded LIFO queue, no UI impact).
        """
        if not bool(get_setting("live_info_bg_precache", True)):
            return
        if not context or not context.get("channel_name"):
            return
        ctx = dict(context)
        ctx.pop("xtream_short_epg_fn", None)
        ch_key = "{}|{}".format(ctx.get("channel_name", ""), ctx.get("epg_title", ""))
        with self._bg_lock:
            self._bg_queue = [
                c for c in self._bg_queue
                if "{}|{}".format(c.get("channel_name", ""), c.get("epg_title", "")) != ch_key
            ]
            self._bg_queue.append(ctx)
            if len(self._bg_queue) > 8:
                self._bg_queue = self._bg_queue[-8:]
            if not self._bg_worker_running:
                self._bg_worker_running = True
                threading.Thread(target=self._bg_precache_loop, daemon=True).start()

    def _bg_precache_loop(self):
        try:
            while True:
                with self._bg_lock:
                    if not self._bg_queue:
                        self._bg_worker_running = False
                        return
                    ctx = self._bg_queue.pop()
                try:
                    res, complete = self.enrich_fast(ctx, force_refresh=False)
                    if res and not complete and res.get("kind") in ("movie", "series", "episode", "epg_only"):
                        self.enrich_slow_extras(res)
                except Exception as e:
                    print("[XStreamityPVR][LiveEnricher] bg precache note:", e)
                time.sleep(0.25)
        finally:
            with self._bg_lock:
                self._bg_worker_running = False

    def _get_session(self):
        sess = getattr(self._thread_local, "http_session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=6, pool_maxsize=6)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def _tmdb_get(self, url, cancel_event=None):
        host = "api.themoviedb.org"
        if GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self._get_session()
        try:
            r = sess.get(url, headers={"User-Agent": _UA}, timeout=(2.2, 4.5), verify=False)
            if r.status_code == 200:
                GLOBAL_HOST_BREAKER.mark_ok(host)
                d = r.json()
                r.close()
                return d
            r.close()
        except requests.exceptions.SSLError:
            if url.startswith("https://"):
                try:
                    r2 = sess.get("http://" + url[8:], headers={"User-Agent": _UA}, timeout=(2.2, 4.5))
                    if r2.status_code == 200:
                        GLOBAL_HOST_BREAKER.mark_ok(host)
                        d = r2.json()
                        r2.close()
                        return d
                    r2.close()
                except Exception:
                    pass
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
        except Exception:
            pass
        return None

    def _fetch_imdb_suggestion_poster(self, title, media_type, year="", cancel_event=None):
        host = "v3.sg.media-imdb.com"
        if not title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return ""
        sess = self._get_session()
        try:
            q_first = re.sub(r"[^a-z0-9]", "", title.lower()[:1]) or "x"
            su = "https://v3.sg.media-imdb.com/suggestion/{}/{}.json".format(q_first, quote(title))
            r = sess.get(su, headers={"User-Agent": _UA}, timeout=(2.2, 4.0), verify=False)
            if r.status_code != 200:
                r.close()
                return ""
            GLOBAL_HOST_BREAKER.mark_ok(host)
            rows = (r.json() or {}).get("d") or []
            r.close()
            best_img = ""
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
                img_u = ((row.get("i") or {}).get("imageUrl") or "").strip()
                if not img_u:
                    continue
                sim = difflib.SequenceMatcher(None, normalize_compare(title), normalize_compare(row.get("l", ""))).ratio()
                yb = 0.2 if (year and str(row.get("y", "")) == str(year)[:4]) else 0.0
                if sim >= 0.62 and (sim + yb) > best_sc:
                    best_sc = sim + yb
                    best_img = img_u
            return best_img
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return ""
        except Exception:
            return ""

    def _cinemeta_search(self, media_type, title, year="", cancel_event=None):
        host = "v3-cinemeta.strem.io"
        if not title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        ep = "series" if media_type == "tv" else "movie"
        sess = self._get_session()
        try:
            su = "https://v3-cinemeta.strem.io/catalog/{}/top/search={}.json".format(ep, quote(title))
            r = sess.get(su, headers={"User-Agent": _UA}, timeout=(3.5, 5.5), verify=False)
            if r.status_code != 200:
                r.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            metas = (r.json() or {}).get("metas") or []
            r.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host)
            return None
        except Exception:
            return None

        best = None
        best_score = 0.0
        for m in metas[:10]:
            m_name = str(m.get("name", "")).strip()
            sim = difflib.SequenceMatcher(None, normalize_compare(title), normalize_compare(m_name)).ratio()
            rel = str(m.get("releaseInfo", "") or "")
            my = rel[:4] if len(rel) >= 4 and rel[:4].isdigit() else ""
            ybonus = 0.25 if (year and my and abs(int(year) - int(my)) <= 1) else (-0.25 if (year and my and abs(int(year) - int(my)) > 3) else 0.0)
            sc = sim + ybonus
            if sim >= 0.65 and sc > best_score:
                best_score = sc
                best = m

        if not best or not best.get("id"):
            return None

        imdb_id = str(best["id"])
        if cancel_event and cancel_event.is_set():
            return None
        try:
            du = "https://v3-cinemeta.strem.io/meta/{}/{}.json".format(ep, quote(imdb_id))
            r2 = sess.get(du, headers={"User-Agent": _UA}, timeout=(3.5, 6.0), verify=False)
            if r2.status_code != 200:
                r2.close()
                return None
            meta = (r2.json() or {}).get("meta") or {}
            r2.close()
            if meta and not meta.get("id"):
                meta["id"] = imdb_id
            return meta
        except Exception:
            return None

    def _match_cinemeta_episode(self, meta, season=None, episode=None, episode_title="", raw_desc=""):
        videos = meta.get("videos") or []
        if not videos:
            return None
        if season is not None and episode is not None:
            for v in videos:
                if v.get("season") == int(season) and (v.get("number") == int(episode) or v.get("episode") == int(episode)):
                    return v
        if episode is not None and season is None:
            for v in videos:
                if v.get("number") == int(episode) or v.get("episode") == int(episode):
                    return v
        if episode_title:
            best_v = None
            best_sim = 0.0
            for v in videos:
                vn = str(v.get("name") or v.get("title") or "").strip()
                if not vn:
                    continue
                sim = difflib.SequenceMatcher(None, normalize_compare(episode_title), normalize_compare(vn)).ratio()
                if sim > best_sim and sim >= 0.72:
                    best_sim = sim
                    best_v = v
            if best_v:
                return best_v
        if raw_desc and len(raw_desc) >= 25:
            low_desc = normalize_compare(raw_desc[:220])
            for v in videos:
                vn = normalize_compare(v.get("name") or v.get("title") or "")
                if len(vn) >= 8 and vn in low_desc:
                    return v
        return None

    def _fetch_tmdb_movie(self, title, year="", orig_title="", cancel_event=None):
        if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return None
        lang_param = get_current_xstreamity_language_param()
        q = orig_title or title
        yr_q = "&primary_release_year={}".format(quote(year)) if year else ""
        su = "https://api.themoviedb.org/3/search/movie?api_key={}&query={}{}&language={}".format(
            self._tmdb_key, quote(q), yr_q, quote(lang_param)
        )
        sdata = self._tmdb_get(su, cancel_event=cancel_event)
        results = (sdata or {}).get("results") or []
        if not results and year and not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            su2 = "https://api.themoviedb.org/3/search/movie?api_key={}&query={}&language={}".format(
                self._tmdb_key, quote(q), quote(lang_param)
            )
            sdata = self._tmdb_get(su2, cancel_event=cancel_event)
            results = (sdata or {}).get("results") or []
        if not results:
            return None

        best = None
        best_sc = 0.0
        for item in results[:8]:
            t1 = item.get("title") or ""
            t2 = item.get("original_title") or ""
            sim = max(
                difflib.SequenceMatcher(None, normalize_compare(q), normalize_compare(t1)).ratio(),
                difflib.SequenceMatcher(None, normalize_compare(q), normalize_compare(t2)).ratio(),
            )
            rel = str(item.get("release_date") or "")
            cy = rel[:4] if len(rel) >= 4 else ""
            yb = 0.25 if (year and cy and abs(int(year) - int(cy)) <= 1) else (-0.30 if (year and cy and abs(int(year) - int(cy)) > 3) else 0.0)
            if sim >= 0.68 and (sim + yb) > best_sc:
                best_sc = sim + yb
                best = item
        if not best:
            return None

        tid = best.get("id")
        du = "https://api.themoviedb.org/3/movie/{}?api_key={}&append_to_response=credits,images,release_dates,external_ids&include_image_language=en,es,de,null&language={}".format(
            tid, self._tmdb_key, quote(lang_param)
        )
        d = self._tmdb_get(du, cancel_event=cancel_event)
        if not d:
            return None

        overview = str(d.get("overview") or "").strip()
        if not overview and not lang_param.startswith("en"):
            d_en = self._tmdb_get(
                "https://api.themoviedb.org/3/movie/{}?api_key={}&language=en-US".format(tid, self._tmdb_key),
                cancel_event=cancel_event,
            )
            if d_en:
                overview = str(d_en.get("overview") or "").strip()

        credits = d.get("credits") or {}
        cast = ", ".join(a.get("name", "") for a in (credits.get("cast") or [])[:10] if a.get("name"))
        directors = ", ".join(c.get("name", "") for c in (credits.get("crew") or []) if c.get("job") == "Director" and c.get("name"))
        genres = " / ".join(g.get("name", "") for g in (d.get("genres") or [])[:4] if g.get("name"))
        logos = ((d.get("images") or {}).get("logos") or [])
        logo_url = "https://image.tmdb.org/t/p/w300{}".format(logos[0]["file_path"]) if logos and logos[0].get("file_path") else ""
        poster_url = "https://image.tmdb.org/t/p/w400{}".format(d["poster_path"]) if d.get("poster_path") else ""
        backdrop_url = "https://image.tmdb.org/t/p/w1280{}".format(d["backdrop_path"]) if d.get("backdrop_path") else ""
        rel = str(d.get("release_date") or "")
        imdb_id = str((d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id") or "")
        vote = d.get("vote_average")

        return {
            "tmdb_id": str(tid),
            "imdb_id": imdb_id,
            "title": str(d.get("title") or "").strip(),
            "original_title": str(d.get("original_title") or "").strip(),
            "year": rel[:4] if len(rel) >= 4 else year,
            "overview": overview,
            "tagline": str(d.get("tagline") or "").strip(),
            "runtime": int(d.get("runtime") or 0),
            "genres": genres,
            "cast": cast,
            "director": directors,
            "poster_url": poster_url,
            "backdrop_url": backdrop_url,
            "logo_url": logo_url,
            "tmdb_score": round(float(vote), 1) if vote else None,
        }

    def _fetch_tmdb_tv_and_episode(self, show_title, parsed, cancel_event=None):
        if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return None
        lang_param = get_current_xstreamity_language_param()
        su = "https://api.themoviedb.org/3/search/tv?api_key={}&query={}&language={}".format(
            self._tmdb_key, quote(show_title), quote(lang_param)
        )
        sdata = self._tmdb_get(su, cancel_event=cancel_event)
        results = (sdata or {}).get("results") or []
        if not results:
            return None

        best = None
        best_sc = 0.0
        for item in results[:8]:
            t1 = item.get("name") or ""
            t2 = item.get("original_name") or ""
            sim = max(
                difflib.SequenceMatcher(None, normalize_compare(show_title), normalize_compare(t1)).ratio(),
                difflib.SequenceMatcher(None, normalize_compare(show_title), normalize_compare(t2)).ratio(),
            )
            if sim >= 0.68 and sim > best_sc:
                best_sc = sim
                best = item
        if not best:
            return None

        tid = best.get("id")
        du = "https://api.themoviedb.org/3/tv/{}?api_key={}&append_to_response=credits,images,external_ids&include_image_language=en,es,de,null&language={}".format(
            tid, self._tmdb_key, quote(lang_param)
        )
        d = self._tmdb_get(du, cancel_event=cancel_event)
        if not d:
            return None

        overview = str(d.get("overview") or "").strip()
        if not overview and not lang_param.startswith("en"):
            d_en = self._tmdb_get(
                "https://api.themoviedb.org/3/tv/{}?api_key={}&language=en-US".format(tid, self._tmdb_key),
                cancel_event=cancel_event,
            )
            if d_en:
                overview = str(d_en.get("overview") or "").strip()

        ep_data = None
        s_num = parsed.get("season")
        e_num = parsed.get("episode")
        if s_num is not None and e_num is not None:
            eu = "https://api.themoviedb.org/3/tv/{}/season/{}/episode/{}?api_key={}&language={}".format(
                tid, s_num, e_num, self._tmdb_key, quote(lang_param)
            )
            ed = self._tmdb_get(eu, cancel_event=cancel_event)
            if ed and (ed.get("name") or ed.get("overview") or ed.get("still_path")):
                ep_ov = str(ed.get("overview") or "").strip()
                if not ep_ov and not lang_param.startswith("en"):
                    ed_en = self._tmdb_get(
                        "https://api.themoviedb.org/3/tv/{}/season/{}/episode/{}?api_key={}&language=en-US".format(
                            tid, s_num, e_num, self._tmdb_key
                        ),
                        cancel_event=cancel_event,
                    )
                    if ed_en:
                        ep_ov = str(ed_en.get("overview") or "").strip()
                ep_data = {
                    "season": s_num,
                    "episode": e_num,
                    "title": str(ed.get("name") or "").strip(),
                    "overview": ep_ov,
                    "airdate": str(ed.get("air_date") or "").strip(),
                    "still_url": "https://image.tmdb.org/t/p/w780{}".format(ed["still_path"]) if ed.get("still_path") else "",
                    "rating": round(float(ed["vote_average"]), 1) if ed.get("vote_average") else None,
                }

        credits = d.get("credits") or {}
        cast = ", ".join(a.get("name", "") for a in (credits.get("cast") or [])[:10] if a.get("name"))
        genres = " / ".join(g.get("name", "") for g in (d.get("genres") or [])[:4] if g.get("name"))
        logos = ((d.get("images") or {}).get("logos") or [])
        logo_url = "https://image.tmdb.org/t/p/w300{}".format(logos[0]["file_path"]) if logos and logos[0].get("file_path") else ""
        poster_url = "https://image.tmdb.org/t/p/w400{}".format(d["poster_path"]) if d.get("poster_path") else ""
        backdrop_url = "https://image.tmdb.org/t/p/w1280{}".format(d["backdrop_path"]) if d.get("backdrop_path") else ""
        rel = str(d.get("first_air_date") or "")
        imdb_id = str((d.get("external_ids") or {}).get("imdb_id") or "")
        vote = d.get("vote_average")

        return {
            "tmdb_id": str(tid),
            "imdb_id": imdb_id,
            "title": str(d.get("name") or "").strip(),
            "original_title": str(d.get("original_name") or "").strip(),
            "year": rel[:4] if len(rel) >= 4 else "",
            "overview": overview,
            "genres": genres,
            "cast": cast,
            "poster_url": poster_url,
            "backdrop_url": backdrop_url,
            "logo_url": logo_url,
            "tmdb_score": round(float(vote), 1) if vote else None,
            "episode": ep_data,
        }

    def _fetch_filmaffinity_fast(self, query_title, alt_title, year, media_type, fa_lang="es", cancel_event=None):
        """Fast single-pass FilmAffinity fetcher using full browser Accept headers."""
        host = "www.filmaffinity.com"
        fa_lang = "es" if str(fa_lang).lower() == "es" else "en"
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self._get_session()
        hdr = {
            "User-Agent": _UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8" if fa_lang == "es" else "en-US,en;q=0.9",
        }
        base_dom = "https://www.filmaffinity.com/{}".format(fa_lang)

        try:
            su = "{}/search.php?stext={}".format(base_dom, quote_plus(query_title))
            rs = sess.get(su, headers=hdr, timeout=(3.5, 5.5), verify=False)
            if rs.status_code in (403, 429):
                rs.close()
                GLOBAL_HOST_BREAKER.mark_failed(host)
                return None
            if rs.status_code != 200:
                rs.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            final_url = rs.url
            search_html = rs.text
            rs.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except Exception:
            return None

        if cancel_event and cancel_event.is_set():
            return None

        film_url = ""
        film_html = ""
        card_poster = ""

        if re.search(r"/film\d+\.html", final_url):
            film_url = final_url
            film_html = search_html
        else:
            parts = re.split(r'data-movie-id="\d+"', search_html)
            best_sc = -999.0
            for block in parts[1:30]:
                mh = re.search(
                    r'<a[^>]+href="(https://www\.filmaffinity\.com/' + fa_lang + r'/film\d+\.html)"[^>]*>(.*?)</a>',
                    block,
                    re.S,
                )
                if not mh:
                    continue
                cand_url = mh.group(1)
                cand_raw = _strip_html(mh.group(2))
                is_tv_card = any(t in cand_raw.lower() for t in ("(serie de tv)", "(tv series)", "(miniserie"))
                cand_title = re.sub(r"\((?:serie de tv|tv series|miniserie.*?)\)", "", cand_raw, flags=re.I).strip()
                if not cand_title:
                    continue

                my = re.search(r'class="mc-year[^"]*"[^>]*>(\d{4})<', block)
                cand_year = my.group(1) if my else ""

                sim = max(
                    difflib.SequenceMatcher(None, normalize_compare(query_title), normalize_compare(cand_title)).ratio(),
                    difflib.SequenceMatcher(None, normalize_compare(alt_title or query_title), normalize_compare(cand_title)).ratio(),
                )
                if media_type == "tv":
                    type_bonus = 0.25 if is_tv_card else -0.20
                elif media_type == "movie":
                    type_bonus = -0.35 if is_tv_card else 0.10
                else:
                    type_bonus = 0.0
                y_bonus = 0.0
                if year and cand_year:
                    try:
                        y_bonus = 0.25 if abs(int(year) - int(cand_year)) <= 1 else -0.25
                    except Exception:
                        pass

                sc = sim + type_bonus + y_bonus
                if sim >= 0.60 and sc > best_sc:
                    best_sc = sc
                    film_url = cand_url
                    mpic = re.findall(r'https://pics\.filmaffinity\.com/[^"\'\s<>]+-(?:large|mmed|msmall)\.jpg', block)
                    if mpic:
                        card_poster = mpic[-1].replace("-msmall.jpg", "-large.jpg").replace("-mmed.jpg", "-large.jpg")

        if not film_url:
            return None

        if not film_html:
            try:
                rf = sess.get(film_url, headers=hdr, timeout=(3.5, 5.5), verify=False)
                if rf.status_code == 200:
                    film_html = rf.text
                rf.close()
            except Exception:
                pass

        fa_score = None
        fa_desc = ""
        fa_poster = card_poster
        if film_html:
            mr = re.search(r'id="movie-rat-avg"[^>]*>\s*([0-9]+[.,][0-9]+)', film_html)
            if not mr:
                mr = re.search(r'movie-rat-avg[^>]*>\s*([0-9]+[.,][0-9]+)', film_html)
            if mr:
                try:
                    val = float(mr.group(1).replace(",", "."))
                    if val > 0.0:
                        fa_score = round(val, 1)
                except Exception:
                    pass

            md = re.search(r'itemprop="description"[^>]*>(.*?)</dd>', film_html, re.S)
            if md:
                fa_desc = re.sub(r"\s*\(FILMAFFINITY\)\s*$", "", _strip_html(md.group(1)), flags=re.I).strip()

            mog = re.search(r'property="og:image"\s+content="(https://pics\.filmaffinity\.com/[^"]+)"', film_html)
            if not mog:
                mog = re.search(r'src="(https://pics\.filmaffinity\.com/[^"]+-large\.jpg)"', film_html)
            if mog:
                fa_poster = mog.group(1).strip()

        return {
            "fa_score": fa_score,
            "fa_desc": fa_desc,
            "fa_poster": fa_poster,
            "fa_title": query_title,
        }

    def _fetch_rt_fast_oneshot(self, query_title, alt_title, year, media_type, cancel_event=None):
        """Non-blocking single-shot Rotten Tomatoes fetcher (no sleep retries)."""
        host = "www.rottentomatoes.com"
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self._get_session()
        hdr = {
            "User-Agent": _UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        target_prefix = "/tv/" if media_type == "tv" else "/m/"
        try:
            su = "https://www.rottentomatoes.com/search?search={}".format(quote(query_title))
            rs = sess.get(su, headers=hdr, timeout=(2.5, 4.5), verify=False)
            if rs.status_code in (403, 429):
                rs.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if rs.status_code != 200:
                rs.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            search_html = rs.text
            rs.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except Exception:
            return None

        rows = re.findall(r"<search-page-media-row([^>]*)>(.*?)</search-page-media-row>", search_html, re.S)
        best_url = ""
        best_score = -999.0
        for attrs, body in rows[:12]:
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
            sim = max(
                difflib.SequenceMatcher(None, normalize_compare(query_title), normalize_compare(cand_title)).ratio(),
                difflib.SequenceMatcher(None, normalize_compare(alt_title or query_title), normalize_compare(cand_title)).ratio(),
            )
            yb = 0.25 if (year and cand_year and abs(int(year) - int(cand_year)) <= 1) else 0.0
            if sim >= 0.62 and (sim + yb) > best_score:
                best_score = sim + yb
                best_url = href

        if not best_url or (cancel_event and cancel_event.is_set()):
            return None

        try:
            rf = sess.get(best_url, headers=hdr, timeout=(2.5, 4.5), verify=False)
            if rf.status_code in (403, 429):
                rf.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if rf.status_code != 200:
                rf.close()
                return None
            fhtml = rf.text
            rf.close()
        except Exception:
            return None

        rt_critic = None
        rt_audience = None
        mc = re.search(r'criticsScore[^>]*>\s*(\d{1,3})\s*%', fhtml)
        if mc:
            try:
                rt_critic = int(mc.group(1))
            except Exception:
                pass
        ma = re.search(r'audienceScore[^>]*>\s*(\d{1,3})\s*%', fhtml)
        if ma:
            try:
                rt_audience = int(ma.group(1))
            except Exception:
                pass
        rt_desc = ""
        ms = re.search(r'data-qa=["\']synopsis-value["\'][^>]*>(.*?)</', fhtml, re.S)
        if ms:
            rt_desc = _strip_html(ms.group(1))

        return {
            "rt_critic": rt_critic,
            "rt_audience": rt_audience,
            "rt_desc": rt_desc,
        }

    def enrich_fast(self, context, manual_query=None, cancel_event=None, force_refresh=False, status_cb=None):
        """
        Phase 1: Fast JSON-only lookup (TMDB + TVMaze + Cinemeta + IMDb suggestion + Wikipedia).
        Also builds RPDB & Metahub fallback URLs from IMDb ID so posters/backdrops/logos work
        even when a VPN blocks non-Cloudflare CDNs.
        """
        self._sync_cache_path()
        if force_refresh:
            GLOBAL_HOST_BREAKER.clear_all()

        ctx = dict(context or {})
        channel_name = str(ctx.get("channel_name", "Live TV")).strip()
        orig_epg_title = str(ctx.get("epg_title", "") or "").strip()
        orig_epg_desc = str(ctx.get("epg_desc", "") or "").strip()
        epg_title = orig_epg_title
        epg_desc = orig_epg_desc
        next_title = str(ctx.get("next_title", "") or "").strip()
        next_desc = str(ctx.get("next_desc", "") or "").strip()
        start_ts = float(ctx.get("start_ts", 0) or 0)
        end_ts = float(ctx.get("end_ts", 0) or 0)
        next_start_ts = float(ctx.get("next_start_ts", 0) or 0)
        next_end_ts = float(ctx.get("next_end_ts", 0) or 0)
        picon_url = str(ctx.get("picon_url", "") or "").strip()
        epg_source = "epg" if epg_title else "none"
        guide_icon = ""
        guide_genre = ""
        guide_ep_num = ""
        source_badges = []

        lang_code = get_current_xstreamity_language_code()
        region_hint = str(get_setting("tv_guide_region", "auto") or "auto")
        if region_hint == "auto":
            region_hint = infer_channel_region(channel_name, fallback_lang=lang_code)

        ch_logo_icon = self._guide_repo.get_channel_icon(channel_name)

        if not epg_title and callable(ctx.get("xtream_short_epg_fn")) and not manual_query:
            if status_cb:
                status_cb("Checking Xtream channel EPG...")
            try:
                sepg = ctx["xtream_short_epg_fn"]()
                if sepg and sepg.get("title"):
                    epg_title = sepg["title"]
                    epg_desc = sepg.get("desc", "")
                    start_ts = float(sepg.get("start_ts", start_ts) or start_ts)
                    end_ts = float(sepg.get("end_ts", end_ts) or end_ts)
                    next_title = sepg.get("next_title", next_title)
                    next_desc = sepg.get("next_desc", next_desc)
                    next_start_ts = float(sepg.get("next_start_ts", next_start_ts) or next_start_ts)
                    next_end_ts = float(sepg.get("next_end_ts", next_end_ts) or next_end_ts)
                    epg_source = "xtream_short_epg"
                    source_badges.append("Xtream EPG")
            except Exception:
                pass

        if not manual_query and region_hint != "disabled":
            if status_cb and not epg_title:
                status_cb("Checking Alternative TV Guide...")
            guide_hit = self._guide_repo.lookup_schedule(
                channel_name,
                at_ts=time.time(),
                region_hint=region_hint,
                fallback_lang=lang_code,
                allow_initial_sync=(not epg_title),
            )
            if guide_hit:
                if _is_alt_epg_better(epg_title, epg_desc, guide_hit):
                    alt_title = guide_hit["title"]
                    if guide_hit.get("subtitle") and guide_hit["subtitle"].lower() not in alt_title.lower():
                        alt_title = "{} - {}".format(alt_title, guide_hit["subtitle"])
                    if not epg_title or len(alt_title) >= len(epg_title):
                        epg_title = alt_title
                    if guide_hit.get("desc"):
                        epg_desc = guide_hit["desc"]
                    start_ts = guide_hit.get("start_ts", 0) or start_ts
                    end_ts = guide_hit.get("end_ts", 0) or end_ts
                    if guide_hit.get("next_title") and (not next_title or len(guide_hit.get("next_desc", "")) > len(next_desc)):
                        next_title = guide_hit["next_title"]
                        next_desc = guide_hit.get("next_desc", "")
                        next_start_ts = guide_hit.get("next_start_ts", 0) or next_start_ts
                        next_end_ts = guide_hit.get("next_end_ts", 0) or next_end_ts
                    epg_source = guide_hit.get("source", "TV Guide")
                    source_badges.append(epg_source)
                if not epg_title or _is_alt_epg_better(epg_title, epg_desc, guide_hit) or normalize_compare(clean_iptv_title(epg_title)) == normalize_compare(clean_iptv_title(guide_hit.get("title", ""))):
                    guide_icon = guide_hit.get("icon", "")
                    guide_genre = guide_hit.get("genre", "")
                    guide_ep_num = guide_hit.get("ep_num", "")

        if cancel_event and cancel_event.is_set():
            return None, True

        if not epg_title and not manual_query:
            return {
                "channel_name": channel_name,
                "picon_url": picon_url or ch_logo_icon,
                "orig_epg_title": orig_epg_title,
                "orig_epg_desc": orig_epg_desc,
                "epg_title": "",
                "epg_desc": "No EPG data or online TV schedule match found for this channel.",
                "epg_source": "none",
                "display_title": channel_name,
                "original_title": "",
                "kind": "epg_only",
                "episode_code": "",
                "episode_title": "",
                "episode_overview": "",
                "series_overview": "",
                "enriched_desc": "",
                "year": "",
                "genres": "",
                "duration_text": "",
                "certification": "",
                "director": "",
                "cast": "",
                "network": "",
                "source_badges": ["No EPG"],
                "start_ts": start_ts,
                "end_ts": end_ts,
                "next_title": next_title,
                "next_desc": next_desc,
                "next_start_ts": next_start_ts,
                "next_end_ts": next_end_ts,
                "ratings": {},
                "cover_url": picon_url or ch_logo_icon,
                "rpdb_poster": "",
                "imdb_poster": "",
                "fa_poster": "",
                "guide_icon": guide_icon or ch_logo_icon,
                "episode_still_url": "",
                "backdrop_url": "",
                "logo_url": "",
            }, True

        query_for_parse = manual_query if manual_query else epg_title
        parsed = parse_live_epg_context(
            query_for_parse,
            epg_desc=epg_desc if not manual_query else "",
            epg_genre=guide_genre,
            ep_num_hint=guide_ep_num,
        )
        search_title = parsed["clean_title"]
        prefix_title = parsed.get("prefix_title", "")

        cache_key = "{}|{}|{}|{}".format(
            lang_code,
            normalize_compare(search_title),
            parsed.get("season") or "",
            parsed.get("episode") or "",
        )
        if not force_refresh:
            with self._lock:
                c_entry = self._cache.get(cache_key)
                if c_entry and int(c_entry.get("_v", 1)) >= CACHE_VERSION:
                    ttl = float(c_entry.get("_ttl", LIVE_INFO_TTL_SHOW) or LIVE_INFO_TTL_SHOW)
                    if (time.time() - float(c_entry.get("_cached_at", 0))) < ttl:
                        out = dict(c_entry)
                        out.update({
                            "channel_name": channel_name,
                            "picon_url": picon_url or ch_logo_icon,
                            "orig_epg_title": orig_epg_title,
                            "orig_epg_desc": orig_epg_desc,
                            "epg_title": epg_title,
                            "epg_desc": epg_desc,
                            "start_ts": start_ts,
                            "end_ts": end_ts,
                            "next_title": next_title,
                            "next_desc": next_desc,
                            "next_start_ts": next_start_ts,
                            "next_end_ts": next_end_ts,
                        })
                        if not out.get("cover_url"):
                            out["cover_url"] = guide_icon or picon_url or ch_logo_icon
                        return out, True

        if status_cb:
            status_cb("Searching Cinemeta, TMDB, TVMaze & FilmAffinity...")

        kind = parsed["kind"]
        tmdb_movie = None
        tmdb_tv = None
        cm_movie = None
        cm_tv = None
        tvmaze = None
        wiki = None
        imdb_poster = ""
        wlang = region_hint if region_hint in ("es", "de") else lang_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            if kind in ("episode", "series"):
                f_tt = pool.submit(self._fetch_tmdb_tv_and_episode, search_title, parsed, cancel_event)
                f_ct = pool.submit(self._cinemeta_search, "tv", search_title, parsed["year"], cancel_event)
                f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, parsed["season"], parsed["episode"], parsed["episode_title"], cancel_event)
                f_imp = pool.submit(self._fetch_imdb_suggestion_poster, search_title, "tv", parsed["year"], cancel_event)
                tmdb_tv = f_tt.result()
                cm_tv = f_ct.result()
                tvmaze = f_tmz.result()
                imdb_poster = f_imp.result() or ""
            elif kind == "movie":
                f_tm = pool.submit(self._fetch_tmdb_movie, search_title, parsed["year"], parsed["original_title"], cancel_event)
                f_cm = pool.submit(self._cinemeta_search, "movie", parsed["original_title"] or search_title, parsed["year"], cancel_event)
                f_imp = pool.submit(self._fetch_imdb_suggestion_poster, parsed["original_title"] or search_title, "movie", parsed["year"], cancel_event)
                tmdb_movie = f_tm.result()
                cm_movie = f_cm.result()
                imdb_poster = f_imp.result() or ""
            elif kind in ("news", "sports", "documentary"):
                f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)
                f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, None, None, "", cancel_event)
                f_ct = pool.submit(self._cinemeta_search, "tv", search_title, parsed["year"], cancel_event)
                f_cm = pool.submit(self._cinemeta_search, "movie", search_title, parsed["year"], cancel_event) if kind == "documentary" else None
                f_tt = pool.submit(self._fetch_tmdb_tv_and_episode, search_title, parsed, cancel_event)
                wiki = f_wk.result()
                tvmaze = f_tmz.result()
                cm_tv = f_ct.result()
                cm_movie = f_cm.result() if f_cm else None
                tmdb_tv = f_tt.result()
                if not wiki and wlang != "en":
                    wiki = self._guide_repo.lookup_wikipedia(search_title, lang="en", cancel_event=cancel_event)
            else:
                f_tm = pool.submit(self._fetch_tmdb_movie, search_title, parsed["year"], parsed["original_title"], cancel_event)
                f_cm = pool.submit(self._cinemeta_search, "movie", parsed["original_title"] or search_title, parsed["year"], cancel_event)
                f_tt = pool.submit(self._fetch_tmdb_tv_and_episode, search_title, parsed, cancel_event)
                f_ct = pool.submit(self._cinemeta_search, "tv", search_title, parsed["year"], cancel_event)
                f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, parsed["season"], parsed["episode"], parsed["episode_title"], cancel_event)
                f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)
                tmdb_movie = f_tm.result()
                cm_movie = f_cm.result()
                tmdb_tv = f_tt.result()
                cm_tv = f_ct.result()
                tvmaze = f_tmz.result()
                wiki = f_wk.result()

        if not (tmdb_movie or cm_movie or tmdb_tv or cm_tv or tvmaze or wiki) and prefix_title and not (cancel_event and cancel_event.is_set()):
            with ThreadPoolExecutor(max_workers=4) as pool2:
                f_ct2 = pool2.submit(self._cinemeta_search, "tv", prefix_title, parsed["year"], cancel_event)
                f_tt2 = pool2.submit(self._fetch_tmdb_tv_and_episode, prefix_title, parsed, cancel_event)
                f_tmz2 = pool2.submit(self._guide_repo.lookup_tvmaze, prefix_title, parsed["season"], parsed["episode"], parsed["episode_title"], cancel_event)
                f_wk2 = pool2.submit(self._guide_repo.lookup_wikipedia, prefix_title, wlang, cancel_event)
                cm_tv = f_ct2.result()
                tmdb_tv = f_tt2.result()
                tvmaze = f_tmz2.result()
                wiki = f_wk2.result()

        if cancel_event and cancel_event.is_set():
            return None, True

        result = {
            "_cache_key": cache_key,
            "_default_overview": "",
            "_prefix_title": prefix_title,
            "channel_name": channel_name,
            "picon_url": picon_url or ch_logo_icon,
            "orig_epg_title": orig_epg_title,
            "orig_epg_desc": orig_epg_desc,
            "epg_title": epg_title,
            "epg_desc": epg_desc,
            "epg_source": epg_source,
            "start_ts": start_ts,
            "end_ts": end_ts,
            "next_title": next_title,
            "next_desc": next_desc,
            "next_start_ts": next_start_ts,
            "next_end_ts": next_end_ts,
            "display_title": search_title,
            "original_title": parsed["original_title"],
            "kind": "epg_only",
            "episode_code": "",
            "episode_title": "",
            "episode_overview": "",
            "series_overview": "",
            "enriched_desc": "",
            "year": parsed["year"],
            "genres": guide_genre,
            "duration_text": "",
            "certification": "",
            "director": parsed["director"],
            "cast": parsed["cast"],
            "network": "",
            "ratings": {},
            "cover_url": guide_icon or picon_url or ch_logo_icon,
            "rpdb_poster": "",
            "imdb_poster": imdb_poster,
            "fa_poster": "",
            "guide_icon": guide_icon or ch_logo_icon,
            "episode_still_url": "",
            "backdrop_url": "",
            "logo_url": "",
            "source_badges": source_badges,
            "_imdb_desc": "",
        }

        if tmdb_movie or cm_movie:
            result["kind"] = "movie"
            src = tmdb_movie or {}
            cm = cm_movie or {}
            imdb_id = str(src.get("imdb_id") or cm.get("id") or "").strip()
            result["display_title"] = src.get("title") or cm.get("name") or search_title
            result["original_title"] = src.get("original_title") or result["original_title"]
            result["year"] = src.get("year") or str(cm.get("releaseInfo") or "")[:4] or result["year"]
            result["genres"] = src.get("genres") or " / ".join(cm.get("genres") or []) or result["genres"]
            result["cast"] = src.get("cast") or ", ".join(cm.get("cast") or []) or result["cast"]
            result["director"] = src.get("director") or ", ".join(cm.get("director") or []) or result["director"]
            if src.get("runtime"):
                h, m = divmod(int(src["runtime"]), 60)
                result["duration_text"] = "{}h {:02d}m".format(h, m) if h else "{}m".format(m)
            elif cm.get("runtime"):
                result["duration_text"] = str(cm["runtime"])

            if imdb_id.startswith("tt"):
                result["rpdb_poster"] = "https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{}.jpg".format(imdb_id)

            result["cover_url"] = src.get("poster_url") or cm.get("poster") or result["rpdb_poster"] or guide_icon or picon_url or ch_logo_icon
            result["backdrop_url"] = src.get("backdrop_url") or cm.get("background") or (
                "https://images.metahub.space/background/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else result["cover_url"]
            )
            result["logo_url"] = src.get("logo_url") or cm.get("logo") or (
                "https://images.metahub.space/logo/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else ""
            )

            if src.get("tmdb_score"):
                result["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(float(src["tmdb_score"]))
            try:
                if cm.get("imdbRating") not in (None, "", "N/A"):
                    result["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(float(cm["imdbRating"]))
            except Exception:
                pass
            result["_imdb_desc"] = cm.get("description", "") or ""
            result["_default_overview"] = src.get("overview") or result["_imdb_desc"]
            result["enriched_desc"] = result["_default_overview"]
            if src:
                result["source_badges"].append("TMDB")
            if cm:
                result["source_badges"].append("IMDb/Cinemeta")

        elif tmdb_tv or cm_tv or tvmaze:
            src = tmdb_tv or {}
            cm = cm_tv or {}
            tvm = tvmaze or {}
            imdb_id = str(src.get("imdb_id") or cm.get("id") or "").strip()
            result["kind"] = "series"
            result["display_title"] = src.get("title") or cm.get("name") or tvm.get("show_title") or search_title
            result["original_title"] = src.get("original_title") or result["original_title"]
            result["year"] = src.get("year") or str(cm.get("releaseInfo") or "")[:4] or tvm.get("year") or result["year"]
            result["genres"] = src.get("genres") or " / ".join(cm.get("genres") or []) or tvm.get("genres") or result["genres"]
            result["cast"] = src.get("cast") or ", ".join(cm.get("cast") or []) or tvm.get("cast") or result["cast"]
            result["network"] = tvm.get("network") or ""

            if imdb_id.startswith("tt"):
                result["rpdb_poster"] = "https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{}.jpg".format(imdb_id)

            result["cover_url"] = src.get("poster_url") or tvm.get("poster_url") or cm.get("poster") or result["rpdb_poster"] or guide_icon or picon_url or ch_logo_icon
            result["backdrop_url"] = src.get("backdrop_url") or cm.get("background") or (
                "https://images.metahub.space/background/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else result["cover_url"]
            )
            result["logo_url"] = src.get("logo_url") or cm.get("logo") or (
                "https://images.metahub.space/logo/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else ""
            )

            ep_t = src.get("episode") or {}
            ep_c = self._match_cinemeta_episode(
                cm, season=parsed["season"], episode=parsed["episode"],
                episode_title=parsed["episode_title"], raw_desc=epg_desc,
            ) if cm else None
            ep_m = tvm.get("episode") or {}

            if ep_t or ep_c or ep_m:
                result["kind"] = "episode"
                s_v = ep_t.get("season") or (ep_c.get("season") if ep_c else None) or ep_m.get("season") or parsed["season"]
                e_v = ep_t.get("episode") or (ep_c.get("number") or ep_c.get("episode") if ep_c else None) or ep_m.get("episode") or parsed["episode"]
                if s_v is not None and e_v is not None:
                    result["episode_code"] = "S{:02d}E{:02d}".format(int(s_v), int(e_v))
                elif e_v is not None:
                    result["episode_code"] = "Ep. {}".format(int(e_v))
                result["episode_title"] = ep_t.get("title") or (ep_c.get("name") or ep_c.get("title") if ep_c else "") or ep_m.get("title") or parsed["episode_title"]
                result["episode_overview"] = ep_t.get("overview") or (ep_c.get("overview") or ep_c.get("description") if ep_c else "") or ep_m.get("overview") or ""
                result["episode_still_url"] = ep_t.get("still_url") or ep_m.get("still_url") or (ep_c.get("thumbnail") if ep_c else "") or ""

            t_score = src.get("tmdb_score") or tvm.get("rating")
            if t_score:
                result["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(float(t_score))
            try:
                if cm.get("imdbRating") not in (None, "", "N/A"):
                    result["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(float(cm["imdbRating"]))
            except Exception:
                pass
            result["_imdb_desc"] = cm.get("description", "") or ""
            series_ov = src.get("overview") or result["_imdb_desc"] or tvm.get("summary") or ""
            result["series_overview"] = series_ov
            result["_default_overview"] = series_ov
            result["enriched_desc"] = result["episode_overview"] or series_ov
            if src:
                result["source_badges"].append("TMDB")
            if cm:
                result["source_badges"].append("IMDb/Cinemeta")
            if tvm:
                result["source_badges"].append("TVMaze")

        elif wiki:
            result["kind"] = "show"
            result["display_title"] = wiki.get("title") or search_title
            result["enriched_desc"] = wiki.get("summary") or ""
            if wiki.get("image"):
                result["cover_url"] = wiki["image"]
                result["backdrop_url"] = wiki.get("image_large") or wiki["image"]
            result["source_badges"].append(wiki.get("source", "Wikipedia"))

        else:
            result["kind"] = "epg_only"
            if guide_icon or ch_logo_icon:
                result["backdrop_url"] = guide_icon or ch_logo_icon
            if not result["source_badges"]:
                result["source_badges"].append("EPG Only")

        seen_b = []
        for b in result["source_badges"]:
            if b and b not in seen_b:
                seen_b.append(b)
        result["source_badges"] = seen_b

        if result["kind"] == "show":
            self._save_to_cache(result, had_match=True)
            return result, True

        return result, False

    def enrich_slow_extras(self, result, cancel_event=None):
        """
        Phase 2: Background Cloudflare-compatible enhancement (FilmAffinity + one-shot RT).
        """
        if not result or (cancel_event and cancel_event.is_set()):
            return result

        out = dict(result)
        out["ratings"] = dict(result.get("ratings") or {})
        out["source_badges"] = list(result.get("source_badges") or [])
        cur_kind = out.get("kind", "epg_only")
        media_type = "movie" if cur_kind == "movie" else ("tv" if cur_kind in ("series", "episode") else "any")

        title = out.get("display_title") or ""
        orig_title = out.get("original_title") or title
        prefix_title = out.get("_prefix_title") or ""
        year = out.get("year") or ""

        raw_lang = get_current_xstreamity_language_code()
        fa_lang = "es" if raw_lang == "es" else "en"
        fetch_fa = bool(get_setting("ratings_fetch_fa", True))
        fetch_rt = bool(get_setting("ratings_fetch_rt", True)) and cur_kind in ("movie", "series", "episode")

        fa_res = None
        rt_res = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_fa = pool.submit(
                self._fetch_filmaffinity_fast,
                title if fa_lang == "es" else (orig_title or title),
                orig_title or title,
                year,
                media_type,
                fa_lang,
                cancel_event,
            ) if fetch_fa else None
            f_rt = pool.submit(
                self._fetch_rt_fast_oneshot,
                orig_title if re.match(r"^[\x00-\x7F]+$", orig_title or "") else title,
                title,
                year,
                "movie" if cur_kind == "movie" else "tv",
                cancel_event,
            ) if fetch_rt else None
            if f_fa:
                fa_res = f_fa.result()
            if f_rt:
                rt_res = f_rt.result()

        if not fa_res and fetch_fa and prefix_title and cur_kind == "epg_only" and not (cancel_event and cancel_event.is_set()):
            fa_res = self._fetch_filmaffinity_fast(prefix_title, prefix_title, year, "any", fa_lang, cancel_event)

        if cancel_event and cancel_event.is_set():
            return out

        if fa_res:
            if fa_res.get("fa_score"):
                out["ratings"][RATING_SOURCE_FA] = "{:.1f}".format(float(fa_res["fa_score"]))
            if "FilmAffinity" not in out["source_badges"] and (fa_res.get("fa_score") or fa_res.get("fa_poster") or fa_res.get("fa_desc")):
                out["source_badges"].append("FilmAffinity")
            if fa_res.get("fa_poster"):
                out["fa_poster"] = fa_res["fa_poster"]
                if not out.get("backdrop_url"):
                    out["backdrop_url"] = fa_res["fa_poster"]
            out["_fa_desc"] = fa_res.get("fa_desc", "")
            if cur_kind == "epg_only":
                if "EPG Only" in out["source_badges"]:
                    out["source_badges"].remove("EPG Only")
                out["kind"] = "show"
                if out["_fa_desc"] and not out.get("enriched_desc"):
                    out["enriched_desc"] = out["_fa_desc"]

        if rt_res:
            if rt_res.get("rt_critic") is not None:
                out["ratings"][RATING_SOURCE_RT_CRITIC] = "{}%".format(int(rt_res["rt_critic"]))
                if "Rotten Tomatoes" not in out["source_badges"]:
                    out["source_badges"].append("Rotten Tomatoes")
            if rt_res.get("rt_audience") is not None:
                out["ratings"][RATING_SOURCE_RT_AUDIENCE] = "{}%".format(int(rt_res["rt_audience"]))
            out["_rt_desc"] = rt_res.get("rt_desc", "")

        if not out.get("episode_overview") and cur_kind in ("movie", "series", "episode"):
            d_src = str(get_setting("desc_source", DESC_SOURCE_TMDB) or DESC_SOURCE_TMDB)
            candidates = {
                DESC_SOURCE_TMDB: out.get("_default_overview", ""),
                DESC_SOURCE_FA: out.get("_fa_desc", ""),
                DESC_SOURCE_IMDB: out.get("_imdb_desc", ""),
                DESC_SOURCE_RT: out.get("_rt_desc", ""),
            }
            chosen = candidates.get(d_src, "")
            if chosen:
                out["enriched_desc"] = chosen

        self._save_to_cache(out, had_match=(out.get("kind") != "epg_only"))
        return out

    def _save_to_cache(self, result, had_match=True):
        cache_key = result.get("_cache_key")
        if not cache_key:
            return
        to_store = {k: v for k, v in result.items() if not k.startswith("_")}
        picon_u = result.get("picon_url", "")
        has_art = any(to_store.get(k) for k in ("rpdb_poster", "episode_still_url", "fa_poster", "imdb_poster", "backdrop_url")) or (
            bool(to_store.get("cover_url")) and to_store.get("cover_url") != picon_u
        )
        to_store["_v"] = CACHE_VERSION
        to_store["_cached_at"] = time.time()
        to_store["_ttl"] = LIVE_INFO_TTL_SHOW if (had_match and has_art) else LIVE_INFO_TTL_PARTIAL
        with self._lock:
            self._cache[cache_key] = to_store
        self._save_cache()

    def enrich(self, context, manual_query=None, cancel_event=None, force_refresh=False, status_cb=None):
        res, complete = self.enrich_fast(
            context, manual_query=manual_query, cancel_event=cancel_event, force_refresh=force_refresh, status_cb=status_cb
        )
        if res is None or complete:
            return res
        return self.enrich_slow_extras(res, cancel_event=cancel_event)