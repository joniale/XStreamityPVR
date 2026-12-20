# -*- coding: utf-8 -*-
import html
import json
import os
import re
import socket
import threading
import time
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
import urllib3.util.connection as urllib3_cn

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

from .pvr_config import (
    AI_PROVIDER_DISABLED,
    AI_PROVIDER_GEMINI,
    AI_PROVIDER_GROQ_GPT120B,
    AI_PROVIDER_GROQ_GPT20B,
    AI_PROVIDER_GROQ_QWEN,
    ETC_DIR,
    HDD_CACHE_DIR,
    USB_DIR,
    format_bytes,
    get_ai_api_key,
    get_cache_root_dir,
    get_setting,
)
from .ratings_manager import (
    clean_iptv_title,
    normalize_compare,
)
from .tv_guide_providers import GLOBAL_HOST_BREAKER

CONTENT_TYPES = [
    {"key": "movie", "label": "Movie / Película / Film"},
    {"key": "series", "label": "TV Series / Episodio"},
    {"key": "show", "label": "TV Show / Entretenimiento"},
    {"key": "talk", "label": "Late Night / Talk Show"},
    {"key": "documentary", "label": "Documentary / Documental"},
    {"key": "news", "label": "News / Noticias / Magacín"},
    {"key": "sports", "label": "Sports / Deportes"},
    {"key": "kids", "label": "Kids / Family / Infantil"},
    {"key": "music", "label": "Music / Musical"},
]

CONTENT_TYPE_MAP = {c["key"]: c for c in CONTENT_TYPES}

RATING_THRESHOLDS = [
    {"key": "rating_6", "label": "Rating >= 6.0", "min_score": 6.0},
    {"key": "rating_7", "label": "Rating >= 7.0", "min_score": 7.0},
    {"key": "rating_8", "label": "Rating >= 8.0", "min_score": 8.0},
]

LIVE_SEARCH_TTL_SEC = 180.0   # 3 minutes
VOD_SEARCH_TTL_SEC = 600.0    # 10 minutes

_RE_CH_PREFIX = re.compile(r"^(?:\[[^\]]+\]|\([^\)]+\)|[a-z]{2,4}\s*[\|\:\-\/]+\s*)+", re.IGNORECASE)
_RE_CH_QUALITY = re.compile(
    r"\b(?:uhd|4k|8k|fhd|hd|sd|hevc|h265|h\.?265|h264|h\.?264|raw|vip|backup|alt|live|\d+fps|de|es|at|ch|uk|us)\b",
    re.IGNORECASE,
)

_RE_SERIES_SIGNS = re.compile(
    r"\b(?:s\d{1,2}\s*[.\-_x/]?\s*e\d{1,3}|t\d{1,2}\s*[.\-_x/]?\s*[ec]\d{1,3}|\d{1,2}\s*[x×]\s*\d{1,3}|"
    r"temporada|staffel|folge|episodio|cap[ií]tulo|cap\.?|e\d{1,4}\s+folge)\b",
    re.IGNORECASE,
)
_RE_MOVIE_SIGNS = re.compile(
    r"^(?:cine(?:\s+\w+){0,3}|pel[ií]cula|estreno|spielfilm|kinofilm|film|cinema)\s*:\s*",
    re.IGNORECASE,
)
_RE_NEWS_SIGNS = re.compile(
    r"\b(?:telediario|informativo[s]?|noticias|tagesschau|tagesthemen|heute\s*journal|heute\b|nachtmagazin|"
    r"al rojo vivo|la hora de la 1|espejo p[uú]blico|el programa de|las ma[ñn]anas|zdf[- ]mittagsmagazin|"
    r"ard[- ]morgenmagazin|morgenmagazin|el tiempo|wetter|sportstudio|el chiringuito|deporteplus|bbc news|cnn)\b",
    re.IGNORECASE,
)
_RE_SPORTS_SIGNS = re.compile(
    r"\b(?:f[uú]tbol|fu[sß]ball|bundesliga|champions league|premier league|la\s*liga|liga\s+(?:ea|hypermotion|endesa)|"
    r"copa del rey|dfb[- ]pokal|grand prix|f[oó]rmula\s*1|formula\s*1|motogp|roland garros|wimbledon|nba|nfl|nhl|acb|ciclismo)\b",
    re.IGNORECASE,
)
_RE_DOC_SIGNS = re.compile(
    r"\b(?:documental|doku|dokumentarfilm|reportaje|reportage|planet earth|national geographic|historia|odisea)\b",
    re.IGNORECASE,
)
_RE_TALK_SIGNS = re.compile(
    r"\b(?:el hormiguero|la revuelta|late motiv|talkshow|talk-show|die anstalt|late night|markus lanz|maischberger|maybrit illner|anne will)\b",
    re.IGNORECASE,
)

_GENRE_KEYWORDS_ES_DE = {
    "action": ("acción", "accion", "action", "aventura", "adventure", "abenteuer", "artes marciales", "policiaco"),
    "animation": ("animación", "animacion", "animation", "anime", "dibujos", "zeichentrick", "cartoon"),
    "comedy": ("comedia", "comedy", "komödie", "komodie", "humor", "sitcom", "divertido", "chistes"),
    "crime": ("crimen", "crime", "krimi", "policial", "policíaco", "policiaco", "asesinato", "investigación", "tatort"),
    "documentary": ("documental", "documentary", "doku", "reportaje", "naturaleza", "fauna", "historia"),
    "drama": ("drama", "dramático", "tragedia", "conflicto", "sentimientos", "emotivo", "schicksal"),
    "family": ("familiar", "family", "familie", "infantil", "niños", "para todos los públicos", "children"),
    "fantasy": ("fantasía", "fantasia", "fantasy", "magia", "mágico", "cuento"),
    "history": ("historia", "history", "histórico", "historisch", "siglo", "guerra mundial", "edad media"),
    "horror": ("terror", "horror", "miedo", "pesadilla", "sobrenatural", "zombi", "sangre", "grusel"),
    "music": ("música", "musica", "music", "musik", "concierto", "musical", "canciones"),
    "mystery": ("misterio", "mystery", "enigma", "desaparición", "intriga"),
    "romance": ("romance", "romántica", "romantica", "romantic", "amor", "enamorados", "liebesfilm"),
    "scifi": ("ciencia ficción", "ciencia ficcion", "sci-fi", "scifi", "science fiction", "espacio", "futurista", "alien", "weltraum"),
    "thriller": ("thriller", "suspense", "tensión", "conspiración", "secuestro", "psicológico"),
    "war": ("bélico", "belico", "guerra", "war", "krieg", "soldados", "batalla"),
    "western": ("western", "oeste", "vaqueros", "cowboy"),
    "reality": ("reality", "concurso", "talent", "show", "supervivientes", "gran hermano", "masterchef", "duell"),
}


def normalize_channel_base(ch_name):
    """
    Strip quality/country tags so SD/HD/FHD/UHD/HEVC variants of the same channel
    share a single relational key (e.g. 'RTL Zwei FHD DE' -> 'rtl zwei').
    """
    s = str(ch_name or "").strip()
    if not s:
        return ""
    s = _RE_CH_PREFIX.sub("", s)
    s = _RE_CH_QUALITY.sub(" ", s)
    s = re.sub(r"[^a-z0-9\s]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def duration_bucket(dur_sec):
    """Classify event duration into coarse buckets for memoization & collision safety."""
    d = int(dur_sec or 0)
    if d <= 0:
        return "unk"
    if d < 900:
        return "short"      # < 15 min
    if d < 4200:
        return "episode"    # 15 - 69 min
    return "movie"          # >= 70 min


def is_duration_compatible(dur_sec, kind_group):
    """Guard against homonym collisions (e.g. 8-min short or 30-min news matching a 2h movie)."""
    d = int(dur_sec or 0)
    if d <= 0:
        return True
    if kind_group == "movie":
        return d >= 3600    # >= 60 min
    if kind_group == "tv":
        return d <= 9000    # <= 150 min
    return True


def _fast_unescape(text):
    s = str(text or "")
    return html.unescape(s) if "&" in s else s


class SmartFinderEngine:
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
        self._ai_batch_cache = {}  # norm_clean_title -> (timestamp, dict_result)
        self._search_cache = {}    # cache_key -> (monotonic_ts, wall_ts, payload_dict)
        self._groq_working_model = "qwen/qwen3.8-27b"
        self._ai_cache_file = self._resolve_ai_cache_path()
        self._load_ai_cache()

    def _resolve_ai_cache_path(self):
        return os.path.join(get_cache_root_dir(), "smart_finder_ai_cache.json")

    def _sync_ai_cache_path(self):
        cur = self._resolve_ai_cache_path()
        if cur != self._ai_cache_file:
            with self._lock:
                self._ai_cache_file = cur
                self._load_ai_cache()

    def _ai_ttl_seconds(self):
        if not bool(get_setting("cache_auto_purge_enabled", False)):
            return 0.0
        days = int(get_setting("ai_cache_retention_days", 0) or 0)
        return (days * 86400.0) if days > 0 else 0.0

    def _load_ai_cache(self):
        with self._lock:
            self._ai_batch_cache = {}
            if not os.path.isfile(self._ai_cache_file):
                return
            try:
                with open(self._ai_cache_file, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                now = time.time()
                ttl = self._ai_ttl_seconds()
                if isinstance(raw, dict):
                    self._ai_batch_cache = {
                        k: (float(v[0]), v[1])
                        for k, v in raw.items()
                        if isinstance(v, (list, tuple)) and len(v) == 2 and (ttl <= 0 or (now - float(v[0])) < ttl)
                    }
            except Exception:
                self._ai_batch_cache = {}

    def _save_ai_cache(self):
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self._ai_cache_file), exist_ok=True)
                tmp = self._ai_cache_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._ai_batch_cache, f, ensure_ascii=False)
                os.replace(tmp, self._ai_cache_file)
            except Exception:
                pass

    def get_cache_stats(self):
        self._sync_ai_cache_path()
        with self._lock:
            cnt = len(self._ai_batch_cache)
            sz = os.path.getsize(self._ai_cache_file) if os.path.isfile(self._ai_cache_file) else 0
        return {
            "count": cnt,
            "size_bytes": sz,
            "size_fmt": format_bytes(sz),
            "path": self._ai_cache_file,
        }

    def clear_ai_cache(self):
        with self._lock:
            self._ai_batch_cache.clear()
            for root in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
                for fn in ("smart_finder_ai_cache.json", "smart_finder_ai_cache.json.tmp"):
                    p = os.path.join(root, fn)
                    if os.path.isfile(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass

    def _title_cache_key(self, title):
        return normalize_compare(clean_iptv_title(str(title or "")))

    def snapshot_ai_cache(self):
        """
        Return a lock-free, syscall-free snapshot {norm_clean_title: dict_result}
        for tight scanning loops (eliminates per-event stat()/makedirs() overhead).
        """
        self._sync_ai_cache_path()
        now = time.time()
        ttl = self._ai_ttl_seconds()
        with self._lock:
            if ttl <= 0:
                return {k: v[1] for k, v in self._ai_batch_cache.items()}
            return {k: v[1] for k, v in self._ai_batch_cache.items() if (now - v[0]) < ttl}

    def get_cached_ai_for_title(self, title):
        self._sync_ai_cache_path()
        nt = self._title_cache_key(title)
        if not nt:
            return None
        now = time.time()
        ttl = self._ai_ttl_seconds()
        with self._lock:
            entry = self._ai_batch_cache.get(nt)
            if entry and (ttl <= 0 or (now - entry[0]) < ttl):
                return dict(entry[1])
        return None

    def get_cached_search(self, cache_key, mode="live"):
        ttl = LIVE_SEARCH_TTL_SEC if mode == "live" else VOD_SEARCH_TTL_SEC
        now_m = time.monotonic()
        with self._lock:
            entry = self._search_cache.get(cache_key)
            if not entry:
                return None, 0
            mono_ts, _wall_ts, payload = entry
            age = now_m - mono_ts
            if age >= ttl:
                self._search_cache.pop(cache_key, None)
                return None, 0
            return payload, int(age)

    def set_cached_search(self, cache_key, payload):
        with self._lock:
            # Keep RAM cache tiny (max 16 recent searches)
            if len(self._search_cache) >= 16:
                oldest_k = min(self._search_cache.keys(), key=lambda k: self._search_cache[k][0])
                self._search_cache.pop(oldest_k, None)
            self._search_cache[cache_key] = (time.monotonic(), time.time(), payload)

    def clear_search_cache(self):
        with self._lock:
            self._search_cache.clear()

    def _get_http_session(self):
        sess = getattr(self._thread_local, "http_session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=6, pool_maxsize=6)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def classify_live_event_deterministic(self, ch_name, title, desc="", duration_sec=0, start_ts=0):
        raw_t = _fast_unescape(title).strip()
        raw_d = _fast_unescape(desc).strip()
        dur_m = int(duration_sec or 0) // 60 if duration_sec else 0
        comb = (raw_t + " " + raw_d).lower() if raw_d else raw_t.lower()
        ch_low = str(ch_name or "").lower()

        types = set()
        if _RE_SERIES_SIGNS.search(comb):
            types.add("series")
        if _RE_MOVIE_SIGNS.search(raw_t) or (dur_m >= 75 and any(k in ch_low for k in ("cine", "film", "movie", "hollywood", "action", "classics", "tcm", "somos"))):
            types.add("movie")
        if _RE_NEWS_SIGNS.search(comb) or any(k in ch_low for k in ("24h", "24 horas", "noticias", "news", "tagesschau", "n-tv", "welt", "phoenix")):
            types.add("news")
        if _RE_SPORTS_SIGNS.search(comb) or any(k in ch_low for k in ("sport", "fútbol", "futbol", "laliga", "liga", "dazn", "bundesliga", "motogp", "golf", "vamos", "eurosport", "teledeporte")):
            types.add("sports")
        if _RE_DOC_SIGNS.search(comb) or any(k in ch_low for k in ("doku", "historia", "discovery", "nat geo", "odisea", "planet", "zdfinfo", "caza y pesca")):
            types.add("documentary")
        if _RE_TALK_SIGNS.search(comb):
            types.add("talk")
        if any(k in comb for k in ("infantil", "dibujos", "animación", "kinder", "zeichentrick")) or any(k in ch_low for k in ("clan", "boing", "disney", "kika", "panda", "super rtl", "nick")):
            types.add("kids")
        if any(k in comb for k in ("música", "musica", "concierto", "musik", "konzert")) or any(k in ch_low for k in ("mtv", "sol música", "m+ música")):
            types.add("music")

        if not types:
            if dur_m >= 80:
                types.add("movie")
            elif 20 <= dur_m <= 65:
                types.add("series" if (":" in raw_t or "-" in raw_t) else "show")
            else:
                types.add("show")

        genres = set()
        for gkey, kws in _GENRE_KEYWORDS_ES_DE.items():
            for kw in kws:
                if kw in comb:
                    genres.add(gkey)
                    break

        if not genres:
            if any(k in ch_low for k in ("comedy", "comedia")):
                genres.add("comedy")
            elif any(k in ch_low for k in ("action", "acción")):
                genres.add("action")
            elif any(k in ch_low for k in ("terror", "horror", "dark")):
                genres.add("horror")
            elif any(k in ch_low for k in ("drama", "emoción")):
                genres.add("drama")
            elif any(k in ch_low for k in ("scifi", "sci-fi", "syfy")):
                genres.add("scifi")
            elif any(k in ch_low for k in ("suspense", "thriller")):
                genres.add("thriller")
            elif "sports" in types:
                genres.add("action")
            elif "kids" in types:
                genres.add("family")

        return {
            "types": list(types),
            "genres": list(genres),
            "score": None,
            "origin": "deterministic",
        }

    def classify_batch_with_groq(self, events, lang_code="es", cancel_event=None):
        """
        Send up to 25 unique ambiguous titles in ONE single JSON prompt to the configured
        AI provider (Groq Cloud with model fallback, or Google Gemini).
        Persisted indefinitely unless auto-purge is explicitly enabled by user.
        """
        self._sync_ai_cache_path()
        now = time.time()
        ttl = self._ai_ttl_seconds()
        results = {}
        pending = []

        with self._lock:
            for ev in events:
                nt = self._title_cache_key(ev["title"])
                if not nt:
                    continue
                cached = self._ai_batch_cache.get(nt)
                if cached and (ttl <= 0 or (now - cached[0]) < ttl):
                    results[ev["id"]] = dict(cached[1])
                else:
                    pending.append((ev, nt))

        if not pending or (cancel_event and cancel_event.is_set()):
            return results

        provider = str(get_setting("ai_epg_provider", AI_PROVIDER_DISABLED) or AI_PROVIDER_DISABLED).lower()
        if provider == AI_PROVIDER_DISABLED:
            return results

        api_key = get_ai_api_key()
        if not api_key:
            return results

        chunk = pending[:25]
        items_payload = []
        id_to_nt = {}
        for ev, nt in chunk:
            id_to_nt[ev["id"]] = nt
            items_payload.append({
                "id": ev["id"],
                "ch": ev.get("ch_name", ""),
                "title": ev["title"],
                "desc": (ev.get("desc") or "")[:180],
            })

        sys_prompt = (
            "You are an expert TV guide classifier. Broadcast language hint: {}.\n"
            "Given an array of broadcast programs, classify each item strictly.\n"
            "Valid types: movie, series, show, talk, documentary, news, sports, kids, music.\n"
            "Valid genres (0 to 3): action, animation, comedy, crime, documentary, drama, family, fantasy, history, horror, music, mystery, romance, scifi, thriller, war, western, reality.\n"
            "Estimate rating (0.0 to 10.0) if well known, else null.\n"
            'Return ONLY JSON: {{"items": [{{"id": ..., "type": "...", "genres": [...], "rating": 7.4}}]}}'
        ).format(str(lang_code or "en"))
        user_payload_str = json.dumps({"programs": items_payload}, ensure_ascii=False)

        sess = self._get_http_session()
        raw_txt = ""
        origin_tag = "groq_batch"

        if provider.startswith("groq"):
            host = "api.groq.com"
            if GLOBAL_HOST_BREAKER.is_blocked(host):
                return results

            if provider == AI_PROVIDER_GROQ_GPT120B:
                candidates = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
            elif provider == AI_PROVIDER_GROQ_GPT20B:
                candidates = ["openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"]
            elif provider == AI_PROVIDER_GROQ_QWEN:
                candidates = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"]
            else:
                first = self._groq_working_model or "qwen/qwen3.8-27b"
                candidates = [first]
                for c in ("qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"):
                    if c not in candidates:
                        candidates.append(c)

            for cand_model in candidates:
                if cancel_event and cancel_event.is_set():
                    return results
                payload = {
                    "model": cand_model,
                    "temperature": 0.1,
                    "max_completion_tokens": 1400,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_payload_str},
                    ],
                }
                if "qwen" in cand_model:
                    payload["reasoning_effort"] = "none"
                    payload["reasoning_format"] = "hidden"
                elif "gpt-oss" in cand_model:
                    payload["reasoning_effort"] = "low"
                    payload["reasoning_format"] = "hidden"

                try:
                    r = sess.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                        json=payload,
                        timeout=(3.0, 8.0),
                        verify=False,
                    )
                    code = r.status_code
                    if code == 200:
                        GLOBAL_HOST_BREAKER.mark_ok(host)
                        self._groq_working_model = cand_model
                        data = r.json() or {}
                        raw_txt = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
                        r.close()
                        break
                    elif code in (400, 404, 429):
                        err_txt = r.text[:140]
                        r.close()
                        print("[XStreamityPVR][SmartFinder] Groq {} HTTP {}: {}".format(cand_model, code, err_txt))
                        continue
                    else:
                        print("[XStreamityPVR][SmartFinder] Groq HTTP {}: {}".format(code, r.text[:140]))
                        r.close()
                        break
                except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                    return results
                except Exception as e:
                    print("[XStreamityPVR][SmartFinder] Groq batch error ({}): {}".format(cand_model, e))
                    continue

        elif provider == AI_PROVIDER_GEMINI:
            host = "generativelanguage.googleapis.com"
            origin_tag = "gemini_batch"
            if GLOBAL_HOST_BREAKER.is_blocked(host):
                return results
            try:
                url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key=" + quote(api_key)
                r = sess.post(
                    url,
                    headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                    json={
                        "contents": [{"parts": [{"text": sys_prompt + "\n\n" + user_payload_str}]}],
                        "generationConfig": {
                            "temperature": 0.1,
                            "maxOutputTokens": 1400,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=(3.0, 9.0),
                    verify=False,
                )
                if r.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(host)
                    data = r.json() or {}
                    parts = (((data.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                    if parts:
                        raw_txt = parts[0].get("text", "")
                else:
                    print("[XStreamityPVR][SmartFinder] Gemini HTTP {}: {}".format(r.status_code, r.text[:140]))
                r.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return results
            except Exception as e:
                print("[XStreamityPVR][SmartFinder] Gemini batch error:", e)
                return results

        if not raw_txt:
            return results

        try:
            clean_json = re.sub(r"^```json\s*|\s*```$", "", raw_txt.strip(), flags=re.I)
            parsed = json.loads(clean_json).get("items") or []
            with self._lock:
                for p in parsed:
                    pid = p.get("id")
                    score_val = None
                    if p.get("rating") not in (None, ""):
                        try:
                            score_val = float(p["rating"])
                        except (TypeError, ValueError):
                            score_val = None
                    res_obj = {
                        "types": [str(p.get("type", "show")).lower()],
                        "genres": [str(g).lower() for g in (p.get("genres") or [])],
                        "score": score_val,
                        "origin": origin_tag,
                    }
                    results[pid] = res_obj
                    nt = id_to_nt.get(pid)
                    if nt:
                        self._ai_batch_cache[nt] = (now, res_obj)
                self._save_ai_cache()
        except Exception as e:
            print("[XStreamityPVR][SmartFinder] AI JSON parse error:", e)

        return results

    def match_criteria(self, item_props, selected_criteria):
        """
        Evaluate 4-state criteria against item properties.
        selected_criteria: dict of {key: "AND" | "OR" | "OPT"}
          - AND : Mandatory (MUST match all AND keys)
          - OR  : Group OR  (MUST match at least 1 OR key when any OR is selected)
          - OPT : Optional  (SHOULD boost — never filters out; marks is_full=True when matched)
        Returns (matched: bool, is_full: bool, matched_keys: list, score_label: str)
        """
        if not selected_criteria:
            return True, True, [], ""

        and_criteria = [k for k, mode in selected_criteria.items() if mode == "AND"]
        or_criteria = [k for k, mode in selected_criteria.items() if mode == "OR"]
        opt_criteria = [k for k, mode in selected_criteria.items() if mode == "OPT"]

        matched_keys = []
        item_types = set(item_props.get("types") or [])
        item_genres = set(item_props.get("genres") or [])
        item_score = item_props.get("score")

        def _test_single(k):
            if k in CONTENT_TYPE_MAP:
                return k in item_types
            if k in _GENRE_KEYWORDS_ES_DE:
                return k in item_genres
            if k == "rating_6":
                return item_score is not None and item_score >= 6.0
            if k == "rating_7":
                return item_score is not None and item_score >= 7.0
            if k == "rating_8":
                return item_score is not None and item_score >= 8.0
            return False

        # 1. Mandatory AND checks
        for k in and_criteria:
            if _test_single(k):
                matched_keys.append(k)
            else:
                return False, False, [], ""

        # 2. Group OR checks (at least 1 must match when any OR is selected)
        or_matched = []
        if or_criteria:
            or_matched = [k for k in or_criteria if _test_single(k)]
            if not or_matched:
                return False, False, [], ""
            matched_keys.extend(or_matched)

        # 3. Optional OPT boost checks (never filter out!)
        opt_matched = []
        if opt_criteria:
            opt_matched = [k for k in opt_criteria if _test_single(k)]
            matched_keys.extend(opt_matched)

        or_all = (len(or_matched) == len(or_criteria)) if or_criteria else True
        opt_all = (len(opt_matched) == len(opt_criteria)) if opt_criteria else True
        is_full = or_all and opt_all

        parts = []
        if and_criteria:
            parts.append("AND")
        if or_criteria:
            parts.append("Full OR" if or_all else "{}/{} OR".format(len(or_matched), len(or_criteria)))
        if opt_criteria:
            parts.append("+{}/{} OPT".format(len(opt_matched), len(opt_criteria)))

        score_lbl = "[{}]".format(" | ".join(parts)) if parts else "[ALL]"
        return True, is_full, matched_keys, score_lbl