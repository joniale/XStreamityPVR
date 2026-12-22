# -*- coding: utf-8 -*-
import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from .epg_parser import (
    _check_det_matches_ai,
    _collect_ep_title_candidates,
    _description_overlap_score,
    _extract_se_from_text,
    _is_alt_epg_better,
    _is_alt_epg_same_show,
    _is_direct_title_match,
    _parse_rating_10,
    _parse_runtime_minutes,
    _safe_opt_int,
    _title_sim,
    _verify_translated_hit,
    parse_live_epg_context,
)
from .epg_providers import EPGProviders, fetch_xtream_short_epg
from .media_cache import MediaCacheManager
from .pvr_config import (
    AI_PROVIDER_DISABLED,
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
from .ratings_manager import _decode_tmdb_key, clean_iptv_title, normalize_compare
from .tv_guide_providers import GLOBAL_HOST_BREAKER, TVGuideRepository, infer_channel_region

# Keep CACHE_VERSION = 11 so existing valid movie/series caches are preserved untouched
CACHE_VERSION = 11
MAX_SHOWS_CAP = 500
MAX_EPISODES_CAP = 1500
MAX_ALIASES_CAP = 1500
LIVE_INFO_TTL_PARTIAL = 900
ACCESS_FLUSH_THRESHOLD = 10

__all__ = [
    "CACHE_VERSION",
    "LiveEPGEnricher",
    "fetch_xtream_short_epg",
    "parse_live_epg_context",
]


def _safe_fut_result(fut, default=None):
    if fut is None:
        return default
    try:
        return fut.result()
    except Exception as e:
        print("[XStreamityPVR][LiveEnricher] Future error:", e)
        return default


class LiveEPGEnricher:
    """
    Orchestrator combining:
      - core/epg_parser.py    (parsing, Rytec '║' cleanup, validation, spin-off guard)
      - core/epg_providers.py (Groq/Gemini, TMDB, Cinemeta, OMDb, MDBList, FA, RT)
      - Hierarchical USB cache (shows + episodes + episode-aware epg_aliases)
    Preserves authoritative EPG episode index (e.g. S04E05), never drops the
    receiver's original episode plot before calling AI, and keeps both
    episode-specific synopsis and generic series overview intact.
    """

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
        self._tmdb_key = _decode_tmdb_key()
        self._providers = EPGProviders(self._tmdb_key)
        self._guide_repo = TVGuideRepository.get_instance()
        self._cache_path = self._resolve_cache_path()
        self._shows = OrderedDict()
        self._episodes = OrderedDict()
        self._epg_aliases = OrderedDict()
        self._dirty_access_count = 0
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
            for k in [
                k for k, v in self._episodes.items()
                if (now - float(v.get("last_accessed", v.get("created_at", 0)) or 0)) >= ret_sec
            ]:
                self._episodes.pop(k, None)
                changed = True
            for k in [
                k for k, v in self._shows.items()
                if (now - float(v.get("last_accessed", v.get("created_at", 0)) or 0)) >= float(v.get("_ttl_override", ret_sec))
            ]:
                self._shows.pop(k, None)
                changed = True

        for k in [k for k, v in self._episodes.items() if v.get("show_key") not in self._shows]:
            self._episodes.pop(k, None)
            changed = True

        for ak in [
            ak for ak, av in self._epg_aliases.items()
            if av.get("show_key") not in self._shows or (av.get("ep_key") and av.get("ep_key") not in self._episodes)
        ]:
            self._epg_aliases.pop(ak, None)
            changed = True

        if auto_purge:
            while len(self._episodes) > MAX_EPISODES_CAP:
                oldest = min(self._episodes.keys(), key=lambda k: float(self._episodes[k].get("last_accessed", 0)))
                self._episodes.pop(oldest, None)
                changed = True
            while len(self._shows) > MAX_SHOWS_CAP:
                oldest = min(self._shows.keys(), key=lambda k: float(self._shows[k].get("last_accessed", 0)))
                self._shows.pop(oldest, None)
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
                    if isinstance(raw.get("shows"), dict):
                        self._shows = OrderedDict(raw["shows"])
                    if isinstance(raw.get("episodes"), dict):
                        self._episodes = OrderedDict(raw["episodes"])
                    if isinstance(raw.get("epg_aliases"), dict):
                        self._epg_aliases = OrderedDict(raw["epg_aliases"])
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
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "_v": CACHE_VERSION,
                            "shows": self._shows,
                            "episodes": self._episodes,
                            "epg_aliases": self._epg_aliases,
                        },
                        f,
                        ensure_ascii=False,
                    )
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
        cand_shows, cand_eps, cand_aliases, titles_p, assets_p = set(), set(), set(), set(), set()

        ch_n = normalize_compare((context or {}).get("channel_name", ""))
        if not ch_n:
            ch_n = normalize_compare((current_info or {}).get("channel_name", ""))

        def _add_alias_variants(epg_t):
            if epg_t and ch_n:
                base_al = "{}|{}|{}".format(lang_code, ch_n, normalize_compare(epg_t))
                cand_aliases.add(base_al)
                with self._lock:
                    for ak in list(self._epg_aliases.keys()):
                        if ak.startswith(base_al + "|"):
                            cand_aliases.add(ak)

        if isinstance(current_info, dict):
            if current_info.get("_show_key"):
                cand_shows.add(current_info["_show_key"])
            if current_info.get("_ep_key"):
                cand_eps.add(current_info["_ep_key"])
            if current_info.get("_alias_key"):
                cand_aliases.add(current_info["_alias_key"])
            for tk in ("epg_title", "orig_epg_title"):
                _add_alias_variants(str(current_info.get(tk) or "").strip())
            for t in (current_info.get("display_title"), current_info.get("original_title"), current_info.get("epg_title"), current_info.get("orig_epg_title")):
                if t:
                    titles_p.add(str(t))
                    norm = normalize_compare(clean_iptv_title(t))
                    if norm:
                        for bk in ("tv", "movie", "show"):
                            cand_shows.add("{}|{}|{}".format(lang_code, bk, norm))
            for iv, pfx in ((current_info.get("imdb_id"), "imdb"), (current_info.get("tmdb_id"), "tmdb")):
                iv = str(iv or "").strip()
                if iv:
                    for bk in ("tv", "movie", "live"):
                        bid = "{}:{}:{}".format(bk, pfx, iv)
                        assets_p.update((bid, "backdrop:" + bid, "logo:" + bid))
                    for bk in ("tv", "movie", "show"):
                        cand_shows.add("{}|{}|id:{}".format(lang_code, bk, iv))

        if isinstance(context, dict):
            epg_t = str(context.get("epg_title", "") or "").strip()
            for id_h in (context.get("tmdb_id_hint"), context.get("imdb_id_hint")):
                if id_h:
                    for bk in ("tv", "movie", "show"):
                        cand_shows.add("{}|{}|id:{}".format(lang_code, bk, str(id_h).strip()))
            if epg_t:
                titles_p.add(epg_t)
                _add_alias_variants(epg_t)
                norm = normalize_compare(parse_live_epg_context(epg_t, epg_desc=context.get("epg_desc", ""))["clean_title"])
                if norm:
                    for bk in ("tv", "movie", "show"):
                        cand_shows.add("{}|{}|{}".format(lang_code, bk, norm))

        rem_s = 0
        rem_e = 0
        with self._lock:
            for ak in list(cand_aliases):
                al = self._epg_aliases.pop(ak, None)
                if al:
                    if al.get("show_key"):
                        cand_shows.add(al["show_key"])
                    if al.get("ep_key"):
                        cand_eps.add(al["ep_key"])
            for ek in list(cand_eps):
                if ek in self._episodes:
                    self._episodes.pop(ek, None)
                    rem_e += 1
            for sk in list(cand_shows):
                sh = self._shows.pop(sk, None)
                if sh:
                    rem_s += 1
                    for iv, pfx in ((sh.get("imdb_id"), "imdb"), (sh.get("tmdb_id"), "tmdb")):
                        iv = str(iv or "").strip()
                        if iv:
                            for bk in ("tv", "movie", "live"):
                                bid = "{}:{}:{}".format(bk, pfx, iv)
                                assets_p.update((bid, "backdrop:" + bid, "logo:" + bid))
                for ek in [k for k, v in self._episodes.items() if v.get("show_key") == sk]:
                    self._episodes.pop(ek, None)
                    rem_e += 1
            for ak in [k for k, v in self._epg_aliases.items() if v.get("show_key") in cand_shows]:
                self._epg_aliases.pop(ak, None)

        mc = MediaCacheManager.get_instance()
        for aid in assets_p:
            mc.purge_by_id(aid)
        for ts in titles_p:
            mc.purge_by_title(ts, year="")

        self._save_cache()
        GLOBAL_HOST_BREAKER.clear_all()
        print("[XStreamityPVR][LiveEnricher] Purged {} show(s), {} episode(s), {} alias(es).".format(rem_s, rem_e, len(cand_aliases)))
        return rem_s, rem_e

    def enqueue_background_precache(self, context):
        if not bool(get_setting("live_info_bg_precache", True)) or not context or not context.get("channel_name"):
            return
        ctx = dict(context)
        ctx.pop("xtream_short_epg_fn", None)
        ch_key = "{}|{}|{}".format(
            ctx.get("channel_name", ""),
            ctx.get("epg_title", ""),
            str(ctx.get("epg_desc", "") or "")[:40],
        )
        with self._bg_lock:
            self._bg_queue = [
                c for c in self._bg_queue
                if "{}|{}|{}".format(c.get("channel_name", ""), c.get("epg_title", ""), str(c.get("epg_desc", "") or "")[:40]) != ch_key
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
                        p, s, o = ctx["player_api"], ctx["stream_id"], ctx.get("serveroffset", 0)
                        ctx["xtream_short_epg_fn"] = lambda p=p, s=s, o=o: fetch_xtream_short_epg(p, s, o)
                    res, complete = self.enrich_fast(ctx, force_refresh=False, allow_ai=False)
                    if res and not complete and res.get("kind") in ("movie", "series", "episode", "show"):
                        self.enrich_slow_extras(res)
                except Exception as e:
                    print("[XStreamityPVR][LiveEnricher] bg precache note:", e)
                time.sleep(0.25)
        finally:
            with self._bg_lock:
                self._bg_worker_running = False

    def _trigger_gap_fill(self, result, ctx):
        try:
            if (ctx or {}).get("disable_gap_fill") or get_setting("openvix_epg_gapfill_mode", "auto") == EPG_GAPFILL_DISABLED:
                return
            if not result or str(result.get("orig_epg_title", "") or "").strip() or result.get("epg_source") in (None, "none"):
                return
            from .epg_gap_filler import EPGGapFiller
            EPGGapFiller.get_instance().fill_from_live_enricher(result, extra_srefs=(ctx or {}).get("service_refs"), respect_setting=True)
        except Exception as e:
            print("[XStreamityPVR][LiveEnricher] gap-fill note:", e)

    # ------------------------------------------------------------------
    # Hierarchical Cache Keys & Lookups
    # ------------------------------------------------------------------
    def _build_keys(self, lang_code, kind, search_title, season=None, episode=None, episode_title="", id_hint=""):
        bk = "tv" if kind in ("series", "episode") else ("movie" if kind == "movie" else "show")
        sk = "{}|{}|id:{}".format(lang_code, bk, str(id_hint).strip()) if id_hint else "{}|{}|{}".format(lang_code, bk, normalize_compare(search_title))
        ek = ""
        if bk == "tv":
            if season is not None or episode is not None:
                ek = "{}|s{}_e{}".format(sk, season if season is not None else 0, episode if episode is not None else 0)
            elif episode_title:
                ek = "{}|t_{}".format(sk, normalize_compare(episode_title))
        return sk, ek

    def _build_epg_alias_key(self, lang_code, channel_name, query_for_parse, parsed, orig_epg_desc=""):
        base = "{}|{}|{}".format(lang_code, normalize_compare(channel_name), normalize_compare(query_for_parse))
        sn, en = parsed.get("season"), parsed.get("episode")
        ep_t = parsed.get("episode_title") or parsed.get("candidate_episode_title") or ""
        if sn is not None or en is not None:
            ep_part = "|ep:{}".format(normalize_compare(ep_t)[:28]) if ep_t else ""
            return "{}|s{}e{}{}".format(base, sn if sn is not None else 0, en if en is not None else 0, ep_part)
        if ep_t:
            return "{}|ep:{}".format(base, normalize_compare(ep_t)[:48])
        if orig_epg_desc and parsed.get("kind") in ("series", "episode", "unknown"):
            d_sig = hashlib.sha1(normalize_compare(orig_epg_desc[:140]).encode("utf-8", "ignore")).hexdigest()[:8]
            return "{}|d:{}".format(base, d_sig)
        return base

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
            if ep_key and ep_key in self._episodes:
                er = self._episodes[ep_key]
                if ret_sec <= 0 or (now - float(er.get("last_accessed", 0) or 0)) < ret_sec:
                    er["last_accessed"] = now
                    ep = dict(er)
            return dict(sh), ep

    def _lookup_by_epg_alias(self, alias_key):
        if not alias_key:
            return None, None
        with self._lock:
            al = self._epg_aliases.get(alias_key)
            if not al:
                return None, None
            sk, ek = al.get("show_key", ""), al.get("ep_key", "")
        if not sk:
            return None, None
        c_show, c_ep = self._lookup_hierarchical_cache(sk, ek, True)
        return (c_show, c_ep) if (c_show and (not ek or c_ep)) else (None, None)

    def _merge_show_and_ep(self, show_rec, ep_rec, live_ctx):
        out = dict(show_rec)
        if ep_rec:
            out.update({
                "kind": "episode",
                "season": ep_rec.get("season"),
                "episode": ep_rec.get("episode"),
                "episode_code": ep_rec.get("episode_code", ""),
                "db_episode_code": ep_rec.get("db_episode_code", ""),
                "episode_title": ep_rec.get("episode_title", ""),
                "episode_overview": ep_rec.get("episode_overview", ""),
                "episode_still_url": ep_rec.get("episode_still_url", ""),
                "episode_airdate": ep_rec.get("episode_airdate", ""),
            })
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

    # ------------------------------------------------------------------
    # Parallel Provider Orchestration & Spin-Off Resolution
    # ------------------------------------------------------------------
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
        ref_dir, ref_cast = parsed.get("director", ""), parsed.get("cast", "")
        wlang = region_hint if region_hint in ("es", "de") else lang_code
        alt_titles = []
        for t in (eng_hint, prefix_title):
            if t and t not in alt_titles:
                alt_titles.append(t)
        for t in (orig_hint, eng_hint, search_title):
            if t and ":" in t:
                h = t.split(":", 1)[0].strip()
                if h and h not in alt_titles:
                    alt_titles.append(h)

        imdb_verified = bool(imdb_id_hint)
        eff_imdb = str(imdb_id_hint or ai_imdb_hint or "").strip()
        tmdb_b = GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org")
        tmz_b = GLOBAL_HOST_BREAKER.is_blocked("api.tvmaze.com")
        imp_b = GLOBAL_HOST_BREAKER.is_blocked("v3.sg.media-imdb.com")
        wk_b = GLOBAL_HOST_BREAKER.is_blocked("{}.wikipedia.org".format(wlang))
        ep_qt = parsed.get("episode_title") or parsed.get("candidate_episode_title") or ""

        f_ai = f_tm = f_tt = f_cm = f_tmz = f_wk = f_imp = None
        tmdb_movie = tmdb_tv = cm_movie = cm_tv = tvmaze = wiki = ai_res = None
        imdb_poster = ""

        with ThreadPoolExecutor(max_workers=7) as pool:
            if include_ai_ctx is not None:
                f_ai = pool.submit(
                    self._providers.consult_ai_epg,
                    include_ai_ctx["channel_name"],
                    include_ai_ctx["query"],
                    include_ai_ctx["epg_desc"],
                    lang_code,
                    include_ai_ctx.get("expected_type_hint", ""),
                    broadcast_dur_min,
                    cancel_event,
                )

            if kind in ("episode", "series"):
                if not tmdb_b:
                    f_tt = pool.submit(self._providers.fetch_tmdb_tv_and_episode, search_title, parsed, lang_code, tmdb_id_hint, eff_imdb, imdb_verified, ref_desc, cancel_event)
                f_cm = pool.submit(self._providers.cinemeta_search_cross_type, "tv", search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_verified, ref_dir, ref_cast, broadcast_dur_min, allow_cross_type, cancel_event)
                if not tmdb_id_hint and not imdb_verified:
                    if not tmz_b:
                        f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, orig_hint or eng_hint or prefix_title or search_title, parsed["season"], parsed["episode"], ep_qt, cancel_event)
                    if not imp_b:
                        f_imp = pool.submit(self._providers.fetch_imdb_suggestion_poster, orig_hint or eng_hint or search_title, "tv", parsed["year"], cancel_event)
            elif kind == "movie":
                if not tmdb_b:
                    f_tm = pool.submit(self._providers.fetch_tmdb_movie, search_title, parsed["year"], orig_hint or eng_hint, lang_code, tmdb_id_hint, eff_imdb, imdb_verified, ref_desc, ref_dir, ref_cast, broadcast_dur_min, cancel_event)
                f_cm = pool.submit(self._providers.cinemeta_search_cross_type, "movie", search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_verified, ref_dir, ref_cast, broadcast_dur_min, allow_cross_type, cancel_event)
                if not tmdb_id_hint and not imdb_verified and not imp_b:
                    f_imp = pool.submit(self._providers.fetch_imdb_suggestion_poster, orig_hint or eng_hint or search_title, "movie", parsed["year"], cancel_event)
            elif kind in ("news", "sports"):
                if not wk_b:
                    f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)
                if not tmz_b:
                    f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, None, None, "", cancel_event)
            elif kind in ("documentary", "show"):
                if not wk_b:
                    f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)
                if not tmz_b:
                    f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, search_title, None, None, "", cancel_event)
                f_cm = pool.submit(self._providers.cinemeta_search_cross_type, "tv", search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_verified, ref_dir, ref_cast, broadcast_dur_min, True, cancel_event)
                if not tmdb_b:
                    f_tt = pool.submit(self._providers.fetch_tmdb_tv_and_episode, search_title, parsed, lang_code, tmdb_id_hint, eff_imdb, imdb_verified, ref_desc, cancel_event)
            else:
                pcm = "movie" if broadcast_dur_min >= 70 else "tv"
                if not tmdb_b:
                    f_tm = pool.submit(self._providers.fetch_tmdb_movie, search_title, parsed["year"], orig_hint or eng_hint, lang_code, tmdb_id_hint, eff_imdb, imdb_verified, ref_desc, ref_dir, ref_cast, broadcast_dur_min, cancel_event)
                    f_tt = pool.submit(self._providers.fetch_tmdb_tv_and_episode, search_title, parsed, lang_code, tmdb_id_hint, eff_imdb, imdb_verified, ref_desc, cancel_event)
                f_cm = pool.submit(self._providers.cinemeta_search_cross_type, pcm, search_title, parsed["year"], eff_imdb, orig_hint, alt_titles, ref_desc, imdb_verified, ref_dir, ref_cast, broadcast_dur_min, True, cancel_event)
                if not tmz_b:
                    f_tmz = pool.submit(self._guide_repo.lookup_tvmaze, prefix_title or search_title, parsed["season"], parsed["episode"], ep_qt, cancel_event)
                if not wk_b:
                    f_wk = pool.submit(self._guide_repo.lookup_wikipedia, search_title, wlang, cancel_event)

            tmdb_movie = _safe_fut_result(f_tm)
            tmdb_tv = _safe_fut_result(f_tt)
            cm_pair = _safe_fut_result(f_cm, (None, None))
            if isinstance(cm_pair, tuple) and len(cm_pair) == 2:
                cm_movie, cm_tv = cm_pair
            tvmaze = _safe_fut_result(f_tmz)
            wiki = _safe_fut_result(f_wk)
            imdb_poster = _safe_fut_result(f_imp, "") or ""

            if f_wk is not None and wlang != "en" and GLOBAL_HOST_BREAKER.is_blocked("{}.wikipedia.org".format(wlang)):
                GLOBAL_HOST_BREAKER.mark_failed("en.wikipedia.org", immediate=True)
            if not wiki and f_wk is not None and wlang != "en" and not GLOBAL_HOST_BREAKER.is_blocked("en.wikipedia.org") and not (cancel_event and cancel_event.is_set()):
                wiki = self._guide_repo.lookup_wikipedia(search_title, "en", cancel_event)

            if include_ai_ctx is None and not (tmdb_movie or cm_movie or tmdb_tv or cm_tv or tvmaze or wiki) and prefix_title and not (cancel_event and cancel_event.is_set()):
                fp_cm = pool.submit(self._providers.cinemeta_search_cross_type, "tv", prefix_title, parsed["year"], "", "", [], ref_desc, False, ref_dir, ref_cast, broadcast_dur_min, allow_cross_type, cancel_event)
                fp_tt = pool.submit(self._providers.fetch_tmdb_tv_and_episode, prefix_title, parsed, lang_code, "", "", False, ref_desc, cancel_event) if not tmdb_b else None
                fp_tmz = pool.submit(self._guide_repo.lookup_tvmaze, prefix_title, parsed["season"], parsed["episode"], ep_qt, cancel_event) if not tmz_b else None
                fp_wk = pool.submit(self._guide_repo.lookup_wikipedia, prefix_title, wlang, cancel_event) if not wk_b else None
                cm_p_pair = _safe_fut_result(fp_cm, (None, None))
                if isinstance(cm_p_pair, tuple) and len(cm_p_pair) == 2:
                    cm_movie, cm_tv = cm_p_pair
                tmdb_tv = _safe_fut_result(fp_tt)
                tvmaze = _safe_fut_result(fp_tmz)
                wiki = _safe_fut_result(fp_wk)

            if include_ai_ctx is not None:
                if include_ai_ctx.get("partial_cb") and f_ai and not f_ai.done() and (tmdb_movie or cm_movie or tmdb_tv or cm_tv or tvmaze or wiki):
                    try:
                        include_ai_ctx["partial_cb"](parsed, {
                            "tmdb_movie": tmdb_movie, "tmdb_tv": tmdb_tv,
                            "cm_movie": cm_movie, "cm_tv": cm_tv,
                            "tvmaze": tvmaze, "wiki": wiki, "imdb_poster": imdb_poster,
                        })
                    except Exception:
                        pass
                ai_res = _safe_fut_result(f_ai)

        return {
            "tmdb_movie": tmdb_movie, "tmdb_tv": tmdb_tv,
            "cm_movie": cm_movie, "cm_tv": cm_tv,
            "tvmaze": tvmaze, "wiki": wiki,
            "imdb_poster": imdb_poster, "ai_res": ai_res,
        }

    def _try_spinoff_tv_match(self, parsed, prov_data, lang_code, cancel_event=None):
        """
        Deterministic spin-off resolver (works EVEN WITHOUT AI!):
        Probes alternate TMDB TV IDs (e.g. Stargate Atlantis) when the top hit
        (e.g. Stargate SG-1) did not contain the episode title (e.g. 'Reisende').
        """
        tmdb_tv = prov_data.get("tmdb_tv")
        if not tmdb_tv or tmdb_tv.get("episode"):
            return False
        alt_ids = list(tmdb_tv.get("_alt_tv_ids") or [])
        ep_cands = _collect_ep_title_candidates(parsed, ai_res=prov_data.get("ai_res"))
        if not alt_ids or not ep_cands or GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return False

        for alt_tid in alt_ids[:3]:
            if cancel_event and cancel_event.is_set():
                return False
            ep_hit = self._providers.fetch_tmdb_episode_details(
                alt_tid,
                season=parsed.get("season"),
                episode=parsed.get("episode"),
                ep_titles=ep_cands,
                lang_code=lang_code,
                cancel_event=cancel_event,
            )
            if ep_hit:
                alt_tv = self._providers.fetch_tmdb_tv_by_id(alt_tid, parsed, lang_code=lang_code, cancel_event=cancel_event)
                if alt_tv:
                    alt_tv["episode"] = ep_hit
                    prov_data["tmdb_tv"] = alt_tv
                    print(
                        "[XStreamityPVR][LiveEnricher] Spin-off resolved via episode title '{}': '{}' -> '{}'".format(
                            ep_cands[0], tmdb_tv.get("title", ""), alt_tv.get("title", "")
                        )
                    )
                    if prov_data.get("cm_tv") and normalize_compare(prov_data["cm_tv"].get("name", "")) != normalize_compare(alt_tv.get("original_title", "")):
                        prov_data["cm_tv"] = None
                    return True
        return False

    def _enrich_matched_tv_episode_with_ai(self, parsed, prov_data, ai_res, lang_code, ref_desc="", cancel_event=None):
        """
        Merge AI episode cues when the TV series already matched (never overwriting
        an explicit EPG season/episode!) and fetch title-verified episode details.
        """
        tmdb_tv = prov_data.get("tmdb_tv")
        cm_tv = prov_data.get("cm_tv")
        tvmaze = prov_data.get("tvmaze")

        ai_s = _safe_opt_int(ai_res.get("season"))
        ai_e = _safe_opt_int(ai_res.get("episode"))
        ai_ep_t = str(ai_res.get("episode_title") or "").strip()
        ai_en_ep_t = str(ai_res.get("english_episode_title") or "").strip()

        if parsed.get("epg_season") is None and parsed.get("season") is None and ai_s is not None:
            parsed["season"] = ai_s
        if parsed.get("epg_episode") is None and parsed.get("episode") is None and ai_e is not None:
            parsed["episode"] = ai_e
        if ai_ep_t and not parsed.get("episode_title"):
            parsed["episode_title"] = ai_ep_t
        if ai_en_ep_t:
            parsed["english_episode_title"] = ai_en_ep_t
        if not parsed.get("episode_title") and parsed.get("candidate_episode_title"):
            parsed["episode_title"] = parsed["candidate_episode_title"]

        ep_cands = _collect_ep_title_candidates(parsed, ai_res=ai_res)
        if not (parsed.get("season") is not None or parsed.get("episode") is not None or ep_cands):
            return

        ex_ep = (tmdb_tv or {}).get("episode") or {}
        if ex_ep.get("overview") and ex_ep.get("season") and ex_ep.get("episode"):
            return
        if cancel_event and cancel_event.is_set():
            return

        s_lk = parsed.get("season")
        e_lk = parsed.get("episode")

        if cm_tv:
            ep_c = self._providers.match_cinemeta_episode(
                cm_tv, season=s_lk, episode=e_lk, episode_titles=ep_cands, raw_desc=ref_desc, strict_se=False
            )
            if ep_c:
                cs = _safe_opt_int(ep_c.get("season"))
                ce = _safe_opt_int(ep_c.get("number") or ep_c.get("episode"))
                if cs is not None and ce is not None:
                    s_lk, e_lk = cs, ce
                    if parsed.get("epg_season") is None:
                        parsed["season"] = cs
                    if parsed.get("epg_episode") is None:
                        parsed["episode"] = ce

        if tmdb_tv and tmdb_tv.get("tmdb_id") and not GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            ep_d = self._providers.fetch_tmdb_episode_details(
                tmdb_tv["tmdb_id"],
                season=s_lk,
                episode=e_lk,
                ep_titles=ep_cands,
                lang_code=lang_code,
                seasons_meta=tmdb_tv.get("_seasons_meta"),
                cancel_event=cancel_event,
            )
            if ep_d:
                tmdb_tv["episode"] = ep_d
                return

        if (not tvmaze or not tvmaze.get("episode")) and not GLOBAL_HOST_BREAKER.is_blocked("api.tvmaze.com") and not (cancel_event and cancel_event.is_set()):
            sq = (tmdb_tv or {}).get("original_title") or (cm_tv or {}).get("name") or parsed.get("original_title") or parsed.get("clean_title")
            eq = parsed.get("english_episode_title") or parsed.get("episode_title") or (ep_cands[0] if ep_cands else "")
            if sq and (s_lk is not None or eq):
                th = self._guide_repo.lookup_tvmaze(sq, s_lk, e_lk, eq, cancel_event)
                if th and th.get("episode"):
                    prov_data["tvmaze"] = th

    # ------------------------------------------------------------------
    # Result Assembly (Authoritative EPG Index + Anti-Generic Guard)
    # ------------------------------------------------------------------
    def _assemble_result(self, parsed, prov_data, live_ctx, lang_code, source_badges_in, ai_res=None, cached_show=None, guide_genre=""):
        tmdb_movie, tmdb_tv = prov_data.get("tmdb_movie"), prov_data.get("tmdb_tv")
        cm_movie, cm_tv = prov_data.get("cm_movie"), prov_data.get("cm_tv")
        tvmaze, wiki = prov_data.get("tvmaze"), prov_data.get("wiki")
        imdb_poster = prov_data.get("imdb_poster") or ""

        search_title = parsed["clean_title"]
        prefix_title = parsed.get("prefix_title", "")
        epg_desc = live_ctx.get("epg_desc", "")
        guide_icon, picon_url = live_ctx.get("guide_icon", ""), live_ctx.get("picon_url", "")

        ai_prov = str((ai_res or {}).get("_ai_provider") or "")
        ai_ep_syn = str((ai_res or {}).get("episode_synopsis") or "").strip()
        ai_syn = str((ai_res or {}).get("synopsis") or "").strip()
        strict_se = bool(parsed.get("season") is not None and parsed.get("episode") is not None)

        badges = list(source_badges_in or [])
        if ai_res:
            b_ai = "AI ({})".format(ai_prov or "LLM")
            if b_ai not in badges:
                badges.append(b_ai)

        id_key = str(
            (tmdb_movie or {}).get("tmdb_id")
            or (tmdb_tv or {}).get("tmdb_id")
            or (cm_movie or {}).get("id")
            or (cm_tv or {}).get("id")
            or ""
        ).strip()
        sk, ek = self._build_keys(
            lang_code, parsed["kind"], search_title,
            parsed.get("season"), parsed.get("episode"),
            parsed.get("episode_title") or parsed.get("candidate_episode_title") or "",
            id_key,
        )

        result = {
            "_show_key": sk, "_ep_key": ek, "_ai_verified": bool(ai_res), "_from_imdb_aka": False, "_runtime_min": 0,
            "ai_provider": ai_prov, "ai_text_used": False, "_default_overview": "", "_prefix_title": prefix_title,
            "tmdb_id": "", "imdb_id": "", "channel_name": live_ctx["channel_name"], "picon_url": picon_url,
            "orig_epg_title": live_ctx["orig_epg_title"], "orig_epg_desc": live_ctx["orig_epg_desc"],
            "epg_title": live_ctx["epg_title"], "epg_desc": epg_desc, "epg_source": live_ctx.get("epg_source", "epg"),
            "start_ts": live_ctx["start_ts"], "end_ts": live_ctx["end_ts"],
            "next_title": live_ctx["next_title"], "next_desc": live_ctx["next_desc"],
            "next_start_ts": live_ctx["next_start_ts"], "next_end_ts": live_ctx["next_end_ts"],
            "display_title": search_title, "original_title": parsed["original_title"], "kind": "epg_only",
            "season": parsed.get("season"), "episode": parsed.get("episode"),
            "episode_code": "", "db_episode_code": "",
            "episode_title": parsed.get("episode_title") or "", "episode_overview": "", "episode_airdate": "",
            "series_overview": "", "enriched_desc": ai_ep_syn or ai_syn,
            "year": parsed["year"], "genres": guide_genre, "duration_text": "", "certification": "",
            "director": parsed["director"], "cast": parsed["cast"], "network": "", "ratings": {},
            "cover_url": guide_icon or picon_url, "rpdb_poster": "", "imdb_poster": imdb_poster,
            "fa_poster": "", "omdb_poster": "", "guide_icon": guide_icon, "episode_still_url": "",
            "backdrop_url": "", "logo_url": "", "source_badges": badges, "_imdb_desc": "", "_omdb_desc": "",
        }

        use_tv = bool((tmdb_tv or cm_tv) and (not (tmdb_movie or cm_movie) or parsed["kind"] in ("series", "episode", "show")))

        if not use_tv and (tmdb_movie or cm_movie):
            src, cm = tmdb_movie or {}, cm_movie or {}
            result["kind"] = "movie"
            result["_from_imdb_aka"] = bool(cm.get("_from_imdb_aka"))
            imdb_id = str(src.get("imdb_id") or cm.get("id") or "").strip()
            result.update({
                "tmdb_id": str(src.get("tmdb_id") or ""),
                "imdb_id": imdb_id,
                "display_title": src.get("title") or cm.get("name") or search_title,
                "original_title": src.get("original_title") or result["original_title"],
                "year": src.get("year") or str(cm.get("releaseInfo") or "")[:4] or result["year"],
                "genres": src.get("genres") or " / ".join(cm.get("genres") or []) or result["genres"],
                "cast": src.get("cast") or ", ".join(cm.get("cast") or []) or result["cast"],
                "director": src.get("director") or ", ".join(cm.get("director") or []) or result["director"],
            })
            if src.get("runtime"):
                rv = int(src["runtime"])
                result["_runtime_min"] = rv
                h, m = divmod(rv, 60)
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
            if _parse_rating_10(src.get("tmdb_score")) is not None:
                result["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(_parse_rating_10(src["tmdb_score"]))
            if _parse_rating_10(cm.get("imdbRating")) is not None:
                result["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(_parse_rating_10(cm["imdbRating"]))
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
            src, cm, tvm = tmdb_tv or {}, cm_tv or {}, tvmaze or {}
            imdb_id = str(src.get("imdb_id") or cm.get("id") or "").strip()
            result.update({
                "kind": "series",
                "_from_imdb_aka": bool(cm.get("_from_imdb_aka")),
                "tmdb_id": str(src.get("tmdb_id") or ""),
                "imdb_id": imdb_id,
                "display_title": src.get("title") or cm.get("name") or tvm.get("show_title") or search_title,
                "original_title": src.get("original_title") or result["original_title"],
                "year": src.get("year") or str(cm.get("releaseInfo") or "")[:4] or tvm.get("year") or result["year"],
                "genres": src.get("genres") or " / ".join(cm.get("genres") or []) or tvm.get("genres") or result["genres"],
                "cast": src.get("cast") or ", ".join(cm.get("cast") or []) or tvm.get("cast") or result["cast"],
                "network": tvm.get("network") or "",
            })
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

            result["_imdb_desc"] = cm.get("description", "") or ""
            series_ov = src.get("overview") or ai_syn or result["_imdb_desc"] or tvm.get("summary") or ""

            ep_cands = _collect_ep_title_candidates(parsed, ai_res=ai_res)
            if not parsed.get("episode_title") and ep_cands:
                parsed["episode_title"] = ep_cands[0]

            ep_t = src.get("episode") or {}
            ep_c = self._providers.match_cinemeta_episode(
                cm, season=parsed.get("season"), episode=parsed.get("episode"),
                episode_titles=ep_cands, raw_desc=epg_desc, strict_se=strict_se,
            ) if cm else None
            ep_m = tvm.get("episode") or {}

            has_ep = bool(
                ep_t or ep_c or ep_m
                or parsed.get("epg_season") is not None or parsed.get("epg_episode") is not None
                or parsed.get("season") is not None or parsed.get("episode") is not None
                or parsed.get("episode_title") or ai_ep_syn
            )
            if has_ep:
                result["kind"] = "episode"
                db_s = ep_t.get("season") or (ep_c.get("season") if ep_c else None) or ep_m.get("season")
                db_e = ep_t.get("episode") or ((ep_c.get("number") or ep_c.get("episode")) if ep_c else None) or ep_m.get("episode")
                epg_s = parsed.get("epg_season")
                epg_e = parsed.get("epg_episode")

                # AUTHORITATIVE EPG INDEX RULE:
                # Always keep explicit EPG SxxExx (e.g. S04E05) on screen — never confuse with DB/AI offset!
                disp_s = epg_s if epg_s is not None else (db_s if db_s is not None else parsed.get("season"))
                disp_e = epg_e if epg_e is not None else (db_e if db_e is not None else parsed.get("episode"))
                result["season"], result["episode"] = disp_s, disp_e
                if disp_s is not None and disp_e is not None:
                    result["episode_code"] = "S{:02d}E{:02d}".format(int(disp_s), int(disp_e))
                elif disp_e is not None:
                    result["episode_code"] = "Ep. {}".format(int(disp_e))

                if db_s is not None and db_e is not None:
                    db_code = "S{:02d}E{:02d}".format(int(db_s), int(db_e))
                    if result["episode_code"] and db_code != result["episode_code"]:
                        result["db_episode_code"] = db_code
                        print(
                            "[XStreamityPVR][LiveEnricher] Keeping EPG episode index {} (DB matched title under {})".format(
                                result["episode_code"], db_code
                            )
                        )

                result["episode_title"] = (
                    ep_t.get("title")
                    or parsed.get("episode_title")
                    or (ep_c.get("name") or ep_c.get("title") if ep_c else "")
                    or ep_m.get("title")
                    or ""
                )
                result["episode_airdate"] = str(ep_t.get("airdate") or ep_m.get("airdate") or "").strip()

                ep_c_ov = (ep_c.get("overview") or ep_c.get("description") if ep_c else "") or ""
                ep_m_ov = ep_m.get("overview") or ""

                # Guard against generic series premises mistakenly echoed into AI's episode_synopsis
                ep_syn_is_generic = bool(ai_ep_syn and (
                    (ai_syn and _title_sim(ai_ep_syn[:140], ai_syn[:140]) >= 0.72)
                    or (series_ov and _title_sim(ai_ep_syn[:140], series_ov[:140]) >= 0.72)
                    or (result["_imdb_desc"] and _title_sim(ai_ep_syn[:140], result["_imdb_desc"][:140]) >= 0.72)
                ))
                if ep_t.get("overview"):
                    result["episode_overview"] = ep_t["overview"]
                elif ai_ep_syn and not ep_syn_is_generic:
                    result["episode_overview"] = ai_ep_syn
                    result["ai_text_used"] = True
                elif ep_c_ov:
                    result["episode_overview"] = ep_c_ov
                elif ep_m_ov:
                    result["episode_overview"] = ep_m_ov
                elif ai_ep_syn:
                    result["episode_overview"] = ai_ep_syn
                    result["ai_text_used"] = True
                elif ai_syn and not (src.get("overview") or cm.get("description") or tvm.get("summary")):
                    result["episode_overview"] = ai_syn
                    result["ai_text_used"] = True

                result["episode_still_url"] = ep_t.get("still_url") or ep_m.get("still_url") or (ep_c.get("thumbnail") if ep_c else "") or ""

            result["_show_key"], result["_ep_key"] = self._build_keys(
                lang_code, result["kind"], result["display_title"],
                result.get("season"), result.get("episode"),
                result.get("episode_title"),
                result["tmdb_id"] or result["imdb_id"],
            )
            if _parse_rating_10(src.get("tmdb_score") or tvm.get("rating")) is not None:
                result["ratings"][RATING_SOURCE_TMDB] = "{:.1f}".format(_parse_rating_10(src.get("tmdb_score") or tvm.get("rating")))
            if _parse_rating_10(cm.get("imdbRating")) is not None:
                result["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(_parse_rating_10(cm["imdbRating"]))

            result["series_overview"] = result["_default_overview"] = series_ov
            result["enriched_desc"] = result["episode_overview"] or series_ov
            if result["enriched_desc"] == ai_syn and ai_syn and not result["episode_overview"]:
                result["ai_text_used"] = True
            if src:
                result["source_badges"].append("TMDB")
            if cm:
                result["source_badges"].append("IMDb/Cinemeta")
            if tvm:
                result["source_badges"].append("TVMaze")

        elif wiki:
            result.update({
                "kind": "show",
                "display_title": wiki.get("title") or search_title,
                "enriched_desc": ai_syn or wiki.get("summary") or "",
                "ai_text_used": bool(ai_syn),
            })
            if wiki.get("image"):
                result["cover_url"] = wiki["image"]
                result["backdrop_url"] = wiki.get("image_large") or wiki["image"]
            result["source_badges"].append(wiki.get("source", "Wikipedia"))

        else:
            if ai_res:
                result["kind"] = "show" if parsed["kind"] not in ("movie", "series", "episode") else parsed["kind"]
                result["enriched_desc"] = ai_ep_syn or ai_syn
                result["ai_text_used"] = bool(ai_ep_syn or ai_syn)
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

    # ------------------------------------------------------------------
    # Public Two-Phase Enrichment API
    # ------------------------------------------------------------------
    def enrich_fast(self, context, manual_query=None, cancel_event=None, force_refresh=False, status_cb=None, allow_ai=True, partial_cb=None):
        self._sync_cache_path()
        ctx = dict(context or {})
        channel_name = str(ctx.get("channel_name", "Live TV")).strip()
        orig_epg_title = str(ctx.get("epg_title", "") or "").strip()
        orig_epg_desc = str(ctx.get("epg_desc", "") or "").strip()
        epg_title, epg_desc = orig_epg_title, orig_epg_desc
        next_title, next_desc = str(ctx.get("next_title", "") or "").strip(), str(ctx.get("next_desc", "") or "").strip()
        start_ts, end_ts = float(ctx.get("start_ts", 0) or 0), float(ctx.get("end_ts", 0) or 0)
        next_start_ts, next_end_ts = float(ctx.get("next_start_ts", 0) or 0), float(ctx.get("next_end_ts", 0) or 0)
        picon_url = str(ctx.get("picon_url", "") or "").strip()
        epg_source = "catalog" if ctx.get("disable_tv_guide") else ("epg" if epg_title else "none")
        guide_icon = guide_genre = guide_ep_num = guide_ep_sys = guide_subtitle = guide_year = guide_director = guide_cast = ""
        source_badges = []

        # Lock explicit season/episode from the receiver's ORIGINAL EPG BEFORE any external guide merge!
        orig_s, orig_e = _extract_se_from_text("{}\n{}".format(orig_epg_title, orig_epg_desc[:500]))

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
                    epg_title, epg_desc = sepg["title"], sepg.get("desc", "")
                    start_ts = float(sepg.get("start_ts", start_ts) or start_ts)
                    end_ts = float(sepg.get("end_ts", end_ts) or end_ts)
                    next_title, next_desc = sepg.get("next_title", next_title), sepg.get("next_desc", next_desc)
                    next_start_ts = float(sepg.get("next_start_ts", next_start_ts) or next_start_ts)
                    next_end_ts = float(sepg.get("next_end_ts", next_end_ts) or next_end_ts)
                    epg_source = "xtream_short_epg"
                    source_badges.append("Xtream EPG")
                    if orig_s is None and orig_e is None:
                        orig_s, orig_e = _extract_se_from_text("{}\n{}".format(epg_title, epg_desc[:500]))
            except Exception:
                pass

        if not disable_tv_guide and not manual_query and region_hint != "disabled":
            guide_hit = self._guide_repo.lookup_schedule(
                channel_name, at_ts=start_ts if start_ts > 0 else time.time(),
                region_hint=region_hint, fallback_lang=lang_code, allow_initial_sync=False,
            )
            if guide_hit:
                same_show = _is_alt_epg_same_show(epg_title, epg_desc, guide_hit)
                alt_better = _is_alt_epg_better(epg_title, epg_desc, guide_hit)
                had_no_title = not epg_title
                if alt_better:
                    alt_title = guide_hit["title"]
                    if guide_hit.get("subtitle") and guide_hit["subtitle"].lower() not in alt_title.lower():
                        alt_title = "{} - {}".format(alt_title, guide_hit["subtitle"])
                    if not epg_title or len(alt_title) >= len(epg_title):
                        epg_title = alt_title
                    g_desc = str(guide_hit.get("desc") or "").strip()
                    if g_desc:
                        # CRITICAL: Keep the receiver's original episode plot (e.g. 'S4 E5 Reisende\nAls Gefangener... Larrin...')
                        # BEFORE any longer external guide description so parser AND Groq both receive the real episode plot!
                        if orig_epg_desc and orig_epg_desc[:30].lower() not in g_desc.lower():
                            epg_desc = orig_epg_desc + "\n" + g_desc
                        else:
                            epg_desc = g_desc
                    start_ts = guide_hit.get("start_ts", 0) or start_ts
                    end_ts = guide_hit.get("end_ts", 0) or end_ts
                    if guide_hit.get("next_title") and (not next_title or len(guide_hit.get("next_desc", "")) > len(next_desc)):
                        next_title, next_desc = guide_hit["next_title"], guide_hit.get("next_desc", "")
                        next_start_ts = guide_hit.get("next_start_ts", 0) or next_start_ts
                        next_end_ts = guide_hit.get("next_end_ts", 0) or next_end_ts
                    epg_source = guide_hit.get("source", "TV Guide")
                    for s_lbl in str(epg_source).split(" + "):
                        if s_lbl and s_lbl not in source_badges:
                            source_badges.append(s_lbl)
                if had_no_title or alt_better or same_show:
                    guide_icon = guide_icon or guide_hit.get("icon", "")
                    guide_genre = guide_genre or guide_hit.get("genre", "")
                    guide_ep_num = guide_ep_num or guide_hit.get("ep_num", "")
                    guide_ep_sys = guide_ep_sys or guide_hit.get("ep_sys", "")
                    guide_subtitle = guide_subtitle or guide_hit.get("subtitle", "")
                    guide_year = guide_year or str(guide_hit.get("year") or "").strip()[:4]
                    guide_director = guide_director or str(guide_hit.get("director") or "").strip()
                    guide_cast = guide_cast or str(guide_hit.get("cast") or "").strip()

        if cancel_event and cancel_event.is_set():
            return None, True
        if not epg_title and not manual_query:
            return {
                "channel_name": channel_name, "picon_url": picon_url or ch_logo_icon,
                "orig_epg_title": orig_epg_title, "orig_epg_desc": orig_epg_desc,
                "epg_title": "", "epg_desc": "No EPG data or online TV schedule match found for this channel.",
                "epg_source": "none", "display_title": channel_name, "original_title": "",
                "kind": "epg_only", "tmdb_id": "", "imdb_id": "",
                "episode_code": "", "db_episode_code": "", "episode_title": "",
                "episode_overview": "", "episode_airdate": "", "series_overview": "", "enriched_desc": "",
                "year": "", "genres": "", "duration_text": "", "certification": "",
                "director": "", "cast": "", "network": "", "source_badges": ["No EPG"],
                "ai_provider": "", "ai_text_used": False,
                "start_ts": start_ts, "end_ts": end_ts,
                "next_title": next_title, "next_desc": next_desc,
                "next_start_ts": next_start_ts, "next_end_ts": next_end_ts,
                "ratings": {}, "cover_url": picon_url or ch_logo_icon,
                "rpdb_poster": "", "imdb_poster": "", "fa_poster": "", "omdb_poster": "",
                "guide_icon": guide_icon or ch_logo_icon, "episode_still_url": "",
                "backdrop_url": "", "logo_url": "",
            }, True

        # Do NOT pass a potentially off-by-one XMLTV ep_num when the receiver's original EPG already gave SxxExx!
        eff_ep_num_hint = "" if (orig_s is not None and orig_e is not None) else guide_ep_num
        eff_ep_num_sys = "" if (orig_s is not None and orig_e is not None) else guide_ep_sys

        bd_min = int(round((end_ts - start_ts) / 60.0)) if (start_ts > 0 and end_ts > start_ts) else 0
        query_for_parse = manual_query if manual_query else epg_title
        parsed = parse_live_epg_context(
            query_for_parse,
            epg_desc=epg_desc if not manual_query else "",
            epg_genre=guide_genre,
            ep_num_hint=eff_ep_num_hint,
            ep_num_sys=eff_ep_num_sys,
            year_hint=(year_hint or guide_year) if not manual_query else year_hint,
            director_hint=guide_director if not manual_query else "",
            cast_hint=guide_cast if not manual_query else "",
            subtitle_hint=guide_subtitle if not manual_query else "",
        )
        # Re-assert authoritative original EPG SxxExx if present (even if external guide reordered title/desc)
        if not manual_query and orig_s is not None and orig_e is not None:
            parsed["season"] = parsed["epg_season"] = orig_s
            parsed["episode"] = parsed["epg_episode"] = orig_e
            parsed["epg_index_source"] = parsed.get("epg_index_source") or "orig_epg"
            if parsed["kind"] == "unknown":
                parsed["kind"] = "episode"

        if media_kind_hint in ("movie", "series"):
            parsed["kind"] = media_kind_hint
        elif parsed["kind"] == "unknown" and bd_min >= 75 and any(k in channel_name.lower() for k in ("film", "cine", "movie", "cinema", "hollywood")):
            parsed["kind"] = "movie"

        has_exact_id = bool(tmdb_id_hint or imdb_id_hint)
        ai_enabled = bool(
            allow_ai and not has_exact_id
            and str(get_setting("ai_epg_provider", AI_PROVIDER_DISABLED) or AI_PROVIDER_DISABLED) != AI_PROVIDER_DISABLED
            and get_ai_api_key()
        )
        live_ctx = {
            "channel_name": channel_name, "picon_url": picon_url or ch_logo_icon,
            "guide_icon": guide_icon or ch_logo_icon,
            "orig_epg_title": orig_epg_title, "orig_epg_desc": orig_epg_desc,
            "epg_title": epg_title, "epg_desc": epg_desc, "epg_source": epg_source,
            "start_ts": start_ts, "end_ts": end_ts,
            "next_title": next_title, "next_desc": next_desc,
            "next_start_ts": next_start_ts, "next_end_ts": next_end_ts,
        }
        alias_key = "" if (manual_query or not query_for_parse or has_exact_id) else self._build_epg_alias_key(
            lang_code, channel_name, query_for_parse, parsed, orig_epg_desc
        )
        show_key, ep_key = self._build_keys(
            lang_code, parsed["kind"], parsed["clean_title"],
            parsed.get("season"), parsed.get("episode"),
            parsed.get("episode_title") or parsed.get("candidate_episode_title") or "",
            tmdb_id_hint or imdb_id_hint,
        )
        has_ep_cues = bool(
            parsed.get("epg_season") is not None or parsed.get("epg_episode") is not None
            or parsed.get("season") is not None or parsed.get("episode") is not None
            or parsed.get("episode_title") or parsed.get("candidate_episode_title")
            or (orig_epg_desc and parsed.get("kind") in ("series", "episode", "unknown"))
        )
        cached_show = None

        if not force_refresh:
            c_show, c_ep = self._lookup_hierarchical_cache(show_key, ep_key, True) if has_exact_id else self._lookup_by_epg_alias(alias_key)
            if not c_show and not has_exact_id:
                c_show, c_ep = self._lookup_hierarchical_cache(show_key, ep_key, True)
            need_ep_lookup = bool(c_show and not c_ep and c_show.get("kind") in ("series", "episode") and has_ep_cues and not manual_query)
            if c_show and (not ep_key or c_ep) and not need_ep_lookup:
                flush_now = False
                with self._lock:
                    self._dirty_access_count += 1
                    if self._dirty_access_count >= ACCESS_FLUSH_THRESHOLD:
                        self._dirty_access_count = 0
                        flush_now = True
                if flush_now:
                    self._save_cache()
                merged = self._merge_show_and_ep(c_show, c_ep, live_ctx)
                merged["_alias_key"] = alias_key
                self._trigger_gap_fill(merged, ctx)
                return merged, True
            if c_show:
                cached_show = c_show

        if status_cb:
            status_cb(
                "Exact ID lookup..." if has_exact_id
                else ("Querying AI + Cinemeta + TMDB in parallel..." if ai_enabled else "Fetching posters, ratings & episode details...")
            )

        def _emit_partial(p_obj, p_data):
            if not partial_cb or (cancel_event and cancel_event.is_set()):
                return
            p_res = self._assemble_result(p_obj, p_data, live_ctx, lang_code, source_badges, None, cached_show, guide_genre)
            if ai_enabled and p_res.get("kind") == "movie":
                p_rt = int(p_res.get("_runtime_min") or 0)
                if (not p_obj.get("year") and not p_obj.get("director") and not p_obj.get("cast")) or (
                    bd_min >= 70 and p_rt > 0 and ((bd_min - p_rt) > 30 or (p_rt - bd_min) > 12)
                ):
                    return
            partial_cb(p_res)

        ai_ctx = {
            "channel_name": channel_name,
            "query": query_for_parse,
            "epg_desc": epg_desc if not manual_query else "",
            "expected_type_hint": media_kind_hint or (parsed["kind"] if parsed["kind"] == "movie" else ""),
            "partial_cb": _emit_partial if partial_cb else None,
        } if ai_enabled else None

        prov_data = self._query_providers_for_parsed(
            parsed, lang_code, region_hint, "", tmdb_id_hint, imdb_id_hint,
            epg_desc if not manual_query else "", bd_min, allow_cross_type, cancel_event, ai_ctx,
        )
        if cancel_event and cancel_event.is_set():
            return None, True

        ai_res = prov_data.get("ai_res")
        has_det = bool(prov_data.get("tmdb_movie") or prov_data.get("cm_movie") or prov_data.get("tmdb_tv") or prov_data.get("cm_tv"))

        if ai_res:
            prelim = None
            det_ok = False
            mismatch_reasons = []
            if has_det:
                prelim = self._assemble_result(parsed, prov_data, live_ctx, lang_code, source_badges, ai_res, cached_show, guide_genre)
                det_ok, mismatch_reasons = _check_det_matches_ai(prelim, ai_res, parsed, "{} {}".format(epg_title, epg_desc), bd_min)
                if not det_ok:
                    print(
                        "[XStreamityPVR][LiveEnricher] Reconciling mismatched hit '{}' ({}) for '{}': {}".format(
                            prelim.get("display_title", ""), prelim.get("year", ""), query_for_parse, ", ".join(mismatch_reasons)
                        )
                    )

            if (not has_det) or (not det_ok):
                old_norms = {normalize_compare(parsed["clean_title"]), normalize_compare(parsed.get("original_title", "")), normalize_compare(parsed.get("english_title", ""))}
                old_se = (parsed.get("season"), parsed.get("episode"))
                ref = dict(parsed)
                if ai_res.get("cast") and not ref.get("cast"):
                    ref["cast"] = str(ai_res["cast"]).strip()
                if ai_res.get("director") and not ref.get("director"):
                    ref["director"] = str(ai_res["director"]).strip()
                if media_kind_hint not in ("movie", "series"):
                    atr = str(ai_res.get("type", "")).lower()
                    if any(k in atr for k in ("series", "tv", "show", "episode")):
                        ref["kind"] = "episode" if (ai_res.get("season") is not None or ai_res.get("episode") is not None or ai_res.get("episode_title")) else "series"
                    elif any(k in atr for k in ("movie", "film", "cine")):
                        ref["kind"] = "movie"
                    elif any(k in atr for k in ("sport", "fútbol", "fußball")):
                        ref["kind"] = "sports"
                    elif any(k in atr for k in ("news", "noticia", "nachricht")):
                        ref["kind"] = "news"

                ai_st = str(ai_res.get("show_title") or "").strip()
                ai_ot = str(ai_res.get("original_title") or "").strip()
                ai_et = str(ai_res.get("english_title") or "").strip()
                qsim = parsed.get("prefix_title") or parsed.get("clean_title") or query_for_parse
                is_dir = any(_is_direct_title_match(qsim, t) for t in (ai_st, ai_ot, ai_et) if t)
                orig_diff = bool(ai_ot and not _is_direct_title_match(qsim, ai_ot))
                eng_diff = bool(ai_et and not _is_direct_title_match(qsim, ai_et))
                needs_gt = bool(((not is_dir) and (ai_ot or ai_et or ai_st)) or orig_diff or eng_diff)

                if ai_et:
                    ref["english_title"] = ai_et
                if is_dir and not orig_diff and not eng_diff:
                    if ai_st:
                        ref["clean_title"] = ai_st
                        ref["prefix_title"] = ""
                    if ai_ot:
                        ref["original_title"] = ai_ot
                elif needs_gt:
                    chosen = ai_ot if orig_diff else (ai_et if eng_diff else (ai_ot or ai_st))
                    ref["clean_title"] = chosen
                    ref["original_title"] = ai_ot or chosen
                    ref["prefix_title"] = chosen.split(":", 1)[0].strip() if (":" in chosen and ref["kind"] in ("series", "episode")) else ""

                if ai_res.get("year") and not ref.get("year"):
                    ref["year"] = str(ai_res["year"]).strip()[:4]
                if ref.get("epg_season") is None and _safe_opt_int(ai_res.get("season")) and media_kind_hint != "movie":
                    ref["season"] = _safe_opt_int(ai_res["season"])
                if ref.get("epg_episode") is None and _safe_opt_int(ai_res.get("episode")) and media_kind_hint != "movie":
                    ref["episode"] = _safe_opt_int(ai_res["episode"])
                if str(ai_res.get("episode_title") or "").strip():
                    ref["episode_title"] = str(ai_res["episode_title"]).strip()
                if str(ai_res.get("english_episode_title") or "").strip():
                    ref["english_episode_title"] = str(ai_res["english_episode_title"]).strip()

                ai_imdb_h = str(ai_res.get("imdb_id") or "").strip() if (is_dir or needs_gt) else ""
                need_re = (is_dir or needs_gt) and (
                    (not det_ok)
                    or normalize_compare(ref["clean_title"]) not in old_norms
                    or (ref.get("season"), ref.get("episode")) != old_se
                    or bool(ai_imdb_h)
                    or bool(ref.get("year") and not parsed.get("year"))
                )
                if need_re and ref["kind"] not in ("news", "sports") and not (cancel_event and cancel_event.is_set()):
                    if status_cb:
                        status_cb("Refining metadata & episode match...")
                    re_prov = self._query_providers_for_parsed(
                        ref, lang_code, region_hint, ai_imdb_h, tmdb_id_hint, imdb_id_hint,
                        epg_desc if not manual_query else "", bd_min, allow_cross_type, cancel_event, None,
                    )
                    if any(re_prov.get(k) for k in ("tmdb_movie", "cm_movie", "tmdb_tv", "cm_tv", "tvmaze")):
                        re_res = self._assemble_result(ref, re_prov, live_ctx, lang_code, source_badges, ai_res, cached_show, guide_genre)
                        if needs_gt:
                            ok_re, gt_reason = _verify_translated_hit(re_res, parsed, orig_epg_desc or epg_desc, bd_min, ai_res)
                            if ok_re:
                                print("[XStreamityPVR][LiveEnricher] Verified translated hit '{}' ({}) via {}".format(re_res.get("display_title", ""), re_res.get("year", ""), gt_reason))
                            else:
                                print("[XStreamityPVR][LiveEnricher] Rejected translated hit '{}' ({}) for '{}': {}".format(re_res.get("display_title", ""), re_res.get("year", ""), qsim, gt_reason))
                        else:
                            ok_re, _ = _check_det_matches_ai(re_res, ai_res, ref, "{} {}".format(epg_title, epg_desc), bd_min)

                        if ok_re:
                            prov_data, parsed = re_prov, ref
                        elif not det_ok:
                            prov_data = {"tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None, "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res}
                            parsed = ref
                    elif not det_ok:
                        prov_data = {"tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None, "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res}
                        parsed = ref
                elif not det_ok:
                    prov_data = {"tmdb_movie": None, "tmdb_tv": None, "cm_movie": None, "cm_tv": None, "tvmaze": None, "wiki": None, "imdb_poster": "", "ai_res": ai_res}
                    parsed = ref
            else:
                if ai_res.get("cast") and not parsed.get("cast"):
                    parsed["cast"] = str(ai_res["cast"]).strip()
                if ai_res.get("director") and not parsed.get("director"):
                    parsed["director"] = str(ai_res["director"]).strip()
                if prelim and prelim.get("kind") in ("series", "episode"):
                    if status_cb:
                        status_cb("Matching episode details...")
                    self._enrich_matched_tv_episode_with_ai(parsed, prov_data, ai_res, lang_code, epg_desc if not manual_query else "", cancel_event)
                    ai_res = {
                        "_ai_provider": ai_res.get("_ai_provider", ""),
                        "season": ai_res.get("season"),
                        "episode": ai_res.get("episode"),
                        "episode_title": ai_res.get("episode_title", ""),
                        "english_episode_title": ai_res.get("english_episode_title", ""),
                        "episode_synopsis": ai_res.get("episode_synopsis", ""),
                        "synopsis": ai_res.get("synopsis", ""),
                    }
                else:
                    ai_res = {"_ai_provider": ai_res.get("_ai_provider", ""), "synopsis": ai_res.get("synopsis", "")}

        if cancel_event and cancel_event.is_set():
            return None, True

        if prov_data.get("tmdb_tv") and not (prov_data["tmdb_tv"].get("episode") or {}).get("overview"):
            self._try_spinoff_tv_match(parsed, prov_data, lang_code, cancel_event=cancel_event)

        result = self._assemble_result(parsed, prov_data, live_ctx, lang_code, source_badges, ai_res, cached_show, guide_genre)
        result["_alias_key"] = alias_key

        if (
            media_kind_hint in ("movie", "series")
            and not has_exact_id
            and len(orig_epg_desc) >= 40
            and not manual_query
            and result.get("enriched_desc")
            and result.get("enriched_desc") != orig_epg_desc
            and _description_overlap_score(orig_epg_desc, result.get("enriched_desc", "")) == 0
        ):
            print("[XStreamityPVR][LiveEnricher] Homonym guard: 0 synopsis overlap for '{}' ({}); preserving original catalog data.".format(orig_epg_title, media_kind_hint))
            result.update({
                "enriched_desc": orig_epg_desc, "series_overview": orig_epg_desc,
                "cover_url": picon_url or result["cover_url"], "rpdb_poster": "", "imdb_poster": "",
                "backdrop_url": picon_url or "", "logo_url": "", "tmdb_id": "", "imdb_id": "",
                "ratings": {}, "source_badges": ["Catalog Original (Verified)"],
            })

        self._trigger_gap_fill(result, ctx)
        if cached_show and cached_show.get("ratings"):
            self._save_hierarchical(result, True)
            return result, True
        if result["kind"] == "show" and not result.get("imdb_id") and not get_omdb_api_key():
            self._save_hierarchical(result, True)
            return result, True
        return result, False

    def enrich_slow_extras(self, result, cancel_event=None):
        if not result or (cancel_event and cancel_event.is_set()):
            return result
        out = dict(result)
        out["ratings"] = dict(result.get("ratings") or {})
        out["source_badges"] = list(result.get("source_badges") or [])
        if "Catalog Original (Verified)" in out["source_badges"]:
            return out

        cur_kind = out.get("kind", "epg_only")
        media_type = "movie" if cur_kind == "movie" else ("tv" if cur_kind in ("series", "episode") else "any")
        title = out.get("display_title") or ""
        orig_title = out.get("original_title") or title
        prefix_title = out.get("_prefix_title") or ""
        year = out.get("year") or ""
        imdb_id = str(out.get("imdb_id") or "").strip()
        tmdb_id = str(out.get("tmdb_id") or "").strip()
        fa_lang = "es" if get_effective_epg_language_code() == "es" else "en"

        do_fa = bool(get_setting("ratings_fetch_fa", True)) and not GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com")
        do_rt = bool(get_setting("ratings_fetch_rt", True)) and cur_kind in ("movie", "series", "episode") and not GLOBAL_HOST_BREAKER.is_blocked("www.rottentomatoes.com")
        do_omdb = bool(get_omdb_api_key()) and not GLOBAL_HOST_BREAKER.is_blocked("www.omdbapi.com")
        do_mdb = bool(get_mdblist_api_key()) and (imdb_id.startswith("tt") or (tmdb_id.isdigit() and tmdb_id != "0")) and not GLOBAL_HOST_BREAKER.is_blocked("api.mdblist.com")

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_o = pool.submit(self._providers.fetch_omdb, imdb_id, (orig_title or title) if not imdb_id else "", year, media_type, cancel_event) if do_omdb else None
            f_m = pool.submit(self._providers.fetch_mdblist, imdb_id, tmdb_id, media_type, cancel_event) if do_mdb else None
            f_f = pool.submit(self._providers.fetch_filmaffinity_fast, title if fa_lang == "es" else orig_title, orig_title, year, media_type, fa_lang, cancel_event) if do_fa else None
            rt_q = orig_title if re.match(r"^[\x00-\x7F]+$", orig_title or "") else title
            f_r = pool.submit(self._providers.fetch_rt_fast_oneshot, rt_q, title, year, "movie" if cur_kind == "movie" else "tv", cancel_event) if do_rt else None
            omdb_res, mdb_res, fa_res, rt_res = _safe_fut_result(f_o), _safe_fut_result(f_m), _safe_fut_result(f_f), _safe_fut_result(f_r)

        if not fa_res and do_fa and prefix_title and cur_kind == "epg_only" and not GLOBAL_HOST_BREAKER.is_blocked("www.filmaffinity.com") and not (cancel_event and cancel_event.is_set()):
            fa_res = self._providers.fetch_filmaffinity_fast(prefix_title, prefix_title, year, "any", fa_lang, cancel_event)
        if cancel_event and cancel_event.is_set():
            return out

        if omdb_res:
            if omdb_res.get("imdb_id") and not out.get("imdb_id"):
                out["imdb_id"] = omdb_res["imdb_id"]
                out["rpdb_poster"] = out.get("rpdb_poster") or "https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{}.jpg".format(out["imdb_id"])
            if omdb_res.get("imdb_score") is not None and not out["ratings"].get(RATING_SOURCE_IMDB):
                out["ratings"][RATING_SOURCE_IMDB] = "{:.1f}".format(float(omdb_res["imdb_score"]))
            if omdb_res.get("rt_critic") is not None and not out["ratings"].get(RATING_SOURCE_RT_CRITIC):
                out["ratings"][RATING_SOURCE_RT_CRITIC] = "{}%".format(int(omdb_res["rt_critic"]))
            if omdb_res.get("omdb_poster"):
                out["omdb_poster"] = omdb_res["omdb_poster"]
                if not out.get("cover_url") or out["cover_url"] == out.get("picon_url"):
                    out["cover_url"] = omdb_res["omdb_poster"]
                if not out.get("backdrop_url"):
                    out["backdrop_url"] = "https://images.metahub.space/background/medium/{}/img".format(out["imdb_id"]) if out.get("imdb_id", "").startswith("tt") else omdb_res["omdb_poster"]
            if omdb_res.get("omdb_desc"):
                out["_omdb_desc"] = omdb_res["omdb_desc"]
                out["enriched_desc"] = out.get("enriched_desc") or omdb_res["omdb_desc"]
            for f in ("year", "genres", "director", "cast", "duration_text"):
                if not out.get(f) and omdb_res.get(f):
                    out[f] = omdb_res[f]
            if cur_kind == "epg_only" and (omdb_res.get("imdb_score") is not None or omdb_res.get("imdb_id")):
                if "EPG Only" in out["source_badges"]:
                    out["source_badges"].remove("EPG Only")
                out["kind"] = cur_kind = omdb_res.get("kind", "movie")
                out["display_title"] = omdb_res.get("title") or out["display_title"]
            if "OMDb" not in out["source_badges"]:
                out["source_badges"].append("OMDb")

        if mdb_res:
            for k in ("imdb_id", "tmdb_id"):
                if mdb_res.get(k) and not out.get(k):
                    out[k] = mdb_res[k]
            for rk, mk in ((RATING_SOURCE_IMDB, "imdb_score"), (RATING_SOURCE_TMDB, "tmdb_score")):
                if mdb_res.get(mk) is not None and not out["ratings"].get(rk):
                    out["ratings"][rk] = "{:.1f}".format(float(mdb_res[mk]))
            for rk, mk in ((RATING_SOURCE_RT_CRITIC, "rt_critic"), (RATING_SOURCE_RT_AUDIENCE, "rt_audience")):
                if mdb_res.get(mk) is not None and not out["ratings"].get(rk):
                    out["ratings"][rk] = "{}%".format(int(mdb_res[mk]))
            if mdb_res.get("poster") and (not out.get("cover_url") or out["cover_url"] == out.get("picon_url")):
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
                out["backdrop_url"] = out.get("backdrop_url") or fa_res["fa_poster"]
            out["_fa_desc"] = fa_res.get("fa_desc", "")
            if cur_kind == "epg_only":
                if "EPG Only" in out["source_badges"]:
                    out["source_badges"].remove("EPG Only")
                out["kind"] = cur_kind = "show"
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
            chosen = {
                DESC_SOURCE_TMDB: out.get("_default_overview", ""),
                DESC_SOURCE_FA: out.get("_fa_desc", ""),
                DESC_SOURCE_IMDB: out.get("_imdb_desc", "") or out.get("_omdb_desc", ""),
                DESC_SOURCE_RT: out.get("_rt_desc", ""),
            }.get(str(get_setting("desc_source", DESC_SOURCE_TMDB) or DESC_SOURCE_TMDB), "")
            if chosen:
                out["enriched_desc"] = chosen

        self._save_hierarchical(out, out.get("kind") != "epg_only")
        return out

    def _save_hierarchical(self, result, had_match=True):
        sk = result.get("_show_key")
        if not sk:
            return
        ek, ak, now = result.get("_ep_key") or "", result.get("_alias_key") or "", time.time()
        has_art = any(result.get(k) for k in ("rpdb_poster", "episode_still_url", "fa_poster", "omdb_poster", "imdb_poster", "backdrop_url")) or (
            bool(result.get("cover_url")) and result["cover_url"] != result.get("picon_url", "")
        )
        show_rec = {
            "show_key": sk, "kind": "series" if result.get("kind") == "episode" else result.get("kind", "show"),
            "tmdb_id": str(result.get("tmdb_id") or ""), "imdb_id": str(result.get("imdb_id") or ""),
            "display_title": result.get("display_title", ""), "original_title": result.get("original_title", ""),
            "year": result.get("year", ""), "genres": result.get("genres", ""), "duration_text": result.get("duration_text", ""),
            "certification": result.get("certification", ""), "director": result.get("director", ""), "cast": result.get("cast", ""),
            "network": result.get("network", ""), "series_overview": result.get("series_overview", ""),
            "enriched_desc": result.get("enriched_desc", "") if not ek else result.get("series_overview", ""),
            "ratings": dict(result.get("ratings") or {}), "cover_url": result.get("cover_url", ""),
            "rpdb_poster": result.get("rpdb_poster", ""), "imdb_poster": result.get("imdb_poster", ""),
            "fa_poster": result.get("fa_poster", ""), "omdb_poster": result.get("omdb_poster", ""),
            "backdrop_url": result.get("backdrop_url", ""), "logo_url": result.get("logo_url", ""),
            "source_badges": list(result.get("source_badges") or []), "ai_provider": result.get("ai_provider", ""),
            "ai_text_used": bool(result.get("ai_text_used", False)) if not ek else False,
            "_imdb_desc": result.get("_imdb_desc", ""), "_omdb_desc": result.get("_omdb_desc", ""),
            "_fa_desc": result.get("_fa_desc", ""), "_rt_desc": result.get("_rt_desc", ""),
            "_default_overview": result.get("_default_overview", ""), "_ai_verified": bool(result.get("_ai_verified", False)),
            "created_at": now, "last_accessed": now,
        }
        if not (had_match and has_art):
            show_rec["_ttl_override"] = LIVE_INFO_TTL_PARTIAL

        with self._lock:
            ex_sh = self._shows.get(sk)
            if ex_sh:
                show_rec["created_at"] = ex_sh.get("created_at", now)
                if not show_rec["_ai_verified"] and ex_sh.get("_ai_verified"):
                    show_rec["_ai_verified"] = True
                    show_rec["ai_provider"] = show_rec["ai_provider"] or ex_sh.get("ai_provider", "")
            self._shows[sk] = show_rec
            if ek:
                ep_rec = {
                    "ep_key": ek, "show_key": sk,
                    "season": result.get("season"), "episode": result.get("episode"),
                    "episode_code": result.get("episode_code", ""),
                    "db_episode_code": result.get("db_episode_code", ""),
                    "episode_title": result.get("episode_title", ""),
                    "episode_overview": result.get("episode_overview", ""),
                    "episode_still_url": result.get("episode_still_url", ""),
                    "episode_airdate": result.get("episode_airdate", ""),
                    "ai_provider": result.get("ai_provider", ""),
                    "ai_text_used": bool(result.get("ai_text_used", False)),
                    "_ai_verified": bool(result.get("_ai_verified", False)),
                    "created_at": now, "last_accessed": now,
                }
                if ek in self._episodes:
                    ep_rec["created_at"] = self._episodes[ek].get("created_at", now)
                self._episodes[ek] = ep_rec
            if ak and had_match:
                self._epg_aliases[ak] = {"show_key": sk, "ep_key": ek}
        self._save_cache()

    def enrich(self, context, manual_query=None, cancel_event=None, force_refresh=False, status_cb=None, allow_ai=True, partial_cb=None):
        res, complete = self.enrich_fast(context, manual_query, cancel_event, force_refresh, status_cb, allow_ai, partial_cb)
        return res if (res is None or complete) else self.enrich_slow_extras(res, cancel_event)
# EOF