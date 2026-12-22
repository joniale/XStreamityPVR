# -*- coding: utf-8 -*-
import difflib
import html
import re
from datetime import datetime

from .ratings_manager import clean_iptv_title, normalize_compare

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
    # Matches S04E05, S4 E5, S5/E22, S4, F5, S4-E5
    re.compile(r"\bS(\d{1,2})\s*[,.\-_x/:]?\s*[EF](\d{1,3})\b", re.IGNORECASE),
    # Matches Spanish T01E02 / T1C2
    re.compile(r"\bT(\d{1,2})\s*[,.\-_x/:]?\s*[EC](\d{1,3})\b", re.IGNORECASE),
    # Matches "Staffel: 4 Folge: 5", "Season 4, Episode 5", "St. 4, Flg. 5"
    re.compile(
        r"\b(?:season|series|temporada|staffel|st\.?)\s*[:.]?\s*(\d{1,2})\s*[,.\-/|;:\s]{0,6}\s*"
        r"(?:episode|ep\.?|episodio|cap[ií]tulo|cap\.?|folge|flg\.?)\s*[:.]?\s*(\d{1,3})\b",
        re.IGNORECASE,
    ),
    # Matches German ordinal form "4. Staffel; 5. Folge"
    re.compile(
        r"\b(\d{1,2})\s*\.\s*(?:staffel|season|temporada)\s*[,.\-/|;:\s]{0,6}\s*"
        r"(\d{1,3})\s*\.\s*(?:folge|episode|episodio|cap[ií]tulo)\b",
        re.IGNORECASE,
    ),
    # Matches "4x05" / "4×5"
    re.compile(r"(?<!\d)(\d{1,2})\s*[x×]\s*(\d{1,3})(?!\d)", re.IGNORECASE),
]

_RE_EP_ONLY = re.compile(
    r"\b(?:episode|ep\.?|episodio|cap[ií]tulo|cap\.?|folge|flg\.?|part|pt\.?|parte|teil)\s*[:.]?\s*(\d{1,4})\b",
    re.IGNORECASE,
)
_RE_SE_TOKEN_ONLY = re.compile(r"^\s*[ST]\d{1,2}\s*[,.\-_x/:\s]?\s*[EFC]\d{1,3}\s*$", re.IGNORECASE)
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
_RE_NON_EP_TITLE_LINE = re.compile(
    r"^(?:regie|director|direcci[oó]n|cast|mit|darsteller|reparto|usa|uk|gb|de|es|fr|it|ca|genre|jahr|year|año|"
    r"sci-?fi|action|drama|comedy|kom[öo]die|thriller|krimi|dokumentation|doku|serie|spielfilm|film)\b",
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


def _safe_opt_int(val):
    if val in (None, "", "null", False):
        return None
    try:
        n = int(str(val).strip())
        return n if n > 0 else None
    except Exception:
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


def _collect_ep_title_candidates(parsed, ai_res=None):
    cands = []
    if parsed:
        cands.extend([
            parsed.get("episode_title"),
            parsed.get("candidate_episode_title"),
            parsed.get("english_episode_title"),
        ])
    if ai_res:
        cands.extend([
            ai_res.get("episode_title"),
            ai_res.get("english_episode_title"),
        ])
    return _dedupe_titles(cands)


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


def _strip_html(text):
    t = re.sub(r"<[^>]+>", " ", str(text or ""))
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def _extract_se_from_text(text):
    if not text:
        return None, None
    for idx, pat in enumerate(_EP_PATTERNS):
        for m in pat.finditer(text):
            try:
                s = int(m.group(1))
                e = int(m.group(2))
                # Ignore aspect ratios such as 16x9, 4x3, 16x10
                if idx == 4 and (s, e) in ((16, 9), (4, 3), (16, 10)):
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


def clean_episode_subtitle(raw_sub):
    """
    Clean Rytec DE compound subtitles such as:
      'S5/E22 ║ Als die Götter starben ║ Xena, the Warrior Princess ║ Fantasyserie ║ NZ, USA ║ 2000 ║ 12'
    Returns (season, episode, clean_title).
    """
    s = str(raw_sub or "").strip()
    if not s:
        return None, None, ""
    season, episode = _extract_se_from_text(s)
    if "║" in s:
        parts = [p.strip() for p in s.split("║") if p.strip()]
        chosen = ""
        for p in parts:
            if not _RE_SE_TOKEN_ONLY.match(p):
                chosen = p
                break
        if not chosen and parts:
            chosen = parts[0]
        s = chosen
    for pat in _EP_PATTERNS:
        s = pat.sub("", s)
    s = _RE_EP_ONLY.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" -:|,")
    return season, episode, s


def _extract_desc_episode_title(raw_title, raw_desc):
    """
    Detect OpenViX DVB/EPGShare pattern where short_desc (line 1 before '\\n')
    holds the episode title (e.g. 'S4 E5 Reisende\\nAuf dem Weg zurück...').
    """
    if not raw_desc or "\n" not in raw_desc:
        return ""
    parts = raw_desc.split("\n", 1)
    first_line = parts[0].strip(" -:\t")
    rest = parts[1].strip() if len(parts) > 1 else ""
    if not first_line or not rest or len(rest) < 25:
        return ""
    if not (3 <= len(first_line) <= 95):
        return ""
    if first_line.endswith((".", "!", "?", "…")):
        return ""
    if first_line.count(",") >= 3:
        return ""
    if ":" in first_line and _RE_NON_EP_TITLE_LINE.match(first_line):
        return ""
    if _RE_NON_EP_TITLE_LINE.match(first_line) and len(first_line.split()) <= 3:
        return ""
    _s, _e, cleaned = clean_episode_subtitle(first_line)
    if not (3 <= len(cleaned) <= 68):
        return ""
    if _title_sim(cleaned, raw_title) >= 0.85:
        return ""
    return cleaned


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


def parse_live_epg_context(
    epg_title,
    epg_desc="",
    epg_genre="",
    ep_num_hint="",
    ep_num_sys="",
    year_hint="",
    director_hint="",
    cast_hint="",
    subtitle_hint="",
):
    raw_title = str(epg_title or "").strip()
    raw_desc = str(epg_desc or "").strip()
    raw_genre = str(epg_genre or "").strip()
    raw_sub = str(subtitle_hint or "").strip()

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

    # Parse explicit season/episode with strict source tracking so EPG text beats XMLTV xmltv_ns
    season = None
    episode = None
    epg_index_source = ""

    sub_s, sub_e, clean_sub = clean_episode_subtitle(raw_sub)

    s_t, e_t = _extract_se_from_text(work_title)
    if s_t is not None or e_t is not None:
        season, episode = s_t, e_t
        epg_index_source = "title"

    if season is None and episode is None and (sub_s is not None or sub_e is not None):
        season, episode = sub_s, sub_e
        epg_index_source = "subtitle"

    if season is None and episode is None:
        s_d, e_d = _extract_se_from_text(raw_desc[:500])
        if s_d is not None or e_d is not None:
            season, episode = s_d, e_d
            epg_index_source = "desc"

    if season is None and episode is None and ep_num_hint:
        s_h, e_h = _extract_se_from_text(str(ep_num_hint))
        if s_h is not None or e_h is not None:
            season, episode = s_h, e_h
            epg_index_source = "ep_num_text"
        else:
            m_ns = _RE_XMLTV_NS.match(str(ep_num_hint))
            if m_ns:
                try:
                    a = int(m_ns.group(1))
                    b = int(m_ns.group(2))
                    sys_low = str(ep_num_sys or "").strip().lower()
                    if sys_low == "xmltv_ns" or a == 0 or b == 0:
                        season, episode = a + 1, b + 1
                        epg_index_source = "xmltv_ns"
                    else:
                        season, episode = a, b
                        epg_index_source = "onscreen"
                except Exception:
                    pass

    if (season is not None or episode is not None) and kind == "unknown":
        kind = "episode"

    show_title = work_title
    for pat in _EP_PATTERNS:
        show_title = pat.sub("", show_title)
    show_title = _RE_EP_ONLY.sub("", show_title)

    episode_title = ""
    candidate_ep_title = ""
    prefix_title = ""
    m_split = re.match(r"^(.{3,42}?)\s*(?::|\s-\s)\s*(.{3,80})$", show_title.strip(" -:"))
    if m_split:
        left = m_split.group(1).strip()
        right = m_split.group(2).strip()
        prefix_title = clean_iptv_title(left)
        _rs, _re, right_clean = clean_episode_subtitle(right)
        candidate_ep_title = right_clean or right
        if season is not None or episode is not None or kind == "episode":
            show_title = left
            episode_title = candidate_ep_title

    if clean_sub and _title_sim(clean_sub, show_title) < 0.85:
        if not candidate_ep_title:
            candidate_ep_title = clean_sub
        if not episode_title and (season is not None or episode is not None or kind in ("series", "episode")):
            episode_title = clean_sub

    if not candidate_ep_title and kind != "movie":
        desc_ep_cand = _extract_desc_episode_title(raw_title, raw_desc)
        if desc_ep_cand:
            candidate_ep_title = desc_ep_cand
            if not episode_title and (season is not None or episode is not None or kind in ("series", "episode")):
                episode_title = desc_ep_cand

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

    # Remember authoritative EPG episode index (only from explicit EPG text or onscreen)
    epg_season = season if epg_index_source in ("title", "subtitle", "desc", "ep_num_text", "onscreen") else None
    epg_episode = episode if epg_index_source in ("title", "subtitle", "desc", "ep_num_text", "onscreen") else None

    return {
        "raw_title": raw_title,
        "clean_title": clean_title,
        "prefix_title": prefix_title if (prefix_title and prefix_title.lower() != clean_title.lower()) else "",
        "episode_title": clean_iptv_title(episode_title) if episode_title else "",
        "candidate_episode_title": clean_iptv_title(candidate_ep_title) if candidate_ep_title else "",
        "english_episode_title": "",
        "raw_episode_title": episode_title or candidate_ep_title,
        "original_title": orig_title,
        "english_title": "",
        "kind": kind,
        "season": season,
        "episode": episode,
        "epg_season": epg_season,
        "epg_episode": epg_episode,
        "epg_index_source": epg_index_source,
        "year": year,
        "director": director,
        "cast": cast,
    }


def _is_alt_epg_same_show(orig_title, orig_desc, guide_hit):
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

    if _title_sim(clean_iptv_title(ot), clean_iptv_title(at)) >= 0.62:
        return True
    ot_head = ot.split(" - ", 1)[0].split(": ", 1)[0].strip()
    at_head = at.split(" - ", 1)[0].split(": ", 1)[0].strip()
    if len(ot_head) >= 4 and len(at_head) >= 4 and _title_sim(clean_iptv_title(ot_head), clean_iptv_title(at_head)) >= 0.80:
        return True
    return False


def _is_alt_epg_better(orig_title, orig_desc, guide_hit):
    if not _is_alt_epg_same_show(orig_title, orig_desc, guide_hit):
        return False
    ot = str(orig_title or "").strip()
    od = str(orig_desc or "").strip()
    if not ot:
        return True
    at = str(guide_hit.get("title") or "").strip()
    ast = str(guide_hit.get("subtitle") or "").strip()
    ad = str(guide_hit.get("desc") or "").strip()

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

    # Strict spin-off guard for TV series: 'Stargate SG-1' vs 'Stargate Atlantis' (~0.62 sim) MUST reconcile!
    title_conflict = False
    ai_show_only = _expand_ai_title_variants(ai_res, include_show=True)
    ai_cands = list(ai_show_only)
    if not ai_cands and parsed.get("clean_title"):
        ai_cands.append(parsed["clean_title"])
    if ai_cands and res_disp:
        max_t_sim = max(
            max(_title_sim(t, res_disp), _title_sim(t, res_orig) if res_orig else 0.0)
            for t in ai_cands
        )
        gen_coll = any(_is_generic_word_collision(t, res_disp) for t in ai_cands if t)
        min_sim = 0.82 if (m_type == "tv" and ai_show_only) else 0.60
        if gen_coll or (max_t_sim < min_sim and not result.get("_from_imdb_aka")):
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
            # For TV spin-offs (e.g. Stargate SG-1 vs Atlantis), AI show_title mismatch ALWAYS triggers reconcile
            if (m_type == "tv" and ai_show_only and max_t_sim < 0.82) or not has_gt:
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
# EOF