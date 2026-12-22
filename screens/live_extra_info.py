# -*- coding: utf-8 -*-
from concurrent.futures import ThreadPoolExecutor
import os
import re
import tempfile
import threading
import time
from datetime import datetime

from PIL import Image
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.ProgressBar import ProgressBar
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.VirtualKeyBoard import VirtualKeyBoard
from enigma import eTimer

from ..core.live_epg_enricher import LiveEPGEnricher
from ..core.media_cache import MediaCacheManager
from ..core.pvr_config import (
    ETC_DIR,
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    get_effective_epg_language_code,
    get_setting,
)
from ..core.tv_guide_providers import TVGuideRepository
from ..plugin import common_path, dir_tmp, skin_directory

# Visible lines fit inside the description box area
VISIBLE_LINES = 9
MAX_TIMELINE_EVENTS = 150

_RE_SE_PREFIX = re.compile(r"^\s*S\d{1,2}\s*[/.\-_x]?\s*E\d{1,3}\s*$", re.I)


def _clean_ep_display_title(raw_title):
    """Strip Rytec '║' compound metadata (e.g. 'S5/E22 ║ Title ║ Series ║ ...')."""
    s = str(raw_title or "").strip()
    if not s:
        return ""
    if "║" in s:
        parts = [p.strip() for p in s.split("║") if p.strip()]
        for p in parts:
            if not _RE_SE_PREFIX.match(p):
                return p
        return parts[0] if parts else s
    return s


def _norm_cmp_snip(text):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(text or "").lower())).strip()


def _is_redundant_text(candidate, container):
    nc = _norm_cmp_snip(candidate)
    if not nc:
        return True
    nk = _norm_cmp_snip(container)
    if not nk:
        return False
    if nc == nk or nc in nk:
        return True
    if len(nc) >= 35 and nc[:35] in nk:
        return True
    return False


def _wrap_text_to_lines(text, max_chars_per_line=82):
    lines = []
    for raw_p in str(text or "").split("\n"):
        p = raw_p.strip()
        if not p:
            lines.append("")
            continue
        words = p.split()
        cur = []
        cur_len = 0
        for w in words:
            if cur_len + len(w) + (1 if cur else 0) <= max_chars_per_line:
                cur.append(w)
                cur_len += len(w) + (1 if cur else 0)
            else:
                lines.append(" ".join(cur))
                cur = [w]
                cur_len = len(w)
        if cur:
            lines.append(" ".join(cur))
    return lines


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


def _format_day_prefix(start_ts, now_ts):
    dt = datetime.fromtimestamp(start_ts)
    now_dt = datetime.fromtimestamp(now_ts)
    day_diff = (dt.date() - now_dt.date()).days
    if day_diff == 0:
        return ""
    if day_diff == 1:
        return "Tom "
    return dt.strftime("%a %d/%m ")


def _event_identity(ctx):
    return (
        int(round(float((ctx or {}).get("start_ts", 0) or 0) / 60.0)),
        str((ctx or {}).get("epg_title", "") or "").strip().lower(),
    )


def _merge_event_timelines(base_events, extra_events, max_events=MAX_TIMELINE_EVENTS):
    """
    Merge two chronological event lists, keeping base_events authoritative on
    matching broadcast slots (same start within ±180s and same end/title prefix)
    so multi-source guides never duplicate the same airing with slightly different titles.
    """
    merged = [dict(e) for e in (base_events or []) if isinstance(e, dict)]
    for ex in (extra_events or []):
        if not isinstance(ex, dict):
            continue
        es = float(ex.get("start_ts", 0) or 0)
        ee = float(ex.get("end_ts", 0) or 0)
        et = str(ex.get("epg_title", "") or "").strip()
        if not et or es <= 0 or ee <= es:
            continue
        et_low = et.lower()
        et_head = et_low.split(" - ", 1)[0].split(": ", 1)[0].strip()
        dup = False
        for m in merged:
            ms = float(m.get("start_ts", 0) or 0)
            me = float(m.get("end_ts", 0) or 0)
            mt = str(m.get("epg_title", "") or "").strip().lower()
            mt_head = mt.split(" - ", 1)[0].split(": ", 1)[0].strip()
            same_start = ms > 0 and abs(ms - es) <= 180.0
            same_end = me > 0 and abs(me - ee) <= 300.0
            same_title = (
                not mt
                or mt == et_low
                or mt_head == et_head
                or (len(mt_head) >= 4 and (et_low.startswith(mt_head) or mt.startswith(et_head)))
            )
            if same_start and (same_title or same_end):
                if len(et) > len(mt) and not mt:
                    m["epg_title"] = et
                if len(str(ex.get("epg_desc") or "")) > len(str(m.get("epg_desc") or "")) + 20:
                    m["epg_desc"] = ex["epg_desc"]
                dup = True
                break
        if not dup:
            merged.append(dict(ex))

    merged.sort(key=lambda x: float(x.get("start_ts", 0) or 0))
    if len(merged) > max_events:
        merged = merged[:max_events]
    return merged


def _format_artwork_caption(info, ctx):
    """Build useful show/rating/genre summary under the poster instead of cache source text."""
    src = info if isinstance(info, dict) else (ctx if isinstance(ctx, dict) else {})
    parts = []
    rmap = src.get("ratings") or {}
    for rk, rlbl in (
        (RATING_SOURCE_IMDB, "IMDb"),
        (RATING_SOURCE_TMDB, "TMDB"),
        (RATING_SOURCE_FA, "FA"),
        (RATING_SOURCE_RT_CRITIC, "RT"),
        (RATING_SOURCE_RT_AUDIENCE, "RT-A"),
    ):
        if rmap.get(rk):
            parts.append("★ {} {}".format(rlbl, rmap[rk]))
            break

    kind = str(src.get("kind") or "").lower()
    kind_lbl = {
        "movie": "Movie",
        "series": "Series",
        "episode": "Series",
        "show": "Show",
        "news": "News",
        "sports": "Sports",
        "documentary": "Doc",
    }.get(kind, "")
    if kind_lbl:
        parts.append(kind_lbl)

    genres = str(src.get("genres") or "").strip()
    if genres:
        first_g = genres.split("/")[0].split(",")[0].strip()
        if first_g and first_g.lower() != kind_lbl.lower():
            parts.append(first_g[:18])

    yr = str(src.get("year") or "").strip()[:4]
    if yr and yr.isdigit() and len(parts) < 3:
        parts.append(yr)

    txt = " • ".join(parts)
    if len(txt) > 36:
        txt = txt[:33].rstrip(" •") + "..."
    return txt


class LiveExtraInfoScreen(Screen):
    """
    Two-phase progressive Live TV / VOD / Series Information Panel:
    - Shows BOTH episode-specific info AND generic series overview in default Combined view
    - Preserves original broadcast EPG text whenever distinct (including short episode teasers)
    - Full EPG timeline browsing with LEFT/RIGHT + [2/INFO/EPG]: Jump to NOW + [3]: First
    - Deduplicates multi-source events at identical time slots
    - Discreet receiver clock & live countdown ('in 1h 05m' / '35m left')
    """

    skin = """
    <screen name="XStreamityPVR_LiveExtraInfo" position="0,0" size="1920,1080" backgroundColor="#000a0e14" flags="wfNoBorder" zPosition="12">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#000d1117" zPosition="0" />
        <widget name="backdrop_img" position="60,40" size="1800,1000" zPosition="1" transparent="1" alphatest="blend" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#001f6feb" zPosition="2" />

        <!-- Top Header: Channel, Discreet Clock, Time Slot + Countdown, Progress, AI Tag, Status -->
        <widget name="channel_label" position="100,66" size="860,48" font="Regular;34" foregroundColor="#58a6ff" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="clock_label" position="970,74" size="395,36" font="Regular;22" foregroundColor="#c9d1d9" backgroundColor="#100d1117" halign="right" valign="center" transparent="1" zPosition="3" />
        <widget name="slot_badge" position="100,118" size="680,36" font="Regular;23" foregroundColor="#3fb950" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="progress" position="795,128" size="310,14" backgroundColor="#0021262d" foregroundColor="#2ea043" zPosition="3" />
        <widget name="ai_badge" position="1115,120" size="250,34" font="Regular;22" foregroundColor="#d2a8ff" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />
        <widget name="status_label" position="100,158" size="820,30" font="Regular;21" foregroundColor="#d29922" backgroundColor="#100d1117" transparent="1" zPosition="3" />

        <!-- Top-Right Logo & Source Badges -->
        <widget name="logo_img" position="1380,62" size="440,120" zPosition="3" transparent="1" alphatest="blend" />
        <widget name="badges_label" position="920,186" size="900,30" font="Regular;18" foregroundColor="#8b949e" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />

        <eLabel position="100,224" size="1720,2" backgroundColor="#0030363d" zPosition="3" />

        <!-- Bottom-Left Artwork Card + Useful Show/Rating Tags -->
        <eLabel position="100,252" size="376,556" backgroundColor="#00161b22" zPosition="2" />
        <widget name="cover_img" position="108,260" size="360,540" zPosition="3" transparent="1" alphatest="blend" />
        <widget name="artwork_caption" position="100,816" size="376,34" font="Regular;20" foregroundColor="#79c0ff" backgroundColor="#00161b22" halign="center" transparent="1" zPosition="3" />

        <!-- Center Content Area: Title, Episode, Ratings, Facts, Credits, Auto-Scrolling Overview -->
        <widget name="title_label" position="516,246" size="1304,52" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="subtitle_label" position="516,302" size="1304,38" font="Regular;27" foregroundColor="#ffd33d" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="ratings_label" position="516,346" size="1304,36" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="facts_label" position="516,386" size="1304,34" font="Regular;23" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="credits_label" position="516,424" size="1304,34" font="Regular;21" foregroundColor="#79c0ff" backgroundColor="#100d1117" transparent="1" zPosition="3" />

        <eLabel position="516,466" size="1304,2" backgroundColor="#0030363d" zPosition="3" />
        <widget name="desc_header" position="516,474" size="900,32" font="Regular;22" foregroundColor="#d29922" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="scroll_status" position="1420,474" size="400,32" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />

        <widget name="desc_text" position="516,514" size="1304,336" font="Regular;26" foregroundColor="#e6edf3" backgroundColor="#000d1117" transparent="1" zPosition="5" />

        <!-- Bottom Bar: Next Program + Color Shortcuts -->
        <eLabel position="100,866" size="1720,2" backgroundColor="#0030363d" zPosition="3" />
        <widget name="next_label" position="100,876" size="1720,36" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="hint_bar" position="100,916" size="1720,30" font="Regular;19" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />

        <widget name="key_red" position="100,960" size="300,52" font="Regular;27" foregroundColor="#ff7b72" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />
        <widget name="key_green" position="420,960" size="430,52" font="Regular;27" foregroundColor="#3fb950" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />
        <widget name="key_yellow" position="870,960" size="470,52" font="Regular;27" foregroundColor="#d29922" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />
        <widget name="key_blue" position="1360,960" size="460,52" font="Regular;27" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="right" valign="center" transparent="1" zPosition="3" />
    </screen>
    """

    def __init__(self, session, now_context, next_context=None, on_record_callback=None, events_timeline=None):
        Screen.__init__(self, session)
        self.session = session
        self.now_context = dict(now_context or {})
        self.next_context = dict(next_context) if next_context else None
        self.on_record_callback = on_record_callback

        self._hide_next_epg = bool(self.now_context.get("hide_next_epg"))
        self._events, self._event_index = self._build_initial_timeline(
            self.now_context, self.next_context, events_timeline
        )
        self._timeline_bg_loaded = False
        self._pending_timeline = None

        self._view_mode = "enriched"  # "enriched" | "episode" | "series" | "epg"
        self._manual_query = None

        self._enricher = LiveEPGEnricher.get_instance()
        self.mc = MediaCacheManager.get_instance()
        self._req_id = 0
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._pending_result = None
        self._pending_status = None
        self._pending_images = {}
        self._started_art_sigs = {}
        self._current_info = None
        self._got_cover = False
        self._got_backdrop = False
        self._temp_files = []
        self._mask2_alpha = self._load_mask2_alpha()
        self._last_clock_sec = -1
        self._last_badge_min = -1

        # Text line-paging state
        self._all_text_lines = []
        self._current_line_offset = 0
        self._autoscroll_interval = max(0, int(get_setting("live_info_autoscroll_sec", 6) or 6))
        self._autoscroll_enabled = self._autoscroll_interval > 0
        self._autoscroll_paused_by_user = False
        self._last_scroll_tick = time.monotonic()
        self._pause_at_boundary_ticks = 0

        self["backdrop_img"] = Pixmap()
        self["cover_img"] = Pixmap()
        self["logo_img"] = Pixmap()
        self["progress"] = ProgressBar()
        self["progress"].hide()

        self["channel_label"] = Label(self.now_context.get("channel_name", "Live TV"))
        self["clock_label"] = Label("")
        self["slot_badge"] = Label(self._format_slot_badge(self._active_ctx(), time.time()))
        self["ai_badge"] = Label("")
        self["status_label"] = Label("")
        self["badges_label"] = Label("")
        self["artwork_caption"] = Label("")

        self["title_label"] = Label("")
        self["subtitle_label"] = Label("")
        self["ratings_label"] = Label("")
        self["facts_label"] = Label("")
        self["credits_label"] = Label("")
        self["desc_header"] = Label("Description")
        self["scroll_status"] = Label("")
        self["desc_text"] = Label("")
        self["next_label"] = Label("")
        self["hint_bar"] = Label(self._build_hint_text())

        self["key_red"] = Label("Close")
        self["key_green"] = Label(self._green_button_label(self._active_ctx()))
        self["key_yellow"] = Label("View: Enriched")
        self["key_blue"] = Label("Manual Search")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions", "MenuActions"],
            {
                "cancel": self.closeScreen,
                "red": self.closeScreen,
                "green": self.triggerRecord,
                "yellow": self.cycleViewMode,
                "blue": self.openManualSearch,
                "up": self.scrollUp,
                "down": self.scrollDown,
                "channelUp": self.scrollUp,
                "channelDown": self.scrollDown,
                "left": self.showPrevProgram,
                "right": self.showNextProgram,
                "0": self.toggleAutoScroll,
                "ok": self.toggleAutoScroll,
                "1": self.confirmPurgeAndRefresh,
                "menu": self.confirmPurgeAndRefresh,
                "2": self.jumpToNow,
                "info": self.jumpToNow,
                "epg": self.jumpToNow,
                "3": self.jumpToFirst,
            },
            -2,
        )

        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._pollTick)
        self._nav_debounce_timer = eTimer()
        self._nav_debounce_timer.callback.append(self._onNavDebounceFire)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._onCloseCleanup)

    def _build_initial_timeline(self, now_ctx, next_ctx, events_timeline):
        if self._hide_next_epg:
            return [dict(now_ctx)], 0

        seed = [dict(now_ctx)]
        if next_ctx and next_ctx.get("epg_title"):
            seed.append(dict(next_ctx))

        if events_timeline:
            merged = _merge_event_timelines(list(events_timeline), seed)
        else:
            merged = _merge_event_timelines(seed, [])

        if not merged:
            return [dict(now_ctx)], 0

        target_s = float(now_ctx.get("start_ts", 0) or 0)
        target_t = str(now_ctx.get("epg_title", "") or "").strip().lower()
        chosen_idx = 0
        if target_s > 0:
            best_diff = 1e12
            for i, ev in enumerate(merged):
                es = float(ev.get("start_ts", 0) or 0)
                if es <= 0:
                    continue
                diff = abs(es - target_s)
                if diff < best_diff:
                    best_diff = diff
                    chosen_idx = i
                if diff <= 180.0 and (not target_t or str(ev.get("epg_title", "") or "").strip().lower() == target_t):
                    chosen_idx = i
                    break
        return merged, chosen_idx

    def _find_now_index(self, now_ts=None):
        if not self._events:
            return 0
        now_t = float(now_ts if now_ts is not None else time.time())
        first_upcoming = None
        for i, ev in enumerate(self._events):
            s_ts = float(ev.get("start_ts", 0) or 0)
            e_ts = float(ev.get("end_ts", 0) or 0)
            if s_ts > 0 and e_ts > s_ts:
                if s_ts <= now_t < e_ts:
                    return i
                if first_upcoming is None and e_ts > now_t:
                    first_upcoming = i
        return first_upcoming if first_upcoming is not None else 0

    def _is_future_event(self, ctx, now_ts=None):
        if self._hide_next_epg:
            return False
        now_t = float(now_ts if now_ts is not None else time.time())
        s_ts = float((ctx or {}).get("start_ts", 0) or 0)
        return s_ts > (now_t + 60.0)

    def _green_button_label(self, ctx):
        custom = str(self.now_context.get("custom_key_green") or "").strip()
        if custom:
            return custom
        if not self.on_record_callback:
            return ""
        if self._is_future_event(ctx):
            return "Schedule Timer"
        return "Record / Timer"

    def _build_hint_text(self):
        if self._hide_next_epg:
            return "UP/DOWN: Scroll  |  0: Auto-Rotate  |  1/MENU: Purge & Refresh Entry  |  YELLOW: View  |  BLUE: Search"
        tot = len(self._events)
        if tot <= 1:
            return "UP/DOWN: Scroll | 0: Auto | 1/MENU: Purge & Refresh | YELLOW: View | BLUE: Search"
        now_idx = self._find_now_index()
        jump_lbl = "[2/INFO: Back to NOW] | 3: First" if self._event_index != now_idx else "2: NOW | 3: First"
        return "UP/DN: Scroll | L/R: Prev/Next ({}/{}) | {} | 0: Auto | 1/MENU: Purge".format(
            self._event_index + 1, tot, jump_lbl
        )

    def _format_slot_badge(self, ctx, now_ts=None):
        custom = str((ctx or {}).get("custom_slot_badge") or "").strip()
        if custom:
            return custom

        now_t = float(now_ts if now_ts is not None else time.time())
        s_ts = float((ctx or {}).get("start_ts", 0) or 0)
        e_ts = float((ctx or {}).get("end_ts", 0) or 0)
        tot = len(self._events)

        if s_ts <= 0 or e_ts <= s_ts:
            return "NOW AIRING" if self._event_index == 0 else "EVENT {}/{}".format(self._event_index + 1, max(1, tot))

        t1 = datetime.fromtimestamp(s_ts).strftime("%H:%M")
        t2 = datetime.fromtimestamp(e_ts).strftime("%H:%M")
        day_pref = _format_day_prefix(s_ts, now_t)

        if s_ts <= now_t < e_ts:
            return "NOW AIRING  |  {} - {}  •  {} left".format(t1, t2, _format_rel_delta(e_ts - now_t))
        if now_t >= e_ts:
            return "FINISHED  |  {}{} - {}".format(day_pref, t1, t2)

        in_txt = _format_rel_delta(s_ts - now_t)
        now_idx = self._find_now_index(now_t)
        if self._event_index == now_idx + 1 and float(self._events[now_idx].get("start_ts", 0) or 0) <= now_t:
            tag = "UP NEXT"
        elif tot > 1:
            tag = "EVENT {}/{}".format(self._event_index + 1, tot)
        else:
            tag = "UPCOMING"
        return "{}  |  {}{} - {}  •  in {}".format(tag, day_pref, t1, t2, in_txt)

    def _update_clock_and_timing(self, force_badge=False):
        now_t = time.time()
        sec_int = int(now_t)
        min_int = sec_int // 60
        if sec_int != self._last_clock_sec:
            self._last_clock_sec = sec_int
            self["clock_label"].setText(datetime.fromtimestamp(now_t).strftime("%a %d/%m  %H:%M:%S"))

        if force_badge or min_int != self._last_badge_min:
            self._last_badge_min = min_int
            ctx = self._current_info if self._current_info else self._active_ctx()
            self["slot_badge"].setText(self._format_slot_badge(ctx, now_t))
            self["key_green"].setText(self._green_button_label(ctx))
            self["hint_bar"].setText(self._build_hint_text())
            s_ts = float((ctx or {}).get("start_ts", 0) or 0)
            e_ts = float((ctx or {}).get("end_ts", 0) or 0)
            if not self._hide_next_epg and s_ts > 0 and e_ts > s_ts and s_ts <= now_t < e_ts:
                pct = int(max(0, min(100, ((now_t - s_ts) * 100.0) / max(1.0, e_ts - s_ts))))
                self["progress"].setValue(pct)
                self["progress"].show()
            else:
                self["progress"].hide()
            self._updateNextFooter(ctx, now_t)

    def _load_mask2_alpha(self):
        try:
            mp = os.path.join(skin_directory, "common", "mask2.png")
            if os.path.isfile(mp):
                im = Image.open(mp)
                im.load()
                alpha = im.split()[-1] if im.mode in ("RGBA", "LA") else im.convert("L")
                im.close()
                return alpha
        except Exception:
            pass
        return None

    def _onReady(self):
        custom_badge = str(self.now_context.get("custom_slot_badge") or "").strip()
        self.setTitle("Extra Info ({})".format(custom_badge) if custom_badge else "Live TV Extra EPG Info")
        self._loadDefaultArt()
        self._update_clock_and_timing(force_badge=True)
        self._startLookup()
        self._start_bg_timeline_expand()
        self._poll_timer.start(200, False)

    def _start_bg_timeline_expand(self):
        if self._hide_next_epg or self._timeline_bg_loaded:
            return
        self._timeline_bg_loaded = True
        ch_name = str(self.now_context.get("channel_name", "") or "").strip()
        if not ch_name:
            return
        picon_url = str(self.now_context.get("picon_url", "") or "")
        srefs = list(self.now_context.get("service_refs") or [])

        def _worker():
            try:
                lang = get_effective_epg_language_code()
                raw_evs = TVGuideRepository.get_instance().get_channel_events(ch_name, fallback_lang=lang)
                if not raw_evs:
                    return
                now_t = time.time()
                extra = []
                for ev in raw_evs:
                    try:
                        s_ts = float(ev.get("s", 0) or 0)
                        e_ts = float(ev.get("e", 0) or 0)
                        t = str(ev.get("t", "") or "").strip()
                        if not t or e_ts <= now_t or e_ts <= s_ts:
                            continue
                        sub = _clean_ep_display_title(ev.get("st", ""))
                        title = "{} - {}".format(t, sub) if (sub and sub.lower() not in t.lower()) else t
                        extra.append({
                            "channel_name": ch_name,
                            "epg_title": title,
                            "epg_desc": str(ev.get("d", "") or "").strip(),
                            "start_ts": s_ts,
                            "end_ts": e_ts,
                            "picon_url": str(ev.get("c", "") or picon_url),
                            "service_refs": srefs,
                        })
                    except Exception:
                        continue
                if extra and not self._cancel_event.is_set():
                    with self._lock:
                        self._pending_timeline = extra
            except Exception as ex:
                print("[XStreamityPVR][LiveExtraInfo] bg timeline expand note:", ex)

        threading.Thread(target=_worker, daemon=True).start()

    def _onCloseCleanup(self):
        self._cancel_event.set()
        for t in (self._poll_timer, self._nav_debounce_timer):
            try:
                t.stop()
            except Exception:
                pass
        try:
            self.mc.flush(force=True)
        except Exception:
            pass
        self._cleanupTempFiles()

    def _cleanupTempFiles(self):
        with self._lock:
            files = list(self._temp_files)
            self._temp_files = []
        for p in files:
            try:
                if p and os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass

    def _newTmp(self, prefix, suffix):
        base = dir_tmp if os.path.isdir(dir_tmp) else os.path.join(ETC_DIR, "tmp")
        os.makedirs(base, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=base)
        try:
            os.close(fd)
        except Exception:
            pass
        with self._lock:
            self._temp_files.append(path)
        return path

    def _loadDefaultArt(self):
        blank = os.path.join(common_path, "blank.png")
        picon = os.path.join(common_path, "picon.png")
        try:
            if self["backdrop_img"].instance and os.path.isfile(blank):
                self["backdrop_img"].instance.setPixmapFromFile(blank)
            if self["logo_img"].instance and os.path.isfile(blank):
                self["logo_img"].instance.setPixmapFromFile(blank)
            if self["cover_img"].instance and os.path.isfile(picon):
                self["cover_img"].instance.setPixmapFromFile(picon)
            self["artwork_caption"].setText("")
        except Exception:
            pass

    def _active_ctx(self):
        if self._events and 0 <= self._event_index < len(self._events):
            return self._events[self._event_index]
        return self.now_context

    def _renderImmediateBase(self, ctx):
        ch = str(ctx.get("channel_name", "Live TV")).strip()
        epg_t = str(ctx.get("epg_title", "") or "").strip()
        epg_d = str(ctx.get("epg_desc", "") or "").strip()

        self["channel_label"].setText(ch)
        self["ai_badge"].setText("")
        self["title_label"].setText(epg_t or ch)
        self["subtitle_label"].setText("")
        self["ratings_label"].setText("")
        self["facts_label"].setText("")
        self["credits_label"].setText("")
        self["badges_label"].setText("Loading...")
        self["artwork_caption"].setText(_format_artwork_caption(None, ctx))
        self["status_label"].setText("Checking USB cache, Cinemeta, AI, TMDB & OMDb/MDBList...")
        self._setTextLines(epg_d or "Searching program information...")
        self._update_clock_and_timing(force_badge=True)

    def _updateNextFooter(self, info, now_ts=None):
        if self._hide_next_epg:
            green_lbl = str(self.now_context.get("custom_key_green") or "Queue")
            self["next_label"].setText(
                "Catalog Extra Info  •  GREEN: {}  •  YELLOW: Switch View  •  BLUE: Manual Search".format(green_lbl)
            )
            return

        now_t = float(now_ts if now_ts is not None else time.time())
        tot = len(self._events)
        if self._event_index + 1 < tot:
            nxt = self._events[self._event_index + 1]
            nt = str(nxt.get("epg_title", "") or "").strip()
            ns = float(nxt.get("start_ts", 0) or 0)
            ne = float(nxt.get("end_ts", 0) or 0)
            t_str = ""
            if ns > 0 and ne > ns:
                dp = _format_day_prefix(ns, now_t)
                in_part = " • in {}".format(_format_rel_delta(ns - now_t)) if ns > now_t else ""
                t_str = "{}{} - {}{}  ".format(
                    dp, datetime.fromtimestamp(ns).strftime("%H:%M"), datetime.fromtimestamp(ne).strftime("%H:%M"), in_part
                )
            nav_hints = []
            if self._event_index > 0:
                nav_hints.append("LEFT: Prev")
            nav_hints.append("RIGHT: Next")
            if self._event_index != self._find_now_index(now_t):
                nav_hints.append("2: NOW")
            self["next_label"].setText(
                "Next [{}/{}]: {}{}  ({})".format(self._event_index + 2, tot, t_str, nt[:62], " | ".join(nav_hints))
            )
            return

        nt = str((info or {}).get("next_title", "") or "").strip()
        ns = float((info or {}).get("next_start_ts", 0) or 0)
        ne = float((info or {}).get("next_end_ts", 0) or 0)
        if nt:
            t_str = ""
            if ns > 0 and ne > ns:
                dp = _format_day_prefix(ns, now_t)
                in_part = " • in {}".format(_format_rel_delta(ns - now_t)) if ns > now_t else ""
                t_str = "{}{} - {}{}  ".format(
                    dp, datetime.fromtimestamp(ns).strftime("%H:%M"), datetime.fromtimestamp(ne).strftime("%H:%M"), in_part
                )
            self["next_label"].setText("Next: {}{}  (RIGHT: Next)".format(t_str, nt[:72]))
        elif tot > 1:
            self["next_label"].setText(
                "End of available EPG schedule ({}/{})  (LEFT: Prev | 2: NOW)".format(self._event_index + 1, tot)
            )
        else:
            self["next_label"].setText("No upcoming EPG event cached")

    def _onNavDebounceFire(self):
        try:
            self._nav_debounce_timer.stop()
        except Exception:
            pass
        self._startLookup()

    def _startLookup(self, force_refresh=False):
        try:
            self._nav_debounce_timer.stop()
        except Exception:
            pass
        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._req_id += 1
        req_id = self._req_id
        cancel_ev = self._cancel_event

        ctx = dict(self._active_ctx())
        with self._lock:
            self._pending_result = None
            self._pending_status = None
            self._pending_images.clear()
            self._started_art_sigs = {}
        self._current_info = None
        self._got_cover = False
        self._got_backdrop = False
        self._view_mode = "enriched"
        self._renderImmediateBase(ctx)

        def _status(msg):
            if cancel_ev.is_set():
                return
            with self._lock:
                if req_id == self._req_id:
                    self._pending_status = msg

        def _partial(p_info):
            if cancel_ev.is_set() or p_info is None:
                return
            with self._lock:
                if req_id == self._req_id:
                    self._pending_result = p_info
                    self._pending_status = "AI refining details..."
            threading.Thread(target=self._prepareImagesAsync, args=(p_info, req_id, cancel_ev), daemon=True).start()

        def _worker():
            try:
                info, is_complete = self._enricher.enrich_fast(
                    ctx,
                    manual_query=self._manual_query,
                    cancel_event=cancel_ev,
                    force_refresh=force_refresh,
                    status_cb=_status,
                    allow_ai=not bool(ctx.get("disable_tv_guide")),
                    partial_cb=_partial,
                )
                if cancel_ev.is_set() or info is None:
                    return
                with self._lock:
                    if req_id == self._req_id:
                        self._pending_result = info
                        self._pending_status = "" if is_complete else "Loading artwork & extra ratings..."

                threading.Thread(target=self._prepareImagesAsync, args=(info, req_id, cancel_ev), daemon=True).start()

                if not is_complete and not cancel_ev.is_set():
                    updated = self._enricher.enrich_slow_extras(info, cancel_event=cancel_ev)
                    if cancel_ev.is_set() or updated is None:
                        return
                    with self._lock:
                        if req_id == self._req_id:
                            self._pending_result = updated
                            self._pending_status = ""
                    fallback_art = updated.get("omdb_poster") or updated.get("fa_poster")
                    if fallback_art and (not self._got_cover or not self._got_backdrop):
                        self._prepareImagesAsync(updated, req_id, cancel_ev, fallback_url=fallback_art)
                else:
                    with self._lock:
                        if req_id == self._req_id:
                            self._pending_status = ""
            except Exception as e:
                print("[XStreamityPVR][LiveExtraInfo] worker error:", e)
                if not cancel_ev.is_set():
                    with self._lock:
                        if req_id == self._req_id:
                            self._pending_status = "Lookup note: {}".format(str(e)[:70])

        threading.Thread(target=_worker, daemon=True).start()

    def _should_fetch_slot(self, slot, sig_tuple):
        if not sig_tuple:
            return False
        with self._lock:
            if self._started_art_sigs.get(slot) == sig_tuple:
                return False
            self._started_art_sigs[slot] = sig_tuple
            return True

    def _prepareImagesAsync(self, info, req_id, cancel_ev, fallback_url=None):
        try:
            resamp = Image.Resampling.LANCZOS
            bilinear = Image.Resampling.BILINEAR
        except Exception:
            resamp = Image.ANTIALIAS
            bilinear = Image.BILINEAR

        ctx = self._active_ctx()
        kind_raw = str(info.get("kind") or ctx.get("media_kind_hint") or "live").lower()
        media_type = "movie" if kind_raw == "movie" else ("tv" if kind_raw in ("series", "episode") else "live")
        tmdb_id = str(info.get("tmdb_id") or ctx.get("tmdb_id_hint") or "")
        imdb_id = str(info.get("imdb_id") or ctx.get("imdb_id_hint") or "")
        title = str(info.get("display_title") or info.get("epg_title") or "")
        year = str(info.get("year") or ctx.get("year_hint") or "")
        folder = str(info.get("channel_name") or "")
        sec_name = "live_extra" if not ctx.get("disable_tv_guide") else ("movies" if media_type == "movie" else "series")

        def _publish(slot, value):
            if cancel_ev.is_set():
                return
            with self._lock:
                if req_id == self._req_id:
                    self._pending_images[slot] = value

        def _render_cover_to_slot(local_path, src_used):
            im = Image.open(local_path)
            im.load()
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            tmp_out = self._newTmp("xspvr_cov_", ".png")
            box_w, box_h = 360, 540
            ratio = min(box_w / float(max(1, im.size[0])), box_h / float(max(1, im.size[1])))
            nw = max(1, int(round(im.size[0] * ratio)))
            nh = max(1, int(round(im.size[1] * ratio)))
            if im.size != (nw, nh):
                im = im.resize((nw, nh), resamp)
            bg = Image.new("RGBA", (box_w, box_h), (16, 22, 34, 0))
            bg.paste(im, ((box_w - nw) // 2, (box_h - nh) // 2), mask=im)
            bg.save(tmp_out, "PNG", compress_level=1)
            im.close()
            self._got_cover = True
            _publish("cover", (tmp_out, src_used))

        def _render_backdrop_to_slot(local_path):
            im = Image.open(local_path)
            im.load()
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            tmp_out = self._newTmp("xspvr_bd_", ".png")
            target = (1800, 1000)
            im = im.resize(target, bilinear)
            alpha_mask = Image.new("L", target, 165)
            if self._mask2_alpha is not None:
                try:
                    alpha_mask = self._mask2_alpha.resize(target, bilinear)
                except Exception:
                    pass
            base = Image.new("RGBA", target, (13, 17, 23, 255))
            base.paste(im, (0, 0), alpha_mask)
            base.save(tmp_out, "PNG", compress_level=1)
            im.close()
            self._got_backdrop = True
            _publish("backdrop", tmp_out)

        def _render_logo_to_slot(local_path):
            im = Image.open(local_path)
            im.load()
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            tmp_out = self._newTmp("xspvr_lg_", ".png")
            box_w, box_h = 440, 120
            im.thumbnail((box_w, box_h), resamp)
            bg = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
            bg.paste(im, (box_w - im.size[0], 0), mask=im)
            bg.save(tmp_out, "PNG", compress_level=1)
            im.close()
            _publish("logo", tmp_out)

        def _proc_slot(slot, kind_s, urls, blur=False):
            sig = (slot, media_type, tmdb_id, imdb_id, title, tuple(u for u in urls if u))
            if not self._should_fetch_slot(slot, sig):
                return
            mp, _tp, src_used = self.mc.download_and_store(
                urls, kind=kind_s, media_type=media_type, tmdb_id=tmdb_id, imdb_id=imdb_id,
                title=title, year=year, section=sec_name, folder=folder,
                blur_backdrop=blur, cancel_event=cancel_ev, use_proxy=True,
            )
            if mp and os.path.isfile(mp) and not cancel_ev.is_set():
                try:
                    if slot == "cover":
                        _render_cover_to_slot(mp, src_used)
                    elif slot == "backdrop":
                        _render_backdrop_to_slot(mp)
                    else:
                        _render_logo_to_slot(mp)
                except Exception as e:
                    print("[XStreamityPVR][LiveExtraInfo] {} render error: {}".format(slot, e))

        if fallback_url:
            if not self._got_cover:
                _proc_slot("cover", "poster", [fallback_url])
            if not self._got_backdrop:
                _proc_slot("backdrop", "backdrop", [fallback_url], blur=True)
            return

        cover_candidates = [
            info.get("rpdb_poster"), info.get("cover_url"), info.get("omdb_poster"),
            info.get("imdb_poster"), info.get("fa_poster"), info.get("episode_still_url"),
            info.get("guide_icon"), info.get("picon_url"),
        ]
        bd_candidates = [
            info.get("backdrop_url"), info.get("episode_still_url"), info.get("cover_url"),
            info.get("omdb_poster"), info.get("rpdb_poster"), info.get("imdb_poster"),
            info.get("fa_poster"), info.get("guide_icon"),
        ]
        logo_candidates = [info.get("logo_url")]

        with ThreadPoolExecutor(max_workers=3) as pool:
            f1 = pool.submit(_proc_slot, "cover", "poster", cover_candidates, False)
            f2 = pool.submit(_proc_slot, "backdrop", "backdrop", bd_candidates, True)
            f3 = pool.submit(_proc_slot, "logo", "logo", logo_candidates, False)
            f1.result()
            f2.result()
            f3.result()

    def _pollTick(self):
        res = None
        status_msg = None
        imgs = {}
        extra_tl = None
        with self._lock:
            if self._pending_result is not None:
                res = self._pending_result
                self._pending_result = None
            if self._pending_status is not None:
                status_msg = self._pending_status
                self._pending_status = None
            if self._pending_images:
                imgs = dict(self._pending_images)
                self._pending_images.clear()
            if self._pending_timeline is not None:
                extra_tl = self._pending_timeline
                self._pending_timeline = None

        if extra_tl is not None and not self._hide_next_epg:
            cur_id = _event_identity(self._active_ctx())
            merged = _merge_event_timelines(self._events, extra_tl)
            if len(merged) > len(self._events):
                self._events = merged
                for i, ev in enumerate(self._events):
                    if _event_identity(ev) == cur_id:
                        self._event_index = i
                        break
                self._update_clock_and_timing(force_badge=True)

        if res is not None:
            self._current_info = res
            self._renderInfoView()

        if status_msg is not None:
            if not status_msg and self.mc.is_low_space():
                status_msg = "USB Low Space (< {} MB free) - artwork caching paused".format(int(self.mc.get_min_free_mb()))
            self["status_label"].setText(status_msg)

        for slot, val in imgs.items():
            try:
                if slot == "cover" and val[0] and os.path.isfile(val[0]):
                    self["cover_img"].instance.setPixmapFromFile(val[0])
                elif slot == "backdrop" and val and os.path.isfile(val):
                    self["backdrop_img"].instance.setPixmapFromFile(val)
                elif slot == "logo" and val and os.path.isfile(val):
                    self["logo_img"].instance.setPixmapFromFile(val)
            except Exception:
                pass

        self._update_clock_and_timing(force_badge=False)
        self._tickAutoScroll()

    def _build_combined_body(self, info, ai_tag):
        """
        Display BOTH episode-specific details AND generic series overview in the
        default view, plus distinct original broadcast EPG text (no 30-char cutoff).
        """
        kind = str(info.get("kind") or "").lower()
        ep_code = str(info.get("episode_code") or "").strip()
        ep_title = _clean_ep_display_title(info.get("episode_title"))
        ep_ov = str(info.get("episode_overview") or "").strip()
        series_ov = str(info.get("series_overview") or "").strip()
        enriched = str(info.get("enriched_desc") or "").strip()
        epg_desc = str(info.get("epg_desc") or "").strip()
        orig_desc = str(info.get("orig_epg_desc") or "").strip()
        raw_epg = orig_desc or epg_desc
        ai_ep_note = " {}".format(ai_tag) if (info.get("ai_text_used") and ai_tag and ep_ov) else ""
        ai_gen_note = " {}".format(ai_tag) if (info.get("ai_text_used") and ai_tag and not ep_ov) else ""

        is_tv_ep = (kind == "episode") or bool(ep_code or ep_title or ep_ov)
        if is_tv_ep:
            ep_label_parts = [p for p in (ep_code, ep_title) if p]
            ep_hdr = "[EPISODE: {}]{}".format(" - ".join(ep_label_parts), ai_ep_note) if ep_label_parts else "[EPISODE]{}".format(ai_ep_note)
            sections = []
            ep_primary = ep_ov or raw_epg
            if ep_primary:
                sections.append("{}\n{}".format(ep_hdr, ep_primary))
            if series_ov and not _is_redundant_text(series_ov, ep_primary):
                sections.append("[SERIES OVERVIEW]{}\n{}".format(ai_gen_note, series_ov))
            if raw_epg and not _is_redundant_text(raw_epg, "\n".join(sections)):
                sections.append("[EPG Broadcast]\n{}".format(raw_epg))

            header_txt = "Episode + Series Overview" if (ep_primary and series_ov) else ("Episode Synopsis" if ep_primary else "Series Overview")
            if info.get("ai_text_used") and ai_tag:
                header_txt += "  {}".format(ai_tag)
            return header_txt, ("\n\n".join(sections) if sections else "No description available.")

        # Movie / generic show / EPG-only
        header_txt = "Synopsis / Overview" if enriched else "Program Information"
        if info.get("ai_text_used") and ai_tag:
            header_txt += "  {}".format(ai_tag)
        body = enriched or raw_epg or "No description available."
        if enriched and raw_epg and not _is_redundant_text(raw_epg, enriched):
            body = "{}\n\n[EPG Broadcast]\n{}".format(enriched, raw_epg)
        return header_txt, body

    def _renderInfoView(self):
        info = self._current_info
        if not info:
            return

        ctx = self._active_ctx()
        if (
            not self._hide_next_epg
            and len(self._events) == 1
            and self._event_index == 0
            and info.get("next_title")
            and float(info.get("next_start_ts", 0) or 0) > 0
        ):
            nxt_item = {
                "channel_name": info.get("channel_name", ""),
                "epg_title": info.get("next_title", ""),
                "epg_desc": info.get("next_desc", ""),
                "start_ts": float(info.get("next_start_ts", 0) or 0),
                "end_ts": float(info.get("next_end_ts", 0) or 0),
                "picon_url": info.get("picon_url", ""),
                "service_refs": list(ctx.get("service_refs") or []),
            }
            self._events = _merge_event_timelines(self._events, [nxt_item])

        badges_list = list(info.get("source_badges") or [])
        ai_prov = str(info.get("ai_provider") or "").strip()
        if not ai_prov:
            for b in badges_list:
                if str(b).startswith("AI (") and str(b).endswith(")"):
                    ai_prov = str(b)[4:-1]
                    break
        is_ai = bool(info.get("_ai_verified") or ai_prov)
        ai_tag = "[AI: {}]".format(ai_prov or "LLM") if is_ai else ""
        self["ai_badge"].setText(ai_tag)

        self["badges_label"].setText(" | ".join(badges_list))
        self["artwork_caption"].setText(_format_artwork_caption(info, ctx))
        self._update_clock_and_timing(force_badge=True)

        r_map = info.get("ratings") or {}
        r_parts = []
        for k, lbl in (
            (RATING_SOURCE_IMDB, "IMDb"),
            (RATING_SOURCE_RT_CRITIC, "RT Critics"),
            (RATING_SOURCE_RT_AUDIENCE, "RT Audience"),
            (RATING_SOURCE_FA, "FilmAffinity"),
            (RATING_SOURCE_TMDB, "TMDB"),
        ):
            if r_map.get(k):
                r_parts.append("{}: {}".format(lbl, r_map[k]))
        self["ratings_label"].setText("   |   ".join(r_parts))

        facts = []
        if info.get("year"):
            facts.append(str(info["year"]))
        if info.get("genres"):
            facts.append(str(info["genres"]))
        if info.get("duration_text"):
            facts.append(str(info["duration_text"]))
        if info.get("network"):
            facts.append(str(info["network"]))
        self["facts_label"].setText("  •  ".join(facts))

        cred_parts = []
        if info.get("director"):
            cred_parts.append("Dir: {}".format(info["director"]))
        if info.get("cast"):
            cred_parts.append("Cast: {}".format(info["cast"]))
        cred_line = "   |   ".join(cred_parts)
        if len(cred_line) > 112:
            cred_line = cred_line[:109].rstrip() + "..."
        self["credits_label"].setText(cred_line)

        ep_title_clean = _clean_ep_display_title(info.get("episode_title"))
        ep_airdate = str(info.get("episode_airdate") or "").strip()
        sub_parts = []
        if info.get("episode_code"):
            sub_parts.append(info["episode_code"])
        if ep_title_clean:
            sub_parts.append(ep_title_clean)
        if ep_airdate:
            sub_parts.append(ep_airdate)
        if not sub_parts and info.get("original_title") and info.get("original_title", "").lower() != (info.get("display_title") or "").lower():
            sub_parts.append("Orig: {}".format(info["original_title"]))
        ep_subtitle_line = "  •  ".join(sub_parts)

        ai_txt_suffix = "  {}".format(ai_tag) if (info.get("ai_text_used") and ai_tag) else ""
        has_ep_and_series = bool(info.get("series_overview") and (info.get("episode_overview") or info.get("epg_desc") or info.get("orig_epg_desc")) and (info.get("kind") == "episode" or info.get("episode_code") or ep_title_clean))

        if self._view_mode == "epg":
            self["key_yellow"].setText("View: Original Info" if self._hide_next_epg else "View: Original EPG")
            self["title_label"].setText(info.get("orig_epg_title") or info.get("epg_title") or info.get("channel_name", ""))
            self["subtitle_label"].setText("Raw Catalog Metadata" if self._hide_next_epg else "Raw Broadcast / EPG Data")
            self["desc_header"].setText("Original Description")
            body = info.get("orig_epg_desc") or info.get("epg_desc") or "No description available."
        elif self._view_mode == "episode":
            self["key_yellow"].setText("View: Episode Only")
            self["title_label"].setText(info.get("display_title") or info.get("epg_title") or info.get("channel_name", ""))
            self["subtitle_label"].setText(ep_subtitle_line or "Episode Details")
            self["desc_header"].setText("Episode Synopsis" + ai_txt_suffix)
            body = info.get("episode_overview") or info.get("orig_epg_desc") or info.get("epg_desc") or "No episode description available."
        elif self._view_mode == "series" and info.get("series_overview"):
            self["key_yellow"].setText("View: Series Overview")
            self["title_label"].setText(info.get("display_title") or "")
            self["subtitle_label"].setText("Series Overview" + ("  ({})".format(info["year"]) if info.get("year") else ""))
            self["desc_header"].setText("Series Synopsis")
            body = info.get("series_overview") or ""
        else:
            self["key_yellow"].setText("View: Combined (Ep+Show)" if has_ep_and_series else "View: Enriched Info")
            self["title_label"].setText(info.get("display_title") or info.get("epg_title") or info.get("channel_name", ""))
            self["subtitle_label"].setText(ep_subtitle_line)
            hdr_txt, body = self._build_combined_body(info, ai_tag)
            self["desc_header"].setText(hdr_txt)

        self._setTextLines(body)

    def _setTextLines(self, text):
        self._all_text_lines = _wrap_text_to_lines(text, max_chars_per_line=84)
        self._current_line_offset = 0
        self._pause_at_boundary_ticks = 2
        self._last_scroll_tick = time.monotonic()
        self._updateDisplayedWindow()

    def _updateDisplayedWindow(self):
        tot = len(self._all_text_lines)
        if tot <= VISIBLE_LINES:
            visible = "\n".join(self._all_text_lines)
            self["scroll_status"].setText("")
        else:
            cur = self._current_line_offset
            visible = "\n".join(self._all_text_lines[cur : cur + VISIBLE_LINES])
            cur_p = (cur // 3) + 1
            tot_p = max(1, ((tot - VISIBLE_LINES + 2) // 3) + 1)
            if self._autoscroll_enabled and not self._autoscroll_paused_by_user:
                self["scroll_status"].setText("Auto-Rotate: ON ({}s) [Page {}/{}]  [0: Pause]".format(self._autoscroll_interval, cur_p, tot_p))
            else:
                self["scroll_status"].setText("Manual [UP/DOWN] [Page {}/{}]  [0: Auto]".format(cur_p, tot_p))

        self["desc_text"].setText(visible)

    def _tickAutoScroll(self):
        if not self._autoscroll_enabled or self._autoscroll_paused_by_user or self._autoscroll_interval <= 0:
            return
        tot = len(self._all_text_lines)
        if tot <= VISIBLE_LINES:
            return

        now = time.monotonic()
        if (now - self._last_scroll_tick) < float(self._autoscroll_interval):
            return
        self._last_scroll_tick = now

        if self._pause_at_boundary_ticks > 0:
            self._pause_at_boundary_ticks -= 1
            return

        max_offset = tot - VISIBLE_LINES
        next_offset = self._current_line_offset + 3
        if next_offset > max_offset:
            self._current_line_offset = 0
            self._pause_at_boundary_ticks = 2
        else:
            self._current_line_offset = next_offset
            if self._current_line_offset >= max_offset:
                self._pause_at_boundary_ticks = 2

        self._updateDisplayedWindow()

    def scrollUp(self):
        self._autoscroll_paused_by_user = True
        self._current_line_offset = max(0, self._current_line_offset - 3)
        self._updateDisplayedWindow()

    def scrollDown(self):
        self._autoscroll_paused_by_user = True
        max_offset = max(0, len(self._all_text_lines) - VISIBLE_LINES)
        self._current_line_offset = min(max_offset, self._current_line_offset + 3)
        self._updateDisplayedWindow()

    def toggleAutoScroll(self):
        if self._autoscroll_interval <= 0:
            self._autoscroll_interval = 6
        if self._autoscroll_paused_by_user or not self._autoscroll_enabled:
            self._autoscroll_enabled = True
            self._autoscroll_paused_by_user = False
            self._last_scroll_tick = time.monotonic()
            self._pause_at_boundary_ticks = 0
        else:
            self._autoscroll_enabled = False
        self._updateDisplayedWindow()

    def confirmPurgeAndRefresh(self):
        ctx = self._active_ctx()
        ch = str(ctx.get("channel_name", "Live TV")).strip()
        title = ""
        if self._current_info:
            title = str(self._current_info.get("display_title") or self._current_info.get("epg_title") or "").strip()
        if not title:
            title = str(ctx.get("epg_title", "") or ch).strip()

        msg = (
            "Purge cached Extra Info & artwork (poster/backdrop/logo) for this entry and re-fetch from scratch?\n\n"
            "Source: {}\n"
            "Title: {}"
        ).format(ch, title)

        self.session.openWithCallback(self._onPurgeConfirmed, MessageBox, msg, MessageBox.TYPE_YESNO, default=False)

    def _onPurgeConfirmed(self, answer):
        if not answer:
            return
        ctx = self._active_ctx()
        self._enricher.purge_entry(ctx, current_info=self._current_info)
        self._manual_query = None
        self._loadDefaultArt()
        self._startLookup(force_refresh=True)

    def cycleViewMode(self):
        if not self._current_info:
            return
        info = self._current_info
        ep_title_clean = _clean_ep_display_title(info.get("episode_title"))
        is_tv_ep = (info.get("kind") == "episode") or bool(info.get("episode_code") or ep_title_clean or info.get("episode_overview"))
        modes = ["enriched"]
        if is_tv_ep and info.get("series_overview"):
            modes.append("episode")
        if info.get("series_overview") and is_tv_ep:
            modes.append("series")
        modes.append("epg")
        idx = modes.index(self._view_mode) if self._view_mode in modes else 0
        self._view_mode = modes[(idx + 1) % len(modes)]
        self._renderInfoView()

    def _navigate_to_index(self, new_idx):
        self._event_index = new_idx
        self._manual_query = None
        self._cancel_event.set()
        self._req_id += 1
        with self._lock:
            self._pending_result = None
            self._pending_status = None
            self._pending_images.clear()
            self._started_art_sigs = {}
        self._current_info = None
        self._got_cover = False
        self._got_backdrop = False
        self._view_mode = "enriched"
        self._loadDefaultArt()
        self._renderImmediateBase(self._active_ctx())
        try:
            self._nav_debounce_timer.stop()
        except Exception:
            pass
        self._nav_debounce_timer.start(250, True)

    def jumpToNow(self):
        if self._hide_next_epg or len(self._events) <= 1:
            return
        now_idx = self._find_now_index()
        if self._event_index == now_idx:
            self["status_label"].setText("Already on current NOW event ({}/{}).".format(now_idx + 1, len(self._events)))
            return
        self._navigate_to_index(now_idx)

    def jumpToFirst(self):
        if self._hide_next_epg or len(self._events) <= 1:
            return
        if self._event_index == 0:
            self["status_label"].setText("Already on first event (1/{}).".format(len(self._events)))
            return
        self._navigate_to_index(0)

    def showPrevProgram(self):
        if self._hide_next_epg or self._event_index <= 0:
            return
        self._navigate_to_index(self._event_index - 1)

    def showNextProgram(self):
        if self._hide_next_epg:
            return
        if self._event_index + 1 >= len(self._events):
            self.session.open(
                MessageBox,
                "End of available EPG schedule for this channel ({}/{}).".format(self._event_index + 1, len(self._events)),
                MessageBox.TYPE_INFO,
                timeout=2,
            )
            return
        self._navigate_to_index(self._event_index + 1)

    def openManualSearch(self):
        cur_t = ""
        if self._current_info:
            cur_t = self._current_info.get("display_title") or self._current_info.get("epg_title") or ""
        elif self._active_ctx().get("epg_title"):
            cur_t = self._active_ctx()["epg_title"]
        self.session.openWithCallback(
            self._onManualQuery,
            VirtualKeyBoard,
            title="Search Movie / Series / Program Title",
            text=str(cur_t),
        )

    def _onManualQuery(self, q=None):
        if q is None:
            return
        q = str(q).strip()
        if len(q) < 2:
            return
        self._manual_query = q
        self._loadDefaultArt()
        self._startLookup(force_refresh=True)

    def triggerRecord(self):
        if callable(self.on_record_callback):
            info = self._current_info or self._active_ctx()
            self.on_record_callback(info, self._is_future_event(info))

    def closeScreen(self):
        self.close()
# EOF