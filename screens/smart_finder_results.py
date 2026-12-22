# -*- coding: utf-8 -*-
from concurrent.futures import ThreadPoolExecutor
import html
import json
import os
import re
import socket
import tempfile
import threading
import time
from datetime import datetime
from urllib.parse import quote

from PIL import Image, ImageDraw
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
from ..core.smart_finder_engine import (
    SmartFinderEngine,
    duration_bucket,
    is_duration_compatible,
    normalize_channel_base,
)
from ..core.tv_guide_providers import GLOBAL_HOST_BREAKER, TVGuideRepository
from ..plugin import cfg, common_path, dir_tmp, hdr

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

# Module-level RAM caches
_RAM_CACHE_LOCK = threading.Lock()
_PICON_LOOKUP_CACHE = {"ts": 0.0, "mode": "", "by_b1b2": {}, "by_name": {}, "usb_files": set(), "usb_dir": ""}
_EPG_JSON_CACHE = {}  # pl_name -> {"mtime": float, "data": dict}
_REL_DB_CACHE = {
    "ratings_len": -1,
    "live_shows_len": -1,
    "live_aliases_len": -1,
    "channel_show_index": {},
    "work_index": {},
}
_PROG_PX_CACHE = {}  # quantized pct (0, 5, ..., 100) -> LoadPixmap

_SKIN_LIVE = """
    <screen name="XStreamityPVR_SmartFinderResults" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#2ea043" zPosition="1" />

        <widget name="title" position="96,60" size="1010,48" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="window_badge" position="1120,60" size="704,48" font="Regular;23" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="status_bar" position="96,112" size="1380,36" font="Regular;21" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="clock_label" position="1490,112" size="334,36" font="Regular;21" foregroundColor="#79c0ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
        <eLabel position="96,154" size="1728,2" backgroundColor="#0030363d" zPosition="2" />

        <widget source="results_list" render="Listbox" position="96,166" size="1728,688" foregroundColor="#00e6edf3" backgroundColor="#00161b22" foregroundColorSelected="#00ffffff" backgroundColorSelected="#001f4d7a" scrollbarMode="showOnDemand" enableWrapAround="1" transparent="0" zPosition="2">
            <convert type="TemplatedMultiContent">{"template": [
                MultiContentEntryPixmapAlphaBlend(pos=(14, 10), size=(132, 80), png=0, flags=BT_SCALE|BT_KEEP_ASPECT_RATIO),
                MultiContentEntryText(pos=(162, 10), size=(1046, 38), font=0, color=0x00f0f6fc, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=1),
                MultiContentEntryText(pos=(162, 10), size=(1046, 38), font=0, color=0x009fb3c8, color_sel=0x00e6edf3, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=2),
                MultiContentEntryText(pos=(1220, 10), size=(468, 38), font=1, color=0x003fb950, color_sel=0x007ee787, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=3),
                MultiContentEntryText(pos=(1220, 10), size=(468, 38), font=1, color=0x0058a6ff, color_sel=0x00a5d6ff, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=4),
                MultiContentEntryPixmapAlphaBlend(pos=(162, 56), size=(130, 14), png=5),
                MultiContentEntryText(pos=(306, 48), size=(1382, 34), font=1, color=0x0079c0ff, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=6),
                MultiContentEntryText(pos=(306, 48), size=(1382, 34), font=1, color=0x00d29922, color_sel=0x00ffd33d, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=7),
                MultiContentEntryText(pos=(162, 48), size=(1526, 34), font=1, color=0x0079c0ff, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=8),
                MultiContentEntryText(pos=(162, 48), size=(1526, 34), font=1, color=0x00d29922, color_sel=0x00ffd33d, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=9),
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

        <widget name="title" position="96,60" size="1010,48" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="window_badge" position="1120,60" size="704,48" font="Regular;23" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="status_bar" position="96,112" size="1380,36" font="Regular;21" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="clock_label" position="1490,112" size="334,36" font="Regular;21" foregroundColor="#79c0ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
        <eLabel position="96,154" size="1728,2" backgroundColor="#0030363d" zPosition="2" />

        <widget source="results_list" render="Listbox" position="96,166" size="1728,688" foregroundColor="#00e6edf3" backgroundColor="#00161b22" foregroundColorSelected="#00ffffff" backgroundColorSelected="#001f4d7a" scrollbarMode="showOnDemand" enableWrapAround="1" transparent="0" zPosition="2">
            <convert type="TemplatedMultiContent">{"template": [
                MultiContentEntryPixmapAlphaBlend(pos=(14, 4), size=(66, 92), png=0, flags=BT_SCALE|BT_KEEP_ASPECT_RATIO),
                MultiContentEntryText(pos=(96, 10), size=(1410, 38), font=0, color=0x00f0f6fc, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=1),
                MultiContentEntryText(pos=(96, 10), size=(1410, 38), font=0, color=0x009fb3c8, color_sel=0x00e6edf3, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=2),
                MultiContentEntryText(pos=(1520, 10), size=(168, 38), font=1, color=0x0058a6ff, color_sel=0x00a5d6ff, flags=RT_HALIGN_RIGHT|RT_VALIGN_CENTER, text=4),
                MultiContentEntryText(pos=(96, 52), size=(1592, 34), font=1, color=0x0079c0ff, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=8),
                MultiContentEntryText(pos=(96, 52), size=(1592, 34), font=1, color=0x00d29922, color_sel=0x00ffd33d, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=9),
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


def _format_rel_delta(seconds):
    """Format a positive duration concisely (e.g. '18m', '1h 05m', '2d 6h')."""
    sec = int(max(0, round(float(seconds or 0))))
    if sec < 60:
        return "<1m"
    mins = sec // 60
    if mins < 60:
        return "{}m".format(mins)
    hrs, rem_m = divmod(mins, 60)
    if hrs < 24:
        return "{}h {:02d}m".format(hrs, rem_m) if rem_m else "{}h".format(hrs)
    days, rem_h = divmod(hrs, 24)
    return "{}d {}h".format(days, rem_h) if rem_h else "{}d".format(days)


def _format_live_time_label(start_ts, end_ts, dur_sec, slot, now_ts):
    """Build compact right-aligned start time + live countdown label for EPG rows."""
    dur_m = max(1, int(round(dur_sec / 60.0)))
    dt = datetime.fromtimestamp(start_ts)
    now_dt = datetime.fromtimestamp(now_ts)
    day_diff = (dt.date() - now_dt.date()).days

    if end_ts <= now_ts:
        return "ENDED ({})".format(dt.strftime("%H:%M"))

    if start_ts <= now_ts < end_ts:
        rem_txt = _format_rel_delta(end_ts - now_ts)
        t1 = dt.strftime("%H:%M")
        t2 = datetime.fromtimestamp(end_ts).strftime("%H:%M")
        return "LIVE {}-{} · {} left".format(t1, t2, rem_txt)

    in_txt = _format_rel_delta(start_ts - now_ts)
    hm = dt.strftime("%H:%M")
    if slot == "next":
        if day_diff == 0:
            when_s = "NEXT {}".format(hm)
        elif day_diff == 1:
            when_s = "NEXT Tom {}".format(hm)
        else:
            when_s = "NEXT {} {}".format(dt.strftime("%d/%m"), hm)
    else:
        if day_diff == 0:
            when_s = "Today {}".format(hm)
        elif day_diff == 1:
            when_s = "Tom {} {}".format(dt.strftime("%d/%m"), hm)
        else:
            when_s = dt.strftime("%a %d/%m %H:%M")
    return "{} · in {} ({}m)".format(when_s, in_txt, dur_m)


def _get_progress_bar_px(pct):
    """Return a cached 130x14 green PNG progress bar pixmap (quantized in 5% steps). GUI thread only."""
    q = max(0, min(100, int(round(float(pct or 0) / 5.0) * 5)))
    px = _PROG_PX_CACHE.get(q)
    if px is not None:
        return px
    tmp_path = None
    try:
        im = Image.new("RGBA", (130, 14), (33, 38, 45, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle([0, 0, 129, 13], outline=(72, 82, 96, 255), width=1)
        fill_w = int(round((126 * q) / 100.0))
        if fill_w > 0:
            draw.rectangle([2, 2, 1 + fill_w, 11], fill=(46, 160, 67, 255))
        base = dir_tmp if os.path.isdir(dir_tmp) else "/tmp"
        fd, tmp_path = tempfile.mkstemp(prefix="xspvr_pb_", suffix=".png", dir=base)
        os.close(fd)
        im.save(tmp_path, "PNG", compress_level=1)
        im.close()
        px = LoadPixmap(tmp_path)
        if px is not None:
            _PROG_PX_CACHE[q] = px
        return px
    except Exception:
        return None
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _fast_unescape(text):
    s = str(text or "")
    return html.unescape(s) if "&" in s else s


def _fmt_tag_list(keys):
    return " ".join("[{}]".format(_TAG_SHORT_MAP.get(k, k)) for k in (keys or [])[:6])


def _get_picon_lookup_cached(force=False):
    cur_mode = str(get_setting("cache_storage_mode", "usb") or "usb").lower()
    now_m = time.monotonic()
    with _RAM_CACHE_LOCK:
        if (
            not force
            and _PICON_LOOKUP_CACHE["mode"] == cur_mode
            and _PICON_LOOKUP_CACHE["ts"] > 0
            and (now_m - _PICON_LOOKUP_CACHE["ts"]) < 600.0
        ):
            return (
                _PICON_LOOKUP_CACHE["by_b1b2"],
                _PICON_LOOKUP_CACHE["by_name"],
                _PICON_LOOKUP_CACHE["usb_files"],
                _PICON_LOOKUP_CACHE["usb_dir"],
            )

    by_b1b2 = {}
    by_name = {}
    usb_dir = get_picon_cache_dir()
    usb_files = set()
    if usb_dir and os.path.isdir(usb_dir):
        try:
            for fn in os.listdir(usb_dir):
                if fn.lower().endswith(".png"):
                    usb_files.add(fn)
        except Exception:
            pass

    search_dirs = ["/media/usb/picon", "/usr/share/enigma2/picon", "/picon", usb_dir]
    if cur_mode == CACHE_STORAGE_HDD:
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

    with _RAM_CACHE_LOCK:
        _PICON_LOOKUP_CACHE.update({
            "ts": now_m,
            "mode": cur_mode,
            "by_b1b2": by_b1b2,
            "by_name": by_name,
            "usb_files": usb_files,
            "usb_dir": usb_dir,
        })
    return by_b1b2, by_name, usb_files, usb_dir


def _find_picon_path(ch_name, sref, stream_id, by_b1b2, by_name, usb_files, usb_dir):
    if usb_dir and stream_id:
        fn = "sid_{}.png".format(stream_id)
        if fn in usb_files:
            return os.path.join(usb_dir, fn)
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


def _load_epg_json_cached(pl_name):
    epg_path = _find_epg_json_path(pl_name)
    if not epg_path:
        return {}
    try:
        mtime = os.path.getmtime(epg_path)
    except OSError:
        return {}
    with _RAM_CACHE_LOCK:
        cached = _EPG_JSON_CACHE.get(pl_name)
        if cached and cached["mtime"] == mtime:
            return cached["data"]
    try:
        with open(epg_path, "rb") as f:
            data = json.load(f) or {}
        with _RAM_CACHE_LOCK:
            _EPG_JSON_CACHE[pl_name] = {"mtime": mtime, "data": data}
        return data
    except Exception:
        return {}


def _get_relational_db_cached(force=False):
    rm = RatingsManager.get_instance()
    with rm._db_lock:
        r_len = len(rm._records)

    le_shows = {}
    le_aliases = {}
    try:
        from ..core.live_epg_enricher import LiveEPGEnricher
        le = LiveEPGEnricher.get_instance()
        with le._lock:
            l_len = len(le._shows)
            a_len = len(le._epg_aliases)
            need_build = force or (
                _REL_DB_CACHE["ratings_len"] != r_len
                or _REL_DB_CACHE["live_shows_len"] != l_len
                or _REL_DB_CACHE["live_aliases_len"] != a_len
            )
            if not need_build:
                return _REL_DB_CACHE["channel_show_index"], _REL_DB_CACHE["work_index"]
            le_shows = dict(le._shows)
            le_aliases = dict(le._epg_aliases)
    except Exception:
        l_len = 0
        a_len = 0
        need_build = force or (_REL_DB_CACHE["ratings_len"] != r_len)
        if not need_build:
            return _REL_DB_CACHE["channel_show_index"], _REL_DB_CACHE["work_index"]

    work_index = {}
    channel_show_index = {}
    show_key_to_entry = {}

    def _richness(entry):
        return (
            (3 if entry.get("origin") == "ratings_db" else 1)
            + (2 if entry.get("score") is not None else 0)
            + (1 if entry.get("genres") else 0)
        )

    def _put_work(nt, kind_group, entry):
        if not nt:
            return
        k = (nt, kind_group)
        prev = work_index.get(k)
        if prev is None or _richness(entry) >= _richness(prev):
            work_index[k] = entry

    with rm._db_lock:
        rm_items = list(rm._records.values())
    for rec in rm_items:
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
        is_movie = (rec.get("media_type") == "movie")
        kind_group = "movie" if is_movie else "tv"
        mtype = "movie" if is_movie else "series"
        entry = {
            "types": [mtype],
            "genres": gkeys,
            "score": score,
            "kind_group": kind_group,
            "origin": "ratings_db",
        }
        for t in (rec.get("title"), rec.get("orig_title")):
            nt = normalize_compare(t or "")
            if nt:
                _put_work(nt, kind_group, entry)

    for sk, sh in le_shows.items():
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
        if score is None and rmap.get(RATING_SOURCE_RT_CRITIC):
            try:
                score = round(float(str(rmap[RATING_SOURCE_RT_CRITIC]).rstrip('%')) / 10.0, 1)
            except Exception:
                pass
        kind = str(sh.get("kind", "show") or "show").lower()
        if kind == "movie":
            t_set = ["movie"]
            kind_group = "movie"
        elif kind in ("series", "episode"):
            t_set = ["series"]
            kind_group = "tv"
        else:
            t_set = [kind] if kind in ("show", "talk", "news", "sports", "documentary", "kids", "music") else ["show"]
            kind_group = "tv"
        g_low = str(sh.get("genres") or "").lower()
        gkeys = [g["key"] for g in STANDARD_GENRES if any(kw in g_low for kw in g["keywords"])]
        entry = {
            "types": t_set,
            "genres": gkeys,
            "score": score,
            "kind_group": kind_group,
            "origin": "live_db",
        }
        show_key_to_entry[sk] = entry
        for t in (sh.get("display_title"), sh.get("original_title")):
            nt = normalize_compare(clean_iptv_title(t or ""))
            if nt:
                _put_work(nt, kind_group, entry)

    for alias_key, al in le_aliases.items():
        if not isinstance(al, dict):
            continue
        sk = al.get("show_key", "")
        entry = show_key_to_entry.get(sk)
        if not entry:
            continue
        parts = str(alias_key).split("|", 2)
        if len(parts) == 3:
            _lang, raw_ch, raw_nt = parts
            ch_base = normalize_channel_base(raw_ch)
            if ch_base and raw_nt:
                channel_show_index[(ch_base, raw_nt)] = entry

    with _RAM_CACHE_LOCK:
        _REL_DB_CACHE.update({
            "ratings_len": r_len,
            "live_shows_len": l_len,
            "live_aliases_len": a_len,
            "channel_show_index": channel_show_index,
            "work_index": work_index,
        })
    return channel_show_index, work_index


def _lookup_relational_match(ch_show_idx, work_idx, ch_base, nt, det_types, dur_sec):
    if not nt:
        return None
    if ch_base:
        hit = ch_show_idx.get((ch_base, nt))
        if hit and is_duration_compatible(dur_sec, hit.get("kind_group", "tv")):
            return hit

    det_set = set(det_types or ())
    if "movie" in det_set or dur_sec >= 4200:
        hit_m = work_idx.get((nt, "movie"))
        if hit_m and is_duration_compatible(dur_sec, "movie"):
            return hit_m
    if (det_set & {"series", "show", "talk", "news", "kids"}) or (900 <= dur_sec < 4200):
        hit_t = work_idx.get((nt, "tv"))
        if hit_t and is_duration_compatible(dur_sec, "tv"):
            return hit_t

    for kg in ("movie", "tv"):
        hit = work_idx.get((nt, kg))
        if hit and is_duration_compatible(dur_sec, kg):
            return hit
    return None


class SmartFinderResultsScreen(Screen):
    """
    Step 3: High-Performance 2-Stage Progressive Smart Finder Results.
    - Discreet receiver date/time clock above the schedule column.
    - Countdown ('in 1h 05m' / '35m left') calculated dynamically against receiver clock.
    - Progress bar shown ONLY on LIVE (NOW) items; NEXT / WEEK rows have clean left-aligned tags.
    - Preserves channel name and bouquet selection when zapping / switching to OpenViX
      (prevents '1634.ts' filename fallback and '---' channel number).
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
        self._state = {
            "stage1_done": False,
            "stage2_done": False,
            "done": False,
            "status": "Initializing smart scan...",
            "error": None,
            "telemetry": "",
        }
        self._stage1_rendered = False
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
        self._last_clock_sec = -1
        self._last_clock_min = -1

        orig_lbl = "OpenViX" if self.origin == "openvix" else "XStreamityPVR"
        self["title"] = Label("Smart Finder Results ({} - {})".format(self.mode.upper(), orig_lbl))
        self["window_badge"] = Label("Scanning...")
        self["status_bar"] = Label("Active Filters: {}".format(_fmt_tag_list(list(self.criteria.keys()))))
        self["clock_label"] = Label("")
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
        self._clock_timer = eTimer()
        self._clock_timer.callback.append(self._clockTick)

        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        self._cancel_event.set()
        try:
            self._poll_timer.stop()
            self._ui_update_timer.stop()
            self._clock_timer.stop()
        except Exception:
            pass
        try:
            self.mc.flush(force=True)
        except Exception:
            pass

    def _clockTick(self):
        now_t = time.time()
        sec_i = int(now_t)
        min_i = sec_i // 60
        if sec_i != self._last_clock_sec:
            self._last_clock_sec = sec_i
            self["clock_label"].setText(datetime.fromtimestamp(now_t).strftime("%a %d/%m  %H:%M:%S"))

        if min_i != self._last_clock_min:
            prev_min = self._last_clock_min
            self._last_clock_min = min_i
            if prev_min >= 0 and self.mode == "live" and self._stage1_rendered:
                self.renderResults(preserve_index=True, use_update_list=True)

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
        self._clockTick()
        self._clock_timer.start(1000, False)
        self._launchSearch(force=False)

    def forceRefreshSearch(self):
        self.engine.clear_search_cache()
        with _RAM_CACHE_LOCK:
            _PICON_LOOKUP_CACHE["ts"] = 0.0
            _REL_DB_CACHE["ratings_len"] = -1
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
                    self._stage1_rendered = True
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
                    self._base_status_text = "{}  [RAM hit {}s ago | 0: Refresh]".format(cached.get("status", ""), age_s)
                    self["status_bar"].setText(self._base_status_text)
                    self.renderResults(preserve_index=False)
                return

        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._stage1_rendered = False
        t0 = time.monotonic()
        with self._lock:
            self._state = {
                "stage1_done": False,
                "stage2_done": False,
                "done": False,
                "status": "Scanning...",
                "error": None,
                "telemetry": "",
            }
        self["window_badge"].setText("Scanning...")

        if self.mode == "live" and self.origin == "openvix":
            snapshot = self._collect_openvix_epg_main_thread()
            t_gui = time.monotonic() - t0
            threading.Thread(target=self._worker_live, args=(snapshot, t0, t_gui), daemon=True).start()
        elif self.mode == "live":
            e_map = self._preload_xstreamity_epgcache_main_thread()
            t_gui = time.monotonic() - t0
            threading.Thread(target=self._worker_xstreamity_live, args=(e_map, t0, t_gui), daemon=True).start()
        else:
            threading.Thread(target=self._worker_vod_series, args=(t0,), daemon=True).start()

        self._poll_timer.start(180, False)

    def _set_status(self, txt):
        with self._lock:
            self._state["status"] = txt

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
            bouquet_ref = '1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "{}" ORDER BY bouquet'.format(fname)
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
                                    t = r[3]
                                    if not t:
                                        continue
                                    sd = r[4] if (len(r) > 4 and r[4]) else ""
                                    ed = r[5] if (len(r) > 5 and r[5]) else ""
                                    desc = (sd + "\n" + ed) if (sd and ed and not ed[:24].lower() == sd[:24].lower()) else (ed or sd)
                                    evs.append({"s": b, "e": e, "dur": d, "t": t, "d": desc})
                            except Exception:
                                pass
                        evs.sort(key=lambda x: x["s"])
                        snapshot.append({
                            "sref": sref,
                            "bouquet_ref": bouquet_ref,
                            "stream_id": "",
                            "stream_url": "",
                            "stream_icon": "",
                            "ch_name": ch_name,
                            "bouquet": b_label,
                            "events": evs,
                        })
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
                    t = r[3]
                    if not t:
                        continue
                    sd = r[4] if (len(r) > 4 and r[4]) else ""
                    ed = r[5] if (len(r) > 5 and r[5]) else ""
                    desc = (sd + "\n" + ed) if (sd and ed and not ed[:24].lower() == sd[:24].lower()) else (ed or sd)
                    evs.append({"s": b, "e": e, "dur": d, "t": t, "d": desc})
                if evs:
                    evs.sort(key=lambda x: x["s"])
                    epg_map[sid_s] = evs
        except Exception:
            pass
        return epg_map

    def _worker_xstreamity_live(self, epgcache_map, t0, t_gui):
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
            target_cids = [str(sc["data"]) for sc in self.scopes if sc.get("data")]

            self._set_status("Loading XStreamityPVR live channels...")
            raw_streams = []
            if all_mode or len(target_cids) > 4:
                r = requests.get("{}&action=get_live_streams".format(player_api), headers=hdr, timeout=(10, 30), verify=False)
                r.raise_for_status()
                raw_streams = r.json() or []
                r.close()
            elif len(target_cids) == 1:
                r = requests.get("{}&action=get_live_streams&category_id={}".format(player_api, target_cids[0]), headers=hdr, timeout=(10, 20), verify=False)
                r.raise_for_status()
                part = r.json() or []
                r.close()
                if isinstance(part, list):
                    raw_streams.extend(part)
            else:
                def _fetch_cat(cid):
                    if self._cancel_event.is_set():
                        return []
                    resp = requests.get("{}&action=get_live_streams&category_id={}".format(player_api, cid), headers=hdr, timeout=(10, 20), verify=False)
                    resp.raise_for_status()
                    data = resp.json() or []
                    resp.close()
                    return data if isinstance(data, list) else []

                with ThreadPoolExecutor(max_workers=min(4, len(target_cids))) as pool:
                    for part in pool.map(_fetch_cat, target_cids):
                        raw_streams.extend(part)

            target_set = set(target_cids)
            self._set_status("Reading playlist epg.json (RAM cached)...")
            epg_json = _load_epg_json_cached(pl_name)
            offset_sec = int(pl_info.get("epgoffset", 0) or 0) * 3600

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
                if not all_mode and cid_s not in target_set:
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
                        t = row[2]
                        if t:
                            evs.append({"s": b, "e": e, "dur": e - b, "t": t, "d": row[3] if len(row) > 3 else ""})
                if not evs and sid_s in epgcache_map:
                    evs = list(epgcache_map[sid_s])

                evs.sort(key=lambda x: x["s"])
                snapshot.append({
                    "sref": sref,
                    "bouquet_ref": "",
                    "stream_id": sid_s,
                    "stream_url": stream_url,
                    "stream_icon": str(st.get("stream_icon", "") or ""),
                    "ch_name": cname,
                    "bouquet": b_label,
                    "events": evs,
                })

            self._worker_live(snapshot, t0, t_gui)
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["done"] = True

    def _worker_live(self, snapshot, t0=None, t_gui=0.0):
        t0 = t0 if t0 is not None else time.monotonic()
        try:
            now = time.time()
            self._set_status("Loading RAM relational DB & picons...")
            ch_show_idx, work_idx = _get_relational_db_cached(force=False)
            by_b1b2, by_name, usb_files, usb_dir = _get_picon_lookup_cached(force=False)
            ai_snap = self.engine.snapshot_ai_cache() if self.use_ai else {}
            repo = TVGuideRepository.get_instance()
            lang = get_effective_epg_language_code()

            norm_memo = {}
            det_memo = {}
            ch_base_memo = {}
            next_ev_id = 0

            def _get_norm(raw_title):
                nt = norm_memo.get(raw_title)
                if nt is None:
                    clean_t = clean_iptv_title(_fast_unescape(raw_title))
                    nt = normalize_compare(clean_t)
                    norm_memo[raw_title] = nt
                return nt

            def _get_ch_base(ch_name):
                cb = ch_base_memo.get(ch_name)
                if cb is None:
                    cb = normalize_channel_base(ch_name)
                    ch_base_memo[ch_name] = cb
                return cb

            def _classify_one(ev_dict, allow_ai_queue=False, ambiguous_out=None, seen_ai=None):
                raw_t = ev_dict["title"]
                nt = _get_norm(raw_t)
                ch_base = ev_dict["_ch_base"]
                d_bucket = duration_bucket(ev_dict["dur_sec"])
                memo_key = (ch_base, nt, d_bucket)

                det = det_memo.get(memo_key)
                if det is None:
                    det = self.engine.classify_live_event_deterministic(
                        ev_dict["ch_name"], raw_t, ev_dict["desc"], ev_dict["dur_sec"], ev_dict["start_ts"]
                    )
                    det_memo[memo_key] = det

                cached = _lookup_relational_match(ch_show_idx, work_idx, ch_base, nt, det["types"], ev_dict["dur_sec"])
                ai_cached = ai_snap.get(nt) if (self.use_ai and nt) else None

                if cached:
                    return {
                        "types": cached["types"] if cached["types"] else list(det["types"]),
                        "genres": list(set(det["genres"]) | set(cached["genres"])),
                        "score": cached["score"],
                        "origin": cached["origin"],
                    }, nt
                if ai_cached:
                    return {
                        "types": list(set(ai_cached.get("types") or det["types"])),
                        "genres": list(set(ai_cached.get("genres") or []) | set(det["genres"])),
                        "score": ai_cached.get("score"),
                        "origin": "groq_cache",
                    }, nt
                if allow_ai_queue and ambiguous_out is not None and seen_ai is not None and nt and nt not in seen_ai:
                    if not det["genres"] or any(k.startswith("rating_") for k in self.criteria):
                        seen_ai.add(nt)
                        ambiguous_out.append(ev_dict)
                return det, nt

            stage1_evs = []
            stage2_evs = []
            horizon = now + 7 * 86400

            for ch in snapshot:
                if self._cancel_event.is_set():
                    return
                evs = ch["events"]
                if not evs:
                    alt = repo.get_channel_events(ch["ch_name"], fallback_lang=lang)
                    if alt:
                        evs = [
                            {"s": float(e["s"]), "e": float(e["e"]), "dur": float(e["e"]) - float(e["s"]), "t": e["t"], "d": e.get("d", "")}
                            for e in alt if float(e.get("e", 0)) > now and float(e.get("s", 0)) <= horizon
                        ]
                if not evs:
                    continue

                picon = _find_picon_path(ch["ch_name"], ch["sref"], ch.get("stream_id", ""), by_b1b2, by_name, usb_files, usb_dir)
                ch_base = _get_ch_base(ch["ch_name"])

                cur_idx = None
                for i, ev in enumerate(evs):
                    if ev["s"] <= now < ev["e"]:
                        cur_idx = i
                        break
                next_idx = (cur_idx + 1) if (cur_idx is not None and cur_idx + 1 < len(evs)) else (0 if cur_idx is None else None)

                for i, ev in enumerate(evs):
                    ev_id = next_ev_id
                    next_ev_id += 1
                    rec = {
                        "id": ev_id,
                        "slot": "live" if i == cur_idx else ("next" if i == next_idx else "week"),
                        "sref": ch["sref"],
                        "bouquet_ref": ch.get("bouquet_ref", ""),
                        "stream_id": ch.get("stream_id", ""),
                        "stream_url": ch.get("stream_url", ""),
                        "stream_icon": ch.get("stream_icon", ""),
                        "ch_name": ch["ch_name"],
                        "_ch_base": ch_base,
                        "bouquet": ch["bouquet"],
                        "picon": picon,
                        "title": _fast_unescape(ev["t"]).strip(),
                        "desc": _fast_unescape(ev["d"]).strip(),
                        "start_ts": ev["s"],
                        "end_ts": ev["e"],
                        "dur_sec": ev["dur"],
                    }
                    if i == cur_idx or i == next_idx:
                        stage1_evs.append(rec)
                    else:
                        stage2_evs.append(rec)

            ambiguous_for_ai = []
            seen_ai_titles = set()
            s1_classified = {}
            for ev in stage1_evs:
                if self._cancel_event.is_set():
                    return
                props, nt = _classify_one(ev, allow_ai_queue=self.use_ai, ambiguous_out=ambiguous_for_ai, seen_ai=seen_ai_titles)
                s1_classified[ev["id"]] = (props, nt)

            title_to_ai = {}
            if self.use_ai and ambiguous_for_ai and not self._cancel_event.is_set():
                self._set_status("AI Batch: classifying {} live shows...".format(min(25, len(ambiguous_for_ai))))
                ai_map = self.engine.classify_batch_with_groq(ambiguous_for_ai, lang_code=lang, cancel_event=self._cancel_event)
                for ev in ambiguous_for_ai:
                    ai_r = ai_map.get(ev["id"])
                    if ai_r:
                        nt_a = _get_norm(ev["title"])
                        title_to_ai[nt_a] = ai_r
                        ai_snap[nt_a] = ai_r

            pool_now = []
            pool_next = []
            for ev in stage1_evs:
                props, nt = s1_classified[ev["id"]]
                if nt in title_to_ai:
                    ar = title_to_ai[nt]
                    props = {
                        "types": list(set(ar.get("types") or props["types"])),
                        "genres": list(set(ar.get("genres") or []) | set(props["genres"])),
                        "score": ar.get("score") if ar.get("score") is not None else props["score"],
                        "origin": ar.get("origin", "groq_batch"),
                    }
                matched, is_full, matched_keys, score_lbl = self.engine.match_criteria(props, self.criteria)
                if not matched:
                    continue
                rec = dict(ev)
                rec.pop("_ch_base", None)
                rec["props"] = props
                rec["is_full"] = is_full
                rec["matched_keys"] = matched_keys
                rec["score_lbl"] = score_lbl
                rec["rating"] = props.get("score")
                if ev["slot"] == "live":
                    pool_now.append(rec)
                else:
                    pool_next.append(rec)

            t_stage1 = time.monotonic() - t0
            uniq_s1 = len(det_memo)
            if stage2_evs:
                s1_status = "NOW: {} | NEXT: {}  [{:.2f}s | gui:{:.2f}s | WEEK scanning ({} evs)...]".format(
                    len(pool_now), len(pool_next), t_stage1, t_gui, len(stage2_evs)
                )
            else:
                s1_status = "Matches: {} NOW | {} NEXT | {} WEEK  [{:.2f}s | {} uniq]".format(
                    len(pool_now), len(pool_next), len(pool_next), t_stage1, uniq_s1
                )

            with self._lock:
                self._pool_now = pool_now
                self._pool_next = pool_next
                self._pool_week = list(pool_next)
                self._state["stage1_done"] = True
                self._state["status"] = s1_status
                if not stage2_evs:
                    self._state["stage2_done"] = True
                    self._state["done"] = True

            if not stage2_evs:
                self.engine.set_cached_search(self._cache_key(), {
                    "pool_now": pool_now,
                    "pool_next": pool_next,
                    "pool_week": list(pool_next),
                    "pool_vod": [],
                    "status": s1_status,
                })
                return

            pool_week = list(pool_next)
            for idx, ev in enumerate(stage2_evs):
                if (idx & 255) == 0 and self._cancel_event.is_set():
                    return
                props, nt = _classify_one(ev, allow_ai_queue=False)
                if nt in title_to_ai:
                    ar = title_to_ai[nt]
                    props = {
                        "types": list(set(ar.get("types") or props["types"])),
                        "genres": list(set(ar.get("genres") or []) | set(props["genres"])),
                        "score": ar.get("score") if ar.get("score") is not None else props["score"],
                        "origin": ar.get("origin", "groq_batch"),
                    }
                matched, is_full, matched_keys, score_lbl = self.engine.match_criteria(props, self.criteria)
                if not matched:
                    continue
                rec = dict(ev)
                rec.pop("_ch_base", None)
                rec["props"] = props
                rec["is_full"] = is_full
                rec["matched_keys"] = matched_keys
                rec["score_lbl"] = score_lbl
                rec["rating"] = props.get("score")
                pool_week.append(rec)

            t_total = time.monotonic() - t0
            final_status = "Matches: {} NOW | {} NEXT | {} WEEK  [NOW:{:.2f}s | TOT:{:.2f}s | {} uniq]".format(
                len(pool_now), len(pool_next), len(pool_week), t_stage1, t_total, len(det_memo)
            )
            self.engine.set_cached_search(self._cache_key(), {
                "pool_now": pool_now,
                "pool_next": pool_next,
                "pool_week": pool_week,
                "pool_vod": [],
                "status": final_status,
            })

            with self._lock:
                self._pool_week = pool_week
                self._state["stage2_done"] = True
                self._state["done"] = True
                self._state["status"] = final_status
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["stage1_done"] = True
                self._state["stage2_done"] = True
                self._state["done"] = True

    def _worker_vod_series(self, t0=None):
        t0 = t0 if t0 is not None else time.monotonic()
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

            all_mode = False
            full_cids = set()
            fetch_cids = set()
            allowed_series_ids = set()
            series_seasons_map = {}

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
                def _fetch_one_cat(cid):
                    if self._cancel_event.is_set():
                        return []
                    resp = requests.get("{}&action={}&category_id={}".format(player_api, action, cid), headers=hdr, timeout=(10, 25), verify=False)
                    resp.raise_for_status()
                    part = resp.json() or []
                    resp.close()
                    out = []
                    if isinstance(part, list):
                        for x in part:
                            if not isinstance(x, dict):
                                continue
                            if not x.get("category_id"):
                                x["category_id"] = cid
                            xsid = str(x.get(id_field, ""))
                            if cid in full_cids or xsid in allowed_series_ids:
                                out.append(x)
                    return out

                if len(fetch_cids) == 1:
                    raw_rows.extend(_fetch_one_cat(next(iter(fetch_cids))))
                else:
                    with ThreadPoolExecutor(max_workers=min(4, len(fetch_cids))) as pool:
                        for chunk in pool.map(_fetch_one_cat, list(fetch_cids)):
                            raw_rows.extend(chunk)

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

            t_vod = time.monotonic() - t0
            local_hits = sum(1 for x in matched_pool if x.get("picon"))
            status_txt = "Found {} matching {} ({} posters USB | {:.2f}s)".format(
                len(matched_pool), "movies" if is_vod else "series", local_hits, t_vod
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
                self._state["stage1_done"] = True
                self._state["stage2_done"] = True
                self._state["done"] = True
                self._state["status"] = status_txt
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["stage1_done"] = True
                self._state["stage2_done"] = True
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
            s1_done = self._state["stage1_done"]
            done = self._state["done"]
            status = self._state["status"]
            error = self._state["error"]

        self._base_status_text = status
        self["status_bar"].setText(status)

        if error:
            try:
                self._poll_timer.stop()
            except Exception:
                pass
            self["window_badge"].setText("ERROR")
            self.session.open(MessageBox, "Smart Finder error:\n{}".format(error), MessageBox.TYPE_ERROR, timeout=6)
            return

        if s1_done and not self._stage1_rendered:
            self._stage1_rendered = True
            if self.mode == "live":
                self._time_window = "now" if self._pool_now else ("next" if self._pool_next else "week")
            self.renderResults(preserve_index=False)
            if self.mode in ("vod", "series") and self._pool_vod:
                self._queue_cover_downloads(self._sort_pool(self._pool_vod))

        if not done:
            return

        try:
            self._poll_timer.stop()
        except Exception:
            pass

        if self.mode == "live" and self._time_window == "week":
            self.renderResults(preserve_index=True)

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
            self.renderResults(preserve_index=True, use_update_list=True)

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
        with self._lock:
            base_pool = list(
                self._pool_now if self._time_window == "now" else (self._pool_next if self._time_window == "next" else self._pool_week)
            )
        return self._sort_pool(base_pool)

    def renderResults(self, preserve_index=False, use_update_list=False):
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
                row1 = "[{}]  {}{}".format(it["ch_name"][:26], it["title"][:54], rat_s)
                dur_m = max(1, int(round(it["dur_sec"] / 60.0)))
                tags_txt = "{}m  |  {}  {}".format(dur_m, it["score_lbl"], _fmt_tag_list(it["matched_keys"]))
                time_lbl = _format_live_time_label(it["start_ts"], it["end_ts"], it["dur_sec"], it["slot"], now)

                if it["slot"] == "live" or (it["start_ts"] <= now < it["end_ts"]):
                    pct = int(max(0, min(100, ((now - it["start_ts"]) * 100.0) / max(1.0, it["dur_sec"]))))
                    bar_px = _get_progress_bar_px(pct)
                    if it["is_full"]:
                        rows.append((px, row1, "", time_lbl, "", bar_px, tags_txt, "", "", "", it))
                    else:
                        rows.append((px, "", row1, time_lbl, "", bar_px, "", tags_txt, "", "", it))
                else:
                    if it["is_full"]:
                        rows.append((px, row1, "", "", time_lbl, None, "", "", tags_txt, "", it))
                    else:
                        rows.append((px, "", row1, "", time_lbl, None, "", "", "", tags_txt, it))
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
                row1 = "[{}]  {}{}{}{}".format(it["ch_name"][:24], it["title"][:54], yr_s, ss_tag, rat_s)
                time_future = yr_val
                tags_txt = "{}  {}".format(it["score_lbl"], _fmt_tag_list(it["matched_keys"]))
                if it.get("summary"):
                    tags_txt = "{}  |  {}".format(tags_txt, it["summary"])
                if it["is_full"]:
                    rows.append((px, row1, "", "", time_future, None, "", "", tags_txt, "", it))
                else:
                    rows.append((px, "", row1, "", time_future, None, "", "", "", tags_txt, it))

        cur_list = self["results_list"].list or []
        if use_update_list and len(rows) == len(cur_list):
            self["results_list"].updateList(rows)
        else:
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
        return sel[10] if (sel and len(sel) > 10) else None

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

    def _syncNativeOpenViXService(self, sref_str, ch_name="", bq_ref_str=""):
        """
        Hand off playback cleanly to OpenViX InfoBar/ChannelSelection so native
        InfoBar displays both the real channel name (never '1634.ts') and the
        bouquet channel number (never '---').
        """
        if not sref_str:
            return
        svc_ref = eServiceReference(str(sref_str))
        if ch_name:
            svc_ref.setName(str(ch_name))
        try:
            from Screens.InfoBar import InfoBar
            ib = getattr(InfoBar, "instance", None)
            if ib is not None and bq_ref_str and hasattr(ib, "selectAndStartService"):
                bq_ref = eServiceReference(str(bq_ref_str))
                ib.selectAndStartService(svc_ref, bq_ref)
                return
        except Exception as e:
            print("[XStreamityPVR][SmartFinder] selectAndStartService note:", e)
        try:
            self.session.nav.playService(svc_ref)
        except Exception as e:
            print("[XStreamityPVR][SmartFinder] playService fallback note:", e)

    def _onOpenViXFullscreenClosed(self, res=None):
        if isinstance(res, dict) and res.get("action") == "native_openvix":
            sref_str = res.get("sref", "")
            ch_name = res.get("ch_name", "")
            bq_ref = res.get("bouquet_ref", "")
            self._syncNativeOpenViXService(sref_str, ch_name=ch_name, bq_ref_str=bq_ref)
            self._cleanup()
            self.close({"exit_all": True, "zapped": True, "sref": sref_str})
            return
        if isinstance(res, dict) and res.get("index") is not None:
            idx = int(res["index"])
            try:
                cnt = len(self["results_list"].list or [])
                if 0 <= idx < cnt:
                    self["results_list"].setIndex(idx)
            except Exception:
                pass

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
                sref_obj = eServiceReference(sref_str)
                if it.get("ch_name"):
                    sref_obj.setName(str(it["ch_name"]))
                self.session.nav.playService(sref_obj)
            except Exception as e:
                print("[XStreamityPVR][SmartFinder] playService error:", e)
            pool = self._active_live_pool()[:350]
            sel_idx = 0
            for idx, r in enumerate(pool):
                if r.get("id") == it.get("id"):
                    sel_idx = idx
                    break
            from .fullscreen_tv import FullscreenTVScreen
            self.session.openWithCallback(
                self._onOpenViXFullscreenClosed,
                FullscreenTVScreen,
                results_pool=pool,
                current_index=sel_idx,
                playlist=self.playlist,
                origin=self.origin,
            )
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