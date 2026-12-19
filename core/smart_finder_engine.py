# -*- coding: utf-8 -*-
import difflib
import html
import json
import os
import re
import socket
import threading
import time
from datetime import datetime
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
    ETC_DIR,
    format_bytes,
    get_ai_api_key,
    get_cache_root_dir,
    get_effective_epg_language_code,
    get_setting,
)
from .ratings_manager import (
    STANDARD_GENRES,
    _decode_tmdb_key,
    clean_iptv_title,
    normalize_compare,
    strip_rating_prefix,
)
from .tv_guide_providers import (
    GLOBAL_HOST_BREAKER,
    infer_channel_region,
    normalize_channel_name,
)

# Content Type Taxonomy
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
    r"\b(?:el hormiguero|la revuelta|late motiv|talkshow|talk-show|die anstalt|late night|marx|maischberger|lanx)\b",
    re.IGNORECASE,
)

_GENRE_KEYWORDS_ES_DE = {
    "action": ("acción", "accion", "action", "aventura", "adventure", "abenteuer", "artes marciales", "policiaco"),
    "animation": ("animación", "animacion", "animation", "anime", "dibujos", "zeichentrick", "cartoon"),
    "comedy": ("comedia", "comedy", "komödie", "komodie", "humor", "sitcom", "divertido", "chistes"),
    "crime": ("crimen", "crime", "krimi", "policial", "policíaco", "policiaco", "asesinato", "investigación", "tatort"),
    "documentary": ("documental", "documentary", "doku", "reportaje", "naturaleza", "fauna", "historia"),
    "drama": ("drama", "dramático", "tragedia", "conflicto", "sentimientos", "emotivo"),
    "family": ("familiar", "family", "familie", "infantil", "niños", "para todos los públicos", "children"),
    "fantasy": ("fantasía", "fantasia", "fantasy", "magia", "mágico", "cuento"),
    "history": ("historia", "history", "histórico", "historisch", "siglo", "guerra mundial", "edad media"),
    "horror": ("terror", "horror", "miedo", "pesadilla", "sobrenatural", "zombi", "sangre"),
    "music": ("música", "musica", "music", "musik", "concierto", "musical", "canciones"),
    "mystery": ("misterio", "mystery", "enigma", "desaparición", "intriga"),
    "romance": ("romance", "romántica", "romantica", "romantic", "amor", "enamorados", "liebesfilm"),
    "scifi": ("ciencia ficción", "ciencia ficcion", "sci-fi", "scifi", "science fiction", "espacio", "futurista", "alien"),
    "thriller": ("thriller", "suspense", "tensión", "conspiración", "secuestro", "psicológico"),
    "war": ("bélico", "belico", "guerra", "war", "krieg", "soldados", "batalla"),
    "western": ("western", "oeste", "vaqueros", "cowboy"),
    "reality": ("reality", "concurso", "talent", "show", "supervivientes", "gran hermano", "masterchef"),
}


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
        self._ai_batch_cache = {}  # norm_title -> (timestamp, dict_result)
        self._ai_cache_file = os.path.join(get_cache_root_dir(), "smart_finder_ai_cache.json")
        self._load_ai_cache()

    def _load_ai_cache(self):
        if os.path.isfile(self._ai_cache_file):
            try:
                with open(self._ai_cache_file, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                now = time.time()
                # 24-hour cache for batch classifications
                self._ai_batch_cache = {
                    k: (v[0], v[1]) for k, v in raw.items() if (now - float(v[0])) < 86400
                }
            except Exception:
                self._ai_batch_cache = {}

    def _save_ai_cache(self):
        try:
            os.makedirs(os.path.dirname(self._ai_cache_file), exist_ok=True)
            with open(self._ai_cache_file + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self._ai_batch_cache, f, ensure_ascii=False)
            os.replace(self._ai_cache_file + ".tmp", self._ai_cache_file)
        except Exception:
            pass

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
        raw_t = str(title or "").strip()
        raw_d = str(desc or "").strip()
        dur_m = int(duration_sec or 0) // 60 if duration_sec else 0
        comb = html.unescape(raw_t + " " + raw_d).lower()
        ch_low = str(ch_name or "").lower()

        # 1. Content Type detection
        types = set()
        if _RE_SERIES_SIGNS.search(comb):
            types.add("series")
        if _RE_MOVIE_SIGNS.search(raw_t) or (dur_m >= 75 and any(k in ch_low for k in ("cine", "film", "movie", "hollywood", "action", "comedy"))):
            types.add("movie")
        if _RE_NEWS_SIGNS.search(comb) or any(k in ch_low for k in ("24h", "24 horas", "noticias", "news", "tagesschau", "info")):
            types.add("news")
        if _RE_SPORTS_SIGNS.search(comb) or any(k in ch_low for k in ("sport", "fútbol", "futbol", "laliga", "liga", "dazn", "bundesliga", "motogp", "golf")):
            types.add("sports")
        if _RE_DOC_SIGNS.search(comb) or any(k in ch_low for k in ("doku", "historia", "discovery", "nat geo", "odisea", "planet")):
            types.add("documentary")
        if _RE_TALK_SIGNS.search(comb):
            types.add("talk")
        if any(k in comb for k in ("infantil", "dibujos", "animación", "clan", "boing", "disney", "kika", "panda")):
            types.add("kids")
        if any(k in comb for k in ("música", "musica", "concierto", "mtv", "sol música")):
            types.add("music")

        # Fallback by duration & broadcast slot
        if not types:
            if dur_m >= 80:
                types.add("movie")
            elif dur_m in range(20, 65):
                types.add("series" if ":" in raw_t or "-" in raw_t else "show")
            else:
                types.add("show")

        # 2. Genre detection
        genres = set()
        for gkey, kws in _GENRE_KEYWORDS_ES_DE.items():
            if any(kw in comb for kw in kws):
                genres.add(gkey)

        # Infer genre from channel name if empty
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
        Send up to 20 unique ambiguous titles in ONE single JSON prompt to Groq Cloud.
        Caches results for 24 hours so tokens are never wasted.
        """
        api_key = get_ai_api_key()
        if not api_key or (cancel_event and cancel_event.is_set()):
            return {}
        host = "api.groq.com"
        if GLOBAL_HOST_BREAKER.is_blocked(host):
            return {}

        now = time.time()
        results = {}
        pending = []

        with self._lock:
            for ev in events:
                nt = normalize_compare(ev["title"])
                cached = self._ai_batch_cache.get(nt)
                if cached and (now - cached[0]) < 86400:
                    results[ev["id"]] = cached[1]
                else:
                    pending.append(ev)

        if not pending:
            return results

        chunk = pending[:20]
        items_payload = []
        for it in chunk:
            items_payload.append({
                "id": it["id"],
                "ch": it.get("ch_name", ""),
                "title": it["title"],
                "desc": (it.get("desc") or "")[:180],
            })

        sys_prompt = (
            "You are an expert TV guide classifier. Given an array of broadcast programs, classify each item strictly.\n"
            "Valid types: movie, series, show, talk, documentary, news, sports, kids, music.\n"
            "Valid genres (0 to 3): action, animation, comedy, crime, documentary, drama, family, fantasy, history, horror, music, mystery, romance, scifi, thriller, war, western, reality.\n"
            "Estimate rating (0.0 to 10.0) if known, else null.\n"
            "Return ONLY JSON: {\"items\": [{\"id\": ..., \"type\": \"...\", \"genres\": [...], \"rating\": 7.4}]}"
        )

        sess = self._get_http_session()
        try:
            r = sess.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                json={
                    "model": "qwen/qwen3.8-27b",
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": json.dumps({"programs": items_payload}, ensure_ascii=False)},
                    ],
                },
                timeout=(3.0, 6.5),
                verify=False,
            )
            if r.status_code == 200:
                GLOBAL_HOST_BREAKER.mark_ok(host)
                data = r.json() or {}
                raw_txt = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
                parsed = json.loads(raw_txt).get("items") or []
                with self._lock:
                    for p in parsed:
                        pid = p.get("id")
                        res_obj = {
                            "types": [p.get("type", "show")],
                            "genres": p.get("genres", []),
                            "score": float(p["rating"]) if p.get("rating") else None,
                            "origin": "groq_batch",
                        }
                        results[pid] = res_obj
                        for orig in chunk:
                            if orig["id"] == pid:
                                self._ai_batch_cache[normalize_compare(orig["title"])] = (now, res_obj)
                                break
                    self._save_ai_cache()
            r.close()
        except Exception as e:
            print("[XStreamityPVR][SmartFinder] Groq batch error:", e)

        return results

    def match_criteria(self, item_props, selected_criteria):
        """
        Evaluate criteria against item properties.
        selected_criteria: dict of {key: "AND" | "OR"}
        item_props: dict with 'types' (set), 'genres' (set), 'score' (float or None)
        Returns (matched: bool, is_full_and: bool, matched_keys: list, score_label: str)
        """
        if not selected_criteria:
            return True, True, [], ""

        and_criteria = {k: mode for k, mode in selected_criteria.items() if mode == "AND"}
        or_criteria = {k: mode for k, mode in selected_criteria.items() if mode == "OR"}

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

        # 1. AND criteria must ALL pass
        for k in and_criteria:
            if _test_single(k):
                matched_keys.append(k)
            else:
                return False, False, [], ""

        # 2. OR criteria: if any are defined, at least one must pass
        if or_criteria:
            or_matched = [k for k in or_criteria if _test_single(k)]
            matched_keys.extend(or_matched)
            if not or_matched:
                return False, False, [], ""
            is_full = len(or_matched) == len(or_criteria)
            score_lbl = "[{}/{} OR]".format(len(or_matched), len(or_criteria)) if not is_full else "[Full OR]"
            return True, is_full and not and_criteria, matched_keys, score_lbl

        return True, True, matched_keys, "[AND]"