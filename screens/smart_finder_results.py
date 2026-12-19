# -*- coding: utf-8 -*-
from concurrent.futures import ThreadPoolExecutor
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
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Sources.List import List
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Tools.LoadPixmap import LoadPixmap
from enigma import eEPGCache, eServiceReference, eTimer

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

import urllib3.util.connection as urllib3_cn
try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

from .. import xstreamity_globals as glob
from ..core.live_pvr_helpers import (
    build_xtream_short_epg_fetcher,
    check_live_play_allowed,
    handle_live_record_menu,
    open_live_extra_info,
)
from ..core.live_pvr_session import LivePVRSessionManager
from ..core.media_cache import MediaCacheManager
from ..core.pvr_config import (
    CACHE_STORAGE_HDD,
    get_cache_root_dir,
    get_effective_epg_language_code,
    get_picon_cache_dir,
    get_playlist_key,
    get_setting,
)
from ..core.ratings_manager import (
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    RatingsManager,
    STANDARD_GENRES,
    _decode_tmdb_key,
    clean_iptv_title,
    normalize_compare,
    strip_rating_prefix,
)
from ..core.smart_finder_engine import SmartFinderEngine
from ..core.tv_guide_providers import GLOBAL_HOST_BREAKER, TVGuideRepository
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

_RATING_SHORT_NAMES = {
    RATING_SOURCE_IMDB: "IMDb",
    RATING_SOURCE_TMDB: "TMDB",
    RATING_SOURCE_FA: "FA",
    RATING_SOURCE_RT_CRITIC: "RT-C",
}

_POSTER_WORKERS = 6

_SKIN_LIVE = """
    <screen name="XStreamityPVR_SmartFinderResults" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#2ea043" zPosition="1" />

        <widget name="title" position="96,60" size="1120,48" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="window_badge" position="1230,60" size="594,48" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="status_bar" position="96,112" size="1728,36" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="96,154" size="1728,2" backgroundColor="#0030363d" zPosition="2" />

        <widget source="results_list" render="Listbox" position="96,166" size="1728,688" foregroundColor="#00e6edf3" backgroundColor="#00161b22" foregroundColorSelected="#00ffffff" backgroundColorSelected="#001f4d7a" scrollbarMode="showOnDemand" enableWrapAround="1" transparent="0" zPosition="2">
            <convert type="TemplatedMultiContent">{"template": [
                MultiContentEntryPixmapAlphaBlend(pos=(14, 10), size=(132, 80), png=0, flags=BT_SCALE|BT_KEEP_ASPECT_RATIO),
                MultiContentEntryText(pos=(162, 10), size=(1090, 38), font=0, color=0x00f0f6fc, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=1),
                MultiContentEntryText(pos=(162, 10), size=(1090, 38), font=0, color=0x009fb3c8, color_sel=0x00e6edf3, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=2),
                MultiContentEntryText(pos=(1260, 10), size=(448, 38), font=1, color=0x003fb950, color_sel=0x007ee787, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=3),
                MultiContentEntryText(pos=(1260, 10), size=(448, 38), font=1, color=0x0058a6ff, color_sel=0x00a5d6ff, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=4),
                MultiContentEntryProgress(pos=(162, 56), size=(130, 14), percent=-5, borderWidth=1, foreColor=0x002ea043, foreColorSelected=0x003fb950, backColor=0x0021262d, backColorSelected=0x00161b22),
                MultiContentEntryText(pos=(306, 48), size=(1402, 34), font=1, color=0x0079c0ff, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=6),
                MultiContentEntryText(pos=(306, 48), size=(1402, 34), font=1, color=0x00d29922, color_sel=0x00ffd33d, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=7),
                ],
                "fonts": [gFont("Regular", 23), gFont("Regular", 19)],
                "itemHeight": 100,
                "scrollbarMode": "showOnDemand"
                }</convert>
        </widget>

        <eLabel position="96,866" size="1728,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="hint_line" position="96,878" size="1728,32" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />

        <widget name="key_red" position="96,928" size="280,52" font="Regular;26" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="396,928" size="460,52" font="Regular;26" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="876,928" size="470,52" font="Regular;26" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1366,928" size="458,52" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
"""

_SKIN_VOD_SERIES = """
    <screen name="XStreamityPVR_SmartFinderResults" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#2ea043" zPosition="1" />

        <widget name="title" position="96,60" size="1120,48" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="window_badge" position="1230,60" size="594,48" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="status_bar" position="96,112" size="1728,36" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="96,154" size="1728,2" backgroundColor="#0030363d" zPosition="2" />

        <widget source="results_list" render="Listbox" position="96,166" size="1728,688" foregroundColor="#00e6edf3" backgroundColor="#00161b22" foregroundColorSelected="#00ffffff" backgroundColorSelected="#001f4d7a" scrollbarMode="showOnDemand" enableWrapAround="1" transparent="0" zPosition="2">
            <convert type="TemplatedMultiContent">{"template": [
                MultiContentEntryPixmapAlphaBlend(pos=(14, 4), size=(66, 92), png=0, flags=BT_SCALE|BT_KEEP_ASPECT_RATIO),
                MultiContentEntryText(pos=(96, 10), size=(1430, 38), font=0, color=0x00f0f6fc, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=1),
                MultiContentEntryText(pos=(96, 10), size=(1430, 38), font=0, color=0x009fb3c8, color_sel=0x00e6edf3, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=2),
                MultiContentEntryText(pos=(1540, 10), size=(168, 38), font=1, color=0x0058a6ff, color_sel=0x00a5d6ff, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=4),
                MultiContentEntryText(pos=(96, 52), size=(1612, 34), font=1, color=0x0079c0ff, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=6),
                MultiContentEntryText(pos=(96, 52), size=(1612, 34), font=1, color=0x00d29922, color_sel=0x00ffd33d, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=7),
                ],
                "fonts": [gFont("Regular", 24), gFont("Regular", 19)],
                "itemHeight": 100,
                "scrollbarMode": "showOnDemand"
                }</convert>
        </widget>

        <eLabel position="96,866" size="1728,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="hint_line" position="96,878" size="1728,32" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />

        <widget name="key_red" position="96,928" size="280,52" font="Regular;26" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="396,928" size="460,52" font="Regular;26" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="876,928" size="470,52" font="Regular;26" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1366,928" size="458,52" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
"""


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


def _find_picon_path(ch_name, sref, stream_id, by_b1b2, by_name):
    usb_cache = get_picon_cache_dir()
    if usb_cache and stream_id:
        cp = os.path.join(usb_cache, "sid_{}.png".format(stream_id))
        if os.path.isfile(cp):
            return cp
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


def _find_epg_json_path(pl_name):
    if not pl_name:
        return None
    candidates = [
        os.path.join(str(cfg.epglocation.value).rstrip("/"), "iptv-epg", str(pl_name), "epg.json"),
        os.path.join(get_cache_root_dir(), "iptv-epg", str(pl_name), "epg.json"),
        os.path.join("/media/usb/xstreamitypvr/iptv-epg", str(pl_name), "epg.json"),
        os.path.join("/media/usb/xstreamity/iptv-epg", str(pl_name), "epg.json"),
    ]
    for p in candidates:
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    return None


class SmartFinderResultsScreen(Screen):
    """
    Step 3: Compact 2-Row Results List with unified USB MediaCache posters & larger landscape Live picons,
    6-worker parallel thumbnail downloader (visible-first + HostBreaker + TMDB fallback),
    LiveExtraInfoScreen reuse for VOD & Series full details, transparent fallback rating labels,
    hierarchical scope support (category / series / season), cursor-preserving refresh, and short-TTL cache.
    """

    def __init__(self, session, mode, scopes, criteria_states, playlist=None, use_ai=True, origin="xstreamity"):
        Screen.__init__(self, session)
        self.session = session
        self.mode = mode      # "live" | "vod" | "series"
        self.origin = origin  # "openvix" | "xstreamity"
        self.skin = _SKIN_LIVE if self.mode == "live" else _SKIN_VOD_SERIES

        self.scopes = list(scopes or [])
        self.criteria = dict(criteria_states or {})
        self.playlist = playlist or {}
        self.use_ai = bool(use_ai)

        self.engine = SmartFinderEngine.get_instance()
        self.mc = MediaCacheManager.get_instance()
        self._tmdb_key = _decode_tmdb_key()
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._state = {"done": False, "status": "Initializing smart scan...", "error": None}
        self._pool_now = []
        self._pool_next = []
        self._pool_week = []
        self._pool_vod = []
        self._time_window = "now"
        self._sort_mode = "best"
        self._sort_tag_key = None
        self._px_cache = {}
        self._default_px = LoadPixmap(os.path.join(common_path, "blank.png")) if os.path.isfile(os.path.join(common_path, "blank.png")) else None

        self._cover_worker_running = False
        self._covers_pending_count = 0
        self._covers_fetched_ok = 0
        self._covers_failed = 0
        self._covers_need_render = False
        self._base_status_text = ""

        orig_lbl = "OpenViX" if self.origin == "openvix" else "XStreamityPVR"
        self["title"] = Label("Smart Finder Results ({} - {})".format(self.mode.upper(), orig_lbl))
        self["window_badge"] = Label("Scanning...")
        self["status_bar"] = Label("Active Filters: {}".format(_fmt_tag_list(list(self.criteria.keys()))))
        self["results_list"] = List([], enableWrapAround=True)

        if self.mode == "live":
            self["hint_line"] = Label(
                "OK: Zap/Play  |  INFO/6: Extra Info  |  [1]NOW [2]NEXT [3]WEEK  |  [4/MENU] Sort  |  [0] Refresh  |  REC/5: Rec/Timer"
            )
            self["key_yellow"] = Label("Window: NOW")
        else:
            self["hint_line"] = Label(
                "OK: Play/Seasons  |  INFO/6: Extra Info  |  [4/MENU] Sort  |  [0] Refresh  |  REC/5: Queue Download"
            )
            self["key_yellow"] = Label("Sort: Best Match")

        self["key_red"] = Label("Close")
        self["key_green"] = Label("Full Extra Info")
        self["key_blue"] = Label("Edit Filters")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions", "MenuActions"],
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
                "0": self.forceRefreshSearch,
                "4": self.openSortMenu,
                "menu": self.openSortMenu,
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
        self._ui_update_timer = eTimer()
        self._ui_update_timer.callback.append(self._onCoversUpdated)

        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        self._cancel_event.set()
        try:
            self._poll_timer.stop()
            self._ui_update_timer.stop()
        except Exception:
            pass
        try:
            self.mc.flush(force=True)
        except Exception:
            pass

    def _move(self, direction):
        try:
            inst = self["results_list"].master.master.instance
            inst.moveSelection(getattr(inst, direction))
        except Exception:
            pass

    def _cache_key(self):
        return (
            self.origin,
            self.mode,
            get_playlist_key(self.playlist),
            tuple(sorted(str(sc.get("key", "")) for sc in self.scopes)),
            tuple(sorted(self.criteria.items())),
            bool(self.use_ai),
        )

    def _onReady(self):
        self.setTitle("Smart Finder Results")
        self._launchSearch(force=False)

    def forceRefreshSearch(self):
        self.engine.clear_search_cache()
        self._launchSearch(force=True)

    def _launchSearch(self, force=False):
        if not force:
            cached, age_s = self.engine.get_cached_search(self._cache_key(), mode=self.mode)
            if cached is not None:
                now = time.time()
                self._pool_now = [x for x in cached.get("pool_now", []) if x["end_ts"] > now]
                self._pool_next = [x for x in cached.get("pool_next", []) if x["end_ts"] > now]
                self._pool_week = [x for x in cached.get("pool_week", []) if x["end_ts"] > now]
                self._pool_vod = list(cached.get("pool_vod", []))
                if self.mode == "live":
                    self._time_window = "now" if self._pool_now else ("next" if self._pool_next else "week")
                if self.mode in ("vod", "series"):
                    self._hydrate_local_thumbs(self._pool_vod)
                    usb_hits = sum(1 for x in self._pool_vod if x.get("picon") and os.path.isfile(x["picon"]))
                    self._base_status_text = "Found {} matching {} ({} posters from USB) [Cached {}s ago]".format(
                        len(self._pool_vod), "movies" if self.mode == "vod" else "series", usb_hits, age_s
                    )
                    self["status_bar"].setText(self._base_status_text)
                    self.renderResults(preserve_index=False)
                    self._queue_cover_downloads(self._sort_pool(self._pool_vod))
                else:
                    self._base_status_text = "{}  [Cached {}s ago - press 0 to refresh]".format(cached.get("status", ""), age_s)
                    self["status_bar"].setText(self._base_status_text)
                    self.renderResults(preserve_index=False)
                return

        self._cancel_event.set()
        self._cancel_event = threading.Event()
        with self._lock:
            self._state = {"done": False, "status": "Scanning...", "error": None}
        self["window_badge"].setText("Scanning...")

        if self.mode == "live" and self.origin == "openvix":
            snapshot = self._collect_openvix_epg_main_thread()
            threading.Thread(target=self._worker_live, args=(snapshot,), daemon=True).start()
        elif self.mode == "live":
            e_map = self._preload_xstreamity_epgcache_main_thread()
            threading.Thread(target=self._worker_xstreamity_live, args=(e_map,), daemon=True).start()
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
                    poster = rec.get("poster_url") or rec.get("poster") or rec.get("cover") or ""
                    entry = {
                        "types": [mtype],
                        "genres": gkeys,
                        "score": score,
                        "poster": poster,
                        "tmdb_id": str(rec.get("tmdb_id") or ""),
                        "imdb_id": str(rec.get("imdb_id") or ""),
                        "origin": "ratings_db",
                    }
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
                    poster = sh.get("cover_url") or sh.get("rpdb_poster") or ""
                    entry = {
                        "types": t_set,
                        "genres": gkeys,
                        "score": score,
                        "poster": poster,
                        "tmdb_id": str(sh.get("tmdb_id") or ""),
                        "imdb_id": str(sh.get("imdb_id") or ""),
                        "origin": "live_db",
                    }
                    for t in (sh.get("display_title"), sh.get("original_title")):
                        nt = normalize_compare(clean_iptv_title(t or ""))
                        if nt:
                            title_map[nt] = entry
        except Exception:
            pass
        return title_map

    def _collect_openvix_epg_main_thread(self):
        self._set_status("Reading OpenViX bouquets & eEPGCache...")
        all_mode = any(sc.get("data") == "__all__" or sc.get("type") == "all" for sc in self.scopes)
        skip_adult = bool(get_setting("gapfill_skip_adult", True))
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
                        snapshot.append({"sref": sref, "stream_id": "", "stream_url": "", "stream_icon": "", "ch_name": ch_name, "bouquet": b_label, "events": evs})
            except Exception:
                continue
        return snapshot

    def _preload_xstreamity_epgcache_main_thread(self):
        epg_map = {}
        try:
            pi = self.playlist.get("playlist_info") or {}
            full_url = str(pi.get("full_url", "") or "")
            pl_name = str(pi.get("name", "") or "")
            if not full_url:
                return epg_map
            unique_ref = sum(ord(c) for c in full_url)
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in pl_name)
            map_file = os.path.join(get_cache_root_dir(), "live_map_{}.json".format(safe_name))
            if not os.path.isfile(map_file):
                return epg_map
            epgcache = eEPGCache.getInstance()
            if epgcache is None:
                return epg_map
            with open(map_file, "r", encoding="utf-8") as f:
                mdata = json.load(f) or {}
            now = time.time()
            horizon = now + 7 * 86400
            for st in (mdata.get("streams") or []):
                sid_s = str(st.get("id", ""))
                if not sid_s.isdigit():
                    continue
                sid = int(sid_s)
                b1 = sid // 65535
                b2 = sid - b1 * 65535
                sref = "1:0:1:{:x}:{:x}:{:x}:0:0:0:0:http%3a//example.m3u8".format(b1, b2, unique_ref)
                rows = epgcache.lookupEvent(["IBDTEX", (sref, -1, -1, -1)]) or []
                evs = []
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
                if evs:
                    evs.sort(key=lambda x: x["s"])
                    epg_map[sid_s] = evs
        except Exception:
            pass
        return epg_map

    def _worker_xstreamity_live(self, epgcache_map):
        try:
            pi = self.playlist.get("playlist_info") or {}
            pl_info = self.playlist.get("player_info") or {}
            player_api = str(pi.get("player_api", "")).strip()
            host = str(pi.get("host", "")).strip().rstrip("/")
            user = str(pi.get("username", "")).strip()
            pwd = str(pi.get("password", "")).strip()
            output = "m3u8" if str(pi.get("output", "ts")).strip() == "m3u8" else "ts"
            pl_name = str(pi.get("name", "playlist")).strip()
            full_url = str(pi.get("full_url", "") or "")
            unique_ref = sum(ord(c) for c in full_url) if full_url else 0

            if not player_api:
                raise ValueError("Missing active XStreamityPVR playlist.")

            cat_names = {}
            for c in ((self.playlist.get("data") or {}).get("live_categories") or []):
                cat_names[str(c.get("category_id", ""))] = str(c.get("category_name", "")).strip()

            hidden_cats = set(str(x) for x in (pl_info.get("livehidden") or []))
            hidden_chs = set(str(x) for x in (pl_info.get("channelshidden") or []))
            skip_adult = bool(get_setting("gapfill_skip_adult", True))
            all_mode = any(sc.get("data") == "0" or sc.get("type") == "all" for sc in self.scopes)
            target_cids = {str(sc["data"]) for sc in self.scopes if sc.get("data")}

            self._set_status("Loading XStreamityPVR live channels...")
            raw_streams = []
            if all_mode or len(target_cids) > 4:
                r = requests.get("{}&action=get_live_streams".format(player_api), headers=hdr, timeout=(10, 30), verify=False)
                r.raise_for_status()
                raw_streams = r.json() or []
                r.close()
            else:
                for cid in target_cids:
                    if self._cancel_event.is_set():
                        return
                    r = requests.get("{}&action=get_live_streams&category_id={}".format(player_api, cid), headers=hdr, timeout=(10, 20), verify=False)
                    r.raise_for_status()
                    part = r.json() or []
                    r.close()
                    if isinstance(part, list):
                        raw_streams.extend(part)

            epg_json = {}
            epg_path = _find_epg_json_path(pl_name)
            offset_sec = int(pl_info.get("epgoffset", 0) or 0) * 3600
            if epg_path:
                try:
                    self._set_status("Reading playlist epg.json...")
                    with open(epg_path, "rb") as f:
                        epg_json = json.load(f) or {}
                except Exception:
                    epg_json = {}

            now = time.time()
            horizon = now + 7 * 86400
            snapshot = []
            for st in raw_streams:
                if not isinstance(st, dict):
                    continue
                sid_s = str(st.get("stream_id", "")).strip()
                cid_s = str(st.get("category_id", "")).strip()
                cname = str(st.get("name", "")).strip()
                if not sid_s or not cname or cname == "None" or not sid_s.isdigit():
                    continue
                if cid_s in hidden_cats or sid_s in hidden_chs:
                    continue
                if not all_mode and cid_s not in target_cids:
                    continue
                b_label = cat_names.get(cid_s, "Live TV")
                if skip_adult and re.search(r"(?:adult|18\+|\+18|xxx)", b_label + " " + cname, re.I):
                    continue

                sid = int(sid_s)
                b1 = sid // 65535
                b2 = sid - b1 * 65535
                sref = "1:0:1:{:x}:{:x}:{:x}:0:0:0:0:http%3a//example.m3u8".format(b1, b2, unique_ref)
                stream_url = "{}/live/{}/{}/{}.{}".format(host, user, pwd, sid_s, output)
                epg_id = str(st.get("epg_channel_id", "") or "").strip().lower()

                evs = []
                if epg_id and epg_id in epg_json:
                    for row in (epg_json[epg_id] or []):
                        if not isinstance(row, list) or len(row) < 3:
                            continue
                        b = float(row[0]) + offset_sec
                        e = float(row[1]) + offset_sec
                        if e <= now or b > horizon or e <= b:
                            continue
                        t = str(row[2] or "").strip()
                        d = str(row[3] or "").strip() if len(row) > 3 else ""
                        if t:
                            evs.append({"s": b, "e": e, "dur": e - b, "t": html.unescape(t), "d": html.unescape(d)})
                if not evs and sid_s in epgcache_map:
                    evs = list(epgcache_map[sid_s])

                evs.sort(key=lambda x: x["s"])
                snapshot.append({
                    "sref": sref,
                    "stream_id": sid_s,
                    "stream_url": stream_url,
                    "stream_icon": str(st.get("stream_icon", "") or ""),
                    "ch_name": cname,
                    "bouquet": b_label,
                    "events": evs,
                })

            self._worker_live(snapshot)
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["done"] = True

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
                picon = _find_picon_path(ch["ch_name"], ch["sref"], ch.get("stream_id", ""), by_b1b2, by_name)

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
                        "stream_id": ch.get("stream_id", ""),
                        "stream_url": ch.get("stream_url", ""),
                        "stream_icon": ch.get("stream_icon", ""),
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
                ai_cached = self.engine.get_cached_ai_for_title(ev["title"]) if self.use_ai else None

                if cached:
                    merged_types = cached["types"] if cached["types"] else list(set(det["types"]))
                    merged_genres = list(set(det["genres"]) | set(cached["genres"]))
                    classified[ev["id"]] = {
                        "types": merged_types,
                        "genres": merged_genres,
                        "score": cached["score"],
                        "origin": cached["origin"],
                    }
                elif ai_cached:
                    classified[ev["id"]] = {
                        "types": list(set(ai_cached.get("types") or det["types"])),
                        "genres": list(set(ai_cached.get("genres") or []) | set(det["genres"])),
                        "score": ai_cached.get("score"),
                        "origin": "groq_cache",
                    }
                else:
                    classified[ev["id"]] = det
                    if self.use_ai and ev["slot"] in ("live", "next") and nt and nt not in seen_ai_titles:
                        if not det["genres"] or any(k.startswith("rating_") for k in self.criteria):
                            seen_ai_titles.add(nt)
                            ambiguous_for_ai.append(ev)

            if self.use_ai and ambiguous_for_ai and not self._cancel_event.is_set():
                self._set_status("AI Batch: classifying {} new shows...".format(min(25, len(ambiguous_for_ai))))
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

            status_txt = "Matches: {} NOW | {} NEXT | {} WEEK (7d)".format(len(pool_now), len(pool_next), len(pool_week))
            self.engine.set_cached_search(self._cache_key(), {
                "pool_now": pool_now,
                "pool_next": pool_next,
                "pool_week": pool_week,
                "pool_vod": [],
                "status": status_txt,
            })

            with self._lock:
                self._pool_now = pool_now
                self._pool_next = pool_next
                self._pool_week = pool_week
                self._state["done"] = True
                self._state["status"] = status_txt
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
            mtype = "movie" if is_vod else "tv"
            action = "get_vod_streams" if is_vod else "get_series"
            id_field = "stream_id" if is_vod else "series_id"
            uid_prefix = "vod:" if is_vod else "series:"
            cat_names = {}
            for c in ((self.playlist.get("data") or {}).get("vod_categories" if is_vod else "series_categories") or []):
                cat_names[str(c.get("category_id", ""))] = str(c.get("category_name", "")).strip()

            # Parse hierarchical scopes: all / full category / specific series / specific seasons
            all_mode = False
            full_cids = set()
            fetch_cids = set()
            allowed_series_ids = set()
            series_seasons_map = {}  # series_id -> set(season_str)

            for sc in self.scopes:
                stype = sc.get("type", "category")
                cid = str(sc.get("data", ""))
                if stype == "all" or cid == "0":
                    all_mode = True
                elif stype == "series":
                    sid = str(sc.get("series_id", ""))
                    if sid:
                        allowed_series_ids.add(sid)
                    if cid:
                        fetch_cids.add(cid)
                elif stype == "season":
                    sid = str(sc.get("series_id", ""))
                    sn = str(sc.get("season", ""))
                    if sid:
                        allowed_series_ids.add(sid)
                        if sn:
                            series_seasons_map.setdefault(sid, set()).add(sn)
                    if cid:
                        fetch_cids.add(cid)
                else:
                    if cid:
                        full_cids.add(cid)
                        fetch_cids.add(cid)

            self._set_status("Loading {} catalog from server...".format("VOD" if is_vod else "Series"))
            raw_rows = []
            if all_mode or len(fetch_cids) > 4:
                r = requests.get("{}&action={}".format(player_api, action), headers=hdr, timeout=(10, 40), verify=False)
                r.raise_for_status()
                data = r.json() or []
                r.close()
                for x in data:
                    if not isinstance(x, dict):
                        continue
                    xcid = str(x.get("category_id", ""))
                    xsid = str(x.get(id_field, ""))
                    if all_mode or xcid in full_cids or xsid in allowed_series_ids:
                        raw_rows.append(x)
            else:
                for cid in fetch_cids:
                    if self._cancel_event.is_set():
                        return
                    r = requests.get("{}&action={}&category_id={}".format(player_api, action, cid), headers=hdr, timeout=(10, 25), verify=False)
                    r.raise_for_status()
                    part = r.json() or []
                    r.close()
                    if isinstance(part, list):
                        for x in part:
                            if not isinstance(x, dict):
                                continue
                            if not x.get("category_id"):
                                x["category_id"] = cid
                            xsid = str(x.get(id_field, ""))
                            if cid in full_cids or xsid in allowed_series_ids:
                                raw_rows.append(x)

            self._set_status("Checking {} items against Ratings & USB Poster DB...".format(len(raw_rows)))
            rm = RatingsManager.get_instance()
            r_src = str(get_setting("rating_source", RATING_SOURCE_TMDB) or RATING_SOURCE_TMDB)
            uids = [uid_prefix + str(x.get(id_field, "")) for x in raw_rows if x.get(id_field)]
            rec_map = rm.get_records_for_uids(uids)

            matched_pool = []
            seen_ids = set()
            for ch in raw_rows:
                sid = str(ch.get(id_field, "")).strip()
                title = strip_rating_prefix(str(ch.get("name", "")).strip())
                if not sid or not title or sid in seen_ids:
                    continue
                seen_ids.add(sid)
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
                rating_src = _RATING_SHORT_NAMES.get(r_src, r_src.upper()) if score is not None else ""
                rating_is_fallback = False
                if score is None and rec:
                    for sk in (RATING_SOURCE_IMDB, RATING_SOURCE_TMDB, RATING_SOURCE_FA, RATING_SOURCE_RT_CRITIC):
                        sv = rm.get_normalized_10(rec, sk)
                        if sv is not None:
                            score = sv
                            rating_src = _RATING_SHORT_NAMES.get(sk, sk.upper())
                            rating_is_fallback = True
                            break
                if score is None and ch.get("rating"):
                    try:
                        val = float(ch.get("rating"))
                        if val > 0:
                            score = round(val, 1)
                            rating_src = "IPTV"
                            rating_is_fallback = True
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

                tmdb_id = str((rec.get("tmdb_id") if rec else "") or ch.get("tmdb", "") or "").strip()
                imdb_id = str((rec.get("imdb_id") if rec else "") or "").strip()
                folder_name = cat_names.get(str(ch.get("category_id", "")), "VOD" if is_vod else "Series")

                cover_urls = []
                xt_cover = str(ch.get("stream_icon") if is_vod else (ch.get("cover") or ch.get("cover_big")) or "").strip()
                rec_poster = str((rec.get("poster_url") or rec.get("poster") or rec.get("cover") or "") if rec else "").strip()
                for u in (xt_cover, rec_poster):
                    if u and u.startswith(("http://", "https://")) and u not in cover_urls:
                        cover_urls.append(u)

                local_thumb = self.mc.get_thumb_path(
                    media_type=mtype,
                    aliases=[uid],
                    tmdb_id=tmdb_id,
                    imdb_id=imdb_id,
                    title=title,
                    year=yr,
                    section="smart_finder",
                    folder=folder_name,
                )

                sel_seasons = sorted(series_seasons_map[sid], key=lambda x: int(x) if x.isdigit() else 999) if sid in series_seasons_map else []
                matched_pool.append({
                    "id": sid,
                    "uid": uid,
                    "tmdb_id": tmdb_id,
                    "imdb_id": imdb_id,
                    "title": title,
                    "ch_name": folder_name,
                    "year": yr,
                    "ext": ext,
                    "url": url,
                    "desc": desc,
                    "cover_url": cover_urls[0] if cover_urls else "",
                    "cover_urls": cover_urls,
                    "rating": score,
                    "rating_src": rating_src,
                    "rating_is_fallback": rating_is_fallback,
                    "summary": rm.format_compact_summary(rec) if rec else "",
                    "is_full": is_full,
                    "matched_keys": matched_keys,
                    "score_lbl": score_lbl,
                    "picon": local_thumb,
                    "selected_seasons": sel_seasons,
                    "slot": "vod" if is_vod else "series",
                    "props": props,
                })

            local_hits = sum(1 for x in matched_pool if x.get("picon"))
            status_txt = "Found {} matching {} ({} posters from USB cache)".format(
                len(matched_pool), "movies" if is_vod else "series", local_hits
            )
            self.engine.set_cached_search(self._cache_key(), {
                "pool_now": [],
                "pool_next": [],
                "pool_week": [],
                "pool_vod": matched_pool,
                "status": status_txt,
            })

            with self._lock:
                self._pool_vod = matched_pool
                self._state["done"] = True
                self._state["status"] = status_txt
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["done"] = True

    def _hydrate_local_thumbs(self, items):
        mtype = "movie" if self.mode == "vod" else "tv"
        for it in items:
            if it.get("picon") and it["picon"].lower().endswith(".png") and os.path.isfile(it["picon"]):
                continue
            local = self.mc.get_thumb_path(
                media_type=mtype,
                aliases=[it.get("uid", "")],
                tmdb_id=it.get("tmdb_id", ""),
                imdb_id=it.get("imdb_id", ""),
                title=it.get("title", ""),
                year=it.get("year", ""),
                section="smart_finder",
                folder=it.get("ch_name", ""),
            )
            if local:
                it["picon"] = local

    def _resolve_tmdb_poster_fallback(self, item, mtype):
        """Fetch TMDB poster_path directly if IPTV cover and cached poster_url are empty/dead."""
        if GLOBAL_HOST_BREAKER.is_blocked("api.themoviedb.org"):
            return ""
        ep = "tv" if mtype == "tv" else "movie"
        tid = str(item.get("tmdb_id") or "").strip()
        iid = str(item.get("imdb_id") or "").strip()
        title = clean_iptv_title(item.get("title", ""))
        yr = str(item.get("year") or "").strip()[:4]
        try:
            if tid and tid.isdigit() and tid != "0":
                r = requests.get(
                    "https://api.themoviedb.org/3/{}/{}?api_key={}".format(ep, tid, self._tmdb_key),
                    timeout=(2.5, 4.5), verify=False,
                )
                if r.status_code == 200:
                    pp = (r.json() or {}).get("poster_path") or ""
                    r.close()
                    if pp:
                        return "https://image.tmdb.org/t/p/w400{}".format(pp)
                else:
                    r.close()
            if iid and iid.startswith("tt"):
                r = requests.get(
                    "https://api.themoviedb.org/3/find/{}?api_key={}&external_source=imdb_id".format(quote(iid), self._tmdb_key),
                    timeout=(2.5, 4.5), verify=False,
                )
                if r.status_code == 200:
                    rows = (r.json() or {}).get("tv_results" if ep == "tv" else "movie_results") or []
                    r.close()
                    if rows and rows[0].get("poster_path"):
                        return "https://image.tmdb.org/t/p/w400{}".format(rows[0]["poster_path"])
                else:
                    r.close()
            if title:
                yr_q = ("&{}={}".format("first_air_date_year" if ep == "tv" else "primary_release_year", quote(yr))) if yr.isdigit() else ""
                r = requests.get(
                    "https://api.themoviedb.org/3/search/{}?api_key={}&query={}{}".format(ep, self._tmdb_key, quote(title), yr_q),
                    timeout=(2.5, 4.5), verify=False,
                )
                if r.status_code == 200:
                    rows = (r.json() or {}).get("results") or []
                    r.close()
                    if rows and rows[0].get("poster_path"):
                        return "https://image.tmdb.org/t/p/w400{}".format(rows[0]["poster_path"])
                else:
                    r.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed("api.themoviedb.org", immediate=True)
        except Exception:
            pass
        return ""

    def _poll(self):
        with self._lock:
            done = self._state["done"]
            status = self._state["status"]
            error = self._state["error"]

        self._base_status_text = status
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
            self._time_window = "now" if self._pool_now else ("next" if self._pool_next else "week")
        self.renderResults(preserve_index=False)
        if self.mode in ("vod", "series") and self._pool_vod:
            self._queue_cover_downloads(self._sort_pool(self._pool_vod))

    def _queue_cover_downloads(self, ordered_items):
        missing = [
            it for it in ordered_items
            if not (it.get("picon") and it["picon"].lower().endswith(".png") and os.path.isfile(it["picon"]))
        ]
        if not missing:
            return
        batch = missing[:400]
        with self._lock:
            if self._cover_worker_running:
                return
            self._cover_worker_running = True
            self._covers_pending_count = len(batch)
            self._covers_fetched_ok = 0
            self._covers_failed = 0

        if not self._ui_update_timer.isActive():
            self._ui_update_timer.start(700, False)

        mtype = "movie" if self.mode == "vod" else "tv"

        def _fetch_one(item):
            if self._cancel_event.is_set():
                return
            urls = list(item.get("cover_urls") or ([item["cover_url"]] if item.get("cover_url") else []))
            mp, tp, _src = "", "", ""
            if urls:
                mp, tp, _src = self.mc.download_and_store(
                    urls,
                    kind="poster",
                    media_type=mtype,
                    aliases=[item.get("uid", "")],
                    tmdb_id=item.get("tmdb_id", ""),
                    imdb_id=item.get("imdb_id", ""),
                    title=item.get("title", ""),
                    year=item.get("year", ""),
                    section="smart_finder",
                    folder=item.get("ch_name", ""),
                    cancel_event=self._cancel_event,
                    use_proxy=True,
                )
            # If Xtream URL was missing or dead, resolve real poster directly from TMDB
            if not (tp or mp) and not self._cancel_event.is_set():
                tmdb_p = self._resolve_tmdb_poster_fallback(item, mtype)
                if tmdb_p:
                    item["cover_url"] = tmdb_p
                    item.setdefault("cover_urls", []).append(tmdb_p)
                    mp, tp, _src = self.mc.download_and_store(
                        [tmdb_p],
                        kind="poster",
                        media_type=mtype,
                        aliases=[item.get("uid", "")],
                        tmdb_id=item.get("tmdb_id", ""),
                        imdb_id=item.get("imdb_id", ""),
                        title=item.get("title", ""),
                        year=item.get("year", ""),
                        section="smart_finder",
                        folder=item.get("ch_name", ""),
                        cancel_event=self._cancel_event,
                        use_proxy=True,
                    )
            chosen = tp if (tp and tp.lower().endswith(".png")) else ""
            if chosen and os.path.isfile(chosen):
                item["picon"] = chosen
                self._covers_need_render = True
                with self._lock:
                    self._covers_fetched_ok += 1
            else:
                with self._lock:
                    self._covers_failed += 1
            with self._lock:
                self._covers_pending_count = max(0, self._covers_pending_count - 1)

        def _supervisor():
            try:
                with ThreadPoolExecutor(max_workers=_POSTER_WORKERS) as pool:
                    futures = [pool.submit(_fetch_one, it) for it in batch]
                    for fut in futures:
                        if self._cancel_event.is_set():
                            break
                        try:
                            fut.result()
                        except Exception:
                            pass
            finally:
                try:
                    self.mc.flush(force=True)
                except Exception:
                    pass
                with self._lock:
                    self._cover_worker_running = False
                    self._covers_pending_count = 0

        threading.Thread(target=_supervisor, daemon=True).start()

    def _onCoversUpdated(self):
        if self._cancel_event.is_set():
            try:
                self._ui_update_timer.stop()
            except Exception:
                pass
            return

        if self._covers_need_render:
            self._covers_need_render = False
            self.renderResults(preserve_index=True)

        with self._lock:
            busy = self._cover_worker_running
            rem = self._covers_pending_count
            ok_cnt = self._covers_fetched_ok
            fail_cnt = self._covers_failed

        low_note = "  [USB LOW SPACE < {} MB: paused]".format(int(self.mc.get_min_free_mb())) if self.mc.is_low_space() else ""
        if busy and rem > 0:
            self["status_bar"].setText(
                "{}  |  Posters: +{} saved, {} miss, {} left ({}x){}".format(
                    self._base_status_text, ok_cnt, fail_cnt, rem, _POSTER_WORKERS, low_note
                )
            )
        elif not busy and not self._covers_need_render:
            usb_now = sum(1 for x in self._pool_vod if x.get("picon") and os.path.isfile(x["picon"]))
            self["status_bar"].setText(
                "Found {} matching {} ({} posters ready | +{} new | {} miss){}".format(
                    len(self._pool_vod),
                    "movies" if self.mode == "vod" else "series",
                    usb_now,
                    ok_cnt,
                    fail_cnt,
                    low_note,
                )
            )
            try:
                self._ui_update_timer.stop()
            except Exception:
                pass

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

    def _sort_pool(self, pool):
        items = list(pool)
        sm = self._sort_mode
        if sm == "rating_desc":
            items.sort(key=lambda x: (0 if x.get("rating") is not None else 1, -(x.get("rating") or 0.0), x["title"].lower()))
        elif sm == "rating_asc":
            items.sort(key=lambda x: (0 if x.get("rating") is not None else 1, (x.get("rating") or 99.0), x["title"].lower()))
        elif sm == "title_az":
            items.sort(key=lambda x: x["title"].lower())
        elif sm == "channel_az":
            items.sort(key=lambda x: (x["ch_name"].lower(), x["title"].lower()))
        elif sm == "time_year":
            if self.mode == "live":
                items.sort(key=lambda x: (x.get("start_ts", 0), x["title"].lower()))
            else:
                items.sort(key=lambda x: (-(int(x["year"]) if str(x.get("year", "")).isdigit() else 0), -(x.get("rating") or 0.0)))
        elif sm == "tag_az" and self._sort_tag_key:
            tk = self._sort_tag_key
            items.sort(key=lambda x: (0 if tk in (x.get("matched_keys") or []) else 1, x["title"].lower()))
        else:
            if self.mode == "live":
                items.sort(key=lambda x: (0 if x["is_full"] else 1, -(x.get("rating") or 0.0), x.get("end_ts", 0)))
            else:
                items.sort(key=lambda x: (0 if x["is_full"] else 1, -(x.get("rating") or 0.0), x["title"].lower()))
        return items

    def _active_live_pool(self):
        base_pool = self._pool_now if self._time_window == "now" else (self._pool_next if self._time_window == "next" else self._pool_week)
        return self._sort_pool(base_pool)

    def renderResults(self, preserve_index=False):
        prev_idx = self["results_list"].getIndex() or 0
        rows = []
        now = time.time()
        sort_names = {
            "best": "Best+Rating",
            "rating_desc": "Rating Hi-Lo",
            "rating_asc": "Rating Lo-Hi",
            "title_az": "Title A-Z",
            "channel_az": "Channel A-Z",
            "time_year": "Time" if self.mode == "live" else "Year Newest",
            "tag_az": "Tag:{} A-Z".format(_TAG_SHORT_MAP.get(self._sort_tag_key, "")),
        }
        s_lbl = sort_names.get(self._sort_mode, "Best+Rating")

        if self.mode == "live":
            pool = self._active_live_pool()
            lbl_map = {"now": "NOW", "next": "NEXT", "week": "WEEK (7d)"}
            w_lbl = lbl_map.get(self._time_window, "NOW")
            self["window_badge"].setText("{} ({})  |  Sort: {}".format(w_lbl, len(pool), s_lbl))
            self["key_yellow"].setText("Window: {}".format(w_lbl))

            for it in pool[:350]:
                px = self._get_pixmap(it.get("picon", ""))
                rat_s = "  ★ {:.1f}".format(it["rating"]) if it.get("rating") else ""
                row1 = "[{}]  {}{}".format(it["ch_name"][:26], it["title"][:56], rat_s)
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
            pool = self._sort_pool(self._pool_vod)
            self["window_badge"].setText("{} MATCHES  |  {}".format(len(pool), s_lbl))
            self["key_yellow"].setText("Sort: {}".format(s_lbl))

            for it in pool[:400]:
                px = self._get_pixmap(it.get("picon", ""))
                if it.get("rating"):
                    fb_note = " ({})".format(it["rating_src"]) if (it.get("rating_is_fallback") and it.get("rating_src")) else ""
                    rat_s = "  ★ {:.1f}{}".format(it["rating"], fb_note)
                else:
                    rat_s = ""
                yr_val = str(it.get("year") or "").strip()
                yr_s = " ({})".format(yr_val) if (yr_val and yr_val not in it["title"]) else ""
                ss_tag = " [S{}]".format(",".join(it["selected_seasons"])) if it.get("selected_seasons") else ""
                row1 = "[{}]  {}{}{}{}".format(it["ch_name"][:24], it["title"][:56], yr_s, ss_tag, rat_s)
                time_future = yr_val
                tags_txt = "{}  {}".format(it["score_lbl"], _fmt_tag_list(it["matched_keys"]))
                if it.get("summary"):
                    tags_txt = "{}  |  {}".format(tags_txt, it["summary"])
                if it["is_full"]:
                    rows.append((px, row1, "", "", time_future, 0, tags_txt, "", it))
                else:
                    rows.append((px, "", row1, "", time_future, 0, "", tags_txt, it))

        self["results_list"].setList(rows)
        if rows:
            target_idx = prev_idx if (preserve_index and 0 <= prev_idx < len(rows)) else 0
            self["results_list"].setIndex(target_idx)

    def setTimeWindow(self, win):
        if self.mode != "live":
            return
        self._time_window = win
        self.renderResults(preserve_index=False)

    def cycleYellow(self):
        if self.mode == "live":
            order = ["now", "next", "week"]
            self._time_window = order[(order.index(self._time_window) + 1) % len(order)]
        else:
            order = ["best", "rating_desc", "rating_asc", "title_az", "channel_az", "time_year"]
            cur_i = order.index(self._sort_mode) if self._sort_mode in order else 0
            self._sort_mode = order[(cur_i + 1) % len(order)]
        self.renderResults(preserve_index=False)

    def openSortMenu(self):
        choices = [
            ("Best Match + Rating (High -> Low)", ("best", None)),
            ("Rating (High -> Low)", ("rating_desc", None)),
            ("Rating (Low -> High)", ("rating_asc", None)),
            ("Title (A -> Z)", ("title_az", None)),
            ("Channel / Folder (A -> Z)", ("channel_az", None)),
            ("Start Time (Soonest)" if self.mode == "live" else "Year (Newest first)", ("time_year", None)),
        ]
        for tk in sorted(self.criteria.keys()):
            choices.append(("Prioritize Tag [{}] (A -> Z)".format(_TAG_SHORT_MAP.get(tk, tk)), ("tag_az", tk)))

        def _on_sort(ans):
            if not ans:
                return
            self._sort_mode, self._sort_tag_key = ans[1]
            self.renderResults(preserve_index=False)

        self.session.openWithCallback(_on_sort, ChoiceBox, title="Sort Results", list=choices)

    def _current_item(self):
        sel = self["results_list"].getCurrent()
        return sel[8] if (sel and len(sel) > 8) else None

    def openDetailsCurrent(self):
        it = self._current_item()
        if not it:
            return
        if self.mode == "live":
            is_xst_iptv = (self.origin == "xstreamity" and bool(it.get("stream_url")))
            now_ctx = {
                "channel_name": it["ch_name"],
                "epg_title": it["title"],
                "epg_desc": it["desc"],
                "start_ts": it["start_ts"],
                "end_ts": it["end_ts"],
                "picon_url": it.get("stream_icon") or it.get("picon", ""),
                "service_refs": [it["sref"]],
            }
            if is_xst_iptv:
                now_ctx["xtream_short_epg_fn"] = build_xtream_short_epg_fetcher(self.playlist, it.get("stream_id", ""))
            open_live_extra_info(
                self.session,
                now_ctx,
                playlist=self.playlist if is_xst_iptv else None,
                stream_url=it.get("stream_url", "") if is_xst_iptv else "",
                category_name=it.get("bouquet", "Live TV"),
                is_iptv=is_xst_iptv,
                dvb_sref=None if is_xst_iptv else eServiceReference(it["sref"]),
            )
            return

        # Reuse the full TV-magazine LiveExtraInfoScreen for VOD & Series
        from .live_extra_info import LiveExtraInfoScreen
        is_vod = (self.mode == "vod")
        cat_name = str(it.get("ch_name") or ("VOD" if is_vod else "Series")).strip()
        yr = str(it.get("year") or "").strip()
        title_q = str(it.get("title") or "").strip()
        epg_t = "{} ({})".format(title_q, yr) if (yr and yr not in title_q) else title_q
        now_ctx = {
            "channel_name": "{}  •  {}".format("VOD Movie" if is_vod else "TV Series", cat_name),
            "epg_title": epg_t,
            "epg_desc": str(it.get("desc") or "").strip(),
            "start_ts": 0,
            "end_ts": 0,
            "picon_url": str(it.get("cover_url") or ""),
            "media_kind_hint": "movie" if is_vod else "series",
            "tmdb_id_hint": str(it.get("tmdb_id") or ""),
            "imdb_id_hint": str(it.get("imdb_id") or ""),
            "year_hint": yr,
            "disable_tv_guide": True,
            "disable_gap_fill": True,
            "hide_next_epg": True,
            "custom_slot_badge": "VOD MOVIE" if is_vod else "TV SERIES",
            "custom_key_green": "Queue Download" if is_vod else "Seasons / Queue",
        }
        self.session.open(
            LiveExtraInfoScreen,
            now_ctx,
            next_context=None,
            on_record_callback=lambda _info, _is_next: self.queueCurrent(),
        )

    def queueCurrent(self):
        it = self._current_item()
        if not it:
            return
        if self.mode == "live" and self.origin == "xstreamity" and it.get("stream_url"):
            if it["slot"] == "live":
                handle_live_record_menu(
                    self.session,
                    self.playlist,
                    it["stream_url"],
                    it["ch_name"],
                    epg_title=it["title"],
                    epg_desc=it["desc"],
                    category_name=it.get("bouquet", ""),
                )
            else:
                from .timer_editor import TimerEditorScreen
                self.session.open(
                    TimerEditorScreen,
                    {
                        "playlist": self.playlist,
                        "channel_name": it["ch_name"],
                        "category_name": it.get("bouquet", ""),
                        "stream_url": it["stream_url"],
                        "epg_channel_id": "",
                        "title": it["title"],
                        "description": it["desc"],
                        "start_ts": it["start_ts"],
                        "end_ts": it["end_ts"],
                    },
                )
            return
        if self.mode == "series":
            self._openSeriesSeasonPicker(it, queue_mode=True)
            return
        if self.mode != "vod" or not it.get("url"):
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

        if self.mode == "live" and self.origin == "openvix":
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
            self._cleanup()
            self.close({"exit_all": True, "zapped": True, "sref": sref_str})
            return

        if self.playlist:
            glob.active_playlist = self.playlist

        if self.mode == "live":
            stream_url = it.get("stream_url", "")
            if not stream_url:
                return
            from .. import liveplayer
            stype = str(((self.playlist.get("player_info") or {}).get("livetype")) or "4097")
            if stream_url.lower().endswith(".m3u8") and stype == "1":
                stype = "4097"

            pool = [r for r in self._active_live_pool()[:350] if r.get("stream_url")]
            ch_rows = []
            epg_rows = []
            sel_idx = 0
            for idx, r in enumerate(pool):
                t1 = datetime.fromtimestamp(r["start_ts"]).strftime("%H:%M")
                t2 = datetime.fromtimestamp(r["end_ts"]).strftime("%H:%M")
                ch_rows.append((r["ch_name"], None, idx, r["stream_url"], r.get("stream_id", ""), r.get("stream_icon", ""), False, r["sref"]))
                epg_rows.append((r["ch_name"], idx, t1, r["title"], r.get("desc", ""), t2, "", "", False, int(r["start_ts"]), int(r["end_ts"])))
                if r.get("id") == it.get("id"):
                    sel_idx = idx

            if not ch_rows:
                t1 = datetime.fromtimestamp(it["start_ts"]).strftime("%H:%M")
                t2 = datetime.fromtimestamp(it["end_ts"]).strftime("%H:%M")
                ch_rows = [(it["ch_name"], None, 0, stream_url, it.get("stream_id", ""), it.get("stream_icon", ""), False, it["sref"])]
                epg_rows = [(it["ch_name"], 0, t1, it["title"], it.get("desc", ""), t2, "", "", False, int(it["start_ts"]), int(it["end_ts"]))]
                sel_idx = 0

            glob.pvr_category_name = it.get("bouquet", "")
            glob.currentchannellist = ch_rows
            glob.currentepglist = epg_rows
            glob.currentchannellistindex = sel_idx
            check_live_play_allowed(
                self.session,
                self.playlist,
                lambda u=stream_url, st=stype: self.session.open(liveplayer.XStreamity_StreamPlayer, u, st),
            )
            return

        if self.mode == "vod":
            from .. import vodplayer
            stype = str(((self.playlist.get("player_info") or {}).get("vodtype")) or "4097")
            pool = self._sort_pool(self._pool_vod)[:400]
            ch_rows = []
            sel_idx = 0
            for idx, r in enumerate(pool):
                ch_rows.append((r["title"], None, idx, r["url"], r["id"], r.get("cover_url", ""), "", "", r.get("ext", "mp4"), False, r.get("tmdb_id", ""), "", ""))
                if r.get("id") == it.get("id"):
                    sel_idx = idx
            if not ch_rows:
                ch_rows = [(it["title"], None, 0, it["url"], it["id"], it.get("cover_url", ""), "", "", it.get("ext", "mp4"), False, it.get("tmdb_id", ""), "", "")]
                sel_idx = 0

            url = it["url"]
            sid = it["id"]
            glob.currentchannellist = ch_rows
            glob.currentchannellistindex = sel_idx
            check_live_play_allowed(
                self.session,
                self.playlist,
                lambda u=url, st=stype, s=sid: self.session.open(vodplayer.XStreamity_VodPlayer, u, st, s),
            )
            return

        self._openSeriesSeasonPicker(it, queue_mode=False)

    def _openSeriesSeasonPicker(self, series_item, queue_mode=False):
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
        restrict_seasons = series_item.get("selected_seasons") or []
        if restrict_seasons:
            filtered = [sk for sk in season_keys if str(sk) in restrict_seasons]
            if filtered:
                season_keys = filtered

        def _handle_season_key(sk):
            eps = episodes_dict.get(sk) or []
            if queue_mode:
                from ..core.queue_ui_helpers import (
                    extract_resolution_and_estimate,
                    extract_year,
                    open_batch_select,
                    parse_duration_minutes,
                )
                q_entries = []
                for ep in eps:
                    if not isinstance(ep, dict):
                        continue
                    eid = str(ep.get("id", ""))
                    if not eid:
                        continue
                    etitle = str(ep.get("title", "Episode")).strip()
                    ext = str(ep.get("container_extension") or "mp4")
                    url = "{}/series/{}/{}/{}.{}".format(host, user, pwd, eid, ext)
                    ep_info = ep.get("info", {}) if isinstance(ep.get("info"), dict) else {}
                    dur = parse_duration_minutes(ep_info.get("duration", ""), ep_info.get("duration_secs", 0))
                    res, est_bytes = extract_resolution_and_estimate(ep_info, dur)
                    rel = str(ep_info.get("releaseDate") or ep_info.get("release_date") or ep_info.get("air_date") or "")
                    q_entries.append({
                        "dtype": "series",
                        "title": etitle,
                        "category_name": str(series_item.get("ch_name", "")).strip(),
                        "series_name": str(series_item.get("title", "")).strip(),
                        "season": str(sk),
                        "year": extract_year(rel, series_item.get("year") or etitle),
                        "resolution": res,
                        "estimated_bytes": est_bytes,
                        "container_ext": ext,
                        "url": url,
                        "channel": str(series_item.get("title", "Series")).strip(),
                        "description": str(ep_info.get("plot", "") or "").strip(),
                        "date_str": "",
                        "duration": dur,
                    })
                open_batch_select(
                    self.session,
                    q_entries,
                    self.playlist,
                    header_title="Queue: {} - Season {}".format(series_item["title"], sk),
                )
                return

            ep_choices = []
            ep_rows = []
            for idx, ep in enumerate(eps):
                eid = str(ep.get("id", ""))
                etitle = str(ep.get("title", "Episode"))
                ext = str(ep.get("container_extension") or "mp4")
                url = "{}/series/{}/{}/{}.{}".format(host, user, pwd, eid, ext)
                ep_rows.append((etitle, None, idx, url, eid, series_item.get("cover_url", ""), "", "", ext, False, "", "", ""))
                ep_choices.append((etitle, (url, eid, idx)))

            def _on_ep(eans):
                if not eans:
                    return
                url, eid, ep_idx = eans[1]
                from .. import vodplayer
                stype = str(((self.playlist.get("player_info") or {}).get("vodtype")) or "4097")
                if self.playlist:
                    glob.active_playlist = self.playlist
                glob.currentchannellist = ep_rows
                glob.currentchannellistindex = ep_idx
                check_live_play_allowed(
                    self.session,
                    self.playlist,
                    lambda u=url, st=stype, e=eid: self.session.open(vodplayer.XStreamity_VodPlayer, u, st, e),
                )

            self.session.openWithCallback(_on_ep, ChoiceBox, title="{} - Season {}".format(series_item["title"], sk), list=ep_choices)

        if len(season_keys) == 1:
            _handle_season_key(season_keys[0])
            return

        choices = [("Season {} ({} eps)".format(sk, len(episodes_dict[sk])), sk) for sk in season_keys]
        title_prefix = "Queue Season: {}" if queue_mode else "Select Season: {}"
        self.session.openWithCallback(
            lambda ans: _handle_season_key(ans[1]) if ans else None,
            ChoiceBox,
            title=title_prefix.format(series_item["title"]),
            list=choices,
        )

    def closeScreen(self):
        self._cleanup()
        self.close(None)