# -*- coding: utf-8 -*-
import html
import json
import os
import re
import threading
import time
from datetime import datetime

import requests
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Sources.List import List
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Tools.LoadPixmap import LoadPixmap
from enigma import eEPGCache, eServiceReference, eTimer

from .. import xstreamity_globals as glob
from ..core.connection_manager import ConnectionManager
from ..core.live_pvr_helpers import check_live_play_allowed, open_live_extra_info
from ..core.live_pvr_session import LivePVRSessionManager
from ..core.pvr_config import (
    CACHE_STORAGE_HDD,
    get_cache_root_dir,
    get_effective_epg_language_code,
    get_picon_cache_dir,
    get_setting,
)
from ..core.ratings_manager import (
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    RatingsManager,
    STANDARD_GENRES,
    clean_iptv_title,
    normalize_compare,
    strip_rating_prefix,
)
from ..core.smart_finder_engine import (
    CONTENT_TYPE_MAP,
    SmartFinderEngine,
)
from ..core.tv_guide_providers import TVGuideRepository
from ..plugin import cfg, common_path, hdr

_GENRE_LABEL_MAP = {g["key"]: g["label"].split(" / ")[0].split(" & ")[0] for g in STANDARD_GENRES}
_TAG_SHORT_MAP = {
    "movie": "Movie",
    "series": "Series",
    "show": "Show",
    "talk": "Late/Talk",
    "documentary": "Doc",
    "news": "News",
    "sports": "Sports",
    "kids": "Kids",
    "music": "Music",
    "rating_6": ">=6.0",
    "rating_7": ">=7.0",
    "rating_8": ">=8.0",
}
_TAG_SHORT_MAP.update(_GENRE_LABEL_MAP)


def _fmt_tag_list(keys):
    return " ".join("[{}]".format(_TAG_SHORT_MAP.get(k, k)) for k in (keys or [])[:6])


def _build_local_picon_lookup():
    by_b1b2 = {}
    by_name = {}
    search_dirs = ["/media/usb/picon", "/usr/share/enigma2/picon", "/picon", get_picon_cache_dir()]
    if str(get_setting("cache_storage_mode", "usb") or "usb").lower() == CACHE_STORAGE_HDD:
        search_dirs.append("/media/hdd/picon")
    for base in search_dirs:
        if not base or not os.path.isdir(base):
            continue
        try:
            for fn in os.listdir(base):
                if not fn.lower().endswith(".png"):
                    continue
                fp = os.path.join(base, fn)
                stem = fn[:-4]
                parts = stem.split("_")
                if len(parts) >= 6:
                    by_b1b2.setdefault((parts[3].lower(), parts[4].lower()), fp)
                else:
                    cname = re.sub(r"[^a-z0-9]", "", stem.lower())
                    if cname:
                        by_name.setdefault(cname, fp)
        except Exception:
            continue
    return by_b1b2, by_name


def _find_picon_path(ch_name, sref, by_b1b2, by_name):
    if sref:
        parts = str(sref).split(":")
        if len(parts) >= 6:
            hit = by_b1b2.get((parts[3].lower(), parts[4].lower()))
            if hit:
                return hit
    if ch_name:
        clean = re.sub(r"[^a-z0-9]", "", str(ch_name).lower())
        if clean in by_name:
            return by_name[clean]
        stripped = re.sub(r"(?:uhd|4k|fhd|hd|sd|de|es)$", "", clean)
        if stripped in by_name:
            return by_name[stripped]
    return ""


class SmartFinderResultsScreen(Screen):
    """
    Step 3: Compact 2-Row Results List with Channel Picon, Progress Bar,
    Color-Coded Matched Tags (bright full match vs softer partial OR match),
    instant NOW / NEXT / WEEK (7d) filter, OK zapping/playback, and INFO -> Extra Info.
    """

    skin = """
    <screen name="XStreamityPVR_SmartFinderResults" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#002ea043" zPosition="1" />

        <widget name="title" position="96,60" size="1120,48" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="window_badge" position="1230,60" size="594,48" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="status_bar" position="96,112" size="1728,36" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="96,154" size="1728,2" backgroundColor="#0030363d" zPosition="2" />

        <widget source="results_list" render="Listbox" position="96,166" size="1728,688" foregroundColor="#00e6edf3" backgroundColor="#00161b22" foregroundColorSelected="#00ffffff" backgroundColorSelected="#001f4d7a" scrollbarMode="showOnDemand" enableWrapAround="1" transparent="0" zPosition="2">
            <convert type="TemplatedMultiContent">{"template": [
                MultiContentEntryPixmapAlphaBlend(pos=(8, 10), size=(110, 66), png=0, flags=BT_SCALE|BT_KEEP_ASPECT_RATIO),
                MultiContentEntryText(pos=(132, 6), size=(1120, 36), font=0, color=0x00f0f6fc, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=1),
                MultiContentEntryText(pos=(132, 6), size=(1120, 36), font=0, color=0x009fb3c8, color_sel=0x00e6edf3, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=2),
                MultiContentEntryText(pos=(1260, 6), size=(448, 36), font=1, color=0x003fb950, color_sel=0x007ee787, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=3),
                MultiContentEntryText(pos=(1260, 6), size=(448, 36), font=1, color=0x0058a6ff, color_sel=0x00a5d6ff, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=4),
                MultiContentEntryProgress(pos=(132, 52), size=(130, 14), percent=-5, borderWidth=1, foreColor=0x002ea043, foreColorSelected=0x003fb950, backColor=0x0021262d, backColorSelected=0x00161b22),
                MultiContentEntryText(pos=(276, 44), size=(1432, 34), font=1, color=0x0079c0ff, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=6),
                MultiContentEntryText(pos=(276, 44), size=(1432, 34), font=1, color=0x00d29922, color_sel=0x00ffd33d, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=7),
                ],
                "fonts": [gFont("Regular", 23), gFont("Regular", 19)],
                "itemHeight": 86,
                "scrollbarMode": "showOnDemand"
                }</convert>
        </widget>

        <eLabel position="96,866" size="1728,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="hint_line" position="96,878" size="1728,32" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />

        <widget name="key_red" position="96,928" size="280,52" font="Regular;26" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="396,928" size="460,52" font="Regular;26" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="876,928" size="470,52" font="Regular;26" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1366,928" size="458,52" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, mode, scopes, criteria_states, playlist=None, use_ai=True):
        Screen.__init__(self, session)
        self.session = session
        self.mode = mode  # "live" | "vod" | "series"
        self.scopes = list(scopes or [])
        self.criteria = dict(criteria_states or {})
        self.playlist = playlist or {}
        self.use_ai = bool(use_ai)

        self.engine = SmartFinderEngine.get_instance()
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._state = {"done": False, "status": "Initializing smart scan...", "error": None}
        self._pool_now = []
        self._pool_next = []
        self._pool_week = []
        self._pool_vod = []
        self._time_window = "now"  # "now" | "next" | "week"
        self._vod_sort = "best"    # "best" | "rating" | "title" | "year"
        self._px_cache = {}
        self._default_px = LoadPixmap(os.path.join(common_path, "picon.png")) if os.path.isfile(os.path.join(common_path, "picon.png")) else None

        self["title"] = Label("Smart Finder Results ({})".format(self.mode.upper()))
        self["window_badge"] = Label("Scanning...")
        self["status_bar"] = Label("Active Filters: {}".format(_fmt_tag_list(list(self.criteria.keys()))))
        self["results_list"] = List([], enableWrapAround=True)

        if self.mode == "live":
            self["hint_line"] = Label("OK: Zap to Channel  |  INFO / 6 / GREEN: Full Extra EPG Info  |  [1] NOW  [2] NEXT  [3] WEEK (7d)  |  YELLOW: Cycle Window")
            self["key_yellow"] = Label("Window: NOW")
        else:
            self["hint_line"] = Label("OK: Play / Open Seasons  |  INFO / 6 / GREEN: Details  |  REC / 5: Queue Download  |  YELLOW: Sort")
            self["key_yellow"] = Label("Sort: Best Match")

        self["key_red"] = Label("Close")
        self["key_green"] = Label("Full Extra Info")
        self["key_blue"] = Label("Edit Filters")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.closeScreen,
                "red": self.closeScreen,
                "ok": self.activateCurrent,
                "OK": self.activateCurrent,
                "green": self.openDetailsCurrent,
                "info": self.openDetailsCurrent,
                "epg": self.openDetailsCurrent,
                "6": self.openDetailsCurrent,
                "yellow": self.cycleYellow,
                "blue": self.closeScreen,
                "rec": self.queueCurrent,
                "5": self.queueCurrent,
                "1": lambda: self.setTimeWindow("now"),
                "2": lambda: self.setTimeWindow("next"),
                "3": lambda: self.setTimeWindow("week"),
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
                "channelUp": lambda: self._move("pageUp"),
                "channelDown": lambda: self._move("pageDown"),
            },
            -2,
        )

        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._poll)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        self._cancel_event.set()
        try:
            self._poll_timer.stop()
        except Exception:
            pass

    def _move(self, direction):
        try:
            inst = self["results_list"].master.master.instance
            inst.moveSelection(getattr(inst, direction))
        except Exception:
            pass

    def _onReady(self):
        self.setTitle("Smart Finder Results")
        if self.mode == "live":
            snapshot = self._collect_live_epg_main_thread()
            threading.Thread(target=self._worker_live, args=(snapshot,), daemon=True).start()
        else:
            threading.Thread(target=self._worker_vod_series, daemon=True).start()
        self._poll_timer.start(250, False)

    def _set_status(self, txt):
        with self._lock:
            self._state["status"] = txt

    def _load_local_ratings_index(self):
        title_map = {}
        try:
            rm = RatingsManager.get_instance()
            with rm._db_lock:
                for rec in rm._records.values():
                    if not isinstance(rec, dict):
                        continue
                    score = None
                    for sk in ("imdb_score", "tmdb_score", "fa_score"):
                        v = rec.get(sk)
                        if v is not None and float(v) > 0:
                            score = float(v)
                            break
                    if score is None and rec.get("rt_critic") is not None:
                        score = float(rec["rt_critic"]) / 10.0
                    gkeys = []
                    gids = set(int(x) for x in (rec.get("genre_ids") or []) if str(x).isdigit())
                    for g in STANDARD_GENRES:
                        if gids & (g["movie_ids"] | g["tv_ids"]):
                            gkeys.append(g["key"])
                    mtype = "movie" if rec.get("media_type") == "movie" else "series"
                    entry = {"types": [mtype], "genres": gkeys, "score": score, "origin": "ratings_db"}
                    for t in (rec.get("title"), rec.get("orig_title")):
                        nt = normalize_compare(t or "")
                        if nt:
                            title_map[nt] = entry
        except Exception:
            pass
        try:
            cpath = os.path.join(get_cache_root_dir(), "live_info_cache.json")
            if os.path.isfile(cpath):
                with open(cpath, "r", encoding="utf-8") as f:
                    raw = json.load(f) or {}
                for sh in (raw.get("shows") or {}).values():
                    if not isinstance(sh, dict):
                        continue
                    rmap = sh.get("ratings") or {}
                    score = None
                    for rk in (RATING_SOURCE_IMDB, RATING_SOURCE_TMDB, RATING_SOURCE_FA):
                        if rmap.get(rk):
                            try:
                                score = float(rmap[rk])
                                break
                            except Exception:
                                pass
                    kind = sh.get("kind", "show")
                    t_set = ["movie"] if kind == "movie" else (["series"] if kind in ("series", "episode") else ["show"])
                    g_low = str(sh.get("genres") or "").lower()
                    gkeys = [g["key"] for g in STANDARD_GENRES if any(kw in g_low for kw in g["keywords"])]
                    entry = {"types": t_set, "genres": gkeys, "score": score, "origin": "live_db"}
                    for t in (sh.get("display_title"), sh.get("original_title")):
                        nt = normalize_compare(clean_iptv_title(t or ""))
                        if nt:
                            title_map[nt] = entry
        except Exception:
            pass
        return title_map

    def _collect_live_epg_main_thread(self):
        """
        MUST run on Enigma2 main thread (accesses eEPGCache.getInstance()).
        Collects channels + up to 7 days of events from selected bouquets.
        """
        self._set_status("Reading bouquets & eEPGCache...")
        all_mode = any(sc["data"] == "__all__" for sc in self.scopes)
        skip_adult = bool(get_setting("gapfill_skip_adult", True))
        target_paths = []
        if all_mode:
            from ..core.epg_gap_filler import EPGGapFiller
            target_paths = EPGGapFiller.get_instance()._active_bouquet_paths()
        else:
            target_paths = [sc["data"] for sc in self.scopes if isinstance(sc.get("data"), str) and os.path.isfile(sc["data"])]

        epgcache = eEPGCache.getInstance()
        now = time.time()
        horizon = now + 7 * 86400
        seen_keys = set()
        snapshot = []

        for fp in target_paths:
            fname = os.path.basename(fp)
            if skip_adult and re.search(r"(?:adult|18\+|\+18|xxx)", fname, re.I):
                continue
            b_label = fname.replace("userbouquet.", "").replace(".tv", "").replace("bouquetmakerxtream_live_", "").replace("_", " ")
            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if not line.startswith("#SERVICE "):
                            continue
                        payload = line[9:].strip()
                        if payload.startswith("1:64:"):
                            continue
                        parts = payload.split(":")
                        if len(parts) < 11:
                            continue
                        ch_name = ":".join(parts[11:]).strip()
                        if not ch_name or ch_name.startswith("▬"):
                            continue
                        if skip_adult and re.search(r"(?:adult|18\+|\+18|xxx)", ch_name, re.I):
                            continue
                        sref = ":".join(parts[:11])
                        dkey = tuple(parts[i].lower() for i in (3, 4, 5, 6)) if any(parts[i] != "0" for i in (3, 4, 5)) else sref
                        if dkey in seen_keys:
                            continue
                        seen_keys.add(dkey)

                        evs = []
                        if epgcache is not None:
                            try:
                                rows = epgcache.lookupEvent(["IBDTEX", (sref, -1, -1, -1)]) or []
                                for r in rows:
                                    if not r or len(r) < 4 or r[1] is None or not r[2]:
                                        continue
                                    b = float(r[1])
                                    d = float(r[2])
                                    e = b + d
                                    if e <= now or b > horizon:
                                        continue
                                    t = str(r[3] or "").strip()
                                    sd = str(r[4] or "").strip() if len(r) > 4 and r[4] else ""
                                    ed = str(r[5] or "").strip() if len(r) > 5 and r[5] else ""
                                    desc = (sd + "\n" + ed).strip() if (sd and ed and not ed.lower().startswith(sd.lower())) else (ed or sd)
                                    if t:
                                        evs.append({"s": b, "e": e, "dur": d, "t": html.unescape(t), "d": html.unescape(desc)})
                            except Exception:
                                pass
                        evs.sort(key=lambda x: x["s"])
                        snapshot.append({"sref": sref, "ch_name": ch_name, "bouquet": b_label, "events": evs})
            except Exception:
                continue
        return snapshot

    def _worker_live(self, snapshot):
        try:
            now = time.time()
            self._set_status("Loading local caches & picon index...")
            local_db = self._load_local_ratings_index()
            repo = TVGuideRepository.get_instance()
            by_b1b2, by_name = _build_local_picon_lookup()
            lang = get_effective_epg_language_code()

            all_events = []
            for ch in snapshot:
                if self._cancel_event.is_set():
                    return
                evs = ch["events"]
                if not evs:
                    alt = repo.get_channel_events(ch["ch_name"], fallback_lang=lang)
                    if alt:
                        evs = [
                            {"s": float(e["s"]), "e": float(e["e"]), "dur": float(e["e"]) - float(e["s"]), "t": e["t"], "d": e.get("d", "")}
                            for e in alt if float(e.get("e", 0)) > now and float(e.get("s", 0)) <= now + 7 * 86400
                        ]
                picon = _find_picon_path(ch["ch_name"], ch["sref"], by_b1b2, by_name)

                cur_idx = None
                for i, ev in enumerate(evs):
                    if ev["s"] <= now < ev["e"]:
                        cur_idx = i
                        break
                next_idx = (cur_idx + 1) if (cur_idx is not None and cur_idx + 1 < len(evs)) else (0 if (cur_idx is None and evs) else None)

                for i, ev in enumerate(evs):
                    slot = "live" if i == cur_idx else ("next" if i == next_idx else "week")
                    ev_id = len(all_events)
                    all_events.append({
                        "id": ev_id,
                        "slot": slot,
                        "sref": ch["sref"],
                        "ch_name": ch["ch_name"],
                        "bouquet": ch["bouquet"],
                        "picon": picon,
                        "title": ev["t"],
                        "desc": ev["d"],
                        "start_ts": ev["s"],
                        "end_ts": ev["e"],
                        "dur_sec": ev["dur"],
                    })

            self._set_status("Classifying {} EPG events (deterministic + local DB)...".format(len(all_events)))
            classified = {}
            ambiguous_for_ai = []
            seen_ai_titles = set()

            for ev in all_events:
                nt = normalize_compare(clean_iptv_title(ev["title"]))
                det = self.engine.classify_live_event_deterministic(
                    ev["ch_name"], ev["title"], ev["desc"], ev["dur_sec"], ev["start_ts"]
                )
                cached = local_db.get(nt)
                if cached:
                    merged_types = list(set(det["types"]) | set(cached["types"]))
                    merged_genres = list(set(det["genres"]) | set(cached["genres"]))
                    classified[ev["id"]] = {
                        "types": cached["types"] if cached["types"] else merged_types,
                        "genres": merged_genres,
                        "score": cached["score"],
                        "origin": cached["origin"],
                    }
                else:
                    classified[ev["id"]] = det
                    if self.use_ai and ev["slot"] in ("live", "next") and nt and nt not in seen_ai_titles:
                        if not det["genres"] or any(k.startswith("rating_") for k in self.criteria):
                            seen_ai_titles.add(nt)
                            ambiguous_for_ai.append(ev)

            if self.use_ai and ambiguous_for_ai and not self._cancel_event.is_set():
                self._set_status("Running 1-shot Groq Batch AI for {} ambiguous shows...".format(min(20, len(ambiguous_for_ai))))
                ai_map = self.engine.classify_batch_with_groq(ambiguous_for_ai, lang_code=lang, cancel_event=self._cancel_event)
                title_to_ai = {}
                for ev in ambiguous_for_ai:
                    ai_r = ai_map.get(ev["id"])
                    if ai_r:
                        title_to_ai[normalize_compare(clean_iptv_title(ev["title"]))] = ai_r
                for ev in all_events:
                    nt = normalize_compare(clean_iptv_title(ev["title"]))
                    if nt in title_to_ai:
                        ar = title_to_ai[nt]
                        cur_c = classified[ev["id"]]
                        classified[ev["id"]] = {
                            "types": list(set(ar.get("types") or cur_c["types"])),
                            "genres": list(set(ar.get("genres") or []) | set(cur_c["genres"])),
                            "score": ar.get("score") if ar.get("score") is not None else cur_c["score"],
                            "origin": ar.get("origin", "groq_batch"),
                        }

            pool_now = []
            pool_next = []
            pool_week = []

            for ev in all_events:
                props = classified[ev["id"]]
                matched, is_full, matched_keys, score_lbl = self.engine.match_criteria(props, self.criteria)
                if not matched:
                    continue
                rec = dict(ev)
                rec["props"] = props
                rec["is_full"] = is_full
                rec["matched_keys"] = matched_keys
                rec["score_lbl"] = score_lbl
                rec["rating"] = props.get("score")
                if ev["slot"] == "live":
                    pool_now.append(rec)
                elif ev["slot"] == "next":
                    pool_next.append(rec)
                    pool_week.append(rec)
                else:
                    pool_week.append(rec)

            pool_now.sort(key=lambda x: (0 if x["is_full"] else 1, -(x["rating"] or 0.0), x["end_ts"]))
            pool_next.sort(key=lambda x: (0 if x["is_full"] else 1, -(x["rating"] or 0.0), x["start_ts"]))
            pool_week.sort(key=lambda x: (0 if x["is_full"] else 1, x["start_ts"]))

            with self._lock:
                self._pool_now = pool_now
                self._pool_next = pool_next
                self._pool_week = pool_week
                self._state["done"] = True
                self._state["status"] = "Matches: {} NOW | {} NEXT | {} WEEK (7d)".format(
                    len(pool_now), len(pool_next), len(pool_week)
                )
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["done"] = True

    def _worker_vod_series(self):
        try:
            pi = self.playlist.get("playlist_info") or {}
            player_api = str(pi.get("player_api", "")).strip()
            host = str(pi.get("host", "")).strip().rstrip("/")
            user = str(pi.get("username", "")).strip()
            pwd = str(pi.get("password", "")).strip()
            if not player_api:
                raise ValueError("Missing active playlist API URL.")

            is_vod = (self.mode == "vod")
            action = "get_vod_streams" if is_vod else "get_series"
            id_field = "stream_id" if is_vod else "series_id"
            uid_prefix = "vod:" if is_vod else "series:"
            cat_names = {}
            for c in ((self.playlist.get("data") or {}).get("vod_categories" if is_vod else "series_categories") or []):
                cat_names[str(c.get("category_id", ""))] = str(c.get("category_name", "")).strip()

            all_mode = any(sc["data"] == "0" for sc in self.scopes)
            target_cids = {str(sc["data"]) for sc in self.scopes}

            self._set_status("Loading {} catalog from server...".format("VOD" if is_vod else "Series"))
            raw_rows = []
            if all_mode or len(target_cids) > 4:
                r = requests.get("{}&action={}".format(player_api, action), headers=hdr, timeout=(10, 40), verify=False)
                r.raise_for_status()
                data = r.json() or []
                r.close()
                raw_rows = [x for x in data if isinstance(x, dict) and (all_mode or str(x.get("category_id", "")) in target_cids)]
            else:
                for cid in target_cids:
                    if self._cancel_event.is_set():
                        return
                    r = requests.get("{}&action={}&category_id={}".format(player_api, action, cid), headers=hdr, timeout=(10, 25), verify=False)
                    r.raise_for_status()
                    part = r.json() or []
                    r.close()
                    if isinstance(part, list):
                        raw_rows.extend(part)

            self._set_status("Checking {} items against Ratings & Genres DB...".format(len(raw_rows)))
            rm = RatingsManager.get_instance()
            r_src = str(get_setting("rating_source", RATING_SOURCE_TMDB) or RATING_SOURCE_TMDB)
            uids = [uid_prefix + str(x.get(id_field, "")) for x in raw_rows if x.get(id_field)]
            rec_map = rm.get_records_for_uids(uids)

            matched_pool = []
            for ch in raw_rows:
                sid = str(ch.get(id_field, "")).strip()
                title = strip_rating_prefix(str(ch.get("name", "")).strip())
                if not sid or not title:
                    continue
                uid = uid_prefix + sid
                rec = rec_map.get(uid)
                gkeys = set()
                if rec and rec.get("genre_ids"):
                    r_ids = set(int(x) for x in rec["genre_ids"] if str(x).isdigit())
                    for g in STANDARD_GENRES:
                        if r_ids & (g["movie_ids"] | g["tv_ids"]):
                            gkeys.add(g["key"])
                fb_genre = str(ch.get("genre", "") or "").lower()
                if fb_genre:
                    for g in STANDARD_GENRES:
                        if any(kw in fb_genre for kw in g["keywords"]):
                            gkeys.add(g["key"])

                score = rm.get_normalized_10(rec, r_src) if rec else None
                if score is None and rec:
                    for sk in (RATING_SOURCE_IMDB, RATING_SOURCE_TMDB, RATING_SOURCE_FA, RATING_SOURCE_RT_CRITIC):
                        sv = rm.get_normalized_10(rec, sk)
                        if sv is not None:
                            score = sv
                            break
                if score is None and ch.get("rating"):
                    try:
                        val = float(ch.get("rating"))
                        if val > 0:
                            score = round(val, 1)
                    except Exception:
                        pass

                props = {
                    "types": ["movie" if is_vod else "series"],
                    "genres": list(gkeys),
                    "score": score,
                    "origin": "ratings_db",
                }
                matched, is_full, matched_keys, score_lbl = self.engine.match_criteria(props, self.criteria)
                if not matched:
                    continue

                ext = str(ch.get("container_extension") or "mp4")
                url = "{}/movie/{}/{}/{}.{}".format(host, user, pwd, sid, ext) if is_vod else ""
                yr = str((rec.get("year") if rec else "") or ch.get("year") or "").strip()
                if not yr:
                    m = re.findall(r"\b(19\d{2}|20\d{2})\b", title)
                    if m:
                        yr = m[-1]
                desc = ""
                if rec:
                    desc, _ = rm.get_description(rec, str(get_setting("desc_source", "tmdb") or "tmdb"), fallback=True)
                if not desc:
                    desc = str(ch.get("plot", "") or "").strip()

                matched_pool.append({
                    "id": sid,
                    "uid": uid,
                    "title": title,
                    "ch_name": cat_names.get(str(ch.get("category_id", "")), "VOD" if is_vod else "Series"),
                    "year": yr,
                    "ext": ext,
                    "url": url,
                    "desc": desc,
                    "rating": score,
                    "summary": rm.format_compact_summary(rec) if rec else "",
                    "is_full": is_full,
                    "matched_keys": matched_keys,
                    "score_lbl": score_lbl,
                    "picon": "",
                    "slot": "vod" if is_vod else "series",
                    "props": props,
                })

            matched_pool.sort(key=lambda x: (0 if x["is_full"] else 1, -(x["rating"] or 0.0), x["title"].lower()))
            with self._lock:
                self._pool_vod = matched_pool
                self._state["done"] = True
                self._state["status"] = "Found {} matching {} (from {} scanned)".format(
                    len(matched_pool), "movies" if is_vod else "series", len(raw_rows)
                )
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["done"] = True

    def _poll(self):
        with self._lock:
            done = self._state["done"]
            status = self._state["status"]
            error = self._state["error"]

        self["status_bar"].setText(status)
        if not done:
            return
        try:
            self._poll_timer.stop()
        except Exception:
            pass
        if error:
            self["window_badge"].setText("ERROR")
            self.session.open(MessageBox, "Smart Finder error:\n{}".format(error), MessageBox.TYPE_ERROR, timeout=6)
            return

        if self.mode == "live":
            if self._pool_now:
                self._time_window = "now"
            elif self._pool_next:
                self._time_window = "next"
            else:
                self._time_window = "week"
        self.renderResults()

    def _get_pixmap(self, path):
        if not path or not os.path.isfile(path):
            return self._default_px
        if path in self._px_cache:
            return self._px_cache[path]
        px = LoadPixmap(path)
        if px is not None:
            self._px_cache[path] = px
            return px
        return self._default_px

    def renderResults(self):
        rows = []
        now = time.time()

        if self.mode == "live":
            pool = self._pool_now if self._time_window == "now" else (self._pool_next if self._time_window == "next" else self._pool_week)
            lbl_map = {"now": "NOW", "next": "NEXT", "week": "WEEK (7d)"}
            w_lbl = lbl_map.get(self._time_window, "NOW")
            self["window_badge"].setText("VIEW: {} ({} matches)".format(w_lbl, len(pool)))
            self["key_yellow"].setText("Window: {}".format(w_lbl))

            for it in pool[:350]:
                px = self._get_pixmap(it.get("picon", ""))
                rat_s = "  ★ {:.1f}".format(it["rating"]) if it.get("rating") else ""
                row1 = "[{}]  {}{}".format(it["ch_name"][:26], it["title"][:58], rat_s)
                dur_m = max(1, int(round(it["dur_sec"] / 60.0)))
                tags_txt = "{}m  |  {}  {}".format(dur_m, it["score_lbl"], _fmt_tag_list(it["matched_keys"]))

                if it["slot"] == "live":
                    rem_m = max(0, int((it["end_ts"] - now) // 60))
                    t1 = datetime.fromtimestamp(it["start_ts"]).strftime("%H:%M")
                    t2 = datetime.fromtimestamp(it["end_ts"]).strftime("%H:%M")
                    pct = int(max(0, min(100, ((now - it["start_ts"]) * 100.0) / max(1.0, it["dur_sec"]))))
                    time_live = "LIVE {}-{} ({}m left)".format(t1, t2, rem_m)
                    time_future = ""
                else:
                    pct = 0
                    dt_s = datetime.fromtimestamp(it["start_ts"]).strftime("%a %d/%m %H:%M")
                    tag = "NEXT" if it["slot"] == "next" else "FUT"
                    time_live = ""
                    time_future = "{} {} ({}m)".format(tag, dt_s, dur_m)

                if it["is_full"]:
                    rows.append((px, row1, "", time_live, time_future, pct, tags_txt, "", it))
                else:
                    rows.append((px, "", row1, time_live, time_future, pct, "", tags_txt, it))
        else:
            pool = list(self._pool_vod)
            if self._vod_sort == "rating":
                pool.sort(key=lambda x: (-(x["rating"] or 0.0), x["title"].lower()))
            elif self._vod_sort == "title":
                pool.sort(key=lambda x: x["title"].lower())
            elif self._vod_sort == "year":
                pool.sort(key=lambda x: (-(int(x["year"]) if str(x["year"]).isdigit() else 0), -(x["rating"] or 0.0)))
            else:
                pool.sort(key=lambda x: (0 if x["is_full"] else 1, -(x["rating"] or 0.0), x["title"].lower()))

            self["window_badge"].setText("{} MATCHES".format(len(pool)))
            self["key_yellow"].setText("Sort: {}".format(self._vod_sort.title()))

            for it in pool[:400]:
                rat_s = "  ★ {:.1f}".format(it["rating"]) if it.get("rating") else ""
                yr_s = " ({})".format(it["year"]) if it.get("year") else ""
                row1 = "[{}]  {}{}{}".format(it["ch_name"][:24], it["title"][:56], yr_s, rat_s)
                time_future = it["year"] or ""
                tags_txt = "{}  {}".format(it["score_lbl"], _fmt_tag_list(it["matched_keys"]))
                if it.get("summary"):
                    tags_txt = "{}  |  {}".format(tags_txt, it["summary"])
                if it["is_full"]:
                    rows.append((self._default_px, row1, "", "", time_future, 0, tags_txt, "", it))
                else:
                    rows.append((self._default_px, "", row1, "", time_future, 0, "", tags_txt, it))

        self["results_list"].setList(rows)
        if rows:
            self["results_list"].setIndex(0)

    def setTimeWindow(self, win):
        if self.mode != "live":
            return
        self._time_window = win
        self.renderResults()

    def cycleYellow(self):
        if self.mode == "live":
            order = ["now", "next", "week"]
            self._time_window = order[(order.index(self._time_window) + 1) % len(order)]
        else:
            order = ["best", "rating", "title", "year"]
            self._vod_sort = order[(order.index(self._vod_sort) + 1) % len(order)]
        self.renderResults()

    def _current_item(self):
        sel = self["results_list"].getCurrent()
        return sel[8] if (sel and len(sel) > 8) else None

    def openDetailsCurrent(self):
        it = self._current_item()
        if not it:
            return
        if self.mode == "live":
            now_ctx = {
                "channel_name": it["ch_name"],
                "epg_title": it["title"],
                "epg_desc": it["desc"],
                "start_ts": it["start_ts"],
                "end_ts": it["end_ts"],
                "picon_url": it.get("picon", ""),
                "service_refs": [it["sref"]],
            }
            open_live_extra_info(
                self.session,
                now_ctx,
                playlist=self.playlist if self.playlist else None,
                stream_url="",
                category_name=it.get("bouquet", "Live TV"),
                is_iptv=False,
                dvb_sref=eServiceReference(it["sref"]),
            )
        else:
            msg = (
                "{title} ({year})\nFolder: {folder}\n"
                "Matched: {tags}\nRatings: {summary}\n\n{desc}"
            ).format(
                title=it["title"],
                year=it.get("year") or "--",
                folder=it.get("ch_name", ""),
                tags=_fmt_tag_list(it.get("matched_keys")),
                summary=it.get("summary") or ("{:.1f}".format(it["rating"]) if it.get("rating") else "--"),
                desc=(it.get("desc") or "No synopsis available.")[:420],
            )
            self.session.open(MessageBox, msg, MessageBox.TYPE_INFO, timeout=20)

    def queueCurrent(self):
        it = self._current_item()
        if not it or self.mode != "vod" or not it.get("url"):
            return
        from ..core.queue_ui_helpers import process_enqueued_items
        entry = {
            "dtype": "vod",
            "title": it["title"],
            "url": it["url"],
            "channel": "VOD",
            "category_name": it.get("ch_name", ""),
            "year": it.get("year", ""),
            "container_ext": it.get("ext", "mp4"),
            "description": it.get("desc", ""),
        }
        process_enqueued_items(self.session, [entry], self.playlist)

    def activateCurrent(self):
        it = self._current_item()
        if not it:
            return
        if self.mode == "live":
            sref_str = it["sref"]
            pvr_mgr = LivePVRSessionManager.get_instance()
            if pvr_mgr.is_recording():
                self.session.open(
                    MessageBox,
                    "1-Connection PVR recording is active. Stop the recording first before zapping.",
                    MessageBox.TYPE_WARNING,
                    timeout=5,
                )
                return
            try:
                self.session.nav.playService(eServiceReference(sref_str))
            except Exception as e:
                print("[XStreamityPVR][SmartFinder] playService error:", e)
            self.close()
        elif self.mode == "vod":
            from .. import vodplayer
            stype = str(((self.playlist.get("player_info") or {}).get("vodtype")) or "4097")
            url = it["url"]
            sid = it["id"]
            glob.currentchannellist = [(it["title"], None, 0, url, sid, "", "", "", it.get("ext", "mp4"), False, "", "", "")]
            glob.currentchannellistindex = 0
            check_live_play_allowed(
                self.session,
                self.playlist,
                lambda u=url, st=stype, s=sid: self.session.open(vodplayer.XStreamity_VodPlayer, u, st, s),
            )
        else:
            self._openSeriesSeasonPicker(it)

    def _openSeriesSeasonPicker(self, series_item):
        pi = self.playlist.get("playlist_info") or {}
        player_api = str(pi.get("player_api", "")).strip()
        host = str(pi.get("host", "")).strip().rstrip("/")
        user = str(pi.get("username", "")).strip()
        pwd = str(pi.get("password", "")).strip()
        sid = series_item["id"]
        try:
            r = requests.get("{}&action=get_series_info&series_id={}".format(player_api, sid), headers=hdr, timeout=(8, 20), verify=False)
            data = r.json() or {}
            r.close()
        except Exception as e:
            self.session.open(MessageBox, "Error loading series seasons:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=5)
            return

        episodes_dict = data.get("episodes") or {}
        if not episodes_dict:
            self.session.open(MessageBox, "No seasons/episodes found for this series.", MessageBox.TYPE_INFO, timeout=4)
            return

        season_keys = sorted(episodes_dict.keys(), key=lambda x: int(x) if str(x).isdigit() else 999)
        choices = [("Season {} ({} eps)".format(sk, len(episodes_dict[sk])), sk) for sk in season_keys]

        def _on_season(ans):
            if not ans:
                return
            sk = ans[1]
            eps = episodes_dict.get(sk) or []
            ep_choices = []
            for ep in eps:
                eid = str(ep.get("id", ""))
                etitle = str(ep.get("title", "Episode"))
                ext = str(ep.get("container_extension") or "mp4")
                url = "{}/series/{}/{}/{}.{}".format(host, user, pwd, eid, ext)
                ep_choices.append((etitle, (url, eid)))

            def _on_ep(eans):
                if not eans:
                    return
                url, eid = eans[1]
                from .. import vodplayer
                stype = str(((self.playlist.get("player_info") or {}).get("vodtype")) or "4097")
                glob.currentchannellist = [(eans[0], None, 0, url, eid, "", "", "", "mp4", False, "", "", "")]
                glob.currentchannellistindex = 0
                check_live_play_allowed(
                    self.session,
                    self.playlist,
                    lambda u=url, st=stype, e=eid: self.session.open(vodplayer.XStreamity_VodPlayer, u, st, e),
                )

            self.session.openWithCallback(_on_ep, ChoiceBox, title="{} - Season {}".format(series_item["title"], sk), list=ep_choices)

        self.session.openWithCallback(_on_season, ChoiceBox, title="Select Season: {}".format(series_item["title"]), list=choices)

    def closeScreen(self):
        self._cleanup()
        self.close()