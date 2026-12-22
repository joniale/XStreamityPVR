# -*- coding: utf-8 -*-
import base64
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
from datetime import datetime, timedelta
from urllib.parse import quote, quote_plus

import requests
from requests.adapters import HTTPAdapter
import urllib3.util.connection as urllib3_cn

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from .media_cache import MediaCacheManager
from .pvr_config import (
    AI_PROVIDER_DISABLED,
    AI_PROVIDER_GEMINI,
    AI_PROVIDER_GROQ_GPT120B,
    AI_PROVIDER_GROQ_GPT20B,
    AI_PROVIDER_GROQ_QWEN,
    DESC_SOURCE_FA,
    DESC_SOURCE_IMDB,
    DESC_SOURCE_RT,
    DESC_SOURCE_TMDB,
    EPG_GAPFILL_DISABLED,
    ETC_DIR,
    HDD_CACHE_DIR,
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    USB_DIR,
    format_bytes,
    get_ai_api_key,
    get_cache_root_dir,
    get_effective_epg_language_code,
    get_mdblist_api_key,
    get_omdb_api_key,
    get_setting,
)
from .ratings_manager import (
    _decode_tmdb_key,
    clean_iptv_title,
    get_current_xstreamity_language_param,
    normalize_compare,
)
from .tv_guide_providers import GLOBAL_HOST_BREAKER, TVGuideRepository, infer_channel_region

try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"

CACHE_VERSION = 11
MAX_SHOWS_CAP = 500
MAX_EPISODES_CAP = 1500
MAX_ALIASES_CAP = 1500
LIVE_INFO_TTL_PARTIAL = 900
ACCESS_FLUSH_THRESHOLD = 10

_LANG_FULL_NAMES = {
    "es": "Spanish (Español)",
    "de": "German (Deutsch)",
    "en": "English",
    "fr": "French (Français)",
    "it": "Italian (Italiano)",
    "pt": "Portuguese (Português)",
    "nl": "Dutch (Nederlands)",
    "pl": "Polish (Polski)",
    "tr": "Turkish (Türkçe)",
    "ru": "Russian",
}

_STOPWORDS = {
    "about", "after", "again", "their", "there", "these", "those", "where", "which", "while",
    "would", "could", "should", "being", "through", "between", "under", "against", "before",
    "during", "without", "within", "along", "across", "behind", "beyond", "since", "until",
    "because", "though", "first", "second", "third", "young", "story", "world", "years",
    "sobre", "entre", "desde", "hasta", "contra", "hacia", "según", "segun", "donde", "cuando",
    "quien", "todos", "todas", "tiene", "hacer", "puede", "pueden", "después", "despues",
    "antes", "ahora", "mientras", "durante", "historia", "mundo", "joven", "película", "serie",
    "durch", "unter", "gegen", "zwischen", "während", "wahrend", "nachdem", "bevor", "sowie",
    "einem", "einen", "einer", "seine", "seiner", "ihrem", "ihren", "ihrer", "werden", "wurde",
}

_GENERIC_TITLE_WORDS = {
    "the", "and", "for", "with", "from", "into", "that", "this", "die", "der", "das", "ein", "eine",
    "und", "von", "mit", "fur", "für", "bei", "aus", "las", "los", "una", "uno", "del", "con", "por",
    "para", "king", "kings", "queen", "queens", "deal", "deals", "bros", "brothers", "house", "home",
    "world", "life", "time", "love", "night", "nights", "day", "days", "show", "shows", "team",
    "club", "city", "live", "news", "sport", "sports", "family", "money", "gold", "star", "stars",
    "mega", "super", "best", "real", "true", "lost", "dark", "dead", "wild", "fast", "big", "new",
    "neue", "neuen", "lager", "drama", "dramen", "chaos", "dicke", "zeit", "menschen", "welt",
    "leben", "liebe", "nacht", "story", "stories", "tales", "special", "extra", "series", "serie",
    "film", "movie", "movies", "episode", "folge", "part", "teil", "staffel", "season", "chapter",
}

_RE_LEADING_ARTICLE = re.compile(
    r"^(?:the|a|an|der|die|das|el|la|los|las|un|una|le|les|il|lo|gli|ein|eine)\s+",
    re.IGNORECASE,
)

_RE_TITLE_RELEASE_YEAR = re.compile(
    r"(?:[\(\[]\s*(18\d{2}|19\d{2}|20\d{2})\s*[\)\]]|[-–]\s*(18\d{2}|19\d{2}|20\d{2})\s*$)"
)
_RE_DESC_PAREN_YEAR = re.compile(
    r"\((?:[^()]{0,36}[,/;\s])?(19\d{2}|20\d{2})(?:\s*[,/;]\s*\d{2,3}\s*min\.?)?\)",
    re.IGNORECASE,
)
_RE_DESC_LABEL_YEAR = re.compile(
    r"(?<!en el )(?<!in the )(?<!im )(?<!von )(?<!anno )(?<!del )"
    r"\b(?:año|year|jahr|erscheinungsjahr|release\s*year|producción|produktion|usa|us|uk|gb|de|es|fr|it|ca|jp|kr|au)"
    r"\s*[:/,]\s*(19\d{2}|20\d{2})\b",
    re.IGNORECASE,
)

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
    re.compile(r"\bS(\d{1,2})\s*[.\-_x/]?\s*E(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bT(\d{1,2})\s*[.\-_x/]?\s*[EC](\d{1,3})\b", re.IGNORECASE),
    re.compile(
        r"\b(?:season|series|temporada|staffel|st\.?)\s*(\d{1,2})\s*[,.\-/|]?\s*"
        r"(?:episode|ep\.?|episodio|cap[ií]tulo|cap\.?|folge|flg\.?)\s*(\d{1,3})\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?<!\d)(\d{1,2})\s*[x×]\s*(\d{1,3})(?!\d)", re.IGNORECASE),
]
_RE_EP_ONLY = re.compile(
    r"\b(?:episode|ep\.?|episodio|cap[ií]tulo|cap\.?|folge|flg\.?|part|pt\.?|parte|teil)\s*(\d{1,4})\b",
    re.IGNORECASE,
)
_RE_XMLTV_NS = re.compile(r"^\s*(\d+)\s*\.\s*(\d+)\s*(?:\.\s*\d*(?:/\d+)?)?\s*$")

_RE_NEWS_KEYWORDS = re.compile(
    r"\b(?:telediario|informativo[s]?|noticias|tagesschau|tagesthemen|heute\s*journal|heute\b|nachtmagazin|"
    r"al rojo vivo|la hora de la 1|espejo p[uú]blico|el programa de|las ma[ñn]anas|zdf[- ]mittagsmagazin|"
    r"ard[- ]morgenmagazin|morgenmagazin|el tiempo|wetter|sportstudio|el chiringuito|deporteplus|bbc news|cnn|euronews)\b",
    re.IGNORECASE,
)
_RE_SPORTS_KEYWORDS = re.compile(
    r"\b(?:f[uú]tbol|fu[sß]ball|bundesliga|champions league|premier league|la\s*liga|liga\s+(?:ea|hypermotion|endesa)|"
    r"copa del rey|dfb[- ]pokal|grand prix|f[oó]rmula\s*1|formula\s*1|motogp|roland garros|wimbledon|nba|nfl|nhl|acb)\b",
    re.IGNORECASE,
)
_RE_ANIMATION_HINT = re.compile(
    r"\b(?:animaci[oó]n|animation|animated|anime|cartoon|dibujos|zeichentrick|trickfilm|pixar|dreamworks)\b",
    re.IGNORECASE,
)


def _norm_no_article(text):
    norm = normalize_compare(text or "")
    return _RE_LEADING_ARTICLE.sub("", norm).strip() or norm


def _title_sim(a, b):
    na = normalize_compare(a or "")
    nb = normalize_compare(b or "")
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sa = _norm_no_article(na)
    sb = _norm_no_article(nb)
    if sa == sb:
        return 1.0
    return max(
        difflib.SequenceMatcher(None, na, nb).ratio(),
        difflib.SequenceMatcher(None, sa, sb).ratio(),
    )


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


def _dedupe_titles(titles):
    out = []
    seen = set()
    for t in (titles or []):
        s = str(t or "").strip()
        if not s:
            continue
        k = normalize_compare(s)
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out


def _expand_ai_title_variants(ai_res, include_show=False):
    if not ai_res:
        return []
    keys = ("original_title", "english_title", "show_title") if include_show else ("original_title", "english_title")
    out = []
    for k in keys:
        raw = str(ai_res.get(k) or "").strip()
        if not raw:
            continue
        out.append(raw)
        if ":" in raw:
            head = raw.split(":", 1)[0].strip()
            if len(head) >= 3:
                out.append(head)
        if " - " in raw:
            head = raw.split(" - ", 1)[0].strip()
            if len(head) >= 3:
                out.append(head)
    return _dedupe_titles(out)


def _is_generic_word_collision(query_title, candidate_title):
    sa = _norm_no_article(query_title)
    sb = _norm_no_article(candidate_title)
    if not sa or not sb or sa == sb:
        return False
    ta = {t for t in sa.split() if len(t) >= 3}
    tb = {t for t in sb.split() if len(t) >= 3}
    shared = ta & tb
    if not shared:
        return False
    non_generic = shared - _GENERIC_TITLE_WORDS
    return len(non_generic) == 0 and _title_sim(query_title, candidate_title) < 0.72


def _is_pure_aka_candidate(query_titles, cand_name):
    """
    Return True when Cinemeta returned cand_name despite ZERO shared words
    with query_titles — indicating an exact IMDb official AKA lookup (e.g.
    'Inspector Barnaby' -> 'Midsomer Murders') rather than loose keyword
    matching (e.g. 'Die Restposten-Kings' -> 'Velocity Kings').
    """
    cand_norm = _norm_no_article(cand_name)
    if not cand_norm:
        return False
    cand_tokens = {t for t in cand_norm.split() if len(t) >= 3 and t not in _STOPWORDS}
    if not cand_tokens:
        return False
    for qt in (query_titles or []):
        if _is_generic_word_collision(qt, cand_name):
            return False
        q_norm = _norm_no_article(qt)
        q_tokens = {t for t in q_norm.split() if len(t) >= 3 and t not in _STOPWORDS}
        if q_tokens & cand_tokens:
            return False
        if any((t in cand_norm) for t in q_tokens if len(t) >= 4):
            return False
    return True


def _is_direct_title_match(query_title, candidate_title):
    if not query_title or not candidate_title:
        return False
    sa = _norm_no_article(query_title)
    sb = _norm_no_article(candidate_title)
    if not sa or not sb:
        return False
    if sa == sb:
        return True
    sim = _title_sim(query_title, candidate_title)
    if sim >= 0.78:
        return True
    short, long_s = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if len(short) >= 6 and short in long_s and sim >= 0.60:
        short_toks = [t for t in short.split() if len(t) >= 3]
        distinctive = [t for t in short_toks if t not in _GENERIC_TITLE_WORDS]
        if distinctive:
            return True
    return False


def _year_matches_release_info(query_year, rel_str, media_type="movie"):
    q_str = str(query_year or "").strip()[:4]
    if not (len(q_str) == 4 and q_str.isdigit()):
        return 0.0, True
    qy = int(q_str)
    rel = str(rel_str or "").strip()
    if not rel:
        return 0.0, True

    m_range = re.search(r"(\d{4})\s*[-–—]\s*(\d{4})?", rel)
    if media_type == "tv" and m_range:
        start_y = int(m_range.group(1))
        end_y = int(m_range.group(2)) if m_range.group(2) else (datetime.now().year + 1)
        if (start_y - 1) <= qy <= (end_y + 1):
            return 0.35, True
        if qy < (start_y - 1):
            return -0.45, False
        return -0.20, (qy <= end_y + 5)

    ym = re.search(r"(\d{4})", rel)
    if not ym:
        return 0.0, True
    cy = int(ym.group(1))

    if media_type == "tv":
        if qy < (cy - 1):
            return -0.45, False
        if abs(qy - cy) <= 1:
            return 0.35, True
        if qy > cy and (qy - cy) <= 35:
            return 0.15, True
        return 0.0, True

    diff_y = abs(qy - cy)
    if diff_y <= 1:
        return 0.35, True
    if diff_y >= 3:
        return -0.45, False
    return 0.0, True


def _parse_runtime_minutes(raw):
    if raw is None or raw == "":
        return 0
    if isinstance(raw, (int, float)):
        val = int(raw)
        return val if 1 <= val <= 600 else 0
    s = str(raw).strip().lower()
    if not s:
        return 0
    mh = re.match(r"^(\d{1,2})\s*h(?:\s*(\d{1,2})\s*m)?", s)
    if mh:
        return int(mh.group(1)) * 60 + int(mh.group(2) or 0)
    mc = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", s)
    if mc:
        return int(mc.group(1)) * 60 + int(mc.group(2))
    mm = re.search(r"(\d{1,3})", s)
    if mm:
        val = int(mm.group(1))
        return val if 1 <= val <= 600 else 0
    return 0


def _runtime_compat_score(runtime_min, broadcast_dur_min):
    rt = int(runtime_min or 0)
    bd = int(broadcast_dur_min or 0)
    if rt <= 0 or bd <= 0:
        return 0.0
    diff = bd - rt
    if -5 <= diff <= 20:
        return 0.28
    if 20 < diff <= 35:
        return 0.08
    if diff > 35:
        return -0.28
    if diff < -10:
        return -0.35
    return 0.0


def _people_overlap(ref_people, cand_people):
    if not ref_people or not cand_people:
        return 0

    def _surnames(txt):
        out = set()
        for part in re.split(r"[,;/|\n]+", str(txt or "")):
            toks = [t for t in normalize_compare(part).split() if len(t) >= 4]
            if toks:
                out.add(toks[-1])
        return out

    rset = _surnames(ref_people)
    cset = _surnames(cand_people)
    if not rset or not cset:
        return 0
    return len(rset & cset)


def _extract_tokens(text):
    norm = normalize_compare(text or "")
    return {t for t in norm.split() if len(t) >= 5 and t not in _STOPWORDS and not t.isdigit()}


def _description_overlap_score(ref_desc, cand_desc):
    if not ref_desc or not cand_desc:
        return 0
    t_ref = _extract_tokens(ref_desc)
    t_cand = _extract_tokens(cand_desc)
    if not t_ref or not t_cand:
        return 0
    return len(t_ref & t_cand)


def _extract_proper_nouns(text):
    out = set()
    for m in re.finditer(r"\b([A-ZÄÖÜÁÉÍÓÚÑ][a-zäöüßáéíóúñ]{3,})\b", str(text or "")):
        w = normalize_compare(m.group(1))
        if w and len(w) >= 4 and w not in _STOPWORDS and w not in _GENERIC_TITLE_WORDS:
            out.add(w)
    return out


def _extract_person_bigrams(text):
    names = []
    for m in re.finditer(r"\b([A-ZÄÖÜÁÉÍÓÚÑ][a-zäöüßáéíóúñ]{2,})\s+([A-ZÄÖÜÁÉÍÓÚÑ][a-zäöüßáéíóúñ]{2,})\b", str(text or "")):
        w1 = normalize_compare(m.group(1))
        w2 = normalize_compare(m.group(2))
        if w1 in _GENERIC_TITLE_WORDS or w2 in _GENERIC_TITLE_WORDS:
            continue
        if w1 in _STOPWORDS or w2 in _STOPWORDS:
            continue
        names.append("{} {}".format(w1, w2))
    return names


def _verify_translated_hit(result, parsed_orig, orig_epg_desc, broadcast_dur_min=0, ai_res=None):
    if not result:
        return False, "empty"
    r_kind = str(result.get("kind") or "")
    if r_kind not in ("movie", "series", "episode"):
        return False, "non_media"

    m_type = "tv" if r_kind in ("series", "episode") else "movie"
    query_raw = str(parsed_orig.get("clean_title") or "").strip()
    cand_disp = str(result.get("display_title") or "").strip()
    cand_orig = str(result.get("original_title") or "").strip()

    ai_title_variants = _expand_ai_title_variants(ai_res, include_show=False)
    strong_ai_title_hit = any(
        _title_sim(t, cand_disp) >= 0.85 or (cand_orig and _title_sim(t, cand_orig) >= 0.85)
        for t in ai_title_variants
    )

    if _people_overlap(parsed_orig.get("cast", ""), result.get("cast", "")) > 0:
        return True, "cast_match"
    if _people_overlap(parsed_orig.get("director", ""), result.get("director", "")) > 0:
        return True, "director_match"

    ref_nouns = _extract_proper_nouns(orig_epg_desc)
    db_blob = "{} {} {} {}".format(
        result.get("series_overview") or "",
        result.get("episode_overview") or "",
        result.get("_default_overview") or "",
        result.get("_imdb_desc") or "",
    )
    db_tokens = set(normalize_compare(db_blob).split())
    noun_hits = len(ref_nouns & db_tokens)

    res_cast = str(result.get("cast", "") or "").strip()
    epg_persons = _extract_person_bigrams(orig_epg_desc)
    person_hit = False
    if epg_persons and (res_cast or db_blob):
        cast_norm = normalize_compare(res_cast)
        db_norm = normalize_compare(db_blob)
        person_hit = any(p in cast_norm or p in db_norm for p in epg_persons)
        if person_hit:
            return True, "epg_person_match"

    orig_cast = str(parsed_orig.get("cast", "") or "").strip()
    orig_dir = str(parsed_orig.get("director", "") or "").strip()
    if m_type == "movie":
        if orig_cast and res_cast and _people_overlap(orig_cast, res_cast) == 0:
            return False, "cast_conflict"
        if orig_dir and result.get("director") and _people_overlap(orig_dir, result.get("director", "")) == 0:
            return False, "director_conflict"
    else:
        if orig_cast and res_cast and _people_overlap(orig_cast, res_cast) == 0 and noun_hits < 1:
            if not strong_ai_title_hit and not result.get("_from_imdb_aka"):
                return False, "tv_cast_conflict"

    if epg_persons and res_cast and not person_hit and noun_hits < 2:
        if m_type == "movie" or (not strong_ai_title_hit and not result.get("_from_imdb_aka")):
            return False, "epg_person_mismatch"

    if noun_hits >= 2:
        return True, "proper_noun_overlap({})".format(noun_hits)

    orig_year = str(parsed_orig.get("year") or "").strip()[:4]
    has_explicit_year = bool(len(orig_year) == 4 and orig_year.isdigit())
    _yb, yr_ok = _year_matches_release_info(orig_year, result.get("year", ""), media_type=m_type)
    if has_explicit_year and not yr_ok:
        return False, "year_mismatch"

    if _is_generic_word_collision(query_raw, cand_disp):
        return False, "generic_word_collision"

    r_rt = int(result.get("_runtime_min") or _parse_runtime_minutes(result.get("duration_text")))
    dur_diff = (broadcast_dur_min - r_rt) if (r_rt > 0 and broadcast_dur_min > 0) else 0
    movie_dur_ok = (r_rt <= 0 or broadcast_dur_min <= 0 or (-22 <= dur_diff <= 45))

    if m_type == "movie" and has_explicit_year and yr_ok and movie_dur_ok:
        return True, "year_and_runtime"

    if r_kind == "episode" and has_explicit_year and yr_ok and parsed_orig.get("season") and parsed_orig.get("episode") and result.get("episode_overview"):
        return True, "episode_and_year"

    if result.get("_from_imdb_aka") and (m_type == "tv" or movie_dur_ok):
        return True, "imdb_aka_match"

    if ai_res and strong_ai_title_hit:
        ai_year = str(ai_res.get("year") or "").strip()[:4]
        ai_imdb = str(ai_res.get("imdb_id") or "").strip()
        cand_imdb = str(result.get("imdb_id") or "").strip()
        if ai_imdb.startswith("tt") and cand_imdb == ai_imdb:
            return True, "ai_imdb_and_title"
        if ai_year.isdigit():
            _ayb, ai_yr_ok = _year_matches_release_info(ai_year, result.get("year", ""), media_type=m_type)
            if not ai_yr_ok:
                return False, "ai_year_mismatch"
            if m_type == "movie" and movie_dur_ok:
                return True, "ai_title_year_runtime"
            if m_type == "tv":
                return True, "ai_tv_title_and_year"
        elif m_type == "tv":
            return True, "ai_tv_translated_title"
        elif m_type == "movie" and movie_dur_ok and r_rt > 0 and broadcast_dur_min >= 50:
            return True, "ai_movie_title_and_runtime"

    return False, "insufficient_ground_truth(rt={},bd={},y={})".format(r_rt, broadcast_dur_min, result.get("year", ""))


def _extract_confident_release_year(raw_title, raw_desc):
    mt = _RE_TITLE_RELEASE_YEAR.search(str(raw_title or ""))
    if mt:
        return mt.group(1) or mt.group(2) or ""

    head = str(raw_desc or "")[:500]
    mp = _RE_DESC_PAREN_YEAR.search(head)
    if mp:
        yr = int(mp.group(1))
        if 1915 <= yr <= datetime.now().year + 1:
            return str(yr)

    ml = _RE_DESC_LABEL_YEAR.search(head)
    if ml:
        yr = int(ml.group(1))
        if 1915 <= yr <= datetime.now().year + 1:
            return str(yr)

    return ""


def _extract_se_from_text(text):
    if not text:
        return None, None
    for idx, pat in enumerate(_EP_PATTERNS):
        for m in pat.finditer(text):
            try:
                s = int(m.group(1))
                e = int(m.group(2))
                if idx == 3 and (s, e) in ((16, 9), (4, 3), (16, 10)):
                    continue
                if 1 <= s <= 60 and 1 <= e <= 999:
                    return s, e
            except Exception:
                continue
    m_ep = _RE_EP_ONLY.search(text)
    if m_ep:
        try:
            e = int(m_ep.group(1))
            if 1 <= e <= 5000:
                return None, e
        except Exception:
            pass
    return None, None


def parse_live_epg_context(epg_title, epg_desc="", epg_genre="", ep_num_hint="", ep_num_sys="", year_hint="", director_hint="", cast_hint=""):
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

    season, episode = _extract_se_from_text(work_title)
    if season is None and episode is None:
        season, episode = _extract_se_from_text(raw_desc[:500])

    if season is None and episode is None and ep_num_hint:
        season, episode = _extract_se_from_text(str(ep_num_hint))
        if season is None and episode is None:
            m_ns = _RE_XMLTV_NS.match(str(ep_num_hint))
            if m_ns:
                try:
                    a = int(m_ns.group(1))
                    b = int(m_ns.group(2))
                    sys_low = str(ep_num_sys or "").strip().lower()
                    if sys_low == "xmltv_ns" or a == 0 or b == 0:
                        season = a + 1
                        episode = b + 1
                    else:
                        season = a
                        episode = b
                except Exception:
                    pass

    if (season is not None or episode is not None) and kind == "unknown":
        kind = "episode"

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

    year = str(year_hint or "").strip()[:4]
    if not (len(year) == 4 and year.isdigit()):
        year = _extract_confident_release_year(raw_title, raw_desc)

    orig_title = ""
    om = re.search(r"(?:t[ií]tulo original|originaltitel|original title)\s*:\s*([^\n\.;]+)", raw_desc, re.IGNORECASE)
    if om:
        orig_title = om.group(1).strip()

    director = str(director_hint or "").strip()[:120]
    if not director:
        dm = re.search(r"(?:director|direcci[oó]n|dir\.?|regie)\s*:\s*([^\n\.]+)", raw_desc, re.IGNORECASE)
        if dm:
            director = dm.group(1).strip()[:120]

    cast = str(cast_hint or "").strip()[:220]
    if not cast:
        cm = re.search(r"(?:reparto|int[eé]rpretes|actores|darsteller|starring|cast|mit)\s*:\s*([^\n]+)", raw_desc, re.IGNORECASE)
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
        "english_title": "",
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

    os_n, oe_n = _extract_se_from_text(ot + "\n" + od[:250])
    if os_n is not None or oe_n is not None:
        gs_n, ge_n = _extract_se_from_text(at + "\n" + ast + "\n" + ad[:250])
        if (gs_n is not None and os_n is not None and gs_n != os_n) or (ge_n is not None and oe_n is not None and ge_n != oe_n):
            return False

    sim = _title_sim(clean_iptv_title(ot), clean_iptv_title(at))
    same_show = sim >= 0.62
    if not same_show:
        return False

    orig_score = (1 if ot else 0) + len(od)
    alt_score = (
        (1 if at else 0)
        + len(ad)
        + (40 if ast and ast.lower() not in ot.lower() else 0)
        + (30 if guide_hit.get("ep_num") else 0)
        + (25 if guide_hit.get("year") else 0)
        + (25 if guide_hit.get("director") or guide_hit.get("cast") else 0)
        + (20 if guide_hit.get("icon") else 0)
    )
    if len(ad) >= len(od) + 15:
        return True
    if not od and (ad or ast or guide_hit.get("ep_num") or guide_hit.get("year")):
        return True
    if alt_score > orig_score + 35:
        return True
    return False


def _strip_html(text):
    t = re.sub(r"<[^>]+>", " ", str(text or ""))
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def _safe_fut_result(fut, default=None):
    if fut is None:
        return default
    try:
        return fut.result()
    except Exception as e:
        print("[XStreamityPVR][LiveEnricher] Future error:", e)
        return default


def _check_det_matches_ai(result, ai_res, parsed, raw_epg_text, broadcast_dur_min=0):
    reasons = []
    res_kind = str(result.get("kind") or "")
    if res_kind not in ("movie", "series", "episode"):
        return True, reasons

    m_type = "tv" if res_kind in ("series", "episode") else "movie"
    res_disp = str(result.get("display_title") or "").strip()
    res_orig = str(result.get("original_title") or "").strip()
    res_year = str(result.get("year") or "").strip()
    res_dir = str(result.get("director") or "").strip()
    res_cast = str(result.get("cast") or "").strip()
    res_imdb = str(result.get("imdb_id") or "").strip()
    res_genres = str(result.get("genres") or "").strip()
    res_rt = int(result.get("_runtime_min") or _parse_runtime_minutes(result.get("duration_text")))

    ai_type_raw = str((ai_res or {}).get("type") or "").lower()
    ai_m_type = ""
    if any(k in ai_type_raw for k in ("series", "tv", "show", "episode")):
        ai_m_type = "tv"
    elif any(k in ai_type_raw for k in ("movie", "film", "cine")):
        ai_m_type = "movie"

    ai_year = str((ai_res or {}).get("year") or "").strip()[:4]
    ai_dir = str((ai_res or {}).get("director") or "").strip()
    ai_cast = str((ai_res or {}).get("cast") or "").strip()
    ai_imdb = str((ai_res or {}).get("imdb_id") or "").strip()
    ai_genres = str((ai_res or {}).get("genres") or "").strip()
    ai_syn = str((ai_res or {}).get("synopsis") or "").strip()

    type_conflict = bool(ai_m_type and ai_m_type != m_type)
    if type_conflict:
        reasons.append("type({}!={})".format(m_type, ai_m_type))

    title_conflict = False
    ai_cands = _expand_ai_title_variants(ai_res, include_show=True)
    if parsed.get("clean_title"):
        ai_cands.append(parsed["clean_title"])
    if ai_cands and res_disp:
        max_t_sim = max(
            max(_title_sim(t, res_disp), _title_sim(t, res_orig) if res_orig else 0.0)
            for t in ai_cands
        )
        gen_coll = any(_is_generic_word_collision(t, res_disp) for t in ai_cands if t)
        if gen_coll or (max_t_sim < 0.60 and not result.get("_from_imdb_aka")):
            db_blob = "{} {} {}".format(
                result.get("series_overview") or "",
                result.get("_default_overview") or "",
                result.get("_imdb_desc") or "",
            )
            has_gt = (
                _people_overlap(parsed.get("cast", ""), res_cast) > 0
                or _people_overlap(parsed.get("director", ""), res_dir) > 0
                or _description_overlap_score(raw_epg_text, db_blob) >= 2
            )
            if not has_gt:
                title_conflict = True
                reasons.append("title_mismatch({} vs sim={:.2f})".format(res_disp[:24], max_t_sim))

    year_conflict = False
    ref_year = parsed.get("year") or ai_year
    if ref_year and res_year:
        _yb, yr_ok = _year_matches_release_info(ref_year, res_year, media_type=m_type)
        if not yr_ok:
            year_conflict = True
            reasons.append("year({}!={})".format(res_year, ref_year))

    dir_conflict = False
    if m_type == "movie":
        ref_dir = parsed.get("director") or ai_dir
        if ref_dir and res_dir and _people_overlap(ref_dir, res_dir) == 0:
            dir_conflict = True
            reasons.append("director({}!={})".format(res_dir[:20], ref_dir[:20]))

    cast_conflict = False
    ref_cast = parsed.get("cast") or ai_cast
    if m_type == "movie" and ref_cast and res_cast and _people_overlap(ref_cast, res_cast) == 0:
        cast_conflict = True
        reasons.append("cast_mismatch")

    rt_conflict = False
    if m_type == "movie" and broadcast_dur_min >= 70 and res_rt > 0:
        diff = broadcast_dur_min - res_rt
        if diff > 35 or diff < -22:
            rt_conflict = True
            reasons.append("runtime({}m vs slot {}m)".format(res_rt, broadcast_dur_min))

    anim_conflict = False
    if m_type == "movie" and _RE_ANIMATION_HINT.search(res_genres):
        ctx_blob = "{} {} {}".format(raw_epg_text or "", ai_genres, ai_syn)
        if not _RE_ANIMATION_HINT.search(ctx_blob):
            anim_conflict = True
            reasons.append("unexpected_animation")

    imdb_conflict = bool(
        ai_imdb.startswith("tt")
        and res_imdb.startswith("tt")
        and ai_imdb != res_imdb
        and (type_conflict or title_conflict or year_conflict or dir_conflict or cast_conflict or rt_conflict or anim_conflict)
    )
    if imdb_conflict:
        reasons.append("imdb({}!={})".format(res_imdb, ai_imdb))

    bad = (
        type_conflict
        or title_conflict
        or year_conflict
        or (dir_conflict and cast_conflict)
        or (rt_conflict and (dir_conflict or cast_conflict or anim_conflict or imdb_conflict))
        or (anim_conflict and (dir_conflict or cast_conflict))
    )
    return (not bad), reasons


def fetch_xtream_short_epg(player_api, stream_id, serveroffset=0, timeout=(3.5, 5.5)):
    if not player_api or not stream_id:
        return None
    url = "{}&action=get_short_epg&stream_id={}&limit=3".format(player_api, stream_id)
    try:
        r = requests.get(
            url,
            headers={"User-Agent": _UA},
            timeout=timeout,
            verify=False,
        )
        if r.status_code != 200:
            r.close()
            return None
        listings = (r.json() or {}).get("epg_listings") or []
        r.close()
    except Exception:
        return None

    shift = int(serveroffset or 0)
    parsed = []
    fmts = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H-%M-%S", "%Y-%m-%d-%H:%M:%S")
    for row in listings:
        try:
            t_raw = row.get("title", "")
            d_raw = row.get("description", "")
            title = base64.b64decode(t_raw).decode("utf-8", "ignore").strip() if t_raw else ""
            desc = base64.b64decode(d_raw).decode("utf-8", "ignore").strip() if d_raw else ""
            s_str = row.get("start", "")
            e_str = row.get("end", row.get("stop", ""))
            s_dt = None
            e_dt = None
            for fmt in fmts:
                if not s_dt and s_str:
                    try:
                        s_dt = datetime.strptime(s_str, fmt) + timedelta(hours=shift)
                    except Exception:
                        pass
                if not e_dt and e_str:
                    try:
                        e_dt = datetime.strptime(e_str, fmt) + timedelta(hours=shift)
                    except Exception:
                        pass
            if s_dt and e_dt and title:
                parsed.append({
                    "title": title,
                    "desc": desc,
                    "start_ts": s_dt.timestamp(),
                    "end_ts": e_dt.timestamp(),
                })
        except Exception:
            continue

    if not parsed:
        return None
    now = time.time()
    cur = None
    nxt = None
    for i, ev in enumerate(parsed):
        if ev["start_ts"] <= now < ev["end_ts"]:
            cur = ev
            if i + 1 < len(parsed):
                nxt = parsed[i + 1]
            break
        if ev["end_ts"] > now and cur is None:
            cur = ev
            if i + 1 < len(parsed):
                nxt = parsed[i + 1]
            break
    if not cur:
        cur = parsed[0]
        if len(parsed) > 1:
            nxt = parsed[1]

    return {
        "title": cur["title"],
        "desc": cur["desc"],
        "start_ts": cur["start_ts"],
        "end_ts": cur["end_ts"],
        "next_title": nxt["title"] if nxt else "",
        "next_desc": nxt["desc"] if nxt else "",
        "next_start_ts": nxt["start_ts"] if nxt else 0.0,
        "next_end_ts": nxt["end_ts"] if nxt else 0.0,
    }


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
        self._shows = OrderedDict()
        self._episodes = OrderedDict()
        self._epg_aliases = OrderedDict()
        self._dirty_access_count = 0
        self._bg_lock = threading.Lock()
        self._bg_queue = []
        self._bg_worker_running = False
        self._groq_working_model = "qwen/qwen3.8-27b"
        self._load_cache()

    def _resolve_cache_path(self):
        return os.path.join(get_cache_root_dir(), "live_info_cache.json")

    def _sync_cache_path(self):
        cur = self._resolve_cache_path()
        if cur != self._cache_path:
            with self._lock:
                self._cache_path = cur
                self._load_cache()

    def _auto_purge_enabled(self):
        return bool(get_setting("cache_auto_purge_enabled", False))

    def _retention_seconds(self):
        if not self._auto_purge_enabled():
            return 0.0
        days = int(get_setting("epg_cache_retention_days", 0) or 0)
        return (days * 86400.0) if days > 0 else 0.0

    def _prune_locked(self, now=None):
        now = float(now or time.time())
        auto_purge = self._auto_purge_enabled()
        ret_sec = self._retention_seconds()
        changed = False

        if auto_purge and ret_sec > 0:
            exp_eps = [
                k for k, v in self._episodes.items()
                if (now - float(v.get("last_accessed", v.get("created_at", 0)) or 0)) >= ret_sec
            ]
            for k in exp_eps:
                self._episodes.pop(k, None)
                changed = True

            exp_shows = [
                k for k, v in self._shows.items()
                if (now - float(v.get("last_accessed", v.get("created_at", 0)) or 0)) >= float(v.get("_ttl_override", ret_sec))
            ]
            for k in exp_shows:
                self._shows.pop(k, None)
                changed = True

        orphans = [k for k, v in self._episodes.items() if v.get("show_key") not in self._shows]
        for k in orphans:
            self._episodes.pop(k, None)
            changed = True

        bad_aliases = [
            ak for ak, av in self._epg_aliases.items()
            if av.get("show_key") not in self._shows
            or (av.get("ep_key") and av.get("ep_key") not in self._episodes)
        ]
        for ak in bad_aliases:
            self._epg_aliases.pop(ak, None)
            changed = True

        if auto_purge:
            while len(self._episodes) > MAX_EPISODES_CAP:
                oldest_k = min(self._episodes.keys(), key=lambda k: float(self._episodes[k].get("last_accessed", 0)))
                self._episodes.pop(oldest_k, None)
                changed = True
            while len(self._shows) > MAX_SHOWS_CAP:
                oldest_k = min(self._shows.keys(), key=lambda k: float(self._shows[k].get("last_accessed", 0)))
                self._shows.pop(oldest_k, None)
                changed = True
            while len(self._epg_aliases) > MAX_ALIASES_CAP:
                self._epg_aliases.popitem(last=False)
                changed = True

        return changed

    def _load_cache(self):
        with self._lock:
            self._shows = OrderedDict()
            self._episodes = OrderedDict()
            self._epg_aliases = OrderedDict()
            self._dirty_access_count = 0
            if not os.path.isfile(self._cache_path):
                return
            try:
                with open(self._cache_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and int(raw.get("_v", 1)) >= CACHE_VERSION:
                    shows = raw.get("shows", {})
                    episodes = raw.get("episodes", {})
                    aliases = raw.get("epg_aliases", {})
                    if isinstance(shows, dict):
                        self._shows = OrderedDict(shows)
                    if isinstance(episodes, dict):
                        self._episodes = OrderedDict(episodes)
                    if isinstance(aliases, dict):
                        self._epg_aliases = OrderedDict(aliases)
                    self._prune_locked()
            except Exception:
                self._shows = OrderedDict()
                self._episodes = OrderedDict()
                self._epg_aliases = OrderedDict()

    def _save_cache(self):
        with self._lock:
            try:
                self._prune_locked()
                os.makedirs(os.path.dirname(self._cache_path), exist_ok=True)
                tmp = self._cache_path + ".tmp"
                payload = {
                    "_v": CACHE_VERSION,
                    "shows": self._shows,
                    "episodes": self._episodes,
                    "epg_aliases": self._epg_aliases,
                }
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                os.replace(tmp, self._cache_path)
                self._dirty_access_count = 0
            except Exception as e:
                print("[XStreamityPVR][LiveEnricher] Cache save error:", e)

    def get_cache_stats(self):
        self._sync_cache_path()
        with self._lock:
            self._prune_locked()
            s_cnt = len(self._shows)
            e_cnt = len(self._episodes)
            sz = os.path.getsize(self._cache_path) if os.path.isfile(self._cache_path) else 0
        return {
            "shows_count": s_cnt,
            "episodes_count": e_cnt,
            "count": s_cnt + e_cnt,
            "size_bytes": sz,
            "size_fmt": format_bytes(sz),
            "path": self._cache_path,
        }

    def clear_cache(self):
        with self._bg_lock:
            self._bg_queue.clear()
        with self._lock:
            self._shows.clear()
            self._episodes.clear()
            self._epg_aliases.clear()
            self._dirty_access_count = 0
            for root in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
                for fn in ("live_info_cache.json", "live_info_cache.json.tmp"):
                    p = os.path.join(root, fn)
                    if os.path.isfile(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass

    def purge_entry(self, context, current_info=None):
        self._sync_cache_path()
        lang_code = get_effective_epg_language_code()
        candidate_show_keys = set()
        candidate_ep_keys = set()
        candidate_aliases = set()
        titles_to_purge = set()
        asset_ids_to_purge = set()

        ch_n = ""
        if isinstance(context, dict):
            ch_n = normalize_compare(context.get("channel_name", ""))
        if not ch_n and isinstance(current_info, dict):
            ch_n = normalize_compare(current_info.get("channel_name", ""))

        if isinstance(current_info, dict):
            if current_info.get("_show_key"):
                candidate_show_keys.add(current_info["_show_key"])
            if current_info.get("_ep_key"):
                candidate_ep_keys.add(current_info["_ep_key"])
            if current_info.get("_alias_key"):
                candidate_aliases.add(current_info["_alias_key"])
            for t_key in ("epg_title", "orig_epg_title"):
                et = str(current_info.get(t_key) or "").strip()
                if et and ch_n:
                    candidate_aliases.add("{}|{}|{}".format(lang_code, ch_n, normalize_compare(et)))
            for t in (current_info.get("display_title"), current_info.get("original_title"), current_info.get("epg_title"), current_info.get("orig_epg_title")):
                if t:
                    titles_to_purge.add(str(t))
                    norm = normalize_compare(clean_iptv_title(t))
                    if norm:
                        for bk in ("tv", "movie", "show"):
                            candidate_show_keys.add("{}|{}|{}".format(lang_code, bk, norm))
            for id_val, prefix in ((current_info.get("imdb_id"), "imdb"), (current_info.get("tmdb_id"), "tmdb")):
                iv = str(id_val or "").strip()
                if iv:
                    for bk in ("tv", "movie", "live"):
                        base_id = "{}:{}:{}".format(bk, prefix, iv)
                        asset_ids_to_purge.add(base_id)
                        asset_ids_to_purge.add("backdrop:" + base_id)
                        asset_ids_to_purge.add("logo:" + base_id)
                    for bk in ("tv", "movie", "show"):
                        candidate_show_keys.add("{}|{}|id:{}".format(lang_code, bk, iv))

        if isinstance(context, dict):
            epg_t = str(context.get("epg_title", "") or "").strip()
            for id_h in (context.get("tmdb_id_hint"), context.get("imdb_id_hint")):
                if id_h:
                    iv = str(id_h).strip()
                    for bk in ("tv", "movie", "show"):
                        candidate_show_keys.add("{}|{}|id:{}".format(lang_code, bk, iv))
            if epg_t:
                titles_to_purge.add(epg_t)
                if ch_n:
                    candidate_aliases.add("{}|{}|{}".format(lang_code, ch_n, normalize_compare(epg_t)))
                parsed = parse_live_epg_context(epg_t, epg_desc=context.get("epg_desc", ""))
                norm = normalize_compare(parsed["clean_title"])
                if norm:
                    titles_to_purge.add(parsed["clean_title"])
                    for bk in ("tv", "movie", "show"):
                        candidate_show_keys.add("{}|{}|{}".format(lang_code, bk, norm))

        removed_shows = 0
        removed_eps = 0
        with self._lock:
            for ak in list(candidate_aliases):
                al = self._epg_aliases.pop(ak, None)
                if al:
                    if al.get("show_key"):
                        candidate_show_keys.add(al["show_key"])
                    if al.get("ep_key"):
                        candidate_ep_keys.add(al["ep_key"])
            for ek in list(candidate_ep_keys):
                if ek in self._episodes:
                    self._episodes.pop(ek, None)
                    removed_eps += 1
            for sk in list(candidate_show_keys):
                if sk in self._shows:
                    sh_rec = self._shows.pop(sk, None)
                    removed_shows += 1
                    if isinstance(sh_rec, dict):
                        for id_val, prefix in ((sh_rec.get("imdb_id"), "imdb"), (sh_rec.get("tmdb_id"), "tmdb")):
                            iv = str(id_val or "").strip()
                            if iv:
                                for bk in ("tv", "movie", "live"):
                                    base_id = "{}:{}:{}".format(bk, prefix, iv)
                                    asset_ids_to_purge.add(base_id)
                                    asset_ids_to_purge.add("backdrop:" + base_id)
                                    asset_ids_to_purge.add("logo:" + base_id)
                for ek in [k for k, v in self._episodes.items() if v.get("show_key") == sk]:
                    self._episodes.pop(ek, None)
                    removed_eps += 1
            for ak in [k for k, v in self._epg_aliases.items() if v.get("show_key") in candidate_show_keys]:
                self._epg_aliases.pop(ak, None)

        mc = MediaCacheManager.get_instance()
        for aid in asset_ids_to_purge:
            mc.purge_by_id(aid)
        for t_str in titles_to_purge:
            mc.purge_by_title(t_str, year="")

        self._save_cache()
        GLOBAL_HOST_BREAKER.clear_all()
        return removed_shows, removed_eps

    def enqueue_background_precache(self, context):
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
                    if not ctx.get("epg_title") and ctx.get("player_api") and ctx.get("stream_id"):
                        papi = ctx.get("player_api")
                        sid = ctx.get("stream_id")
                        soff = ctx.get("serveroffset", 0)
                        ctx["xtream_short_epg_fn"] = lambda p=papi, s=sid, o=soff: fetch_xtream_short_epg(p, s, o)
                    res, complete = self.enrich_fast(ctx, force_refresh=False, allow_ai=False)
                    if res and not complete and res.get("kind") in ("movie", "series", "episode", "show"):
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
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def _trigger_gap_fill(self, result, ctx):
        try:
            if (ctx or {}).get("disable_gap_fill"):
                return
            if get_setting("openvix_epg_gapfill_mode", "auto") == EPG_GAPFILL_DISABLED:
                return
            if not result or str(result.get("orig_epg_title", "") or "").strip():
                return
            if result.get("epg_source") in (None, "none"):
                return
            from .epg_gap_filler import EPGGapFiller
            extra_srefs = (ctx or {}).get("service_refs")
            EPGGapFiller.get_instance().fill_from_live_enricher(result, extra_srefs=extra_srefs, respect_setting=True)
        except Exception as e:
            print("[XStreamityPVR][LiveEnricher] gap-fill note:", e)

    # ------------------------------------------------------------------
    # Layer 2: Priority AI EPG Assistant with Ground-Truth Anchor
    # ------------------------------------------------------------------
    def _consult_ai_epg(self, channel_name, epg_title, epg_desc, lang_code, expected_type_hint="", broadcast_dur_min=0, cancel_event=None):
        provider = str(get_setting("ai_epg_provider", AI_PROVIDER_DISABLED) or AI_PROVIDER_DISABLED).lower()
        if provider == AI_PROVIDER_DISABLED or (cancel_event and cancel_event.is_set()):
            return None
        api_key = get_ai_api_key()
        if not api_key:
            return None

        target_lang = _LANG_FULL_NAMES.get(str(lang_code or "en").lower(), "English")
        type_rule = ""
        if expected_type_hint == "series":
            type_rule = "8. STRICT EXPECTED TYPE: This item is a TV SERIES (NOT a movie or short film). Match only a TV series.\n"
        elif expected_type_hint == "movie":
            type_rule = "8. STRICT EXPECTED TYPE: This item is a MOVIE / DOCUMENTARY FILM (NOT a TV series). Match only a movie.\n"

        sys_prompt = (
            "You are a strict TV/Catalog metadata expert.\n"
            "CRITICAL RULES:\n"
            "1. The broadcast/catalog Title, Desc, Channel and Duration are the ABSOLUTE GROUND TRUTH anchor. Never confuse homonyms.\n"
            "2. Distinguish RELEASE YEAR ('year') from fictional story setting years inside the plot.\n"
            "3. For TV series episodes (e.g. 'Inspector Barnaby: Haus voller Hass'), put ONLY the series name ('Midsomer Murders') in 'show_title'/'original_title'/'english_title' (NEVER append the episode subtitle after ':'), and put the episode name in 'episode_title'. For localized movies (e.g. 'Der Uhrmacherlehrling'), provide original ('Hodinárův učeň') and English ('The Watchmaker's Apprentice').\n"
            "4. Remember 90-minute TV crime episodes like 'Inspector Barnaby', 'Tatort', 'Wilsberg', 'Der Alte', 'Columbo' are type 'series', NOT 'movie'.\n"
            "5. If Title is a local German/Spanish regional reality/docu/show (e.g. Kabel Eins, ZDF, Antena 3 productions), DO NOT map it to an unrelated US/UK show that merely shares a generic word like 'Kings', 'Deals', 'House', 'Bros', or 'Show' — keep 'original_title' equal to 'show_title', 'english_title' empty, and leave 'imdb_id' empty.\n"
            "6. If Title is a series episode, identify Season and Episode numbers from text/description.\n"
            "7. Do NOT guess 'imdb_id' — leave \"\" unless 100% certain of the exact verified ID.\n"
            "   Write 'synopsis' strictly in " + target_lang + ".\n"
            + type_rule +
            "Return ONLY a strict valid JSON object:\n"
            '{"type":"movie|series|episode|show|sports|news","show_title":"canonical series or movie title ONLY",'
            '"original_title":"original title ONLY","english_title":"english title ONLY if different",'
            '"season":null,"episode":null,'
            '"episode_title":"","year":"","genres":"","imdb_id":"","cast":"","director":"","synopsis":"accurate synopsis"}'
        )
        dur_line = "Duration: {} min\n".format(int(broadcast_dur_min)) if broadcast_dur_min > 0 else ""
        user_msg = "Channel: {}\n{}Title: {}\nDesc: {}".format(
            channel_name, dur_line, epg_title, (epg_desc or "")[:900]
        )

        sess = self._get_session()
        raw_text = ""
        ai_provider_label = "Groq"

        if provider.startswith("groq"):
            host = "api.groq.com"
            if GLOBAL_HOST_BREAKER.is_blocked(host):
                return None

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
                    return None
                payload = {
                    "model": cand_model,
                    "temperature": 0.0,
                    "max_completion_tokens": 520,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_msg},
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
                        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json", "User-Agent": _UA},
                        json=payload,
                        timeout=(2.5, 4.5),
                        verify=False,
                    )
                    code = r.status_code
                    if code == 200:
                        GLOBAL_HOST_BREAKER.mark_ok(host)
                        self._groq_working_model = cand_model
                        data = r.json() or {}
                        raw_text = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
                        r.close()
                        break
                    elif code in (400, 404, 429):
                        err_txt = r.text[:160]
                        r.close()
                        print("[XStreamityPVR][AI-Groq] {} HTTP {}: {}".format(cand_model, code, err_txt))
                        continue
                    else:
                        print("[XStreamityPVR][AI-Groq] HTTP {}: {}".format(code, r.text[:160]))
                        r.close()
                        break
                except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                    return None
                except requests.exceptions.ReadTimeout:
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
                    continue
                except Exception as e:
                    print("[XStreamityPVR][AI-Groq] error {}: {}".format(cand_model, e))
                    continue

        elif provider == AI_PROVIDER_GEMINI:
            host = "generativelanguage.googleapis.com"
            ai_provider_label = "Gemini"
            if GLOBAL_HOST_BREAKER.is_blocked(host):
                return None
            try:
                url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key=" + quote(api_key, safe="")
                r = sess.post(
                    url,
                    headers={"Content-Type": "application/json", "User-Agent": _UA},
                    json={
                        "contents": [{"parts": [{"text": sys_prompt + "\n\n" + user_msg}]}],
                        "generationConfig": {
                            "temperature": 0.0,
                            "maxOutputTokens": 520,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=(2.5, 5.0),
                    verify=False,
                )
                if r.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(host)
                    data = r.json() or {}
                    parts = (((data.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                    if parts:
                        raw_text = parts[0].get("text", "")
                else:
                    print("[XStreamityPVR][AI-Gemini] HTTP {}: {}".format(r.status_code, r.text[:180]))
                r.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
                return None
            except Exception as e:
                print("[XStreamityPVR][AI-Gemini] error:", e)
                return None

        if not raw_text:
            return None

        try:
            clean_json = re.sub(r"^```json\s*|\s*```$", "", raw_text.strip(), flags=re.I)
            parsed = json.loads(clean_json)
            if isinstance(parsed, dict) and parsed.get("show_title"):
                parsed["_ai_provider"] = ai_provider_label
                return parsed
        except Exception as e:
            print("[XStreamityPVR][AI] JSON parse error:", e)
        return None

    # ------------------------------------------------------------------
    # Metadata Providers (TMDB / Cinemeta Cross-Type / OMDb / MDBList / FA / RT)
    # ------------------------------------------------------------------
    def _tmdb_get(self, url, cancel_event=None):
        host = "api.themoviedb.org"
        if GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self._get_session()
        try:
            r = sess.get(
                url,
                headers={"User-Agent": _UA, "Accept": "application/json"},
                timeout=(1.8, 4.5),
                verify=False,
            )
            code = r.status_code
            if code == 200:
                GLOBAL_HOST_BREAKER.mark_ok(host)
                data = r.json()
                r.close()
                return data
            print("[XStreamityPVR][LiveEnricher] TMDB HTTP {} for {}".format(code, url.split("?")[0]))
            r.close()
            return None
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError) as e:
            print("[XStreamityPVR][LiveEnricher] TMDB blocked/timeout -> breaker active:", type(e).__name__)
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
            return None
        except Exception as e:
            print("[XStreamityPVR][LiveEnricher] TMDB error:", e)
            return None

    def _find_tmdb_id_by_imdb(self, imdb_id, media_type, cancel_event=None):
        if not imdb_id or not str(imdb_id).startswith("tt"):
            return ""
        u = "https://api.themoviedb.org/3/find/{}?api_key={}&external_source=imdb_id".format(
            quote(str(imdb_id).strip(), safe=""), self._tmdb_key
        )
        data = self._tmdb_get(u, cancel_event=cancel_event)
        if not data:
            return ""
        key = "tv_results" if media_type == "tv" else "movie_results"
        rows = data.get(key) or []
        if rows and rows[0].get("id"):
            return str(rows[0]["id"])
        return ""

    def _fetch_imdb_suggestion_poster(self, query_title, media_type="movie", year="", cancel_event=None):
        host = "v3.sg.media-imdb.com"
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return ""
        sess = self._get_session()
        q_first = re.sub(r"[^a-z0-9]", "", str(query_title).lower()[:1]) or "x"
        try:
            su = "https://v3.sg.media-imdb.com/suggestion/{}/{}.json".format(q_first, quote(str(query_title), safe=""))
            r = sess.get(su, headers={"User-Agent": _UA, "Accept": "application/json"}, timeout=(1.8, 3.8), verify=False)
            if r.status_code != 200:
                r.close()
                return ""
            GLOBAL_HOST_BREAKER.mark_ok(host)
            rows = (r.json() or {}).get("d") or []
            r.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return ""
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
            return ""
        except Exception:
            return ""

        best_url = ""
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
            img = (row.get("i") or {}).get("imageUrl", "")
            if not img:
                continue
            sim = _title_sim(query_title, row.get("l", ""))
            cy = str(row.get("yr") or row.get("y") or "")
            yb, _ok = _year_matches_release_info(year, cy, media_type=media_type)
            if sim >= 0.72 and (sim + yb) > best_sc:
                best_sc = sim + yb
                best_url = str(img).strip()
        return best_url

    def _score_cinemeta_meta(
        self,
        meta_cand,
        query_titles,
        year="",
        ref_desc="",
        ref_dir="",
        ref_cast="",
        broadcast_dur_min=0,
        media_type="movie",
        from_server_alias=False,
    ):
        cand_name = str(meta_cand.get("name", "")).strip()
        if not cand_name:
            return -999.0

        sim = max((_title_sim(qt, cand_name) for qt in query_titles if qt), default=0.0)

        rel = str(meta_cand.get("releaseInfo") or meta_cand.get("year") or "")
        yb, yr_ok = _year_matches_release_info(year, rel, media_type=media_type)

        rt_min = _parse_runtime_minutes(meta_cand.get("runtime"))
        rt_b = _runtime_compat_score(rt_min, broadcast_dur_min) if media_type == "movie" else 0.0

        cand_dir = ", ".join(meta_cand.get("director") or []) if isinstance(meta_cand.get("director"), list) else str(meta_cand.get("director") or "")
        cand_cast = ", ".join(meta_cand.get("cast") or []) if isinstance(meta_cand.get("cast"), list) else str(meta_cand.get("cast") or "")
        dir_ov = _people_overlap(ref_dir, cand_dir)
        cast_ov = _people_overlap(ref_cast, cand_cast)
        ov_cnt = _description_overlap_score(ref_desc, meta_cand.get("description", ""))

        is_pure_aka = bool(from_server_alias and yr_ok and _is_pure_aka_candidate(query_titles, cand_name))

        if sim < 0.65:
            if any(_is_generic_word_collision(qt, cand_name) for qt in query_titles if qt):
                return -999.0
            strong_ground_truth = (
                cast_ov >= 1
                or (dir_ov >= 1 and media_type == "movie")
                or ov_cnt >= 2
            )
            dur_diff = (broadcast_dur_min - rt_min) if (rt_min > 0 and broadcast_dur_min > 0) else 0
            aka_dur_ok = (media_type != "movie" or rt_min <= 0 or broadcast_dur_min <= 0 or (-22 <= dur_diff <= 45))
            if not ((strong_ground_truth and yr_ok) or (is_pure_aka and aka_dur_ok)):
                return -999.0
            if is_pure_aka:
                meta_cand["_from_imdb_aka"] = True
                sim = max(sim, 0.78)

        if media_type == "movie":
            dir_b = 0.45 if dir_ov > 0 else (-0.15 if (ref_dir and cand_dir) else 0.0)
            cast_b = min(0.75, 0.30 * cast_ov) if cast_ov > 0 else (-0.25 if (ref_cast and cand_cast) else 0.0)
        else:
            dir_b = 0.0
            cast_b = min(0.75, 0.30 * cast_ov) if cast_ov > 0 else 0.0
        ov_b = min(0.45, 0.14 * ov_cnt)
        rat_b = 0.08 if _parse_rating_10(meta_cand.get("imdbRating")) is not None else 0.0

        return sim + yb + rt_b + dir_b + cast_b + ov_b + rat_b

    def _cinemeta_fetch_meta(self, ep, imdb_id, cancel_event=None):
        host = "v3-cinemeta.strem.io"
        if not imdb_id or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self._get_session()
        hdr = {"User-Agent": _UA, "Accept": "application/json"}
        try:
            mu = "https://v3-cinemeta.strem.io/meta/{}/{}.json".format(ep, quote(str(imdb_id), safe=""))
            rm = sess.get(mu, headers=hdr, timeout=(2.5, 4.5), verify=False)
            if rm.status_code == 200:
                GLOBAL_HOST_BREAKER.mark_ok(host)
                meta = (rm.json() or {}).get("meta") or None
                rm.close()
                return meta
            rm.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
        except Exception:
            pass
        return None

    def _cinemeta_search_with_score(
        self,
        media_type,
        query_title,
        year="",
        imdb_hint="",
        orig_title="",
        alt_titles=None,
        ref_desc="",
        imdb_hint_verified=False,
        ref_dir="",
        ref_cast="",
        broadcast_dur_min=0,
        cancel_event=None,
    ):
        host = "v3-cinemeta.strem.io"
        if GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None, -999.0
        ep = "series" if media_type == "tv" else "movie"
        sess = self._get_session()
        hdr = {"User-Agent": _UA, "Accept": "application/json"}

        query_titles = _dedupe_titles([orig_title] + list(alt_titles or []) + [query_title])
        if not query_titles and not imdb_hint:
            return None, -999.0

        if imdb_hint and str(imdb_hint).startswith("tt"):
            meta_cand = self._cinemeta_fetch_meta(ep, imdb_hint, cancel_event=cancel_event)
            if meta_cand and meta_cand.get("name"):
                if imdb_hint_verified:
                    return meta_cand, 2.0
                cand_name = str(meta_cand.get("name", "")).strip()
                sim = max((_title_sim(qt, cand_name) for qt in query_titles), default=0.0)
                ov = _description_overlap_score(ref_desc, meta_cand.get("description", ""))
                rel = str(meta_cand.get("releaseInfo") or meta_cand.get("year") or "")
                _yb, year_ok = _year_matches_release_info(year, rel, media_type=media_type)
                if (sim >= 0.72 and year_ok) or ov >= 2:
                    return meta_cand, sim + 0.5
                print(
                    "[XStreamityPVR][LiveEnricher] Rejected unverified AI IMDb {} ('{}', {}) for '{}' (year_hint={}, sim={:.2f})".format(
                        imdb_hint, cand_name, rel, query_title, year, sim
                    )
                )

        candidate_ids = []
        alias_ids = set()
        seen_ids = set()
        has_ground_truth = bool(ref_cast or ref_dir or year or len(ref_desc or "") >= 30)

        def _collect_candidates_from_list(rows, is_imdb_sugg=False):
            scored = []
            fallback_ids = []
            for item in (rows or [])[:12]:
                cid = str((item.get("imdb_id") or item.get("id")) if not is_imdb_sugg else (item.get("id") or "")).strip()
                if not cid.startswith("tt") or cid in seen_ids:
                    continue
                if is_imdb_sugg:
                    qid = str(item.get("qid") or "").lower()
                    if media_type == "tv" and "series" not in qid and "tv" not in qid:
                        continue
                    if media_type == "movie" and "series" in qid:
                        continue
                    cname = str(item.get("l") or "")
                    cy = str(item.get("yr") or item.get("y") or "")
                    cdesc = ""
                else:
                    cname = str(item.get("name") or "")
                    cy = str(item.get("releaseInfo") or item.get("year") or "")
                    cdesc = str(item.get("description") or "")

                sim = max((_title_sim(qt, cname) for qt in query_titles), default=0.0)
                yb, yr_ok = _year_matches_release_info(year, cy, media_type=media_type)
                ov_b = min(0.35, 0.12 * _description_overlap_score(ref_desc, cdesc))
                if sim >= 0.65:
                    scored.append((sim + yb + ov_b, cid))
                elif (
                    (not is_imdb_sugg)
                    and yr_ok
                    and not any(_is_generic_word_collision(qt, cname) for qt in query_titles if qt)
                    and (has_ground_truth or (len(rows) <= 3 and _is_pure_aka_candidate(query_titles, cname)))
                    and len(fallback_ids) < 2
                ):
                    fallback_ids.append(cid)

            scored.sort(key=lambda x: x[0], reverse=True)
            for _sc, cid in scored[:4]:
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    candidate_ids.append(cid)
            if not scored and fallback_ids:
                for cid in fallback_ids:
                    if cid not in seen_ids:
                        seen_ids.add(cid)
                        alias_ids.add(cid)
                        candidate_ids.append(cid)

        for q_try in query_titles[:4]:
            if cancel_event and cancel_event.is_set():
                break
            try:
                su = "https://v3-cinemeta.strem.io/catalog/{}/top/search={}.json".format(ep, quote(str(q_try), safe=""))
                r = sess.get(su, headers=hdr, timeout=(2.5, 4.5), verify=False)
                if r.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(host)
                    _collect_candidates_from_list((r.json() or {}).get("metas") or [], is_imdb_sugg=False)
                r.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None, -999.0
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
                break
            except Exception:
                pass
            if len(candidate_ids) >= 3:
                break

        need_imdb_sugg = (not candidate_ids) or (media_type == "movie" and (year or ref_dir or ref_cast or broadcast_dur_min >= 70))
        primary_q = query_titles[0] if query_titles else ""
        if need_imdb_sugg and primary_q and not GLOBAL_HOST_BREAKER.is_blocked("v3.sg.media-imdb.com") and not (cancel_event and cancel_event.is_set()):
            try:
                q_first = re.sub(r"[^a-z0-9]", "", str(primary_q).lower()[:1]) or "x"
                iu = "https://v3.sg.media-imdb.com/suggestion/{}/{}.json".format(q_first, quote(str(primary_q), safe=""))
                ri = sess.get(iu, headers=hdr, timeout=(1.8, 3.8), verify=False)
                if ri.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok("v3.sg.media-imdb.com")
                    _collect_candidates_from_list((ri.json() or {}).get("d") or [], is_imdb_sugg=True)
                ri.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed("v3.sg.media-imdb.com", immediate=True)
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed("v3.sg.media-imdb.com", immediate=False)
            except Exception:
                pass

        if not candidate_ids or (cancel_event and cancel_event.is_set()):
            return None, -999.0

        top_ids = candidate_ids[:4]
        metas = []
        if len(top_ids) == 1:
            m0 = self._cinemeta_fetch_meta(ep, top_ids[0], cancel_event=cancel_event)
            if m0:
                metas.append((top_ids[0], m0))
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(top_ids))) as pool:
                for cid, m_obj in zip(top_ids, pool.map(lambda c: self._cinemeta_fetch_meta(ep, c, cancel_event), top_ids)):
                    if m_obj:
                        metas.append((cid, m_obj))

        if not metas:
            return None, -999.0

        best_meta = None
        best_sc = -999.0
        for cid, m_obj in metas:
            sc = self._score_cinemeta_meta(
                m_obj,
                query_titles,
                year=year,
                ref_desc=ref_desc,
                ref_dir=ref_dir,
                ref_cast=ref_cast,
                broadcast_dur_min=broadcast_dur_min,
                media_type=media_type,
                from_server_alias=(cid in alias_ids),
            )
            if sc > best_sc:
                best_sc = sc
                best_meta = m_obj
        return best_meta, best_sc

    def _cinemeta_search(
        self,
        media_type,
        query_title,
        year="",
        imdb_hint="",
        orig_title="",
        alt_titles=None,
        ref_desc="",
        imdb_hint_verified=False,
        ref_dir="",
        ref_cast="",
        broadcast_dur_min=0,
        cancel_event=None,
    ):
        meta, _sc = self._cinemeta_search_with_score(
            media_type=media_type,
            query_title=query_title,
            year=year,
            imdb_hint=imdb_hint,
            orig_title=orig_title,
            alt_titles=alt_titles,
            ref_desc=ref_desc,
            imdb_hint_verified=imdb_hint_verified,
            ref_dir=ref_dir,
            ref_cast=ref_cast,
            broadcast_dur_min=broadcast_dur_min,
            cancel_event=cancel_event,
        )
        return meta

    def _cinemeta_search_cross_type(
        self,
        primary_type,
        query_title,
        year="",
        imdb_hint="",
        orig_title="",
        alt_titles=None,
        ref_desc="",
        imdb_hint_verified=False,
        ref_dir="",
        ref_cast="",
        broadcast_dur_min=0,
        allow_cross_type=True,
        cancel_event=None,
    ):
        m_hit, m_sc = None, -999.0
        t_hit, t_sc = None, -999.0

        p_hit, p_sc = self._cinemeta_search_with_score(
            media_type=primary_type,
            query_title=query_title,
            year=year,
            imdb_hint=imdb_hint,
            orig_title=orig_title,
            alt_titles=alt_titles,
            ref_desc=ref_desc,
            imdb_hint_verified=imdb_hint_verified,
            ref_dir=ref_dir,
            ref_cast=ref_cast,
            broadcast_dur_min=broadcast_dur_min if primary_type == "movie" else 0,
            cancel_event=cancel_event,
        )
        if primary_type == "movie":
            m_hit, m_sc = p_hit, p_sc
        else:
            t_hit, t_sc = p_hit, p_sc

        need_opposite = bool(
            allow_cross_type
            and not (cancel_event and cancel_event.is_set())
            and (p_hit is None or p_sc < 0.85)
        )
        if need_opposite:
            opp_type = "tv" if primary_type == "movie" else "movie"
            o_hit, o_sc = self._cinemeta_search_with_score(
                media_type=opp_type,
                query_title=query_title,
                year=year,
                imdb_hint=imdb_hint,
                orig_title=orig_title,
                alt_titles=alt_titles,
                ref_desc=ref_desc,
                imdb_hint_verified=imdb_hint_verified,
                ref_dir=ref_dir,
                ref_cast=ref_cast,
                broadcast_dur_min=broadcast_dur_min if opp_type == "movie" else 0,
                cancel_event=cancel_event,
            )
            if opp_type == "movie":
                m_hit, m_sc = o_hit, o_sc
            else:
                t_hit, t_sc = o_hit, o_sc

        if m_hit is not None and t_hit is not None:
            if t_sc > m_sc + 0.05:
                return None, t_hit
            return m_hit, None
        return m_hit, t_hit

    def _match_cinemeta_episode(self, cm, season=None, episode=None, episode_title="", raw_desc="", strict_se=False):
        videos = (cm or {}).get("videos") or []
        if not videos:
            return None

        if season is not None and episode is not None:
            for v in videos:
                try:
                    vs = int(v.get("season", -1))
                    ve = int(v.get("episode", v.get("number", -1)))
                    if vs == int(season) and ve == int(episode):
                        return v
                except Exception:
                    continue
            if strict_se:
                return None

        if episode is not None and season is None:
            hits = []
            for v in videos:
                try:
                    ve = int(v.get("episode", v.get("number", -1)))
                    if ve == int(episode) and int(v.get("season", 0)) > 0:
                        hits.append(v)
                except Exception:
                    continue
            if len(hits) == 1:
                return hits[0]

        if episode_title:
            nq = normalize_compare(episode_title)
            best_v = None
            best_sim = 0.0
            for v in videos:
                vn = normalize_compare(v.get("name") or v.get("title") or "")
                if not vn:
                    continue
                sim = difflib.SequenceMatcher(None, nq, vn).ratio()
                if sim > best_sim and sim >= 0.72:
                    best_sim = sim
                    best_v = v
            if best_v is not None:
                return best_v

        if raw_desc and not strict_se and len(raw_desc) >= 20:
            nd = normalize_compare(raw_desc[:300])
            for v in videos:
                vn = normalize_compare(v.get("name") or v.get("title") or "")
                if len(vn) >= 10 and vn in nd:
                    return v

        return None

    def _fetch_omdb(self, imdb_id="", title="", year="", media_type="movie", cancel_event=None):
        api_key = get_omdb_api_key()
        host = "www.omdbapi.com"
        if not api_key or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None

        params = {"apikey": api_key, "plot": "full"}
        if imdb_id and str(imdb_id).startswith("tt"):
            params["i"] = str(imdb_id).strip()
        elif title:
            params["t"] = str(title).strip()
            if year and str(year).strip()[:4].isdigit():
                params["y"] = str(year).strip()[:4]
            if media_type == "tv":
                params["type"] = "series"
            elif media_type == "movie":
                params["type"] = "movie"
        else:
            return None

        sess = self._get_session()
        try:
            r = sess.get("https://www.omdbapi.com/", params=params, headers={"User-Agent": _UA}, timeout=(2.2, 4.5), verify=False)
            code = r.status_code
            if code in (401, 403, 429):
                print("[XStreamityPVR][OMDb] HTTP {} -> pausing host".format(code))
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
        except Exception as e:
            print("[XStreamityPVR][OMDb] error:", e)
            return None

        if str(data.get("Response", "")).lower() != "true":
            err = str(data.get("Error") or "")
            if "limit" in err.lower() or "invalid api key" in err.lower():
                print("[XStreamityPVR][OMDb] {} -> pausing host".format(err))
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None

        if "t" in params and not imdb_id:
            if _title_sim(title, data.get("Title", "")) < 0.72:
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
        genre = str(data.get("Genre") or "").strip()
        if genre == "N/A":
            genre = ""
        director = str(data.get("Director") or "").strip()
        if director == "N/A":
            director = ""
        actors = str(data.get("Actors") or "").strip()
        if actors == "N/A":
            actors = ""
        rel_year = str(data.get("Year") or "").strip()[:4]
        if not rel_year.isdigit():
            rel_year = ""

        return {
            "imdb_id": str(data.get("imdbID") or "").strip(),
            "title": str(data.get("Title") or "").strip(),
            "year": rel_year,
            "kind": "series" if str(data.get("Type") or "").lower() == "series" else "movie",
            "imdb_score": _parse_rating_10(data.get("imdbRating")),
            "rt_critic": rt_critic,
            "omdb_desc": plot,
            "omdb_poster": poster,
            "genres": genre.replace(", ", " / ") if genre else "",
            "director": director,
            "cast": actors,
            "runtime_text": "" if str(data.get("Runtime") or "") == "N/A" else str(data.get("Runtime") or ""),
        }

    def _fetch_mdblist(self, imdb_id="", tmdb_id="", media_type="movie", cancel_event=None):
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

        sess = self._get_session()
        try:
            r = sess.get(url, params={"apikey": api_key}, headers={"User-Agent": _UA, "Accept": "application/json"}, timeout=(2.2, 4.5), verify=False)
            code = r.status_code
            if code in (401, 403, 429):
                print("[XStreamityPVR][MDBList] HTTP {} -> pausing host".format(code))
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
        except Exception as e:
            print("[XStreamityPVR][MDBList] error:", e)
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
            "desc": str(data.get("description") or "").strip(),
            "poster": poster,
            "backdrop": backdrop,
            "tmdb_id": str(data.get("tmdbid") or data.get("tmdb_id") or "").strip(),
            "imdb_id": str(data.get("imdbid") or data.get("imdb_id") or "").strip(),
        }

    def _lang_param(self, lang_code):
        return {"es": "es-ES", "de": "de-DE", "en": "en-US", "fr": "fr-FR", "it": "it-IT", "pt": "pt-PT"}.get(
            str(lang_code or "").lower(), get_current_xstreamity_language_param()
        )

    def _fetch_tmdb_movie_by_id(self, tid, year="", lang_code="en", cancel_event=None):
        lang_param = self._lang_param(lang_code)
        du = "https://api.themoviedb.org/3/movie/{}?api_key={}&append_to_response=credits,images,release_dates,external_ids&include_image_language=en,es,de,null&language={}".format(
            tid, self._tmdb_key, quote(lang_param, safe="")
        )
        d = self._tmdb_get(du, cancel_event=cancel_event)
        if not d or not d.get("id"):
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
        backdrop_url = "https://image.tmdb.org/t/p/w780{}".format(d["backdrop_path"]) if d.get("backdrop_path") else ""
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
            "tmdb_score": _parse_rating_10(vote),
        }

    def _fetch_tmdb_movie(
        self,
        title,
        year="",
        orig_title="",
        lang_code="en",
        tmdb_id_hint="",
        imdb_id_hint="",
        imdb_hint_verified=False,
        ref_desc="",
        ref_dir="",
        ref_cast="",
        broadcast_dur_min=0,
        cancel_event=None,
    ):
        if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return None
        if tmdb_id_hint and str(tmdb_id_hint).isdigit() and str(tmdb_id_hint) != "0":
            hit = self._fetch_tmdb_movie_by_id(str(tmdb_id_hint), year=year, lang_code=lang_code, cancel_event=cancel_event)
            if hit:
                return hit
        if imdb_id_hint and str(imdb_id_hint).startswith("tt"):
            found_tid = self._find_tmdb_id_by_imdb(imdb_id_hint, "movie", cancel_event=cancel_event)
            if found_tid:
                hit = self._fetch_tmdb_movie_by_id(found_tid, year=year, lang_code=lang_code, cancel_event=cancel_event)
                if hit:
                    if imdb_hint_verified:
                        return hit
                    sim = max(
                        _title_sim(title, hit.get("title", "")),
                        _title_sim(title, hit.get("original_title", "")),
                    )
                    ov = _description_overlap_score(ref_desc, hit.get("overview", ""))
                    _yb, year_ok = _year_matches_release_info(year, hit.get("year", ""), media_type="movie")
                    if (sim >= 0.72 and year_ok) or ov >= 2:
                        return hit

        lang_param = self._lang_param(lang_code)
        results = []
        seen_tids = set()
        for q_try in _dedupe_titles([orig_title, title]):
            if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                return None
            yr_q = "&primary_release_year={}".format(quote(year, safe="")) if year else ""
            su = "https://api.themoviedb.org/3/search/movie?api_key={}&query={}{}&language={}".format(
                self._tmdb_key, quote(q_try, safe=""), yr_q, quote(lang_param, safe="")
            )
            sdata = self._tmdb_get(su, cancel_event=cancel_event)
            cand_res = (sdata or {}).get("results") or []
            if not cand_res and year and not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                su2 = "https://api.themoviedb.org/3/search/movie?api_key={}&query={}&language={}".format(
                    self._tmdb_key, quote(q_try, safe=""), quote(lang_param, safe="")
                )
                sdata2 = self._tmdb_get(su2, cancel_event=cancel_event)
                cand_res = (sdata2 or {}).get("results") or []
            for item in cand_res:
                tid = str(item.get("id") or "")
                if tid and tid not in seen_tids:
                    seen_tids.add(tid)
                    results.append(item)
            if len(results) >= 6:
                break

        if not results:
            return None

        scored = []
        for item in results[:12]:
            t1 = item.get("title") or ""
            t2 = item.get("original_title") or ""
            sim = max(
                _title_sim(title, t1),
                _title_sim(title, t2),
                _title_sim(orig_title or title, t2),
            )
            if sim < 0.65:
                continue
            rel = str(item.get("release_date") or "")
            yb, _yr_ok = _year_matches_release_info(year, rel, media_type="movie")
            pop_b = min(0.18, float(item.get("popularity") or 0.0) / 250.0)
            ov_bonus = min(0.45, 0.15 * _description_overlap_score(ref_desc, item.get("overview", "")))
            scored.append((sim + yb + ov_bonus + pop_b, item))

        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)

        top_items = [item for _sc, item in scored[:3]]
        need_deep = len(top_items) > 1 and (broadcast_dur_min >= 60 or ref_dir or ref_cast or year)
        if not need_deep:
            return self._fetch_tmdb_movie_by_id(top_items[0].get("id"), year=year, lang_code=lang_code, cancel_event=cancel_event)

        details = []
        with ThreadPoolExecutor(max_workers=min(3, len(top_items))) as pool:
            for d_obj in pool.map(
                lambda it: self._fetch_tmdb_movie_by_id(it.get("id"), year=year, lang_code=lang_code, cancel_event=cancel_event),
                top_items,
            ):
                if d_obj:
                    details.append(d_obj)

        if not details:
            return None

        best_d = None
        best_sc = -999.0
        for d_obj in details:
            sim = max(
                _title_sim(title, d_obj.get("title", "")),
                _title_sim(orig_title or title, d_obj.get("original_title", "")),
            )
            yb, _yr_ok = _year_matches_release_info(year, d_obj.get("year", ""), media_type="movie")
            rt_b = _runtime_compat_score(d_obj.get("runtime", 0), broadcast_dur_min)
            dir_b = 0.45 if _people_overlap(ref_dir, d_obj.get("director", "")) > 0 else (-0.15 if (ref_dir and d_obj.get("director")) else 0.0)
            cast_ov = _people_overlap(ref_cast, d_obj.get("cast", ""))
            cast_b = min(0.55, 0.25 * cast_ov) if cast_ov > 0 else (-0.15 if (ref_cast and d_obj.get("cast")) else 0.0)
            ov_b = min(0.45, 0.15 * _description_overlap_score(ref_desc, d_obj.get("overview", "")))
            sc = sim + yb + rt_b + dir_b + cast_b + ov_b
            if sc > best_sc:
                best_sc = sc
                best_d = d_obj
        return best_d

    def _fetch_tmdb_tv_by_id(self, tid, parsed, lang_code="en", cancel_event=None):
        lang_param = self._lang_param(lang_code)
        du = "https://api.themoviedb.org/3/tv/{}?api_key={}&append_to_response=credits,images,external_ids&include_image_language=en,es,de,null&language={}".format(
            tid, self._tmdb_key, quote(lang_param, safe="")
        )
        d = self._tmdb_get(du, cancel_event=cancel_event)
        if not d or not d.get("id"):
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
                tid, s_num, e_num, self._tmdb_key, quote(lang_param, safe="")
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
                    "rating": _parse_rating_10(ed.get("vote_average")),
                }
        elif parsed.get("episode_title") and not (cancel_event and cancel_event.is_set()):
            seasons_meta = [sm for sm in (d.get("seasons") or []) if sm.get("season_number") and int(sm.get("season_number")) > 0]
            ep_q = normalize_compare(parsed["episode_title"])
            best_ep = None
            best_sim = 0.0
            for sm in seasons_meta[-5:]:
                sn = int(sm["season_number"])
                su_ep = "https://api.themoviedb.org/3/tv/{}/season/{}?api_key={}&language={}".format(
                    tid, sn, self._tmdb_key, quote(lang_param, safe="")
                )
                s_obj = self._tmdb_get(su_ep, cancel_event=cancel_event)
                for ep_row in ((s_obj or {}).get("episodes") or []):
                    en = normalize_compare(ep_row.get("name") or "")
                    if not en:
                        continue
                    sim = difflib.SequenceMatcher(None, ep_q, en).ratio()
                    if sim > best_sim and sim >= 0.78:
                        best_sim = sim
                        best_ep = ep_row
                if best_sim >= 0.92:
                    break
            if best_ep:
                ep_data = {
                    "season": best_ep.get("season_number"),
                    "episode": best_ep.get("episode_number"),
                    "title": str(best_ep.get("name") or "").strip(),
                    "overview": str(best_ep.get("overview") or "").strip(),
                    "airdate": str(best_ep.get("air_date") or "").strip(),
                    "still_url": "https://image.tmdb.org/t/p/w780{}".format(best_ep["still_path"]) if best_ep.get("still_path") else "",
                    "rating": _parse_rating_10(best_ep.get("vote_average")),
                }

        credits = d.get("credits") or {}
        cast = ", ".join(a.get("name", "") for a in (credits.get("cast") or [])[:10] if a.get("name"))
        genres = " / ".join(g.get("name", "") for g in (d.get("genres") or [])[:4] if g.get("name"))
        logos = ((d.get("images") or {}).get("logos") or [])
        logo_url = "https://image.tmdb.org/t/p/w300{}".format(logos[0]["file_path"]) if logos and logos[0].get("file_path") else ""
        poster_url = "https://image.tmdb.org/t/p/w400{}".format(d["poster_path"]) if d.get("poster_path") else ""
        backdrop_url = "https://image.tmdb.org/t/p/w780{}".format(d["backdrop_path"]) if d.get("backdrop_path") else ""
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
            "tmdb_score": _parse_rating_10(vote),
            "episode": ep_data,
        }

    def _fetch_tmdb_tv_and_episode(
        self,
        show_title,
        parsed,
        lang_code="en",
        tmdb_id_hint="",
        imdb_id_hint="",
        imdb_hint_verified=False,
        ref_desc="",
        cancel_event=None,
    ):
        if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return None
        if tmdb_id_hint and str(tmdb_id_hint).isdigit() and str(tmdb_id_hint) != "0":
            hit = self._fetch_tmdb_tv_by_id(str(tmdb_id_hint), parsed, lang_code=lang_code, cancel_event=cancel_event)
            if hit:
                return hit
        if imdb_id_hint and str(imdb_id_hint).startswith("tt"):
            found_tid = self._find_tmdb_id_by_imdb(imdb_id_hint, "tv", cancel_event=cancel_event)
            if found_tid:
                hit = self._fetch_tmdb_tv_by_id(found_tid, parsed, lang_code=lang_code, cancel_event=cancel_event)
                if hit:
                    if imdb_hint_verified:
                        return hit
                    sim = max(
                        _title_sim(show_title, hit.get("title", "")),
                        _title_sim(show_title, hit.get("original_title", "")),
                    )
                    ov = _description_overlap_score(ref_desc, hit.get("overview", ""))
                    if sim >= 0.72 or ov >= 2:
                        return hit

        lang_param = self._lang_param(lang_code)
        results = []
        seen_tids = set()
        for q_try in _dedupe_titles([parsed.get("original_title"), parsed.get("english_title"), show_title]):
            if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                return None
            su = "https://api.themoviedb.org/3/search/tv?api_key={}&query={}&language={}".format(
                self._tmdb_key, quote(q_try, safe=""), quote(lang_param, safe="")
            )
            sdata = self._tmdb_get(su, cancel_event=cancel_event)
            for item in ((sdata or {}).get("results") or []):
                tid = str(item.get("id") or "")
                if tid and tid not in seen_tids:
                    seen_tids.add(tid)
                    results.append(item)
            if len(results) >= 6:
                break
        if not results:
            return None

        year = str(parsed.get("year") or "").strip()
        best = None
        best_sc = 0.0
        for item in results[:8]:
            t1 = item.get("name") or ""
            t2 = item.get("original_name") or ""
            sim = max(
                _title_sim(show_title, t1),
                _title_sim(show_title, t2),
                _title_sim(parsed.get("original_title") or show_title, t2),
            )
            rel = str(item.get("first_air_date") or "")
            yb, _ok = _year_matches_release_info(year, rel, media_type="tv")
            ov_bonus = min(0.45, 0.15 * _description_overlap_score(ref_desc, item.get("overview", "")))
            if sim >= 0.65 and (sim + yb + ov_bonus) > best_sc:
                best_sc = sim + yb + ov_bonus
                best = item
        if not best:
            return None

        return self._fetch_tmdb_tv_by_id(best.get("id"), parsed, lang_code=lang_code, cancel_event=cancel_event)

    def _fetch_filmaffinity_fast(self, query_title, alt_title, year, media_type, fa_lang="es", cancel_event=None):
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
            rs = sess.get(su, headers=hdr, timeout=(2.2, 4.0), verify=False)
            if rs.status_code in (403, 429):
                rs.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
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
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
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

                if media_type == "tv" and not is_tv_card:
                    continue
                if media_type == "movie" and is_tv_card:
                    continue

                my = re.search(r'class="mc-year[^"]*"[^>]*>(\d{4})<', block)
                cand_year = my.group(1) if my else ""

                sim = max(
                    _title_sim(query_title, cand_title),
                    _title_sim(alt_title or query_title, cand_title),
                )
                y_bonus, _ok = _year_matches_release_info(year, cand_year, media_type="tv" if is_tv_card else "movie")

                sc = sim + y_bonus
                if sim >= 0.65 and sc > best_sc:
                    best_sc = sc
                    film_url = cand_url
                    mpic = re.findall(r'https://pics\.filmaffinity\.com/[^"\'\s<>]+-(?:large|mmed|msmall)\.jpg', block)
                    if mpic:
                        card_poster = mpic[-1].replace("-msmall.jpg", "-large.jpg").replace("-mmed.jpg", "-large.jpg")

        if not film_url:
            return None

        if not film_html:
            try:
                rf = sess.get(film_url, headers=hdr, timeout=(2.2, 4.0), verify=False)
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
                fa_score = _parse_rating_10(mr.group(1))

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
            su = "https://www.rottentomatoes.com/search?search={}".format(quote(query_title, safe=""))
            rs = sess.get(su, headers=hdr, timeout=(2.0, 4.0), verify=False)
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
        except requests.exceptions.ReadTimeout:
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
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
                _title_sim(query_title, cand_title),
                _title_sim(alt_title or query_title, cand_title),
            )
            yb, _ok = _year_matches_release_info(year, cand_year, media_type=media_type)
            if sim >= 0.65 and (sim + yb) > best_score:
                best_score = sim + yb
                best_url = href

        if not best_url or (cancel_event and cancel_event.is_set()):
            return None

        try:
            rf = sess.get(best_url, headers=hdr, timeout=(2.0, 4.0), verify=False)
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
        }

    # ------------------------------------------------------------------
    # Hierarchical Cache Helpers (Show Master + Episode Specific + Alias)
    # ------------------------------------------------------------------
    def _build_keys(self, lang_code, kind, search_title, season=None, episode=None, episode_title="", id_hint=""):
        base_kind = "tv" if kind in ("series", "episode") else ("movie" if kind == "movie" else "show")
        if id_hint:
            show_key = "{}|{}|id:{}".format(lang_code, base_kind, str(id_hint).strip())
        else:
            show_key = "{}|{}|{}".format(lang_code, base_kind, normalize_compare(search_title))
        ep_key = ""
        if base_kind == "tv":
            if season is not None or episode is not None:
                ep_key = "{}|s{}_e{}".format(show_key, season if season is not None else 0, episode if episode is not None else 0)
            elif episode_title:
                ep_key = "{}|t_{}".format(show_key, normalize_compare(episode_title))
        return show_key, ep_key

    def _lookup_hierarchical_cache(self, show_key, ep_key, require_complete=True):
        now = time.time()
        ret_sec = self._retention_seconds()
        with self._lock:
            sh = self._shows.get(show_key)
            if not sh:
                return None, None
            if ret_sec > 0 and (now - float(sh.get("last_accessed", 0) or 0)) >= float(sh.get("_ttl_override", ret_sec)):
                return None, None
            if require_complete and sh.get("kind") == "epg_only":
                return None, None

            sh["last_accessed"] = now

            ep = None
            if ep_key:
                ep_rec = self._episodes.get(ep_key)
                if ep_rec:
                    if ret_sec <= 0 or (now - float(ep_rec.get("last_accessed", 0) or 0)) < ret_sec:
                        ep_rec["last_accessed"] = now
                        ep = dict(ep_rec)

            return dict(sh), ep

    def _lookup_by_epg_alias(self, alias_key):
        if not alias_key:
            return None, None
        with self._lock:
            al = self._epg_aliases.get(alias_key)
            if not al:
                return None, None
            sk = al.get("show_key", "")
            ek = al.get("ep_key", "")
        if not sk:
            return None, None
        c_show, c_ep = self._lookup_hierarchical_cache(sk, ek, require_complete=True)
        if c_show and (not ek or c_ep):
            return c_show, c_ep
        return None, None

    def _merge_show_and_ep(self, show_rec, ep_rec, live_ctx):
        out = dict(show_rec)
        if ep_rec:
            out["kind"] = "episode"
            out["episode_code"] = ep_rec.get("episode_code", "")
            out["episode_title"] = ep_rec.get("episode_title", "")
            out["episode_overview"] = ep_rec.get("episode_overview", "")
            out["episode_still_url"] = ep_rec.get("episode_still_url", "")
            if ep_rec.get("ai_provider"):
                out["ai_provider"] = ep_rec["ai_provider"]
            if ep_rec.get("ai_text_used"):
                out["ai_text_used"] = True
            if out["episode_overview"]:
                out["enriched_desc"] = out["episode_overview"]
        out.update(live_ctx)
        if not out.get("cover_url"):
            out["cover_url"] = live_ctx.get("guide_icon") or live_ctx.get("picon_url") or ""
        return out

    def _query_providers_for_parsed(
        self,
        parsed,
        lang_code,
        region_hint,
        ai_imdb_hint="",
        tmdb_id_hint="",
        imdb_id_hint="",
        ref_desc="",
        broadcast_dur_min=0,
        allow_cross_type=True,
        cancel_event=None,
        include_ai_ctx=None,
    ):
        kind = parsed["kind"]
        search_title = parsed["clean_title"]
        prefix_title = parsed.get("prefix_title", "")
        orig_hint = parsed.get("original_title", "")
        eng_hint = parsed.get("english_title", "")
        ref_dir = parsed.get("director", "")
        ref_cast = parsed.get("cast", "")
        wlang = region_hint if region_hint in ("es", "de") else lang_code

        extra_heads = []
        for t in (orig_hint, eng_hint, search_title):
            if t and ":" in t:
                extra_heads.append(t.split(":", 1)[0].strip())
        alt_titles = _dedupe_titles([eng_hint, prefix_title] + extra_heads)

        imdb_hint_verified = bool(imdb_id_hint)
        eff_imdb = str(imdb_id_hint or ai_imdb_hint or "").strip()

        tmdb_movie = None
        tmdb_tv = None
        cm_movie = None
        cm_tv = None
        tvmaze = None
        wiki = None
        imdb_poster = ""
        ai_res = None

        f_ai = None
        f_tm = None
        f_tt = None
        f_cm_cross = None
        f_tmz = None
        f_wk = None
        f_imp = None

        tmdb_blocked = GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org")
        tvmaze_blocked = GLOBAL_HOST_BREAKER.is_blocked("api.tvmaze.com")
        imdb_sugg_blocked = GLOBAL_HOST_BREAKER.is_blocked("v3.sg.media-imdb.com")
        wiki_blocked = GLOBAL_HOST_BREAKER.is_blocked("{}.wikipedia.org".format(wlang))

        with ThreadPoolExecutor(max_workers=7) as pool:
            if include_ai_ctx is not None:
                f_ai = pool.submit(
                    self._consult_ai_epg,
                    include_ai_ctx["channel_name"],
                    include_ai_ctx["query"],
                    include_ai_ctx["epg_desc"],
                    lang_code,
                    include_ai_ctx.get("expected_type_hint", ""),
                    broadcast_dur_min,
                    cancel_event,
                )

            if kind in ("episode", "series"):
                if not tmdb_blocked:
                    f_tt = pool.submit(
                        self._fetch_tmdb_tv_and_episode,
                        search_title, parsed, lang_code, tmdb_id_hint, eff_imdb, imdb_hint_verified, ref_desc, cancel_event
                    )
                f_cm_cross = pool.submit(
                    self._cinemeta_search_cross_type,
                    "tv", search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_hint_verified,
                    ref_dir, ref_cast, broadcast_dur_min, allow_cross_type, cancel_event,
                )
                if not tmdb_id_hint and not imdb_hint_verified:
                    if not tvmaze_blocked:
                        f_tmz = pool.submit(
                            self._guide_repo.lookup_tvmaze,
                            orig_hint or eng_hint or prefix_title or search_title,
                            parsed["season"], parsed["episode"], parsed["episode_title"], cancel_event,
                        )
                    if not imdb_sugg_blocked:
                        f_imp = pool.submit(
                            self._fetch_imdb_suggestion_poster,
                            orig_hint or eng_hint or search_title, "tv", parsed["year"], cancel_event
                        )
            elif kind == "movie":
                if not tmdb_blocked:
                    f_tm = pool.submit(
                        self._fetch_tmdb_movie,
                        search_title, parsed["year"], orig_hint or eng_hint, lang_code, tmdb_id_hint, eff_imdb, imdb_hint_verified,
                        ref_desc, ref_dir, ref_cast, broadcast_dur_min, cancel_event,
                    )
                f_cm_cross = pool.submit(
                    self._cinemeta_search_cross_type,
                    "movie", search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_hint_verified,
                    ref_dir, ref_cast, broadcast_dur_min, allow_cross_type, cancel_event,
                )
                if not tmdb_id_hint and not imdb_hint_verified and not imdb_sugg_blocked:
                    f_imp = pool.submit(
                        self._fetch_imdb_suggestion_poster,
                        orig_hint or eng_hint or search_title, "movie", parsed["year"], cancel_event
                    )
            elif kind in ("news", "sports"):
                if not wiki_blocked:
                    f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)
                if not tvmaze_blocked:
                    f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, None, None, "", cancel_event)
            elif kind in ("documentary", "show"):
                if not wiki_blocked:
                    f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)
                if not tvmaze_blocked:
                    f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, None, None, "", cancel_event)
                f_cm_cross = pool.submit(
                    self._cinemeta_search_cross_type,
                    "tv", search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_hint_verified,
                    ref_dir, ref_cast, broadcast_dur_min, True, cancel_event,
                )
                if not tmdb_blocked:
                    f_tt = pool.submit(
                        self._fetch_tmdb_tv_and_episode,
                        search_title, parsed, lang_code, tmdb_id_hint, eff_imdb, imdb_hint_verified, ref_desc, cancel_event
                    )
            else:
                primary_cm = "movie" if broadcast_dur_min >= 70 else "tv"
                if not tmdb_blocked:
                    f_tm = pool.submit(
                        self._fetch_tmdb_movie,
                        search_title, parsed["year"], orig_hint or eng_hint, lang_code, tmdb_id_hint, eff_imdb, imdb_hint_verified,
                        ref_desc, ref_dir, ref_cast, broadcast_dur_min, cancel_event,
                    )
                    f_tt = pool.submit(
                        self._fetch_tmdb_tv_and_episode,
                        search_title, parsed, lang_code, tmdb_id_hint, eff_imdb, imdb_hint_verified, ref_desc, cancel_event
                    )
                f_cm_cross = pool.submit(
                    self._cinemeta_search_cross_type,
                    primary_cm, search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_hint_verified,
                    ref_dir, ref_cast, broadcast_dur_min, True, cancel_event,
                )
                if not tvmaze_blocked:
                    f_tmz = pool.submit(
                        self._guide_repo.lookup_tvmaze,
                        prefix_title or search_title, parsed["season"], parsed["episode"], parsed["episode_title"], cancel_event
                    )
                if not wiki_blocked:
                    f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)

            tmdb_movie = _safe_fut_result(f_tm)
            tmdb_tv = _safe_fut_result(f_tt)
            cm_pair = _safe_fut_result(f_cm_cross, (None, None))
            if isinstance(cm_pair, tuple) and len(cm_pair) == 2:
                cm_movie, cm_tv = cm_pair
            tvmaze = _safe_fut_result(f_tmz)
            wiki = _safe_fut_result(f_wk)
            imdb_poster = _safe_fut_result(f_imp, "") or ""

            if f_wk is not None and wlang != "en" and GLOBAL_HOST_BREAKER.is_blocked("{}.wikipedia.org".format(wlang)):
                GLOBAL_HOST_BREAKER.mark_failed("en.wikipedia.org", immediate=True)

            if (
                not wiki
                and f_wk is not None
                and wlang != "en"
                and not GLOBAL_HOST_BREAKER.is_blocked("en.wikipedia.org")
                and not (cancel_event and cancel_event.is_set())
            ):
                wiki = self._guide_repo.lookup_wikipedia(search_title, lang="en", cancel_event=cancel_event)

            if (
                include_ai_ctx is None
                and not (tmdb_movie or cm_movie or tmdb_tv or cm_tv or tvmaze or wiki)
                and prefix_title
                and not (cancel_event and cancel_event.is_set())
            ):
                f_cm_p = pool.submit(
                    self._cinemeta_search_cross_type,
                    "tv", prefix_title, parsed["year"], "", "", [], ref_desc, False,
                    ref_dir, ref_cast, broadcast_dur_min, allow_cross_type, cancel_event,
                )
                f_wk2 = pool.submit(self._guide_repo.lookup_wikipedia, prefix_title, wlang, cancel_event) if not GLOBAL_HOST_BREAKER.is_blocked("{}.wikipedia.org".format(wlang)) else None
                f_tt2 = pool.submit(self._fetch_tmdb_tv_and_episode, prefix_title, parsed, lang_code, "", "", False, ref_desc, cancel_event) if not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org") else None
                f_tmz2 = pool.submit(self._guide_repo.lookup_tvmaze, prefix_title, parsed["season"], parsed["episode"], parsed["episode_title"], cancel_event) if not GLOBAL_HOST_BREAKER.is_blocked("api.tvmaze.com") else None
                cm_p_pair = _safe_fut_result(f_cm_p, (None, None))
                if isinstance(cm_p_pair, tuple) and len(cm_p_pair) == 2:
                    cm_movie, cm_tv = cm_p_pair
                tmdb_tv = _safe_fut_result(f_tt2)
                tvmaze = _safe_fut_result(f_tmz2)
                wiki = _safe_fut_result(f_wk2)

            if include_ai_ctx is not None:
                if include_ai_ctx.get("partial_cb") and f_ai and not f_ai.done() and (tmdb_movie or cm_movie or tmdb_tv or cm_tv or tvmaze or wiki):
                    try:
                        partial_data = {
                            "tmdb_movie": tmdb_movie, "tmdb_tv": tmdb_tv,
                            "cm_movie": cm_movie, "cm_tv": cm_tv,
                            "tvmaze": tvmaze, "wiki": wiki, "imdb_poster": imdb_poster,
                        }
                        include_ai_ctx["partial_cb"](parsed, partial_data)
                    except Exception:
                        pass
                ai_res = _safe_fut_result(f_ai)

        return {
            "tmdb_movie": tmdb_movie,
            "tmdb_tv": tmdb_tv,
            "cm_movie": cm_movie,
            "cm_tv": cm_tv,
            "tvmaze": tvmaze,
            "wiki": wiki,
            "imdb_poster": imdb_poster,
            "ai_res": ai_res,
        }

    def _assemble_result(self, parsed, prov_data, live_ctx, lang_code, source_badges_in, ai_res=None, cached_show=None, guide_genre=""):
        tmdb_movie = prov_data.get("tmdb_movie")
        tmdb_tv = prov_data.get("tmdb_tv")
        cm_movie = prov_data.get("cm_movie")
        cm_tv = prov_data.get("cm_tv")
        tvmaze = prov_data.get("tvmaze")
        wiki = prov_data.get("wiki")
        imdb_poster = prov_data.get("imdb_poster") or ""

        search_title = parsed["clean_title"]
        prefix_title = parsed.get("prefix_title", "")
        epg_desc = live_ctx.get("epg_desc", "")
        guide_icon = live_ctx.get("guide_icon", "")
        picon_url = live_ctx.get("picon_url", "")

        ai_provider_name = str((ai_res or {}).get("_ai_provider") or "")
        ai_syn = str((ai_res or {}).get("synopsis") or "").strip()
        strict_se = bool(ai_res or (parsed.get("season") is not None and parsed.get("episode") is not None))

        source_badges = list(source_badges_in or [])
        if ai_res:
            b_ai = "AI ({})".format(ai_provider_name or "LLM")
            if b_ai not in source_badges:
                source_badges.append(b_ai)

        id_hint_for_key = str(
            (tmdb_movie or {}).get("tmdb_id")
            or (tmdb_tv or {}).get("tmdb_id")
            or (cm_movie or {}).get("id")
            or (cm_tv or {}).get("id")
            or ""
        ).strip()
        show_key, ep_key = self._build_keys(
            lang_code,
            parsed["kind"],
            search_title,
            parsed.get("season"),
            parsed.get("episode"),
            parsed.get("episode_title"),
            id_hint=id_hint_for_key,
        )

        result = {
            "_show_key": show_key,
            "_ep_key": ep_key,
            "_ai_verified": bool(ai_res),
            "_from_imdb_aka": False,
            "_runtime_min": 0,
            "ai_provider": ai_provider_name,
            "ai_text_used": False,
            "_default_overview": "",
            "_prefix_title": prefix_title,
            "tmdb_id": "",
            "imdb_id": "",
            "channel_name": live_ctx["channel_name"],
            "picon_url": picon_url,
            "orig_epg_title": live_ctx["orig_epg_title"],
            "orig_epg_desc": live_ctx["orig_epg_desc"],
            "epg_title": live_ctx["epg_title"],
            "epg_desc": epg_desc,
            "epg_source": live_ctx.get("epg_source", "epg"),
            "start_ts": live_ctx["start_ts"],
            "end_ts": live_ctx["end_ts"],
            "next_title": live_ctx["next_title"],
            "next_desc": live_ctx["next_desc"],
            "next_start_ts": live_ctx["next_start_ts"],
            "next_end_ts": live_ctx["next_end_ts"],
            "display_title": search_title,
            "original_title": parsed["original_title"],
            "kind": "epg_only",
            "season": parsed.get("season"),
            "episode": parsed.get("episode"),
            "episode_code": "",
            "episode_title": parsed.get("episode_title") or "",
            "episode_overview": "",
            "series_overview": "",
            "enriched_desc": ai_syn,
            "year": parsed["year"],
            "genres": guide_genre,
            "duration_text": "",
            "certification": "",
            "director": parsed["director"],
            "cast": parsed["cast"],
            "network": "",
            "ratings": {},
            "cover_url": guide_icon or picon_url,
            "rpdb_poster": "",
            "imdb_poster": imdb_poster,
            "fa_poster": "",
            "omdb_poster": "",
            "guide_icon": guide_icon,
            "episode_still_url": "",
            "backdrop_url": "",
            "logo_url": "",
            "source_badges": source_badges,
            "_imdb_desc": "",
            "_omdb_desc": "",
        }

        use_tv = False
        if (tmdb_tv or cm_tv) and not (tmdb_movie or cm_movie):
            use_tv = True
        elif (tmdb_tv or cm_tv) and (tmdb_movie or cm_movie):
            if parsed["kind"] in ("series", "episode", "show"):
                use_tv = True

        if not use_tv and (tmdb_movie or cm_movie):
            result["kind"] = "movie"
            src = tmdb_movie or {}
            cm = cm_movie or {}
            if cm.get("_from_imdb_aka"):
                result["_from_imdb_aka"] = True
            imdb_id = str(src.get("imdb_id") or cm.get("id") or "").strip()
            result["tmdb_id"] = str(src.get("tmdb_id") or "")
            result["imdb_id"] = imdb_id

            result["display_title"] = src.get("title") or cm.get("name") or search_title
            result["original_title"] = src.get("original_title") or result["original_title"]
            result["year"] = src.get("year") or str(cm.get("releaseInfo") or "")[:4] or result["year"]
            result["genres"] = src.get("genres") or " / ".join(cm.get("genres") or []) or result["genres"]
            result["cast"] = src.get("cast") or ", ".join(cm.get("cast") or []) or result["cast"]
            result["director"] = src.get("director") or ", ".join(cm.get("director") or []) or result["director"]
            if src.get("runtime"):
                rt_val = int(src["runtime"])
                result["_runtime_min"] = rt_val
                h, m = divmod(rt_val, 60)
                result["duration_text"] = "{}h {:02d}m".format(h, m) if h else "{}m".format(m)
            elif cm.get("runtime"):
                result["duration_text"] = str(cm["runtime"])
                result["_runtime_min"] = _parse_runtime_minutes(cm["runtime"])

            if imdb_id.startswith("tt"):
                result["rpdb_poster"] = "https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{}.jpg".format(imdb_id)

            result["cover_url"] = src.get("poster_url") or cm.get("poster") or result["rpdb_poster"] or guide_icon or picon_url
            result["backdrop_url"] = src.get("backdrop_url") or cm.get("background") or (
                "https://images.metahub.space/background/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else result["cover_url"]
            )
            result["logo_url"] = src.get("logo_url") or cm.get("logo") or (
                "https://images.metahub.space/logo/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else ""
            )

            t_val = _parse_rating_10(src.get("tmdb_score"))
            if t_val is not None:
                result["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(t_val)
            im_val = _parse_rating_10(cm.get("imdbRating"))
            if im_val is not None:
                result["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(im_val)

            result["_imdb_desc"] = cm.get("description", "") or ""
            if src.get("overview"):
                result["_default_overview"] = src["overview"]
            elif ai_syn:
                result["_default_overview"] = ai_syn
                result["ai_text_used"] = True
            else:
                result["_default_overview"] = result["_imdb_desc"]
            result["enriched_desc"] = result["_default_overview"]
            if src:
                result["source_badges"].append("TMDB")
            if cm:
                result["source_badges"].append("IMDb/Cinemeta")

        elif tmdb_tv or cm_tv or tvmaze or (parsed["kind"] in ("series", "episode") and ai_res):
            src = tmdb_tv or {}
            cm = cm_tv or {}
            if cm.get("_from_imdb_aka"):
                result["_from_imdb_aka"] = True
            tvm = tvmaze or {}
            imdb_id = str(src.get("imdb_id") or cm.get("id") or "").strip()
            result["tmdb_id"] = str(src.get("tmdb_id") or "")
            result["imdb_id"] = imdb_id
            result["kind"] = "series"
            db_title = src.get("title") or cm.get("name") or tvm.get("show_title") or ""
            result["display_title"] = db_title or search_title
            result["original_title"] = src.get("original_title") or result["original_title"]
            result["year"] = src.get("year") or str(cm.get("releaseInfo") or "")[:4] or tvm.get("year") or result["year"]
            result["genres"] = src.get("genres") or " / ".join(cm.get("genres") or []) or tvm.get("genres") or result["genres"]
            result["cast"] = src.get("cast") or ", ".join(cm.get("cast") or []) or tvm.get("cast") or result["cast"]
            result["network"] = tvm.get("network") or ""

            if imdb_id.startswith("tt"):
                result["rpdb_poster"] = "https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{}.jpg".format(imdb_id)

            if cached_show:
                result["cover_url"] = cached_show.get("cover_url") or src.get("poster_url") or result["rpdb_poster"]
                result["backdrop_url"] = cached_show.get("backdrop_url") or ""
                result["logo_url"] = cached_show.get("logo_url") or ""
                result["ratings"] = dict(cached_show.get("ratings") or {})
            else:
                result["cover_url"] = src.get("poster_url") or tvm.get("poster_url") or cm.get("poster") or result["rpdb_poster"] or guide_icon or picon_url
                result["backdrop_url"] = src.get("backdrop_url") or cm.get("background") or (
                    "https://images.metahub.space/background/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else result["cover_url"]
                )
                result["logo_url"] = src.get("logo_url") or cm.get("logo") or (
                    "https://images.metahub.space/logo/medium/{}/img".format(imdb_id) if imdb_id.startswith("tt") else ""
                )

            ep_t = src.get("episode") or {}
            ep_c = self._match_cinemeta_episode(
                cm, season=parsed["season"], episode=parsed["episode"],
                episode_title=parsed["episode_title"], raw_desc=epg_desc, strict_se=strict_se,
            ) if cm else None
            ep_m = tvm.get("episode") or {}

            if ep_t or ep_c or ep_m or parsed["season"] is not None or parsed["episode"] is not None:
                result["kind"] = "episode"
                s_v = ep_t.get("season") or (ep_c.get("season") if ep_c else None) or ep_m.get("season") or parsed["season"]
                e_v = ep_t.get("episode") or (ep_c.get("number") or ep_c.get("episode") if ep_c else None) or ep_m.get("episode") or parsed["episode"]
                result["season"] = s_v
                result["episode"] = e_v
                if s_v is not None and e_v is not None:
                    result["episode_code"] = "S{:02d}E{:02d}".format(int(s_v), int(e_v))
                elif e_v is not None:
                    result["episode_code"] = "Ep. {}".format(int(e_v))

                result["episode_title"] = ep_t.get("title") or parsed["episode_title"] or (ep_c.get("name") or ep_c.get("title") if ep_c else "") or ep_m.get("title") or ""

                ep_c_ov = (ep_c.get("overview") or ep_c.get("description") if ep_c else "") or ""
                ep_m_ov = ep_m.get("overview") or ""
                if ep_t.get("overview"):
                    result["episode_overview"] = ep_t["overview"]
                elif ai_syn:
                    result["episode_overview"] = ai_syn
                    result["ai_text_used"] = True
                else:
                    result["episode_overview"] = ep_c_ov or ep_m_ov or ""
                result["episode_still_url"] = ep_t.get("still_url") or ep_m.get("still_url") or (ep_c.get("thumbnail") if ep_c else "") or ""

            show_key, ep_key = self._build_keys(
                lang_code,
                result["kind"],
                result["display_title"],
                result.get("season"),
                result.get("episode"),
                result.get("episode_title"),
                id_hint=result["tmdb_id"] or result["imdb_id"],
            )
            result["_show_key"] = show_key
            result["_ep_key"] = ep_key

            t_score = _parse_rating_10(src.get("tmdb_score") or tvm.get("rating"))
            if t_score is not None:
                result["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(t_score)
            im_val = _parse_rating_10(cm.get("imdbRating"))
            if im_val is not None:
                result["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(im_val)

            result["_imdb_desc"] = cm.get("description", "") or ""
            series_ov = src.get("overview") or (ai_syn if not result["episode_overview"] else "") or result["_imdb_desc"] or tvm.get("summary") or ""
            result["series_overview"] = series_ov
            result["_default_overview"] = series_ov
            result["enriched_desc"] = result["episode_overview"] or series_ov
            if result["enriched_desc"] == ai_syn and ai_syn:
                result["ai_text_used"] = True
            if src:
                result["source_badges"].append("TMDB")
            if cm:
                result["source_badges"].append("IMDb/Cinemeta")
            if tvm:
                result["source_badges"].append("TVMaze")

        elif wiki:
            result["kind"] = "show"
            result["display_title"] = wiki.get("title") or search_title
            if ai_syn:
                result["enriched_desc"] = ai_syn
                result["ai_text_used"] = True
            else:
                result["enriched_desc"] = wiki.get("summary") or ""
            if wiki.get("image"):
                result["cover_url"] = wiki["image"]
                result["backdrop_url"] = wiki.get("image_large") or wiki["image"]
            result["source_badges"].append(wiki.get("source", "Wikipedia"))

        else:
            if ai_res:
                result["kind"] = "show" if parsed["kind"] not in ("movie", "series") else parsed["kind"]
                if ai_syn:
                    result["enriched_desc"] = ai_syn
                    result["ai_text_used"] = True
            else:
                result["kind"] = parsed["kind"] if parsed["kind"] in ("movie", "series") else "epg_only"
            if guide_icon and not result.get("backdrop_url"):
                result["backdrop_url"] = guide_icon
            if not result["source_badges"]:
                result["source_badges"].append("Catalog Original" if parsed["kind"] in ("movie", "series") else "EPG Only")

        seen_b = []
        for b in result["source_badges"]:
            if b and b not in seen_b:
                seen_b.append(b)
        result["source_badges"] = seen_b
        return result

    def enrich_fast(self, context, manual_query=None, cancel_event=None, force_refresh=False, status_cb=None, allow_ai=True, partial_cb=None):
        self._sync_cache_path()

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
        epg_source = "catalog" if ctx.get("disable_tv_guide") else ("epg" if epg_title else "none")
        guide_icon = ""
        guide_genre = ""
        guide_ep_num = ""
        guide_ep_sys = ""
        guide_year = ""
        guide_director = ""
        guide_cast = ""
        source_badges = []

        media_kind_hint = str(ctx.get("media_kind_hint", "") or "").strip().lower()
        tmdb_id_hint = str(ctx.get("tmdb_id_hint", "") or "").strip()
        imdb_id_hint = str(ctx.get("imdb_id_hint", "") or "").strip()
        year_hint = str(ctx.get("year_hint", "") or "").strip()[:4]
        disable_tv_guide = bool(ctx.get("disable_tv_guide", False))
        allow_cross_type = media_kind_hint not in ("movie", "series")

        if tmdb_id_hint and (not tmdb_id_hint.isdigit() or tmdb_id_hint == "0"):
            if tmdb_id_hint.startswith("tt") and not imdb_id_hint:
                imdb_id_hint = tmdb_id_hint
            tmdb_id_hint = ""

        lang_code = get_effective_epg_language_code()
        region_hint = str(get_setting("tv_guide_region", "auto") or "auto")
        if region_hint == "auto":
            region_hint = infer_channel_region(channel_name, fallback_lang=lang_code)

        ch_logo_icon = "" if disable_tv_guide else self._guide_repo.get_channel_icon(channel_name)

        if not disable_tv_guide and not epg_title and callable(ctx.get("xtream_short_epg_fn")) and not manual_query:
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

        if not disable_tv_guide and not manual_query and region_hint != "disabled":
            guide_hit = self._guide_repo.lookup_schedule(
                channel_name,
                at_ts=start_ts if start_ts > 0 else time.time(),
                region_hint=region_hint,
                fallback_lang=lang_code,
                allow_initial_sync=False,
            )
            if guide_hit:
                alt_is_better = _is_alt_epg_better(epg_title, epg_desc, guide_hit)
                had_no_title = not epg_title
                if alt_is_better:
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
                    for s_lbl in str(epg_source).split(" + "):
                        if s_lbl and s_lbl not in source_badges:
                            source_badges.append(s_lbl)
                if had_no_title or alt_is_better:
                    guide_icon = guide_hit.get("icon", "")
                    guide_genre = guide_hit.get("genre", "")
                    guide_ep_num = guide_hit.get("ep_num", "")
                    guide_ep_sys = guide_hit.get("ep_sys", "")
                    guide_year = str(guide_hit.get("year") or "").strip()[:4]
                    guide_director = str(guide_hit.get("director") or "").strip()
                    guide_cast = str(guide_hit.get("cast") or "").strip()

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
                "tmdb_id": "",
                "imdb_id": "",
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
                "ai_provider": "",
                "ai_text_used": False,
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
                "omdb_poster": "",
                "guide_icon": guide_icon or ch_logo_icon,
                "episode_still_url": "",
                "backdrop_url": "",
                "logo_url": "",
            }, True

        broadcast_dur_min = int(round((end_ts - start_ts) / 60.0)) if (start_ts > 0 and end_ts > start_ts) else 0
        query_for_parse = manual_query if manual_query else epg_title
        parsed = parse_live_epg_context(
            query_for_parse,
            epg_desc=epg_desc if not manual_query else "",
            epg_genre=guide_genre,
            ep_num_hint=guide_ep_num,
            ep_num_sys=guide_ep_sys,
            year_hint=(year_hint or guide_year) if not manual_query else year_hint,
            director_hint=guide_director if not manual_query else "",
            cast_hint=guide_cast if not manual_query else "",
        )

        if media_kind_hint in ("movie", "series"):
            parsed["kind"] = media_kind_hint
        elif parsed["kind"] == "unknown" and broadcast_dur_min >= 75 and any(k in channel_name.lower() for k in ("film", "cine", "movie", "cinema", "hollywood")):
            parsed["kind"] = "movie"

        has_exact_id = bool(tmdb_id_hint or imdb_id_hint)
        ai_enabled = bool(
            allow_ai
            and not has_exact_id
            and str(get_setting("ai_epg_provider", AI_PROVIDER_DISABLED) or AI_PROVIDER_DISABLED) != AI_PROVIDER_DISABLED
            and get_ai_api_key()
        )
        live_ctx = {
            "channel_name": channel_name,
            "picon_url": picon_url or ch_logo_icon,
            "guide_icon": guide_icon or ch_logo_icon,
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
        }

        alias_key = ""
        if not manual_query and query_for_parse and not has_exact_id:
            alias_key = "{}|{}|{}".format(lang_code, normalize_compare(channel_name), normalize_compare(query_for_parse))

        search_title = parsed["clean_title"]
        show_key, ep_key = self._build_keys(
            lang_code,
            parsed["kind"],
            search_title,
            parsed.get("season"),
            parsed.get("episode"),
            parsed.get("episode_title"),
            id_hint=(tmdb_id_hint or imdb_id_hint),
        )
        cached_show = None
        if not force_refresh:
            c_show, c_ep = (None, None)
            if has_exact_id:
                c_show, c_ep = self._lookup_hierarchical_cache(show_key, ep_key, require_complete=True)
            else:
                c_show, c_ep = self._lookup_by_epg_alias(alias_key)
                if not c_show:
                    c_show, c_ep = self._lookup_hierarchical_cache(show_key, ep_key, require_complete=True)
            if c_show and (not ep_key or c_ep):
                should_flush = False
                with self._lock:
                    self._dirty_access_count += 1
                    if self._dirty_access_count >= ACCESS_FLUSH_THRESHOLD:
                        self._dirty_access_count = 0
                        should_flush = True
                if should_flush:
                    self._save_cache()
                merged = self._merge_show_and_ep(c_show, c_ep, live_ctx)
                merged["_alias_key"] = alias_key
                self._trigger_gap_fill(merged, ctx)
                return merged, True
            if c_show and ep_key and not c_ep:
                cached_show = c_show

        if status_cb:
            if has_exact_id:
                status_cb("Exact ID lookup ({})...".format(tmdb_id_hint or imdb_id_hint))
            elif ai_enabled:
                status_cb("Querying AI + Cinemeta (cross-type) + TMDB in parallel...")
            else:
                status_cb("Fetching posters, ratings & details...")

        def _emit_partial(p_obj, p_data):
            if not partial_cb or (cancel_event and cancel_event.is_set()):
                return
            p_res = self._assemble_result(
                p_obj, p_data, live_ctx, lang_code, source_badges, ai_res=None, cached_show=cached_show, guide_genre=guide_genre
            )
            if ai_enabled and p_res.get("kind") == "movie":
                p_rt = int(p_res.get("_runtime_min") or 0)
                if not p_obj.get("year") and not p_obj.get("director") and not p_obj.get("cast"):
                    return
                if broadcast_dur_min >= 70 and p_rt > 0 and ((broadcast_dur_min - p_rt) > 30 or (p_rt - broadcast_dur_min) > 12):
                    return
            partial_cb(p_res)

        ai_ctx = {
            "channel_name": channel_name,
            "query": query_for_parse,
            "epg_desc": epg_desc if not manual_query else "",
            "expected_type_hint": media_kind_hint or (parsed["kind"] if parsed["kind"] in ("movie",) else ""),
            "partial_cb": _emit_partial if partial_cb else None,
        } if ai_enabled else None

        prov_data = self._query_providers_for_parsed(
            parsed,
            lang_code,
            region_hint,
            ai_imdb_hint="",
            tmdb_id_hint=tmdb_id_hint,
            imdb_id_hint=imdb_id_hint,
            ref_desc=(epg_desc if not manual_query else ""),
            broadcast_dur_min=broadcast_dur_min,
            allow_cross_type=allow_cross_type,
            cancel_event=cancel_event,
            include_ai_ctx=ai_ctx,
        )

        if cancel_event and cancel_event.is_set():
            return None, True

        ai_res = prov_data.get("ai_res")
        has_det_hit = bool(
            prov_data.get("tmdb_movie")
            or prov_data.get("cm_movie")
            or prov_data.get("tmdb_tv")
            or prov_data.get("cm_tv")
        )

        if ai_res:
            prelim_result = None
            det_ok = False
            mismatch_reasons = []
            if has_det_hit:
                prelim_result = self._assemble_result(
                    parsed, prov_data, live_ctx, lang_code, source_badges, ai_res=ai_res, cached_show=cached_show, guide_genre=guide_genre
                )
                det_ok, mismatch_reasons = _check_det_matches_ai(
                    prelim_result,
                    ai_res,
                    parsed,
                    raw_epg_text="{} {}".format(epg_title, epg_desc),
                    broadcast_dur_min=broadcast_dur_min,
                )
                if not det_ok:
                    print(
                        "[XStreamityPVR][LiveEnricher] Reconciling mismatched hit '{}' ({}) for '{}': {}".format(
                            prelim_result.get("display_title", ""),
                            prelim_result.get("year", ""),
                            query_for_parse,
                            ", ".join(mismatch_reasons),
                        )
                    )

            if (not has_det_hit) or (not det_ok):
                old_title_norm = normalize_compare(parsed["clean_title"])
                old_orig_norm = normalize_compare(parsed.get("original_title", ""))
                old_eng_norm = normalize_compare(parsed.get("english_title", ""))
                old_se = (parsed.get("season"), parsed.get("episode"))

                refined_parsed = dict(parsed)
                if ai_res.get("cast") and not refined_parsed.get("cast"):
                    refined_parsed["cast"] = str(ai_res["cast"]).strip()
                if ai_res.get("director") and not refined_parsed.get("director"):
                    refined_parsed["director"] = str(ai_res["director"]).strip()

                if media_kind_hint not in ("movie", "series"):
                    ai_type_raw = str(ai_res.get("type", "")).lower()
                    if any(k in ai_type_raw for k in ("series", "tv", "show", "episode")):
                        refined_parsed["kind"] = "episode" if (ai_res.get("season") is not None or ai_res.get("episode") is not None) else "series"
                    elif any(k in ai_type_raw for k in ("movie", "film", "cine")):
                        refined_parsed["kind"] = "movie"
                    elif any(k in ai_type_raw for k in ("sport", "fútbol", "fußball")):
                        refined_parsed["kind"] = "sports"
                    elif any(k in ai_type_raw for k in ("news", "noticia", "nachricht")):
                        refined_parsed["kind"] = "news"

                ai_show_t = str(ai_res.get("show_title") or "").strip()
                ai_orig_t = str(ai_res.get("original_title") or "").strip()
                ai_eng_t = str(ai_res.get("english_title") or "").strip()
                query_title_for_sim = parsed.get("prefix_title") or parsed.get("clean_title") or query_for_parse

                is_direct_match = bool(
                    _is_direct_title_match(query_title_for_sim, ai_show_t)
                    or _is_direct_title_match(query_title_for_sim, ai_orig_t)
                    or _is_direct_title_match(query_title_for_sim, ai_eng_t)
                )
                orig_differs = bool(ai_orig_t and not _is_direct_title_match(query_title_for_sim, ai_orig_t))
                eng_differs = bool(ai_eng_t and not _is_direct_title_match(query_title_for_sim, ai_eng_t))
                needs_ground_truth_verify = bool(
                    ((not is_direct_match) and (ai_orig_t or ai_eng_t or ai_show_t))
                    or orig_differs
                    or eng_differs
                )

                if ai_eng_t:
                    refined_parsed["english_title"] = ai_eng_t

                ai_imdb_hint = ""
                if is_direct_match and not orig_differs and not eng_differs:
                    if ai_show_t:
                        refined_parsed["clean_title"] = ai_show_t
                    if ai_orig_t:
                        refined_parsed["original_title"] = ai_orig_t
                    if ai_res.get("year") and not refined_parsed.get("year"):
                        refined_parsed["year"] = str(ai_res["year"]).strip()[:4]
                    ai_imdb_hint = str(ai_res.get("imdb_id") or "").strip()
                elif needs_ground_truth_verify:
                    chosen_t = ai_orig_t if orig_differs else (ai_eng_t if eng_differs else (ai_orig_t or ai_show_t))
                    refined_parsed["clean_title"] = chosen_t
                    refined_parsed["original_title"] = ai_orig_t or chosen_t
                    if ":" in chosen_t and refined_parsed["kind"] in ("series", "episode"):
                        refined_parsed["prefix_title"] = chosen_t.split(":", 1)[0].strip()
                    if ai_res.get("year") and not refined_parsed.get("year"):
                        refined_parsed["year"] = str(ai_res["year"]).strip()[:4]
                    ai_imdb_hint = str(ai_res.get("imdb_id") or "").strip()
                    print(
                        "[XStreamityPVR][LiveEnricher] Trying AI-translated title '{}' (en='{}') for '{}' (will verify)".format(
                            chosen_t, ai_eng_t, query_title_for_sim
                        )
                    )

                if ai_res.get("season") is not None and media_kind_hint != "movie":
                    try:
                        refined_parsed["season"] = int(ai_res["season"])
                    except Exception:
                        pass
                if ai_res.get("episode") is not None and media_kind_hint != "movie":
                    try:
                        refined_parsed["episode"] = int(ai_res["episode"])
                    except Exception:
                        pass
                if ai_res.get("episode_title"):
                    refined_parsed["episode_title"] = str(ai_res["episode_title"]).strip()

                new_title_norm = normalize_compare(refined_parsed["clean_title"])
                new_orig_norm = normalize_compare(refined_parsed.get("original_title", ""))
                new_eng_norm = normalize_compare(refined_parsed.get("english_title", ""))
                new_se = (refined_parsed.get("season"), refined_parsed.get("episode"))

                need_requery = (is_direct_match or needs_ground_truth_verify) and (
                    (not det_ok)
                    or (new_title_norm not in (old_title_norm, old_orig_norm, old_eng_norm))
                    or (new_orig_norm and new_orig_norm not in (old_title_norm, old_orig_norm, old_eng_norm))
                    or (new_eng_norm and new_eng_norm not in (old_title_norm, old_orig_norm, old_eng_norm))
                    or new_se != old_se
                    or bool(ai_imdb_hint)
                    or bool(refined_parsed.get("year") and not parsed.get("year"))
                )
                if need_requery and refined_parsed["kind"] not in ("news", "sports") and not (cancel_event and cancel_event.is_set()):
                    if status_cb:
                        status_cb("Refining metadata with verified identification...")
                    re_prov = self._query_providers_for_parsed(
                        refined_parsed,
                        lang_code,
                        region_hint,
                        ai_imdb_hint=ai_imdb_hint,
                        tmdb_id_hint=tmdb_id_hint,
                        imdb_id_hint=imdb_id_hint,
                        ref_desc=(epg_desc if not manual_query else ""),
                        broadcast_dur_min=broadcast_dur_min,
                        allow_cross_type=allow_cross_type,
                        cancel_event=cancel_event,
                        include_ai_ctx=None,
                    )
                    re_has_det = bool(
                        re_prov.get("tmdb_movie")
                        or re_prov.get("cm_movie")
                        or re_prov.get("tmdb_tv")
                        or re_prov.get("cm_tv")
                        or re_prov.get("tvmaze")
                    )
                    if re_has_det:
                        re_result = self._assemble_result(
                            refined_parsed, re_prov, live_ctx, lang_code, source_badges, ai_res=ai_res, cached_show=cached_show, guide_genre=guide_genre
                        )
                        if needs_ground_truth_verify:
                            gt_ok, gt_reason = _verify_translated_hit(
                                re_result,
                                parsed,
                                orig_epg_desc or epg_desc,
                                broadcast_dur_min=broadcast_dur_min,
                                ai_res=ai_res,
                            )
                            if gt_ok:
                                print(
                                    "[XStreamityPVR][LiveEnricher] Verified translated hit '{}' ({}) via {}".format(
                                        re_result.get("display_title", ""), re_result.get("year", ""), gt_reason
                                    )
                                )
                                prov_data = re_prov
                                parsed = refined_parsed
                            else:
                                print(
                                    "[XStreamityPVR][LiveEnricher] Rejected translated hit '{}' ({}) for '{}': {}".format(
                                        re_result.get("display_title", ""), re_result.get("year", ""), query_title_for_sim, gt_reason
                                    )
                                )
                                if not det_ok:
                                    prov_data = {
                                        "tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None,
                                        "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res,
                                    }
                                    parsed = refined_parsed
                        else:
                            re_ok, _re_reasons = _check_det_matches_ai(
                                re_result,
                                ai_res,
                                refined_parsed,
                                raw_epg_text="{} {}".format(epg_title, epg_desc),
                                broadcast_dur_min=broadcast_dur_min,
                            )
                            if re_ok:
                                prov_data = re_prov
                                parsed = refined_parsed
                            elif not det_ok:
                                prov_data = {
                                    "tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None,
                                    "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res,
                                }
                                parsed = refined_parsed
                    elif not det_ok:
                        prov_data = {
                            "tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None,
                            "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res,
                        }
                        parsed = refined_parsed
                elif not det_ok:
                    prov_data = {
                        "tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None,
                        "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res,
                    }
                    parsed = refined_parsed
            else:
                if ai_res.get("cast") and not parsed.get("cast"):
                    parsed["cast"] = str(ai_res["cast"]).strip()
                if ai_res.get("director") and not parsed.get("director"):
                    parsed["director"] = str(ai_res["director"]).strip()
                ai_res = {"_ai_provider": ai_res.get("_ai_provider", ""), "synopsis": ai_res.get("synopsis", "")}

        if cancel_event and cancel_event.is_set():
            return None, True

        result = self._assemble_result(
            parsed, prov_data, live_ctx, lang_code, source_badges, ai_res=ai_res, cached_show=cached_show, guide_genre=guide_genre
        )
        result["_alias_key"] = alias_key

        if (
            media_kind_hint in ("movie", "series")
            and not has_exact_id
            and len(orig_epg_desc) >= 40
            and not manual_query
            and result.get("enriched_desc")
            and result.get("enriched_desc") != orig_epg_desc
        ):
            ov = _description_overlap_score(orig_epg_desc, result.get("enriched_desc", ""))
            if ov == 0:
                print(
                    "[XStreamityPVR][LiveEnricher] Homonym guard: 0 synopsis overlap for '{}' ({}); preserving original catalog data.".format(
                        orig_epg_title, media_kind_hint
                    )
                )
                result["enriched_desc"] = orig_epg_desc
                result["series_overview"] = orig_epg_desc
                result["cover_url"] = picon_url or result["cover_url"]
                result["rpdb_poster"] = ""
                result["imdb_poster"] = ""
                result["backdrop_url"] = picon_url or ""
                result["logo_url"] = ""
                result["tmdb_id"] = ""
                result["imdb_id"] = ""
                result["ratings"] = {}
                result["source_badges"] = ["Catalog Original (Verified)"]

        self._trigger_gap_fill(result, ctx)

        if cached_show and cached_show.get("ratings"):
            self._save_hierarchical(result, had_match=True)
            return result, True

        if result["kind"] == "show" and not result.get("imdb_id") and not get_omdb_api_key():
            self._save_hierarchical(result, had_match=True)
            return result, True

        return result, False

    def enrich_slow_extras(self, result, cancel_event=None):
        if not result or (cancel_event and cancel_event.is_set()):
            return result

        out = dict(result)
        out["ratings"] = dict(result.get("ratings") or {})
        out["source_badges"] = list(result.get("source_badges") or [])
        cur_kind = out.get("kind", "epg_only")
        media_type = "movie" if cur_kind == "movie" else ("tv" if cur_kind in ("series", "episode") else "any")

        if "Catalog Original (Verified)" in out["source_badges"]:
            return out

        title = out.get("display_title") or ""
        orig_title = out.get("original_title") or title
        prefix_title = out.get("_prefix_title") or ""
        year = out.get("year") or ""
        imdb_id = str(out.get("imdb_id") or "").strip()
        tmdb_id = str(out.get("tmdb_id") or "").strip()

        raw_lang = get_effective_epg_language_code()
        fa_lang = "es" if raw_lang == "es" else "en"
        fetch_fa = bool(get_setting("ratings_fetch_fa", True)) and not GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com")
        fetch_rt = bool(get_setting("ratings_fetch_rt", True)) and cur_kind in ("movie", "series", "episode") and not GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com")
        fetch_omdb = bool(get_omdb_api_key()) and not GLOBAL_HOST_BREAKER.is_blocked("www.omdbapi.com")
        fetch_mdblist = bool(get_mdblist_api_key()) and (imdb_id.startswith("tt") or (tmdb_id.isdigit() and tmdb_id != "0")) and not GLOBAL_HOST_BREAKER.is_blocked("api.mdblist.com")

        fa_res = None
        rt_res = None
        omdb_res = None
        mdb_res = None

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_omdb = pool.submit(
                self._fetch_omdb,
                imdb_id,
                (orig_title or title) if not imdb_id else "",
                year,
                media_type,
                cancel_event,
            ) if fetch_omdb else None

            f_mdb = pool.submit(
                self._fetch_mdblist,
                imdb_id,
                tmdb_id,
                media_type,
                cancel_event,
            ) if fetch_mdblist else None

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

            omdb_res = _safe_fut_result(f_omdb)
            mdb_res = _safe_fut_result(f_mdb)
            fa_res = _safe_fut_result(f_fa)
            rt_res = _safe_fut_result(f_rt)

        if not fa_res and fetch_fa and prefix_title and cur_kind == "epg_only" and not GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com") and not (cancel_event and cancel_event.is_set()):
            fa_res = self._fetch_filmaffinity_fast(prefix_title, prefix_title, year, "any", fa_lang, cancel_event)

        if cancel_event and cancel_event.is_set():
            return out

        if omdb_res:
            if omdb_res.get("imdb_id") and not out.get("imdb_id"):
                out["imdb_id"] = omdb_res["imdb_id"]
                if not out.get("rpdb_poster"):
                    out["rpdb_poster"] = "https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{}.jpg".format(out["imdb_id"])
            if omdb_res.get("imdb_score") is not None and not out["ratings"].get(RATING_SOURCE_IMDB):
                out["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(float(omdb_res["imdb_score"]))
            if omdb_res.get("rt_critic") is not None and not out["ratings"].get(RATING_SOURCE_RT_CRITIC):
                out["ratings"][RATING_SOURCE_RT_CRITIC] = "{}%".format(int(omdb_res["rt_critic"]))
            if omdb_res.get("omdb_poster"):
                out["omdb_poster"] = omdb_res["omdb_poster"]
                if not out.get("cover_url") or out.get("cover_url") == out.get("picon_url"):
                    out["cover_url"] = omdb_res["omdb_poster"]
                if not out.get("backdrop_url"):
                    out["backdrop_url"] = (
                        "https://images.metahub.space/background/medium/{}/img".format(out["imdb_id"])
                        if out.get("imdb_id", "").startswith("tt")
                        else omdb_res["omdb_poster"]
                    )
            if omdb_res.get("omdb_desc"):
                out["_omdb_desc"] = omdb_res["omdb_desc"]
                if not out.get("enriched_desc"):
                    out["enriched_desc"] = omdb_res["omdb_desc"]
            for field in ("year", "genres", "director", "cast", "duration_text"):
                if not out.get(field) and omdb_res.get(field):
                    out[field] = omdb_res[field]
            if cur_kind == "epg_only" and (omdb_res.get("imdb_score") is not None or omdb_res.get("imdb_id")):
                if "EPG Only" in out["source_badges"]:
                    out["source_badges"].remove("EPG Only")
                out["kind"] = omdb_res.get("kind", "movie")
                cur_kind = out["kind"]
                if omdb_res.get("title"):
                    out["display_title"] = omdb_res["title"]
            if "OMDb" not in out["source_badges"]:
                out["source_badges"].append("OMDb")

        if mdb_res:
            if mdb_res.get("imdb_id") and not out.get("imdb_id"):
                out["imdb_id"] = mdb_res["imdb_id"]
            if mdb_res.get("tmdb_id") and not out.get("tmdb_id"):
                out["tmdb_id"] = mdb_res["tmdb_id"]
            if mdb_res.get("imdb_score") is not None and not out["ratings"].get(RATING_SOURCE_IMDB):
                out["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(float(mdb_res["imdb_score"]))
            if mdb_res.get("tmdb_score") is not None and not out["ratings"].get(RATING_SOURCE_TMDB):
                out["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(float(mdb_res["tmdb_score"]))
            if mdb_res.get("rt_critic") is not None and not out["ratings"].get(RATING_SOURCE_RT_CRITIC):
                out["ratings"][RATING_SOURCE_RT_CRITIC] = "{}%".format(int(mdb_res["rt_critic"]))
            if mdb_res.get("rt_audience") is not None and not out["ratings"].get(RATING_SOURCE_RT_AUDIENCE):
                out["ratings"][RATING_SOURCE_RT_AUDIENCE] = "{}%".format(int(mdb_res["rt_audience"]))
            if mdb_res.get("poster") and (not out.get("cover_url") or out.get("cover_url") == out.get("picon_url")):
                out["cover_url"] = mdb_res["poster"]
            if mdb_res.get("backdrop") and not out.get("backdrop_url"):
                out["backdrop_url"] = mdb_res["backdrop"]
            if mdb_res.get("desc") and not out.get("enriched_desc"):
                out["enriched_desc"] = mdb_res["desc"]
            if "MDBList" not in out["source_badges"]:
                out["source_badges"].append("MDBList")

        if fa_res:
            if fa_res.get("fa_score") is not None:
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
                cur_kind = "show"
                if out["_fa_desc"] and not out.get("enriched_desc"):
                    out["enriched_desc"] = out["_fa_desc"]

        if rt_res:
            if rt_res.get("rt_critic") is not None and not out["ratings"].get(RATING_SOURCE_RT_CRITIC):
                out["ratings"][RATING_SOURCE_RT_CRITIC] = "{}%".format(int(rt_res["rt_critic"]))
                if "Rotten Tomatoes" not in out["source_badges"]:
                    out["source_badges"].append("Rotten Tomatoes")
            if rt_res.get("rt_audience") is not None and not out["ratings"].get(RATING_SOURCE_RT_AUDIENCE):
                out["ratings"][RATING_SOURCE_RT_AUDIENCE] = "{}%".format(int(rt_res["rt_audience"]))
            out["_rt_desc"] = rt_res.get("rt_desc", "")

        if not out.get("episode_overview") and not out.get("ai_text_used") and cur_kind in ("movie", "series", "episode"):
            d_src = str(get_setting("desc_source", DESC_SOURCE_TMDB) or DESC_SOURCE_TMDB)
            candidates = {
                DESC_SOURCE_TMDB: out.get("_default_overview", ""),
                DESC_SOURCE_FA: out.get("_fa_desc", ""),
                DESC_SOURCE_IMDB: out.get("_imdb_desc", "") or out.get("_omdb_desc", ""),
                DESC_SOURCE_RT: out.get("_rt_desc", ""),
            }
            chosen = candidates.get(d_src, "")
            if chosen:
                out["enriched_desc"] = chosen

        self._save_hierarchical(out, had_match=(out.get("kind") != "epg_only"))
        return out

    def _save_hierarchical(self, result, had_match=True):
        show_key = result.get("_show_key")
        if not show_key:
            return
        ep_key = result.get("_ep_key") or ""
        alias_key = result.get("_alias_key") or ""
        now = time.time()
        picon_u = result.get("picon_url", "")
        has_art = any(result.get(k) for k in ("rpdb_poster", "episode_still_url", "fa_poster", "omdb_poster", "imdb_poster", "backdrop_url")) or (
            bool(result.get("cover_url")) and result.get("cover_url") != picon_u
        )

        show_rec = {
            "show_key": show_key,
            "kind": "series" if result.get("kind") == "episode" else result.get("kind", "show"),
            "tmdb_id": str(result.get("tmdb_id") or ""),
            "imdb_id": str(result.get("imdb_id") or ""),
            "display_title": result.get("display_title", ""),
            "original_title": result.get("original_title", ""),
            "year": result.get("year", ""),
            "genres": result.get("genres", ""),
            "duration_text": result.get("duration_text", ""),
            "certification": result.get("certification", ""),
            "director": result.get("director", ""),
            "cast": result.get("cast", ""),
            "network": result.get("network", ""),
            "series_overview": result.get("series_overview", ""),
            "enriched_desc": result.get("enriched_desc", "") if not ep_key else result.get("series_overview", ""),
            "ratings": dict(result.get("ratings") or {}),
            "cover_url": result.get("cover_url", ""),
            "rpdb_poster": result.get("rpdb_poster", ""),
            "imdb_poster": result.get("imdb_poster", ""),
            "fa_poster": result.get("fa_poster", ""),
            "omdb_poster": result.get("omdb_poster", ""),
            "backdrop_url": result.get("backdrop_url", ""),
            "logo_url": result.get("logo_url", ""),
            "source_badges": list(result.get("source_badges") or []),
            "ai_provider": result.get("ai_provider", ""),
            "ai_text_used": bool(result.get("ai_text_used", False)) if not ep_key else False,
            "_imdb_desc": result.get("_imdb_desc", ""),
            "_omdb_desc": result.get("_omdb_desc", ""),
            "_fa_desc": result.get("_fa_desc", ""),
            "_rt_desc": result.get("_rt_desc", ""),
            "_default_overview": result.get("_default_overview", ""),
            "_ai_verified": bool(result.get("_ai_verified", False)),
            "created_at": now,
            "last_accessed": now,
        }
        if not (had_match and has_art):
            show_rec["_ttl_override"] = LIVE_INFO_TTL_PARTIAL

        with self._lock:
            existing_sh = self._shows.get(show_key)
            if existing_sh:
                show_rec["created_at"] = existing_sh.get("created_at", now)
                if not show_rec["_ai_verified"] and existing_sh.get("_ai_verified"):
                    show_rec["_ai_verified"] = True
                    show_rec["ai_provider"] = show_rec["ai_provider"] or existing_sh.get("ai_provider", "")
            self._shows[show_key] = show_rec

            if ep_key:
                ep_rec = {
                    "ep_key": ep_key,
                    "show_key": show_key,
                    "season": result.get("season"),
                    "episode": result.get("episode"),
                    "episode_code": result.get("episode_code", ""),
                    "episode_title": result.get("episode_title", ""),
                    "episode_overview": result.get("episode_overview", ""),
                    "episode_still_url": result.get("episode_still_url", ""),
                    "ai_provider": result.get("ai_provider", ""),
                    "ai_text_used": bool(result.get("ai_text_used", False)),
                    "_ai_verified": bool(result.get("_ai_verified", False)),
                    "created_at": now,
                    "last_accessed": now,
                }
                existing_ep = self._episodes.get(ep_key)
                if existing_ep:
                    ep_rec["created_at"] = existing_ep.get("created_at", now)
                self._episodes[ep_key] = ep_rec

            if alias_key and had_match:
                self._epg_aliases[alias_key] = {"show_key": show_key, "ep_key": ep_key}

        self._save_cache()

    def enrich(self, context, manual_query=None, cancel_event=None, force_refresh=False, status_cb=None, allow_ai=True, partial_cb=None):
        res, complete = self.enrich_fast(
            context,
            manual_query=manual_query,
            cancel_event=cancel_event,
            force_refresh=force_refresh,
            status_cb=status_cb,
            allow_ai=allow_ai,
            partial_cb=partial_cb,
        )
        if res is None or complete:
            return res
        return self.enrich_slow_extras(res, cancel_event=cancel_event)
# EOF