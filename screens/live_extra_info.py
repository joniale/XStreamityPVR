# -*- coding: utf-8 -*-
from concurrent.futures import ThreadPoolExecutor
import io
import os
import socket
import tempfile
import threading
import time
from datetime import datetime
from urllib.parse import quote, urlparse

import requests
from PIL import Image, ImageEnhance, ImageFilter
import urllib3.util.connection as urllib3_cn

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.ProgressBar import ProgressBar
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.VirtualKeyBoard import VirtualKeyBoard
from enigma import eTimer

from ..core.live_epg_enricher import LiveEPGEnricher
from ..core.pvr_config import (
    ETC_DIR,
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    get_setting,
)
from ..plugin import common_path, dir_tmp, skin_directory

try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
_WIKI_UA = "XStreamityPVR/1.0 (https://github.com/joniale/XStreamityPVR; Enigma2 OpenViX)"

# Visible lines fit inside the description box area
VISIBLE_LINES = 9

# Hosts that timed out directly (e.g. VPN blocking non-Cloudflare IPs) are proxied via wsrv.nl immediately
_DIRECT_TIMEOUT_HOSTS = set()
_HOST_LOCK = threading.Lock()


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


def _build_wsrv_proxy_url(url, out_fmt="jpg"):
    no_scheme = url.split("://", 1)[1] if "://" in url else url
    return "https://wsrv.nl/?url={}&output={}".format(quote(no_scheme, safe="/:"), out_fmt)


class LiveExtraInfoScreen(Screen):
    """
    Two-phase progressive Live TV EPG & TV-Magazine Information Panel:
    - Shows clear AI badge tag whenever AI Assistant identified or generated info
    - Runs AI and deterministic metadata in parallel with progressive UI updates
    - [1 / MENU] prompts confirmation to purge this channel/show entry and re-fetch from scratch
    - Works identically inside XStreamityPVR and OpenViX hooks
    """

    skin = """
    <screen name="XStreamityPVR_LiveExtraInfo" position="0,0" size="1920,1080" backgroundColor="#000a0e14" flags="wfNoBorder" zPosition="12">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#000d1117" zPosition="0" />
        <widget name="backdrop_img" position="60,40" size="1800,1000" zPosition="1" transparent="1" alphatest="blend" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#001f6feb" zPosition="2" />

        <!-- Top Header: Channel, Time Slot, Progress, AI Tag, Status -->
        <widget name="channel_label" position="100,66" size="1020,48" font="Regular;34" foregroundColor="#58a6ff" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="slot_badge" position="100,118" size="560,36" font="Regular;24" foregroundColor="#3fb950" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="progress" position="680,128" size="420,14" backgroundColor="#0021262d" foregroundColor="#2ea043" zPosition="3" />
        <widget name="ai_badge" position="1115,120" size="250,34" font="Regular;22" foregroundColor="#d2a8ff" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />
        <widget name="status_label" position="100,158" size="1020,30" font="Regular;21" foregroundColor="#d29922" backgroundColor="#100d1117" transparent="1" zPosition="3" />

        <!-- Top-Right Logo & Source Badges -->
        <widget name="logo_img" position="1380,62" size="440,120" zPosition="3" transparent="1" alphatest="blend" />
        <widget name="badges_label" position="1160,186" size="660,30" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />

        <eLabel position="100,224" size="1720,2" backgroundColor="#0030363d" zPosition="3" />

        <!-- Bottom-Left Artwork Card (Movie Poster / Episode Still / Show Photo / Picon) -->
        <eLabel position="100,252" size="376,556" backgroundColor="#00161b22" zPosition="2" />
        <widget name="cover_img" position="108,260" size="360,540" zPosition="3" transparent="1" alphatest="blend" />
        <widget name="artwork_caption" position="100,816" size="376,34" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#100d1117" halign="center" transparent="1" zPosition="3" />

        <!-- Center Content Area: Title, Episode, Ratings, Facts, Credits, Auto-Scrolling Overview -->
        <widget name="title_label" position="516,246" size="1304,52" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="subtitle_label" position="516,302" size="1304,38" font="Regular;27" foregroundColor="#ffd33d" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="ratings_label" position="516,346" size="1304,36" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="facts_label" position="516,386" size="1304,34" font="Regular;23" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="credits_label" position="516,424" size="1304,34" font="Regular;22" foregroundColor="#79c0ff" backgroundColor="#100d1117" transparent="1" zPosition="3" />

        <eLabel position="516,466" size="1304,2" backgroundColor="#0030363d" zPosition="3" />
        <widget name="desc_header" position="516,474" size="900,32" font="Regular;22" foregroundColor="#d29922" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="scroll_status" position="1420,474" size="400,32" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />

        <widget name="desc_text" position="516,514" size="1304,336" font="Regular;26" foregroundColor="#e6edf3" backgroundColor="#000d1117" transparent="1" zPosition="5" />

        <!-- Bottom Bar: Next Program + Color Shortcuts -->
        <eLabel position="100,866" size="1720,2" backgroundColor="#0030363d" zPosition="3" />
        <widget name="next_label" position="100,876" size="1720,36" font="Regular;23" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="hint_bar" position="100,916" size="1720,30" font="Regular;20" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />

        <widget name="key_red" position="100,960" size="300,52" font="Regular;27" foregroundColor="#ff7b72" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />
        <widget name="key_green" position="420,960" size="430,52" font="Regular;27" foregroundColor="#3fb950" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />
        <widget name="key_yellow" position="870,960" size="470,52" font="Regular;27" foregroundColor="#d29922" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />
        <widget name="key_blue" position="1360,960" size="460,52" font="Regular;27" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="right" valign="center" transparent="1" zPosition="3" />
    </screen>
    """

    def __init__(self, session, now_context, next_context=None, on_record_callback=None):
        Screen.__init__(self, session)
        self.session = session
        self.now_context = dict(now_context or {})
        self.next_context = dict(next_context) if next_context else None
        self.on_record_callback = on_record_callback

        self._showing_next = False
        self._view_mode = "enriched"  # "enriched" | "series" | "epg"
        self._manual_query = None

        self._enricher = LiveEPGEnricher.get_instance()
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
        self["slot_badge"] = Label("NOW AIRING")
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
        self["hint_bar"] = Label(
            "UP/DOWN: Scroll | LEFT/RIGHT: Now/Next | 0: Auto-Rotate | 1/MENU: Purge & Refresh Entry | YELLOW: View | BLUE: Search"
        )

        self["key_red"] = Label("Close")
        self["key_green"] = Label("Record / Timer" if self.on_record_callback else "")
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
                "left": self.showNowProgram,
                "right": self.showNextProgram,
                "0": self.toggleAutoScroll,
                "ok": self.toggleAutoScroll,
                "1": self.confirmPurgeAndRefresh,
                "menu": self.confirmPurgeAndRefresh,
            },
            -2,
        )

        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._pollTick)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._onCloseCleanup)

    def _load_mask2_alpha(self):
        try:
            mp = os.path.join(skin_directory, "common", "mask2.png")
            if os.path.isfile(mp):
                im = Image.open(mp)
                im.load()
                if im.mode in ("RGBA", "LA"):
                    alpha = im.split()[-1]
                else:
                    alpha = im.convert("L")
                im.close()
                return alpha
        except Exception:
            pass
        return None

    def _onReady(self):
        self.setTitle("Live TV Extra EPG Info")
        self._loadDefaultArt()
        self._startLookup()
        self._poll_timer.start(200, False)

    def _onCloseCleanup(self):
        self._cancel_event.set()
        try:
            self._poll_timer.stop()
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
        if self._showing_next and self.next_context:
            return self.next_context
        return self.now_context

    def _renderImmediateBase(self, ctx):
        ch = str(ctx.get("channel_name", "Live TV")).strip()
        epg_t = str(ctx.get("epg_title", "") or "").strip()
        epg_d = str(ctx.get("epg_desc", "") or "").strip()
        s_ts = float(ctx.get("start_ts", 0) or 0)
        e_ts = float(ctx.get("end_ts", 0) or 0)

        self["channel_label"].setText(ch)
        self["ai_badge"].setText("")
        tag = "UP NEXT" if self._showing_next else "NOW AIRING"
        if s_ts > 0 and e_ts > s_ts:
            t1 = datetime.fromtimestamp(s_ts).strftime("%H:%M")
            t2 = datetime.fromtimestamp(e_ts).strftime("%H:%M")
            self["slot_badge"].setText("{}  |  {} - {}".format(tag, t1, t2))
            if not self._showing_next:
                now = time.time()
                pct = int(max(0, min(100, ((now - s_ts) * 100.0) / max(1.0, e_ts - s_ts))))
                self["progress"].setValue(pct)
                self["progress"].show()
            else:
                self["progress"].hide()
        else:
            self["slot_badge"].setText(tag)
            self["progress"].hide()

        self["title_label"].setText(epg_t or ch)
        self["subtitle_label"].setText("")
        self["ratings_label"].setText("")
        self["facts_label"].setText("")
        self["credits_label"].setText("")
        self["badges_label"].setText("Loading...")
        self["status_label"].setText("Looking up AI, Cinemeta, TMDB, TVMaze & TV Guides...")
        self._setTextLines(epg_d or "Searching program information...")
        self._updateNextFooter(ctx)

    def _updateNextFooter(self, info):
        nt = str(info.get("next_title", "") or "").strip()
        ns = float(info.get("next_start_ts", 0) or 0)
        ne = float(info.get("next_end_ts", 0) or 0)
        if self._showing_next:
            self["next_label"].setText("Press LEFT to return to NOW AIRING")
        elif nt:
            t_str = ""
            if ns > 0 and ne > ns:
                t_str = "{} - {}  ".format(
                    datetime.fromtimestamp(ns).strftime("%H:%M"),
                    datetime.fromtimestamp(ne).strftime("%H:%M"),
                )
            self["next_label"].setText("Up Next: {}{}  (Press RIGHT to inspect)".format(t_str, nt))
        else:
            self["next_label"].setText("No upcoming EPG event cached")

    def _startLookup(self, force_refresh=False):
        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._req_id += 1
        req_id = self._req_id
        cancel_ev = self._cancel_event

        ctx = self._active_ctx()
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
            threading.Thread(
                target=self._prepareImagesAsync,
                args=(p_info, req_id, cancel_ev),
                daemon=True,
            ).start()

        def _worker():
            try:
                info, is_complete = self._enricher.enrich_fast(
                    ctx,
                    manual_query=self._manual_query,
                    cancel_event=cancel_ev,
                    force_refresh=force_refresh,
                    status_cb=_status,
                    allow_ai=True,
                    partial_cb=_partial,
                )
                if cancel_ev.is_set() or info is None:
                    return
                with self._lock:
                    if req_id == self._req_id:
                        self._pending_result = info
                        self._pending_status = "" if is_complete else "Loading artwork & FilmAffinity ratings..."

                img_thread = threading.Thread(
                    target=self._prepareImagesAsync,
                    args=(info, req_id, cancel_ev),
                    daemon=True,
                )
                img_thread.start()

                if not is_complete and not cancel_ev.is_set():
                    updated = self._enricher.enrich_slow_extras(info, cancel_event=cancel_ev)
                    if cancel_ev.is_set() or updated is None:
                        return
                    with self._lock:
                        if req_id == self._req_id:
                            self._pending_result = updated
                            self._pending_status = ""
                    if updated.get("fa_poster") and (not self._got_cover or not self._got_backdrop):
                        self._prepareImagesAsync(updated, req_id, cancel_ev, fallback_url=updated["fa_poster"])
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

    def _download_and_decode_image(self, candidate_urls, cancel_ev, out_fmt="jpg"):
        sess = requests.Session()
        seen = set()
        try:
            for u in candidate_urls:
                if not u or cancel_ev.is_set():
                    continue
                s = str(u).strip()
                if not s or s in seen:
                    continue
                seen.add(s)

                raw = None
                src_label = s

                if os.path.isfile(s):
                    try:
                        with open(s, "rb") as f:
                            raw = f.read()
                    except Exception:
                        raw = None
                elif s.startswith(("http://", "https://")):
                    ua = _WIKI_UA if ("wikimedia.org" in s or "wikipedia.org" in s) else _UA
                    host = (urlparse(s).hostname or "").lower()
                    with _HOST_LOCK:
                        skip_direct = (host in _DIRECT_TIMEOUT_HOSTS) and (host != "wsrv.nl")

                    if not skip_direct:
                        try:
                            r = sess.get(s, headers={"User-Agent": ua}, timeout=(1.2, 4.0), verify=False)
                            if r.status_code == 200 and len(r.content) > 512:
                                raw = r.content
                            r.close()
                        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                            if host:
                                with _HOST_LOCK:
                                    _DIRECT_TIMEOUT_HOSTS.add(host)
                            raw = None
                        except Exception:
                            raw = None

                    if not raw and host != "wsrv.nl" and not cancel_ev.is_set():
                        try:
                            proxy_u = _build_wsrv_proxy_url(s, out_fmt=out_fmt)
                            rp = sess.get(proxy_u, headers={"User-Agent": _UA}, timeout=(3.0, 5.5), verify=False)
                            if rp.status_code == 200 and len(rp.content) > 512:
                                raw = rp.content
                            rp.close()
                        except Exception:
                            raw = None

                if not raw or cancel_ev.is_set():
                    continue

                try:
                    im = Image.open(io.BytesIO(raw))
                    im.load()
                    if im.size[0] < 8 or im.size[1] < 8:
                        im.close()
                        continue
                    return im.convert("RGBA"), src_label
                except Exception as e:
                    print("[XStreamityPVR][LiveExtraInfo] Image decode error {}: {}".format(s, e))
                    continue
        finally:
            try:
                sess.close()
            except Exception:
                pass

        return None, ""

    def _should_fetch_slot(self, slot, urls):
        sig = tuple(str(u).strip() for u in urls if u)
        if not sig:
            return False
        with self._lock:
            prev = self._started_art_sigs.get(slot)
            if prev == sig:
                return False
            self._started_art_sigs[slot] = sig
            return True

    def _prepareImagesAsync(self, info, req_id, cancel_ev, fallback_url=None):
        try:
            resamp = Image.Resampling.LANCZOS
            bilinear = Image.Resampling.BILINEAR
        except Exception:
            resamp = Image.ANTIALIAS
            bilinear = Image.BILINEAR

        def _publish(slot, value):
            if cancel_ev.is_set():
                return
            with self._lock:
                if req_id == self._req_id:
                    self._pending_images[slot] = value

        def _proc_cover(urls):
            if not self._should_fetch_slot("cover", urls):
                return
            im, src_used = self._download_and_decode_image(urls, cancel_ev, out_fmt="jpg")
            if im is None or cancel_ev.is_set():
                return
            try:
                tmp_out = self._newTmp("xspvr_cov_", ".png")
                box_w, box_h = 360, 540
                ratio = min(box_w / float(max(1, im.size[0])), box_h / float(max(1, im.size[1])))
                nw = max(1, int(round(im.size[0] * ratio)))
                nh = max(1, int(round(im.size[1] * ratio)))
                if im.size != (nw, nh):
                    im = im.resize((nw, nh), resamp)
                bg = Image.new("RGBA", (box_w, box_h), (16, 22, 34, 0))
                left = (box_w - nw) // 2
                top = (box_h - nh) // 2
                bg.paste(im, (left, top), mask=im)
                bg.save(tmp_out, "PNG", compress_level=1)
                im.close()
                self._got_cover = True
                _publish("cover", (tmp_out, src_used))
            except Exception as e:
                print("[XStreamityPVR][LiveExtraInfo] Cover render error:", e)

        def _proc_backdrop(urls):
            if not self._should_fetch_slot("backdrop", urls):
                return
            im, _src_used = self._download_and_decode_image(urls, cancel_ev, out_fmt="jpg")
            if im is None or cancel_ev.is_set():
                return
            try:
                tmp_out = self._newTmp("xspvr_bd_", ".png")
                small_w, small_h = 450, 250
                target = (1800, 1000)
                ratio = max(small_w / float(max(1, im.size[0])), small_h / float(max(1, im.size[1])))
                nw = max(small_w, int(im.size[0] * ratio))
                nh = max(small_h, int(im.size[1] * ratio))
                im = im.resize((nw, nh), bilinear)
                left = (nw - small_w) // 2
                top = (nh - small_h) // 2
                im = im.crop((left, top, left + small_w, top + small_h))
                im = im.filter(ImageFilter.GaussianBlur(radius=4))
                im = ImageEnhance.Brightness(im).enhance(0.45)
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
            except Exception as e:
                print("[XStreamityPVR][LiveExtraInfo] Backdrop render error:", e)

        def _proc_logo(urls):
            if not self._should_fetch_slot("logo", urls):
                return
            im, _src_used = self._download_and_decode_image(urls, cancel_ev, out_fmt="png")
            if im is None or cancel_ev.is_set():
                return
            try:
                tmp_out = self._newTmp("xspvr_lg_", ".png")
                box_w, box_h = 440, 120
                im.thumbnail((box_w, box_h), resamp)
                bg = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
                left = box_w - im.size[0]
                top = 0
                bg.paste(im, (left, top), mask=im)
                bg.save(tmp_out, "PNG", compress_level=1)
                im.close()
                _publish("logo", tmp_out)
            except Exception as e:
                print("[XStreamityPVR][LiveExtraInfo] Logo render error:", e)

        if fallback_url:
            if not self._got_cover:
                _proc_cover([fallback_url])
            if not self._got_backdrop:
                _proc_backdrop([fallback_url])
            return

        cover_candidates = [
            info.get("rpdb_poster"),
            info.get("cover_url"),
            info.get("imdb_poster"),
            info.get("fa_poster"),
            info.get("episode_still_url"),
            info.get("guide_icon"),
            info.get("picon_url"),
        ]
        bd_candidates = [
            info.get("backdrop_url"),
            info.get("episode_still_url"),
            info.get("cover_url"),
            info.get("rpdb_poster"),
            info.get("imdb_poster"),
            info.get("fa_poster"),
            info.get("guide_icon"),
        ]
        logo_candidates = [
            info.get("logo_url"),
        ]

        with ThreadPoolExecutor(max_workers=3) as pool:
            f1 = pool.submit(_proc_cover, cover_candidates)
            f2 = pool.submit(_proc_backdrop, bd_candidates)
            f3 = pool.submit(_proc_logo, logo_candidates)
            f1.result()
            f2.result()
            f3.result()

    def _pollTick(self):
        res = None
        status_msg = None
        imgs = {}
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

        if res is not None:
            self._current_info = res
            self._renderInfoView()

        if status_msg is not None:
            self["status_label"].setText(status_msg)

        for slot, val in imgs.items():
            if slot == "cover":
                path, src_used = val
                if path and os.path.isfile(path):
                    try:
                        self["cover_img"].instance.setPixmapFromFile(path)
                        if "ratingposterdb" in src_used:
                            self["artwork_caption"].setText("IMDb / RPDB Poster")
                        elif "pics.filmaffinity" in src_used:
                            self["artwork_caption"].setText("FilmAffinity Poster")
                        elif "media-amazon" in src_used:
                            self["artwork_caption"].setText("IMDb Poster")
                        elif "image.tmdb.org" in src_used:
                            self["artwork_caption"].setText("TMDB Poster")
                        elif "tvmaze" in src_used:
                            self["artwork_caption"].setText("TVMaze Poster")
                        elif "metahub" in src_used:
                            self["artwork_caption"].setText("Cinemeta Poster")
                        elif "wikimedia" in src_used or "wikipedia" in src_used:
                            self["artwork_caption"].setText("Wikipedia Photo")
                        elif "sincroguia" in src_used or "movistar" in src_used:
                            self["artwork_caption"].setText("TV Guide / Magazine Photo")
                        else:
                            self["artwork_caption"].setText("Channel / Program Artwork")
                    except Exception:
                        pass
            elif slot == "backdrop" and val and os.path.isfile(val):
                try:
                    self["backdrop_img"].instance.setPixmapFromFile(val)
                except Exception:
                    pass
            elif slot == "logo" and val and os.path.isfile(val):
                try:
                    self["logo_img"].instance.setPixmapFromFile(val)
                except Exception:
                    pass

        self._tickAutoScroll()

    def _renderInfoView(self):
        info = self._current_info
        if not info:
            return

        if not self._showing_next and not self.next_context and info.get("next_title"):
            self.next_context = {
                "channel_name": info.get("channel_name", ""),
                "epg_title": info.get("next_title", ""),
                "epg_desc": info.get("next_desc", ""),
                "start_ts": info.get("next_start_ts", 0),
                "end_ts": info.get("next_end_ts", 0),
                "picon_url": info.get("picon_url", ""),
            }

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

        self["badges_label"].setText("  |  ".join(badges_list))

        s_ts = float(info.get("start_ts", 0) or 0)
        e_ts = float(info.get("end_ts", 0) or 0)
        tag = "UP NEXT" if self._showing_next else "NOW AIRING"
        if s_ts > 0 and e_ts > s_ts:
            t1 = datetime.fromtimestamp(s_ts).strftime("%H:%M")
            t2 = datetime.fromtimestamp(e_ts).strftime("%H:%M")
            self["slot_badge"].setText("{}  |  {} - {}".format(tag, t1, t2))
            if not self._showing_next:
                now = time.time()
                pct = int(max(0, min(100, ((now - s_ts) * 100.0) / max(1.0, e_ts - s_ts))))
                self["progress"].setValue(pct)
                self["progress"].show()
            else:
                self["progress"].hide()
        else:
            self["slot_badge"].setText(tag)
            self["progress"].hide()

        self._updateNextFooter(info)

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
        self["credits_label"].setText("   |   ".join(cred_parts)[:140])

        ai_txt_suffix = "  {}".format(ai_tag) if (info.get("ai_text_used") and ai_tag) else ""

        if self._view_mode == "epg":
            self["key_yellow"].setText("View: Original EPG")
            self["title_label"].setText(info.get("orig_epg_title") or info.get("epg_title") or info.get("channel_name", ""))
            self["subtitle_label"].setText("Raw Broadcast / EPG Data")
            self["desc_header"].setText("Broadcast EPG Description")
            body = info.get("orig_epg_desc") or info.get("epg_desc") or "No EPG description available."
        elif self._view_mode == "series" and info.get("series_overview"):
            self["key_yellow"].setText("View: Series Overview")
            self["title_label"].setText(info.get("display_title") or "")
            self["subtitle_label"].setText("Series Overview" + ("  ({})".format(info["year"]) if info.get("year") else ""))
            self["desc_header"].setText("Series Synopsis")
            body = info.get("series_overview") or ""
        else:
            self["key_yellow"].setText("View: Enriched Info")
            self["title_label"].setText(info.get("display_title") or info.get("epg_title") or info.get("channel_name", ""))
            sub_parts = []
            if info.get("episode_code"):
                sub_parts.append(info["episode_code"])
            if info.get("episode_title"):
                sub_parts.append(info["episode_title"])
            elif info.get("original_title") and info.get("original_title", "").lower() != (info.get("display_title") or "").lower():
                sub_parts.append("Orig: {}".format(info["original_title"]))
            self["subtitle_label"].setText("  •  ".join(sub_parts))

            if info.get("kind") == "episode" and info.get("episode_overview"):
                self["desc_header"].setText("Episode Synopsis" + ai_txt_suffix)
            elif info.get("enriched_desc"):
                self["desc_header"].setText("Synopsis / Overview" + ai_txt_suffix)
            else:
                self["desc_header"].setText("Program Information" + ai_txt_suffix)

            body = info.get("enriched_desc") or info.get("epg_desc") or "No description available for this broadcast."
            if info.get("enriched_desc") and info.get("epg_desc") and info["enriched_desc"] != info["epg_desc"]:
                if len(info["epg_desc"]) > 30 and info["epg_desc"][:30].lower() not in info["enriched_desc"].lower():
                    body = "{}\n\n[TV Guide / EPG]: {}".format(info["enriched_desc"], info["epg_desc"])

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
            page_lines = self._all_text_lines[cur : cur + VISIBLE_LINES]
            visible = "\n".join(page_lines)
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
            "Purge cached Extra EPG & artwork for this entry and re-fetch from scratch?\n\n"
            "Channel: {}\n"
            "Program: {}"
        ).format(ch, title)

        self.session.openWithCallback(
            self._onPurgeConfirmed,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=False,
        )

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
        modes = ["enriched"]
        if self._current_info.get("series_overview") and self._current_info.get("kind") == "episode":
            modes.append("series")
        modes.append("epg")
        idx = modes.index(self._view_mode) if self._view_mode in modes else 0
        self._view_mode = modes[(idx + 1) % len(modes)]
        self._renderInfoView()

    def showNowProgram(self):
        if not self._showing_next:
            return
        self._showing_next = False
        self._manual_query = None
        self._loadDefaultArt()
        self._startLookup()

    def showNextProgram(self):
        if self._showing_next:
            return
        if not self.next_context or not self.next_context.get("epg_title"):
            self.session.open(MessageBox, "No upcoming program EPG is available for this channel.", MessageBox.TYPE_INFO, timeout=3)
            return
        self._showing_next = True
        self._manual_query = None
        self._loadDefaultArt()
        self._startLookup()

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
            self.on_record_callback(info, self._showing_next)

    def closeScreen(self):
        self.close()