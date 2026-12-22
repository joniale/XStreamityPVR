# -*- coding: utf-8 -*-
import base64
import difflib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote, quote_plus

import requests
from requests.adapters import HTTPAdapter

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from .epg_parser import (
    _LANG_FULL_NAMES,
    _collect_ep_title_candidates,
    _dedupe_titles,
    _description_overlap_score,
    _is_generic_word_collision,
    _is_pure_aka_candidate,
    _parse_percent_int,
    _parse_rating_10,
    _parse_runtime_minutes,
    _people_overlap,
    _runtime_compat_score,
    _safe_opt_int,
    _strip_html,
    _title_sim,
    _year_matches_release_info,
)
from .pvr_config import (
    AI_PROVIDER_DISABLED,
    AI_PROVIDER_GEMINI,
    AI_PROVIDER_GROQ_GPT120B,
    AI_PROVIDER_GROQ_GPT20B,
    AI_PROVIDER_GROQ_QWEN,
    get_ai_api_key,
    get_mdblist_api_key,
    get_omdb_api_key,
    get_setting,
)
from .ratings_manager import get_current_xstreamity_language_param, normalize_compare
from .tv_guide_providers import GLOBAL_HOST_BREAKER

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"


def fetch_xtream_short_epg(player_api, stream_id, serveroffset=0, timeout=(3.5, 5.5)):
    if not player_api or not stream_id:
        return None
    url = "{}&action=get_short_epg&stream_id={}&limit=3".format(player_api, stream_id)
    try:
        r = requests.get(url, headers={"User-Agent": _UA}, timeout=timeout, verify=False)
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

    import time as _time
    now = _time.time()
    cur = None
    nxt = None
    for i, ev in enumerate(parsed):
        if ev["start_ts"] <= now < ev["end_ts"]:
            cur = ev
            nxt = parsed[i + 1] if i + 1 < len(parsed) else None
            break
        if ev["end_ts"] > now and cur is None:
            cur = ev
            nxt = parsed[i + 1] if i + 1 < len(parsed) else None
            break
    if not cur:
        cur = parsed[0]
        nxt = parsed[1] if len(parsed) > 1 else None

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


def _name_matches_any(name, cands, threshold=0.68):
    if not name or not cands:
        return False
    return max(_title_sim(c, name) for c in cands) >= threshold


class EPGProviders:
    """
    Isolated HTTP / AI / Metadata clients for LiveEPGEnricher.
    Preserves full HostBreaker protection (ConnectTimeout immediate, ReadTimeout soft),
    diagnostic logging, and title-verified episode matching with off-by-one neighbor check.
    """

    def __init__(self, tmdb_key):
        self._tmdb_key = tmdb_key
        self._thread_local = threading.local()
        self._groq_working_model = "qwen/qwen3.8-27b"

    def get_session(self):
        sess = getattr(self._thread_local, "http_session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def lang_param(self, lang_code):
        return {
            "es": "es-ES",
            "de": "de-DE",
            "en": "en-US",
            "fr": "fr-FR",
            "it": "it-IT",
            "pt": "pt-PT",
        }.get(str(lang_code or "").lower(), get_current_xstreamity_language_param())

    # ------------------------------------------------------------------
    # AI EPG Assistant (Groq Cloud multi-model fallback / Gemini 2.0)
    # ------------------------------------------------------------------
    def consult_ai_epg(
        self,
        channel_name,
        epg_title,
        epg_desc,
        lang_code,
        expected_type_hint="",
        broadcast_dur_min=0,
        cancel_event=None,
    ):
        provider = str(get_setting("ai_epg_provider", AI_PROVIDER_DISABLED) or AI_PROVIDER_DISABLED).lower()
        if provider == AI_PROVIDER_DISABLED or (cancel_event and cancel_event.is_set()):
            return None
        api_key = get_ai_api_key()
        if not api_key:
            return None

        target_lang = _LANG_FULL_NAMES.get(str(lang_code or "en").lower(), "English")
        type_rule = ""
        if expected_type_hint == "series":
            type_rule = "9. STRICT EXPECTED TYPE: This item is a TV SERIES (NOT a movie or short film).\n"
        elif expected_type_hint == "movie":
            type_rule = "9. STRICT EXPECTED TYPE: This item is a MOVIE / DOCUMENTARY FILM (NOT a TV series).\n"

        sys_prompt = (
            "You are a strict TV/Catalog metadata expert.\n"
            "CRITICAL RULES:\n"
            "1. The broadcast/catalog Title, Desc, Channel and Duration are the ABSOLUTE GROUND TRUTH anchor. Never confuse homonyms.\n"
            "2. Distinguish RELEASE YEAR ('year') from fictional story setting years inside the plot.\n"
            "3. For TV series episodes (e.g. 'Stargate - Reisende', 'Stargate: Kinder der Götter', 'Inspector Barnaby: Haus voller Hass'), "
            "identify the EXACT series/spin-off name (e.g. 'Stargate Atlantis' for 'Reisende'/'Travelers', NOT 'Stargate SG-1'!). "
            "Put ONLY the series name in 'show_title'/'original_title'/'english_title' (NEVER append the episode subtitle). "
            "Extract the episode name from Title OR the first line/body of Desc into 'episode_title', AND provide its exact English episode title in 'english_episode_title' when known.\n"
            "4. Remember 90-minute TV crime episodes like 'Inspector Barnaby', 'Tatort', 'Wilsberg', 'Der Alte', 'Columbo' are type 'series', NOT 'movie'.\n"
            "5. If Title is a local German/Spanish regional reality/docu/show (e.g. Kabel Eins, ZDF, Antena 3 productions), DO NOT map it to an unrelated US/UK show sharing a generic word — keep 'original_title' equal to 'show_title', 'english_title' empty, and 'imdb_id' empty.\n"
            "6. If Title is a TV series episode, set 'season' and 'episode' integers ONLY if 100% certain for that exact episode title; otherwise leave them null (never guess!). ALWAYS fill 'episode_title' and 'english_episode_title'.\n"
            "7. For TV series episodes, put the specific EPISODE plot in 'episode_synopsis' and the general SERIES premise in 'synopsis' (both strictly in " + target_lang + "). For movies, put the movie synopsis in 'synopsis' and leave 'episode_synopsis' empty.\n"
            "8. Do NOT guess 'imdb_id' — leave \"\" unless 100% certain of the exact verified ID.\n"
            + type_rule +
            "Return ONLY a strict valid JSON object:\n"
            '{"type":"movie|series|episode|show|sports|news","show_title":"canonical series or movie title ONLY",'
            '"original_title":"original title ONLY","english_title":"english title ONLY if different",'
            '"season":null,"episode":null,"episode_title":"","english_episode_title":"","year":"","genres":"",'
            '"imdb_id":"","cast":"","director":"",'
            '"episode_synopsis":"specific episode synopsis in target language if TV episode else empty",'
            '"synopsis":"accurate series or movie synopsis in target language"}'
        )
        dur_line = "Duration: {} min\n".format(int(broadcast_dur_min)) if broadcast_dur_min > 0 else ""
        user_msg = "Channel: {}\n{}Title: {}\nDesc: {}".format(
            channel_name, dur_line, epg_title, (epg_desc or "")[:900]
        )

        sess = self.get_session()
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
                    "max_completion_tokens": 650,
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
                        headers={
                            "Authorization": "Bearer " + api_key,
                            "Content-Type": "application/json",
                            "User-Agent": _UA,
                        },
                        json=payload,
                        timeout=(2.5, 5.0),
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
                            "maxOutputTokens": 650,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=(2.5, 5.5),
                    verify=False,
                )
                code = r.status_code
                if code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(host)
                    data = r.json() or {}
                    parts = (((data.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                    if parts:
                        raw_text = parts[0].get("text", "")
                else:
                    print("[XStreamityPVR][AI-Gemini] HTTP {}: {}".format(code, r.text[:180]))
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
    # TMDB Core & Movie Lookups
    # ------------------------------------------------------------------
    def tmdb_get(self, url, cancel_event=None):
        host = "api.themoviedb.org"
        if GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self.get_session()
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

    def find_tmdb_id_by_imdb(self, imdb_id, media_type, cancel_event=None):
        if not imdb_id or not str(imdb_id).startswith("tt"):
            return ""
        u = "https://api.themoviedb.org/3/find/{}?api_key={}&external_source=imdb_id".format(
            quote(str(imdb_id).strip(), safe=""), self._tmdb_key
        )
        data = self.tmdb_get(u, cancel_event=cancel_event)
        if not data:
            return ""
        rows = data.get("tv_results" if media_type == "tv" else "movie_results") or []
        return str(rows[0]["id"]) if (rows and rows[0].get("id")) else ""

    def fetch_tmdb_movie_by_id(self, tid, year="", lang_code="en", cancel_event=None):
        lp = self.lang_param(lang_code)
        du = "https://api.themoviedb.org/3/movie/{}?api_key={}&append_to_response=credits,images,release_dates,external_ids&include_image_language=en,es,de,null&language={}".format(
            tid, self._tmdb_key, quote(lp, safe="")
        )
        d = self.tmdb_get(du, cancel_event=cancel_event)
        if not d or not d.get("id"):
            return None

        overview = str(d.get("overview") or "").strip()
        if not overview and not lp.startswith("en"):
            d_en = self.tmdb_get(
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
        rel = str(d.get("release_date") or "")

        return {
            "tmdb_id": str(tid),
            "imdb_id": str((d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id") or ""),
            "title": str(d.get("title") or "").strip(),
            "original_title": str(d.get("original_title") or "").strip(),
            "year": rel[:4] if len(rel) >= 4 else year,
            "overview": overview,
            "tagline": str(d.get("tagline") or "").strip(),
            "runtime": int(d.get("runtime") or 0),
            "genres": genres,
            "cast": cast,
            "director": directors,
            "poster_url": "https://image.tmdb.org/t/p/w400{}".format(d["poster_path"]) if d.get("poster_path") else "",
            "backdrop_url": "https://image.tmdb.org/t/p/w780{}".format(d["backdrop_path"]) if d.get("backdrop_path") else "",
            "logo_url": "https://image.tmdb.org/t/p/w300{}".format(logos[0]["file_path"]) if logos and logos[0].get("file_path") else "",
            "tmdb_score": _parse_rating_10(d.get("vote_average")),
        }

    def fetch_tmdb_movie(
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
            hit = self.fetch_tmdb_movie_by_id(str(tmdb_id_hint), year=year, lang_code=lang_code, cancel_event=cancel_event)
            if hit:
                return hit
        if imdb_id_hint and str(imdb_id_hint).startswith("tt"):
            found_tid = self.find_tmdb_id_by_imdb(imdb_id_hint, "movie", cancel_event=cancel_event)
            if found_tid:
                hit = self.fetch_tmdb_movie_by_id(found_tid, year=year, lang_code=lang_code, cancel_event=cancel_event)
                if hit:
                    if imdb_hint_verified:
                        return hit
                    sim = max(_title_sim(title, hit.get("title", "")), _title_sim(title, hit.get("original_title", "")))
                    ov = _description_overlap_score(ref_desc, hit.get("overview", ""))
                    _yb, year_ok = _year_matches_release_info(year, hit.get("year", ""), media_type="movie")
                    if (sim >= 0.72 and year_ok) or ov >= 2:
                        return hit

        lp = self.lang_param(lang_code)
        results = []
        seen_tids = set()
        for q_try in _dedupe_titles([orig_title, title]):
            if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                return None
            yr_q = "&primary_release_year={}".format(quote(year, safe="")) if year else ""
            su = "https://api.themoviedb.org/3/search/movie?api_key={}&query={}{}&language={}".format(
                self._tmdb_key, quote(q_try, safe=""), yr_q, quote(lp, safe="")
            )
            cand_res = (self.tmdb_get(su, cancel_event=cancel_event) or {}).get("results") or []
            if not cand_res and year and not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                su2 = "https://api.themoviedb.org/3/search/movie?api_key={}&query={}&language={}".format(
                    self._tmdb_key, quote(q_try, safe=""), quote(lp, safe="")
                )
                cand_res = (self.tmdb_get(su2, cancel_event=cancel_event) or {}).get("results") or []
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
            sim = max(
                _title_sim(title, item.get("title") or ""),
                _title_sim(title, item.get("original_title") or ""),
                _title_sim(orig_title or title, item.get("original_title") or ""),
            )
            if sim < 0.65:
                continue
            yb, _ok = _year_matches_release_info(year, str(item.get("release_date") or ""), media_type="movie")
            pop_b = min(0.18, float(item.get("popularity") or 0.0) / 250.0)
            ov_bonus = min(0.45, 0.15 * _description_overlap_score(ref_desc, item.get("overview", "")))
            scored.append((sim + yb + ov_bonus + pop_b, item))

        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)

        top_items = [item for _sc, item in scored[:3]]
        need_deep = len(top_items) > 1 and (broadcast_dur_min >= 60 or ref_dir or ref_cast or year)
        if not need_deep:
            return self.fetch_tmdb_movie_by_id(top_items[0].get("id"), year=year, lang_code=lang_code, cancel_event=cancel_event)

        with ThreadPoolExecutor(max_workers=min(3, len(top_items))) as pool:
            details = [
                d_obj for d_obj in pool.map(
                    lambda it: self.fetch_tmdb_movie_by_id(it.get("id"), year=year, lang_code=lang_code, cancel_event=cancel_event),
                    top_items,
                )
                if d_obj
            ]
        if not details:
            return None

        best_d = None
        best_sc = -999.0
        for d_obj in details:
            sim = max(_title_sim(title, d_obj.get("title", "")), _title_sim(orig_title or title, d_obj.get("original_title", "")))
            yb, _ok = _year_matches_release_info(year, d_obj.get("year", ""), media_type="movie")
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

    # ------------------------------------------------------------------
    # TMDB TV Series & Title-Verified Episode Resolution
    # ------------------------------------------------------------------
    def _build_tmdb_ep_dict(self, tid, ed, lp, cancel_event=None):
        s_val = ed.get("season_number")
        e_val = ed.get("episode_number")
        ov = str(ed.get("overview") or "").strip()
        if not ov and not lp.startswith("en") and s_val and e_val:
            ed_en = self.tmdb_get(
                "https://api.themoviedb.org/3/tv/{}/season/{}/episode/{}?api_key={}&language=en-US".format(
                    tid, s_val, e_val, self._tmdb_key
                ),
                cancel_event=cancel_event,
            )
            if ed_en:
                ov = str(ed_en.get("overview") or "").strip()
        return {
            "season": s_val,
            "episode": e_val,
            "title": str(ed.get("name") or "").strip(),
            "overview": ov,
            "airdate": str(ed.get("air_date") or "").strip(),
            "still_url": "https://image.tmdb.org/t/p/w780{}".format(ed["still_path"]) if ed.get("still_path") else "",
            "rating": _parse_rating_10(ed.get("vote_average")),
        }

    def fetch_tmdb_episode_details(
        self,
        tid,
        season=None,
        episode=None,
        ep_titles=None,
        lang_code="en",
        seasons_meta=None,
        cancel_event=None,
    ):
        """
        Resolve exact TMDB episode details with strict title verification:
          1. Direct (season, episode) lookup — verified against ep_titles (if supplied).
             Checks both localized and en-US name so German/English titles both verify.
          2. If title mismatch (e.g. off-by-one from 2-part pilot numbering), probes
             adjacent neighbors (episode - 1, episode + 1) in the same season first.
          3. Falls back to parallel full-season scan across ALL seasons (up to 20, never last 5).
          4. If ep_titles were supplied and nothing matched, returns None (never returns the wrong episode!).
        """
        if not tid or GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org") or (cancel_event and cancel_event.is_set()):
            return None

        lp = self.lang_param(lang_code)
        s_num = _safe_opt_int(season)
        e_num = _safe_opt_int(episode)
        ep_cands = _dedupe_titles(ep_titles or [])

        def _probe_se(sn, en):
            ed = self.tmdb_get(
                "https://api.themoviedb.org/3/tv/{}/season/{}/episode/{}?api_key={}&language={}".format(
                    tid, sn, en, self._tmdb_key, quote(lp, safe="")
                ),
                cancel_event=cancel_event,
            )
            if not ed or not (ed.get("name") or ed.get("overview") or ed.get("still_path")):
                return None, False
            if not ep_cands:
                return ed, True
            if _name_matches_any(ed.get("name", ""), ep_cands, threshold=0.68):
                return ed, True
            if not lp.startswith("en"):
                ed_en = self.tmdb_get(
                    "https://api.themoviedb.org/3/tv/{}/season/{}/episode/{}?api_key={}&language=en-US".format(
                        tid, sn, en, self._tmdb_key
                    ),
                    cancel_event=cancel_event,
                )
                if ed_en and _name_matches_any(ed_en.get("name", ""), ep_cands, threshold=0.68):
                    if not ed.get("overview") and ed_en.get("overview"):
                        ed["overview"] = ed_en["overview"]
                    return ed, True
            return ed, False

        if s_num is not None and e_num is not None:
            ed, matched = _probe_se(s_num, e_num)
            if ed and matched:
                return self._build_tmdb_ep_dict(tid, ed, lp, cancel_event=cancel_event)

            if ep_cands and not (cancel_event and cancel_event.is_set()):
                # Probe immediate neighbors first (handles +1/-1 2-part pilot offsets instantly)
                for delta in (-1, 1):
                    cand_e = e_num + delta
                    if cand_e < 1:
                        continue
                    nb_ed, nb_matched = _probe_se(s_num, cand_e)
                    if nb_ed and nb_matched:
                        print(
                            "[XStreamityPVR][LiveEnricher] TMDB neighbor match S{:02d}E{:02d} ('{}') for requested S{:02d}E{:02d}".format(
                                s_num, cand_e, nb_ed.get("name", ""), s_num, e_num
                            )
                        )
                        return self._build_tmdb_ep_dict(tid, nb_ed, lp, cancel_event=cancel_event)

        if not ep_cands:
            return None

        if seasons_meta is None:
            d_meta = self.tmdb_get(
                "https://api.themoviedb.org/3/tv/{}?api_key={}&language={}".format(
                    tid, self._tmdb_key, quote(lp, safe="")
                ),
                cancel_event=cancel_event,
            )
            seasons_meta = (d_meta or {}).get("seasons") or []

        valid_seasons = [
            int(sm["season_number"])
            for sm in seasons_meta
            if isinstance(sm, dict) and sm.get("season_number") and int(sm["season_number"]) > 0
        ]
        if not valid_seasons:
            return None

        # Prioritize requested season first when scanning a show with >20 seasons
        if len(valid_seasons) > 20:
            scan_seasons = []
            if s_num and s_num in valid_seasons:
                scan_seasons.append(s_num)
            for sn in (valid_seasons[:10] + valid_seasons[-10:]):
                if sn not in scan_seasons:
                    scan_seasons.append(sn)
            scan_seasons = scan_seasons[:20]
        else:
            scan_seasons = valid_seasons

        def _scan_lang(scan_lang):
            best_ep_local = None
            best_sim_local = 0.0

            def _fetch_s(sn):
                if cancel_event and cancel_event.is_set():
                    return None
                return self.tmdb_get(
                    "https://api.themoviedb.org/3/tv/{}/season/{}?api_key={}&language={}".format(
                        tid, sn, self._tmdb_key, quote(scan_lang, safe="")
                    ),
                    cancel_event=cancel_event,
                )

            with ThreadPoolExecutor(max_workers=min(4, len(scan_seasons))) as pool:
                for s_obj in pool.map(_fetch_s, scan_seasons):
                    for ep_row in ((s_obj or {}).get("episodes") or []):
                        en_raw = str(ep_row.get("name") or "").strip()
                        if not en_raw:
                            continue
                        sim = max(_title_sim(cq, en_raw) for cq in ep_cands)
                        if sim > best_sim_local and sim >= 0.74:
                            best_sim_local = sim
                            best_ep_local = ep_row
            return best_ep_local, best_sim_local

        best_ep, best_sim = _scan_lang(lp)

        if (best_ep is None or best_sim < 0.74) and not lp.startswith("en") and not (cancel_event and cancel_event.is_set()):
            best_en, sim_en = _scan_lang("en-US")
            if best_en and sim_en >= 0.74:
                sn = best_en.get("season_number")
                en = best_en.get("episode_number")
                loc_ed = self.tmdb_get(
                    "https://api.themoviedb.org/3/tv/{}/season/{}/episode/{}?api_key={}&language={}".format(
                        tid, sn, en, self._tmdb_key, quote(lp, safe="")
                    ),
                    cancel_event=cancel_event,
                )
                if loc_ed and (loc_ed.get("name") or loc_ed.get("overview")):
                    return self._build_tmdb_ep_dict(tid, loc_ed, lp, cancel_event=cancel_event)
                return self._build_tmdb_ep_dict(tid, best_en, "en-US", cancel_event=cancel_event)

        if best_ep:
            return self._build_tmdb_ep_dict(tid, best_ep, lp, cancel_event=cancel_event)
        return None

    def fetch_tmdb_tv_by_id(self, tid, parsed, lang_code="en", cancel_event=None):
        lp = self.lang_param(lang_code)
        du = "https://api.themoviedb.org/3/tv/{}?api_key={}&append_to_response=credits,images,external_ids&include_image_language=en,es,de,null&language={}".format(
            tid, self._tmdb_key, quote(lp, safe="")
        )
        d = self.tmdb_get(du, cancel_event=cancel_event)
        if not d or not d.get("id"):
            return None

        overview = str(d.get("overview") or "").strip()
        if not overview and not lp.startswith("en"):
            d_en = self.tmdb_get(
                "https://api.themoviedb.org/3/tv/{}?api_key={}&language=en-US".format(tid, self._tmdb_key),
                cancel_event=cancel_event,
            )
            if d_en:
                overview = str(d_en.get("overview") or "").strip()

        ep_cands = _collect_ep_title_candidates(parsed)
        ep_data = None
        if (parsed.get("season") is not None and parsed.get("episode") is not None) or ep_cands:
            ep_data = self.fetch_tmdb_episode_details(
                tid,
                season=parsed.get("season"),
                episode=parsed.get("episode"),
                ep_titles=ep_cands,
                lang_code=lang_code,
                seasons_meta=d.get("seasons") or [],
                cancel_event=cancel_event,
            )

        credits = d.get("credits") or {}
        logos = ((d.get("images") or {}).get("logos") or [])
        return {
            "tmdb_id": str(tid),
            "imdb_id": str((d.get("external_ids") or {}).get("imdb_id") or ""),
            "title": str(d.get("name") or "").strip(),
            "original_title": str(d.get("original_name") or "").strip(),
            "year": str(d.get("first_air_date") or "")[:4],
            "overview": overview,
            "genres": " / ".join(g.get("name", "") for g in (d.get("genres") or [])[:4] if g.get("name")),
            "cast": ", ".join(a.get("name", "") for a in (credits.get("cast") or [])[:10] if a.get("name")),
            "poster_url": "https://image.tmdb.org/t/p/w400{}".format(d["poster_path"]) if d.get("poster_path") else "",
            "backdrop_url": "https://image.tmdb.org/t/p/w780{}".format(d["backdrop_path"]) if d.get("backdrop_path") else "",
            "logo_url": "https://image.tmdb.org/t/p/w300{}".format(logos[0]["file_path"]) if logos and logos[0].get("file_path") else "",
            "tmdb_score": _parse_rating_10(d.get("vote_average")),
            "episode": ep_data,
            "_seasons_meta": d.get("seasons") or [],
        }

    def fetch_tmdb_tv_and_episode(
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
            hit = self.fetch_tmdb_tv_by_id(str(tmdb_id_hint), parsed, lang_code=lang_code, cancel_event=cancel_event)
            if hit:
                return hit
        if imdb_id_hint and str(imdb_id_hint).startswith("tt"):
            found_tid = self.find_tmdb_id_by_imdb(imdb_id_hint, "tv", cancel_event=cancel_event)
            if found_tid:
                hit = self.fetch_tmdb_tv_by_id(found_tid, parsed, lang_code=lang_code, cancel_event=cancel_event)
                if hit:
                    if imdb_hint_verified:
                        return hit
                    sim = max(_title_sim(show_title, hit.get("title", "")), _title_sim(show_title, hit.get("original_title", "")))
                    ov = _description_overlap_score(ref_desc, hit.get("overview", ""))
                    if sim >= 0.72 or ov >= 2:
                        return hit

        lp = self.lang_param(lang_code)
        results = []
        seen_tids = set()
        for q_try in _dedupe_titles([parsed.get("original_title"), parsed.get("english_title"), parsed.get("prefix_title"), show_title]):
            if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
                return None
            su = "https://api.themoviedb.org/3/search/tv?api_key={}&query={}&language={}".format(
                self._tmdb_key, quote(q_try, safe=""), quote(lp, safe="")
            )
            for item in ((self.tmdb_get(su, cancel_event=cancel_event) or {}).get("results") or []):
                tid = str(item.get("id") or "")
                if tid and tid not in seen_tids:
                    seen_tids.add(tid)
                    results.append(item)
            if len(results) >= 6:
                break
        if not results:
            return None

        year = str(parsed.get("year") or "").strip()
        scored = []
        for item in results[:8]:
            t1 = item.get("name") or ""
            t2 = item.get("original_name") or ""
            sim = max(
                _title_sim(show_title, t1),
                _title_sim(parsed.get("prefix_title") or show_title, t1),
                _title_sim(parsed.get("original_title") or show_title, t2),
            )
            yb, _ok = _year_matches_release_info(year, str(item.get("first_air_date") or ""), media_type="tv")
            ov_bonus = min(0.45, 0.15 * _description_overlap_score(ref_desc, item.get("overview", "")))
            if sim >= 0.55:
                scored.append((sim + yb + ov_bonus, item))
        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)

        best_item = scored[0][1]
        best_res = self.fetch_tmdb_tv_by_id(best_item.get("id"), parsed, lang_code=lang_code, cancel_event=cancel_event)
        if not best_res:
            return None

        # Preserve spin-off alternatives (e.g. Stargate Atlantis, Stargate Universe) for deterministic episode matching
        alt_ids = [str(it.get("id")) for _sc, it in scored[1:4] if it.get("id")]
        if alt_ids:
            best_res["_alt_tv_ids"] = alt_ids
        return best_res

    # ------------------------------------------------------------------
    # Cinemeta / IMDb Suggestions (VPN-friendly)
    # ------------------------------------------------------------------
    def fetch_imdb_suggestion_poster(self, query_title, media_type="movie", year="", cancel_event=None):
        host = "v3.sg.media-imdb.com"
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return ""
        sess = self.get_session()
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
            if not str(row.get("id") or "").startswith("tt"):
                continue
            qid = str(row.get("qid") or "").lower()
            if (media_type == "tv" and "series" not in qid and "tv" not in qid) or (media_type == "movie" and "series" in qid):
                continue
            img = (row.get("i") or {}).get("imageUrl", "")
            if not img:
                continue
            sim = _title_sim(query_title, row.get("l", ""))
            yb, _ok = _year_matches_release_info(year, str(row.get("yr") or row.get("y") or ""), media_type=media_type)
            if sim >= 0.72 and (sim + yb) > best_sc:
                best_sc = sim + yb
                best_url = str(img).strip()
        return best_url

    def score_cinemeta_meta(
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
            strong_gt = (cast_ov >= 1 or (dir_ov >= 1 and media_type == "movie") or ov_cnt >= 2)
            dur_diff = (broadcast_dur_min - rt_min) if (rt_min > 0 and broadcast_dur_min > 0) else 0
            aka_dur_ok = (media_type != "movie" or rt_min <= 0 or broadcast_dur_min <= 0 or (-22 <= dur_diff <= 45))
            if not ((strong_gt and yr_ok) or (is_pure_aka and aka_dur_ok)):
                return -999.0
            if is_pure_aka:
                meta_cand["_from_imdb_aka"] = True
                sim = max(sim, 0.78)

        dir_b = (0.45 if dir_ov > 0 else (-0.15 if (ref_dir and cand_dir) else 0.0)) if media_type == "movie" else 0.0
        cast_b = min(0.75, 0.30 * cast_ov) if cast_ov > 0 else ((-0.25 if (ref_cast and cand_cast) else 0.0) if media_type == "movie" else 0.0)
        return sim + yb + rt_b + dir_b + cast_b + min(0.45, 0.14 * ov_cnt) + (0.08 if _parse_rating_10(meta_cand.get("imdbRating")) is not None else 0.0)

    def cinemeta_fetch_meta(self, ep, imdb_id, cancel_event=None):
        host = "v3-cinemeta.strem.io"
        if not imdb_id or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self.get_session()
        try:
            rm = sess.get(
                "https://v3-cinemeta.strem.io/meta/{}/{}.json".format(ep, quote(str(imdb_id), safe="")),
                headers={"User-Agent": _UA, "Accept": "application/json"},
                timeout=(2.5, 4.5),
                verify=False,
            )
            if rm.status_code == 200:
                GLOBAL_HOST_BREAKER.mark_ok(host)
                meta = (rm.json() or {}).get("meta")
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

    def cinemeta_search_with_score(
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
        sess = self.get_session()
        hdr = {"User-Agent": _UA, "Accept": "application/json"}
        query_titles = _dedupe_titles([orig_title] + list(alt_titles or []) + [query_title])
        if not query_titles and not imdb_hint:
            return None, -999.0

        if imdb_hint and str(imdb_hint).startswith("tt"):
            mc = self.cinemeta_fetch_meta(ep, imdb_hint, cancel_event=cancel_event)
            if mc and mc.get("name"):
                if imdb_hint_verified:
                    return mc, 2.0
                cand_name = str(mc.get("name", "")).strip()
                sim = max((_title_sim(qt, cand_name) for qt in query_titles), default=0.0)
                ov = _description_overlap_score(ref_desc, mc.get("description", ""))
                rel = str(mc.get("releaseInfo") or mc.get("year") or "")
                _yb, yr_ok = _year_matches_release_info(year, rel, media_type=media_type)
                if (sim >= 0.72 and yr_ok) or ov >= 2:
                    return mc, sim + 0.5
                print(
                    "[XStreamityPVR][LiveEnricher] Rejected unverified AI IMDb {} ('{}', {}) for '{}' (year_hint={}, sim={:.2f})".format(
                        imdb_hint, cand_name, rel, query_title, year, sim
                    )
                )

        cand_ids = []
        alias_ids = set()
        seen_ids = set()
        has_gt = bool(ref_cast or ref_dir or year or len(ref_desc or "") >= 30)

        def _collect(rows, is_imdb_sugg=False):
            scored = []
            fallbacks = []
            for item in (rows or [])[:12]:
                cid = str((item.get("id") if is_imdb_sugg else (item.get("imdb_id") or item.get("id"))) or "").strip()
                if not cid.startswith("tt") or cid in seen_ids:
                    continue
                if is_imdb_sugg:
                    qid = str(item.get("qid") or "").lower()
                    if (media_type == "tv" and "series" not in qid and "tv" not in qid) or (media_type == "movie" and "series" in qid):
                        continue
                    cname, cy, cdesc = str(item.get("l") or ""), str(item.get("yr") or item.get("y") or ""), ""
                else:
                    cname = str(item.get("name") or "")
                    cy = str(item.get("releaseInfo") or item.get("year") or "")
                    cdesc = str(item.get("description") or "")
                sim = max((_title_sim(qt, cname) for qt in query_titles), default=0.0)
                yb, yr_ok = _year_matches_release_info(year, cy, media_type=media_type)
                if sim >= 0.65:
                    scored.append((sim + yb + min(0.35, 0.12 * _description_overlap_score(ref_desc, cdesc)), cid))
                elif (
                    (not is_imdb_sugg)
                    and yr_ok
                    and not any(_is_generic_word_collision(qt, cname) for qt in query_titles if qt)
                    and (has_gt or (len(rows) <= 3 and _is_pure_aka_candidate(query_titles, cname)))
                    and len(fallbacks) < 2
                ):
                    fallbacks.append(cid)

            scored.sort(key=lambda x: x[0], reverse=True)
            for _sc, cid in scored[:4]:
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    cand_ids.append(cid)
            if not scored and fallbacks:
                for cid in fallbacks:
                    if cid not in seen_ids:
                        seen_ids.add(cid)
                        alias_ids.add(cid)
                        cand_ids.append(cid)

        for q_try in query_titles[:4]:
            if cancel_event and cancel_event.is_set():
                break
            try:
                r = sess.get(
                    "https://v3-cinemeta.strem.io/catalog/{}/top/search={}.json".format(ep, quote(str(q_try), safe="")),
                    headers=hdr,
                    timeout=(2.5, 4.5),
                    verify=False,
                )
                if r.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok(host)
                    _collect((r.json() or {}).get("metas") or [], is_imdb_sugg=False)
                r.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None, -999.0
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=False)
                break
            except Exception:
                pass
            if len(cand_ids) >= 3:
                break

        need_sugg = (not cand_ids) or (media_type == "movie" and (year or ref_dir or ref_cast or broadcast_dur_min >= 70))
        if need_sugg and query_titles and not GLOBAL_HOST_BREAKER.is_blocked("v3.sg.media-imdb.com") and not (cancel_event and cancel_event.is_set()):
            try:
                pq = query_titles[0]
                qf = re.sub(r"[^a-z0-9]", "", pq.lower()[:1]) or "x"
                ri = sess.get(
                    "https://v3.sg.media-imdb.com/suggestion/{}/{}.json".format(qf, quote(pq, safe="")),
                    headers=hdr,
                    timeout=(1.8, 3.8),
                    verify=False,
                )
                if ri.status_code == 200:
                    GLOBAL_HOST_BREAKER.mark_ok("v3.sg.media-imdb.com")
                    _collect((ri.json() or {}).get("d") or [], is_imdb_sugg=True)
                ri.close()
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                GLOBAL_HOST_BREAKER.mark_failed("v3.sg.media-imdb.com", immediate=True)
            except requests.exceptions.ReadTimeout:
                GLOBAL_HOST_BREAKER.mark_failed("v3.sg.media-imdb.com", immediate=False)
            except Exception:
                pass

        if not cand_ids or (cancel_event and cancel_event.is_set()):
            return None, -999.0

        top_ids = cand_ids[:4]
        with ThreadPoolExecutor(max_workers=min(4, len(top_ids))) as pool:
            metas = [
                (c, m) for c, m in zip(top_ids, pool.map(lambda c: self.cinemeta_fetch_meta(ep, c, cancel_event), top_ids))
                if m
            ]
        best_meta = None
        best_sc = -999.0
        for cid, m_obj in metas:
            sc = self.score_cinemeta_meta(
                m_obj, query_titles, year=year, ref_desc=ref_desc, ref_dir=ref_dir,
                ref_cast=ref_cast, broadcast_dur_min=broadcast_dur_min,
                media_type=media_type, from_server_alias=(cid in alias_ids),
            )
            if sc > best_sc:
                best_sc = sc
                best_meta = m_obj
        return best_meta, best_sc

    def cinemeta_search_cross_type(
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
        p_hit, p_sc = self.cinemeta_search_with_score(
            primary_type, query_title, year, imdb_hint, orig_title, alt_titles,
            ref_desc, imdb_hint_verified, ref_dir, ref_cast,
            broadcast_dur_min if primary_type == "movie" else 0, cancel_event,
        )
        m_hit, m_sc, t_hit, t_sc = (p_hit, p_sc, None, -999.0) if primary_type == "movie" else (None, -999.0, p_hit, p_sc)

        if allow_cross_type and not (cancel_event and cancel_event.is_set()) and (p_hit is None or p_sc < 0.85):
            opp = "tv" if primary_type == "movie" else "movie"
            o_hit, o_sc = self.cinemeta_search_with_score(
                opp, query_title, year, imdb_hint, orig_title, alt_titles,
                ref_desc, imdb_hint_verified, ref_dir, ref_cast,
                broadcast_dur_min if opp == "movie" else 0, cancel_event,
            )
            if opp == "movie":
                m_hit, m_sc = o_hit, o_sc
            else:
                t_hit, t_sc = o_hit, o_sc

        if m_hit is not None and t_hit is not None:
            return (None, t_hit) if t_sc > m_sc + 0.05 else (m_hit, None)
        return m_hit, t_hit

    def match_cinemeta_episode(
        self,
        cm,
        season=None,
        episode=None,
        episode_title="",
        episode_titles=None,
        raw_desc="",
        strict_se=False,
    ):
        """
        Match a Cinemeta TV episode with strict title verification when episode_titles
        are known — prevents attaching the wrong episode on +1/-1 numbering differences.
        """
        videos = (cm or {}).get("videos") or []
        if not videos:
            return None

        ep_cands = _dedupe_titles(list(episode_titles or []) + ([episode_title] if episode_title else []))

        def _match_by_titles():
            if not ep_cands:
                return None
            best_v = None
            best_sim = 0.0
            for v in videos:
                vn = normalize_compare(v.get("name") or v.get("title") or "")
                if not vn:
                    continue
                sim = max(difflib.SequenceMatcher(None, normalize_compare(eq), vn).ratio() for eq in ep_cands)
                if sim > best_sim and sim >= 0.72:
                    best_sim = sim
                    best_v = v
            return best_v

        if season is not None and episode is not None:
            se_hit = None
            for v in videos:
                try:
                    if int(v.get("season", -1)) == int(season) and int(v.get("episode", v.get("number", -1))) == int(episode):
                        se_hit = v
                        break
                except Exception:
                    continue
            if se_hit is not None:
                if not ep_cands:
                    return se_hit
                if _name_matches_any(se_hit.get("name") or se_hit.get("title") or "", ep_cands, threshold=0.68):
                    return se_hit
                # Title didn't match at (S, E): search full episode list for exact title (handles off-by-one!)
                title_hit = _match_by_titles()
                return title_hit
            if ep_cands:
                return _match_by_titles()
            if strict_se:
                return None

        if episode is not None and season is None and not ep_cands:
            hits = [v for v in videos if str(v.get("episode", v.get("number", ""))) == str(episode) and _safe_opt_int(v.get("season"))]
            if len(hits) == 1:
                return hits[0]

        t_hit = _match_by_titles()
        if t_hit is not None:
            return t_hit

        if raw_desc and not strict_se and len(raw_desc) >= 20:
            nd = normalize_compare(raw_desc[:300])
            for v in videos:
                vn = normalize_compare(v.get("name") or v.get("title") or "")
                if len(vn) >= 10 and vn in nd:
                    return v
        return None

    # ------------------------------------------------------------------
    # OMDb / MDBList / FilmAffinity / Rotten Tomatoes
    # ------------------------------------------------------------------
    def fetch_omdb(self, imdb_id="", title="", year="", media_type="movie", cancel_event=None):
        api_key = get_omdb_api_key()
        host = "www.omdbapi.com"
        if not api_key or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None

        params = {"apikey": api_key, "plot": "full"}
        if imdb_id and str(imdb_id).startswith("tt"):
            params["i"] = str(imdb_id).strip()
        elif title:
            params["t"] = str(title).strip()
            if year and str(year)[:4].isdigit():
                params["y"] = str(year)[:4]
            if media_type in ("tv", "movie"):
                params["type"] = "series" if media_type == "tv" else "movie"
        else:
            return None

        try:
            r = self.get_session().get("https://www.omdbapi.com/", params=params, headers={"User-Agent": _UA}, timeout=(2.2, 4.5), verify=False)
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

        if "t" in params and not imdb_id and _title_sim(title, data.get("Title", "")) < 0.72:
            return None

        rt_critic = next(
            (_parse_percent_int(x.get("Value")) for x in (data.get("Ratings") or []) if isinstance(x, dict) and "rotten tomatoes" in str(x.get("Source", "")).lower()),
            None,
        )
        p_val = lambda k: "" if str(data.get(k) or "") == "N/A" else str(data.get(k) or "").strip()
        poster = p_val("Poster")
        return {
            "imdb_id": p_val("imdbID"),
            "title": p_val("Title"),
            "year": p_val("Year")[:4] if p_val("Year")[:4].isdigit() else "",
            "kind": "series" if str(data.get("Type") or "").lower() == "series" else "movie",
            "imdb_score": _parse_rating_10(data.get("imdbRating")),
            "rt_critic": rt_critic,
            "omdb_desc": p_val("Plot"),
            "omdb_poster": poster if poster.startswith(("http://", "https://")) else "",
            "genres": p_val("Genre").replace(", ", " / "),
            "director": p_val("Director"),
            "cast": p_val("Actors"),
            "runtime_text": p_val("Runtime"),
        }

    def fetch_mdblist(self, imdb_id="", tmdb_id="", media_type="movie", cancel_event=None):
        api_key = get_mdblist_api_key()
        host = "api.mdblist.com"
        if not api_key or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        if imdb_id and str(imdb_id).startswith("tt"):
            url = "https://api.mdblist.com/imdb/{}".format(quote(str(imdb_id).strip(), safe=""))
        elif tmdb_id and str(tmdb_id).isdigit() and str(tmdb_id) != "0":
            url = "https://api.mdblist.com/tmdb/{}/{}".format("show" if media_type == "tv" else "movie", quote(str(tmdb_id).strip(), safe=""))
        else:
            return None

        try:
            r = self.get_session().get(url, params={"apikey": api_key}, headers={"User-Agent": _UA, "Accept": "application/json"}, timeout=(2.2, 4.5), verify=False)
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

        imdb_s = tmdb_s = rt_c = rt_a = None
        for row in (data.get("ratings") or []):
            if not isinstance(row, dict):
                continue
            src, val = str(row.get("source") or "").lower(), row.get("value")
            if src == "imdb":
                imdb_s = _parse_rating_10(val)
            elif src == "tmdb":
                v = _parse_rating_10(val)
                if v is None:
                    pct = _parse_percent_int(val)
                    if pct is not None and pct > 0:
                        v = round(pct / 10.0, 1)
                tmdb_s = v
            elif src == "tomatoes":
                rt_c = _parse_percent_int(val)
            elif src in ("popcorn", "tomatoesaudience", "tomatoes_audience"):
                rt_a = _parse_percent_int(val)

        poster = str(data.get("poster") or "").strip()
        backdrop = str(data.get("backdrop") or "").strip()
        return {
            "imdb_score": imdb_s,
            "tmdb_score": tmdb_s,
            "rt_critic": rt_c,
            "rt_audience": rt_a,
            "desc": str(data.get("description") or "").strip(),
            "poster": poster if poster.startswith(("http://", "https://")) else "",
            "backdrop": backdrop if backdrop.startswith(("http://", "https://")) else "",
            "tmdb_id": str(data.get("tmdbid") or data.get("tmdb_id") or "").strip(),
            "imdb_id": str(data.get("imdbid") or data.get("imdb_id") or "").strip(),
        }

    def fetch_filmaffinity_fast(self, query_title, alt_title, year, media_type, fa_lang="es", cancel_event=None):
        host = "www.filmaffinity.com"
        fa_lang = "es" if str(fa_lang).lower() == "es" else "en"
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self.get_session()
        hdr = {
            "User-Agent": _UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8" if fa_lang == "es" else "en-US,en;q=0.9",
        }
        base_dom = "https://www.filmaffinity.com/{}".format(fa_lang)

        try:
            rs = sess.get("{}/search.php?stext={}".format(base_dom, quote_plus(query_title)), headers=hdr, timeout=(2.2, 4.0), verify=False)
            code = rs.status_code
            if code in (403, 429):
                rs.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if code != 200:
                rs.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            final_url, search_html = rs.url, rs.text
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
            film_url, film_html = final_url, search_html
        else:
            best_sc = -999.0
            for block in re.split(r'data-movie-id="\d+"', search_html)[1:30]:
                mh = re.search(
                    r'<a[^>]+href="(https://www\.filmaffinity\.com/' + fa_lang + r'/film\d+\.html)"[^>]*>(.*?)</a>',
                    block,
                    re.S,
                )
                if not mh:
                    continue
                cand_raw = _strip_html(mh.group(2))
                is_tv = any(t in cand_raw.lower() for t in ("(serie de tv)", "(tv series)", "(miniserie"))
                if (media_type == "tv" and not is_tv) or (media_type == "movie" and is_tv):
                    continue
                ct = re.sub(r"\((?:serie de tv|tv series|miniserie.*?)\)", "", cand_raw, flags=re.I).strip()
                if not ct:
                    continue
                my = re.search(r'class="mc-year[^"]*"[^>]*>(\d{4})<', block)
                sim = max(_title_sim(query_title, ct), _title_sim(alt_title or query_title, ct))
                yb, _ok = _year_matches_release_info(year, my.group(1) if my else "", "tv" if is_tv else "movie")
                if sim >= 0.65 and (sim + yb) > best_sc:
                    best_sc = sim + yb
                    film_url = mh.group(1)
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
            mr = re.search(r'id="movie-rat-avg"[^>]*>\s*([0-9]+[.,][0-9]+)', film_html) or re.search(r'movie-rat-avg[^>]*>\s*([0-9]+[.,][0-9]+)', film_html)
            if mr:
                fa_score = _parse_rating_10(mr.group(1))
            md = re.search(r'itemprop="description"[^>]*>(.*?)</dd>', film_html, re.S)
            if md:
                fa_desc = re.sub(r"\s*\(FILMAFFINITY\)\s*$", "", _strip_html(md.group(1)), flags=re.I).strip()
            mog = re.search(r'property="og:image"\s+content="(https://pics\.filmaffinity\.com/[^"]+)"', film_html) or re.search(r'src="(https://pics\.filmaffinity\.com/[^"]+-large\.jpg)"', film_html)
            if mog:
                fa_poster = mog.group(1).strip()

        return {"fa_score": fa_score, "fa_desc": fa_desc, "fa_poster": fa_poster, "fa_title": query_title}

    def fetch_rt_fast_oneshot(self, query_title, alt_title, year, media_type, cancel_event=None):
        host = "www.rottentomatoes.com"
        if not query_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self.get_session()
        hdr = {
            "User-Agent": _UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        target_prefix = "/tv/" if media_type == "tv" else "/m/"

        try:
            rs = sess.get("https://www.rottentomatoes.com/search?search={}".format(quote(query_title, safe="")), headers=hdr, timeout=(2.0, 4.0), verify=False)
            code = rs.status_code
            if code in (403, 429):
                rs.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if code != 200:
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

        best_url = ""
        best_sc = -999.0
        for attrs, body in re.findall(r"<search-page-media-row([^>]*)>(.*?)</search-page-media-row>", search_html, re.S)[:12]:
            mh = re.search(r'href="(https://www\.rottentomatoes\.com/(?:m|tv)/[^"]+)"', attrs + " " + body)
            if not mh or target_prefix not in mh.group(1):
                continue
            mt = re.search(r'slot="title"[^>]*>(.*?)</a>', body, re.S)
            cand_title = _strip_html(mt.group(1)) if mt else ""
            my = re.search(r'release-year="(\d{4})"', attrs) or re.search(r'start-year="(\d{4})"', attrs)
            sim = max(_title_sim(query_title, cand_title), _title_sim(alt_title or query_title, cand_title))
            yb, _ok = _year_matches_release_info(year, my.group(1) if my else "", media_type=media_type)
            if sim >= 0.65 and (sim + yb) > best_sc:
                best_sc = sim + yb
                best_url = mh.group(1)

        if not best_url or (cancel_event and cancel_event.is_set()):
            return None

        try:
            rf = sess.get(best_url, headers=hdr, timeout=(2.0, 4.0), verify=False)
            code = rf.status_code
            if code in (403, 429):
                rf.close()
                GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                return None
            if code != 200:
                rf.close()
                return None
            fhtml = rf.text
            rf.close()
        except Exception:
            return None

        mc = re.search(r'criticsScore[^>]*>\s*(\d{1,3})\s*%', fhtml)
        ma = re.search(r'audienceScore[^>]*>\s*(\d{1,3})\s*%', fhtml)
        ms = re.search(r'data-qa=["\']synopsis-value["\'][^>]*>(.*?)</', fhtml, re.S)
        return {
            "rt_critic": _parse_percent_int(mc.group(1)) if mc else None,
            "rt_audience": _parse_percent_int(ma.group(1)) if ma else None,
            "rt_desc": _strip_html(ms.group(1)) if ms else "",
        }
# EOF