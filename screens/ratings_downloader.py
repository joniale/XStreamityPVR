# -*- coding: utf-8 -*-
import re
import threading

import requests
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Components.ProgressBar import ProgressBar
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from ..core.ratings_manager import RatingsManager


def _fmt_eta(sec):
    sec = int(sec or 0)
    if sec <= 0:
        return "--:--"
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return "{:d}h {:02d}m".format(h, m)
    return "{:02d}:{:02d}".format(m, s)


class RatingsHUDOverlay(Screen):
    # Placed cleanly between main_title (<=1120) and RecIndicatorOverlay (1510..1880)
    skin = """
    <screen name="XStreamityPVR_RatingsHUD" position="1130,12" size="370,46" backgroundColor="#000d1117" flags="wfNoBorder" zPosition="25">
        <eLabel position="0,0" size="370,2" backgroundColor="#1f6feb" zPosition="1" />
        <eLabel position="0,44" size="370,2" backgroundColor="#1f6feb" zPosition="1" />
        <widget name="hud_text" position="8,4" size="354,38" font="Regular;20" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self["hud_text"] = Label("★ Ratings: In progress...")

    def updateText(self, text):
        try:
            self["hud_text"].setText(str(text))
        except Exception:
            pass


class RatingsDownloaderScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_RatingsDownloader" position="260,210" size="1400,640" backgroundColor="#000d1117" flags="wfNoBorder" zPosition="20">
        <eLabel position="0,0" size="1400,6" backgroundColor="#1f6feb" zPosition="1" />
        <eLabel position="0,634" size="1400,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="header" position="45,26" size="1310,50" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="category_label" position="45,84" size="1310,42" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />

        <widget name="counter_label" position="45,145" size="1310,55" font="Regular;36" foregroundColor="#3fb950" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="progress" position="120,216" size="1160,26" backgroundColor="#0021262d" foregroundColor="#2ea043" zPosition="2" />

        <widget name="current_label" position="45,265" size="1310,42" font="Regular;26" foregroundColor="#e6edf3" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="latest_label" position="45,318" size="1310,42" font="Regular;24" foregroundColor="#d29922" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="sources_label" position="45,372" size="1310,42" font="Regular;23" foregroundColor="#8b949e" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />

        <eLabel position="45,432" size="1310,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="bg_hint" position="45,448" size="1310,38" font="Regular;23" foregroundColor="#3fb950" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />

        <eLabel position="45,498" size="1310,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="60,530" size="400,60" font="Regular;26" foregroundColor="#ff7b72" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="820,530" size="520,60" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, items, media_type="movie", category_name="", force_refetch=False, require_genres=False, include_scrapers=True):
        Screen.__init__(self, session)
        self.session = session
        self.media_items = list(items or [])
        self.media_type = media_type
        self.category_name = str(category_name or "Category").strip()
        self.force_refetch = bool(force_refetch)
        self.require_genres = bool(require_genres)
        self.include_scrapers = bool(include_scrapers)
        self.mgr = RatingsManager.get_instance()
        self._closing = False
        self._minimized = False

        mode_str = "FULL 4-Source Adaptive" if self.include_scrapers else "FAST 20x Parallel (TMDB + Genres + IMDb)"
        self["header"] = Label("Downloading Ratings & Genres ({})".format(mode_str))
        self["category_label"] = Label(
            "{}  |  {} items  (0 IPTV connections used)".format(self.category_name, len(self.media_items))
        )
        self["counter_label"] = Label("0 / {} (0%)".format(len(self.media_items)))
        self["progress"] = ProgressBar()
        self["progress"].setValue(0)
        self["current_label"] = Label("Initializing USB cache & parallel workers...")
        self["latest_label"] = Label("Sources: TMDB (Genres + Score) + IMDb" + (" + RT + FilmAffinity" if self.include_scrapers else ""))
        self["sources_label"] = Label("ETA: --:--")
        self["bg_hint"] = Label("Press BLUE or [2] to minimize to background HUD (press [2] again anytime to restore)")

        self["key_red"] = Label("Cancel & Stop")
        self["key_blue"] = Label("Minimize [BLUE / 2]")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions"],
            {
                "cancel": self.cancelJob,
                "red": self.cancelJob,
                "blue": self.minimizeJob,
                "2": self.minimizeJob,
            },
            -2,
        )

        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._poll)
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Downloading Ratings & Genres")
        job = self.mgr.active_job
        if job is None or not job.is_active() or job.items != self.media_items:
            job = self.mgr.start_batch_job(
                self.media_items,
                self.media_type,
                category_name=self.category_name,
                force_refetch=self.force_refetch,
                require_genres=self.require_genres,
                include_scrapers=self.include_scrapers,
            )
        else:
            self.mgr.hide_hud()
        self._poll_timer.start(350, False)

    def _cleanupTimer(self):
        try:
            self._poll_timer.stop()
        except Exception:
            pass

    def _poll(self):
        if self._closing:
            return
        job = self.mgr.active_job
        if job is None:
            self._cleanupTimer()
            self._safeClose(None)
            return

        snap = job.get_snapshot()
        tot = max(1, snap["total"])
        done = snap["done"]
        pct = int((done * 100.0) / float(tot))

        self["counter_label"].setText(
            "{} / {} ({}%)  |  Cached: {}  |  Fetched: {}".format(
                done, snap["total"], pct, snap["cached_hits"], snap["fetched"]
            )
        )
        self["progress"].setValue(max(0, min(100, pct)))

        if snap["current_title"]:
            self["current_label"].setText("Fetching: {}".format(snap["current_title"][:65]))

        if snap["last_preview"]:
            self["latest_label"].setText(snap["last_preview"])

        w_cnt = snap.get("workers", 20)
        self["sources_label"].setText(
            "ETA: {}  |  TMDB/IMDb: {}x  |  RT: {}  |  FilmAffinity: {}  |  Miss: {}".format(
                _fmt_eta(snap["eta_sec"]), w_cnt, snap["rt_mode"], snap["fa_mode"], snap["errors"]
            )
        )

        if snap["finished"]:
            self._cleanupTimer()
            self.mgr.hide_hud()
            self._safeClose({
                "cancelled": bool(snap["cancelled"]),
                "minimized": False,
                "total": snap["total"],
                "done": done,
                "fetched": snap["fetched"],
                "cached": snap["cached_hits"],
            })

    def minimizeJob(self):
        if self._closing:
            return
        self._minimized = True
        self._cleanupTimer()
        self.mgr.start_background_hud(self.session)
        self._safeClose({"minimized": True})

    def cancelJob(self):
        if self._closing:
            return
        self._cleanupTimer()
        self.mgr.cancel_active_job()
        self._safeClose({"cancelled": True})

    def _safeClose(self, payload):
        if not self._closing:
            self._closing = True
            self.close(payload)


class RatingsCategorySelectScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_RatingsCategorySelect" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="title" position="110,75" size="1150,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="counter" position="1270,75" size="540,60" font="Regular;30" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;26" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="cat_list" position="110,220" size="1700,665" font="Regular;28" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="340,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="470,930" size="440,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="930,930" size="440,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1390,930" size="420,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, categories, media_type="movie", title_text="", subtitle_text="", green_label=""):
        Screen.__init__(self, session)
        self.session = session
        self.categories = list(categories or [])
        self.media_type = media_type
        self.selected = set()

        lbl = "VOD Categories" if media_type == "movie" else "Series Categories"
        self["title"] = Label(title_text or "Select {} for Ratings Crawl".format(lbl))
        self["counter"] = Label("0 selected")
        self["subtitle"] = Label(subtitle_text or "Press OK to mark/unmark folders, then GREEN to scan & download ratings + genres")
        self["cat_list"] = MenuList([])

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label(green_label or "Scan Selected Folders")
        self["key_yellow"] = Label("Select / Clear All")
        self["key_blue"] = Label("Invert Selection")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.cancel,
                "red": self.cancel,
                "ok": self.toggleCurrent,
                "yellow": self.toggleAll,
                "blue": self.invertSelection,
                "green": self.confirmSelection,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
                "channelUp": lambda: self._move("pageUp"),
                "channelDown": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Select Categories")
        self.refreshList()

    def _move(self, direction):
        ml = self["cat_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def refreshList(self):
        cur = self["cat_list"].getSelectedIndex()
        rows = []
        for idx, (cid, cname) in enumerate(self.categories):
            mark = "[X]" if idx in self.selected else "[ ]"
            rows.append(("{} {}".format(mark, cname), idx))
        self["cat_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["cat_list"].moveToIndex(cur)
        self["counter"].setText("{} / {} selected".format(len(self.selected), len(self.categories)))

    def toggleCurrent(self):
        sel = self["cat_list"].getCurrent()
        if not sel:
            return
        idx = sel[1]
        if idx in self.selected:
            self.selected.remove(idx)
        else:
            self.selected.add(idx)
        self.refreshList()
        if idx + 1 < len(self.categories):
            self["cat_list"].moveToIndex(idx + 1)

    def toggleAll(self):
        if len(self.selected) == len(self.categories):
            self.selected.clear()
        else:
            self.selected = set(range(len(self.categories)))
        self.refreshList()

    def invertSelection(self):
        self.selected = set(range(len(self.categories))) - self.selected
        self.refreshList()

    def confirmSelection(self):
        if not self.selected:
            self.session.open(MessageBox, "No folders selected.", MessageBox.TYPE_INFO, timeout=4)
            return
        chosen = [self.categories[i] for i in sorted(self.selected)]
        self.close(chosen)

    def cancel(self):
        self.close(None)


class RatingsCrawlerScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_RatingsCrawler" position="410,360" size="1100,320" backgroundColor="#000d1117" flags="wfNoBorder" zPosition="22">
        <eLabel position="0,0" size="1100,6" backgroundColor="#1f6feb" zPosition="1" />
        <eLabel position="0,314" size="1100,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="header" position="40,30" size="1020,52" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="scope_label" position="40,95" size="1020,45" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="status_label" position="40,160" size="1020,60" font="Regular;25" foregroundColor="#e6edf3" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="key_red" position="40,245" size="1020,45" font="Regular;24" foregroundColor="#ff7b72" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, playlist, media_type, scope_name, category_ids, cat_name_map=None, return_raw=False):
        Screen.__init__(self, session)
        self.session = session
        self.playlist = playlist or {}
        self.media_type = media_type
        self.scope_name = str(scope_name or "Catalog")
        self.category_ids = [str(c) for c in (category_ids or ["0"])]
        self.cat_name_map = dict(cat_name_map or {})
        self.return_raw = bool(return_raw)

        self._cancel_event = threading.Event()
        self._state = {"done": False, "status": "Connecting to IPTV server...", "items": [], "raw_rows": [], "error": None}
        self._lock = threading.Lock()
        self._closing = False

        self["header"] = Label("Scanning Folders & Sub-Categories...")
        self["scope_label"] = Label(self.scope_name)
        self["status_label"] = Label("Connecting to IPTV server (0 extra playback connections)...")
        self["key_red"] = Label("Press EXIT / RED to cancel")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "cancel": self.cancelScan,
                "red": self.cancelScan,
            },
            -2,
        )

        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._poll)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        try:
            self._poll_timer.stop()
        except Exception:
            pass

    def _onReady(self):
        self.setTitle("Scanning Categories")
        t = threading.Thread(target=self._worker, daemon=True)
        t.start()
        self._poll_timer.start(200, False)

    def _set_status(self, txt):
        with self._lock:
            self._state["status"] = txt

    def _worker(self):
        try:
            pi = self.playlist.get("playlist_info", {}) or {}
            player_api = str(pi.get("player_api", "")).strip()
            player_info = self.playlist.get("player_info", {}) or {}

            hidden_cats = set(str(x) for x in (player_info.get("vodhidden" if self.media_type == "movie" else "serieshidden", []) or []))
            hidden_streams = set(str(x) for x in (player_info.get("vodstreamshidden" if self.media_type == "movie" else "seriestitleshidden", []) or []))

            raw_rows = []
            if len(self.category_ids) == 1 and self.category_ids[0] == "-1":
                self._set_status("Reading Favourites list...")
                fav_key = "vodfavourites" if self.media_type == "movie" else "seriesfavourites"
                raw_rows = list(player_info.get(fav_key, []) or [])
            elif len(self.category_ids) == 1 and self.category_ids[0] == "-2" and self.media_type == "movie":
                self._set_status("Reading Recently Watched list...")
                raw_rows = list(player_info.get("vodrecents", []) or [])
            else:
                if not player_api:
                    raise ValueError("Missing player_api URL in active playlist.")
                from ..plugin import hdr

                action = "get_vod_streams" if self.media_type == "movie" else "get_series"
                use_all_endpoint = ("0" in self.category_ids) or (len(self.category_ids) > 4)

                if use_all_endpoint:
                    self._set_status("Downloading catalog index from server...")
                    url = "{}&action={}".format(player_api, action)
                    r = requests.get(url, headers=hdr, timeout=(12, 45), verify=False)
                    r.raise_for_status()
                    data = r.json() or []
                    r.close()
                    if "0" in self.category_ids:
                        raw_rows = [
                            ch for ch in data
                            if isinstance(ch, dict) and str(ch.get("category_id", "")) not in hidden_cats
                        ]
                    else:
                        target_set = set(self.category_ids)
                        raw_rows = [
                            ch for ch in data
                            if isinstance(ch, dict) and str(ch.get("category_id", "")) in target_set
                        ]
                else:
                    total_cats = len(self.category_ids)
                    for idx, cid in enumerate(self.category_ids, start=1):
                        if self._cancel_event.is_set():
                            return
                        self._set_status("Fetching folder {} of {}...".format(idx, total_cats))
                        url = "{}&action={}&category_id={}".format(player_api, action, cid)
                        r = requests.get(url, headers=hdr, timeout=(10, 30), verify=False)
                        r.raise_for_status()
                        part = r.json() or []
                        r.close()
                        if isinstance(part, list):
                            for ch in part:
                                if isinstance(ch, dict) and not ch.get("category_id"):
                                    ch["category_id"] = cid
                            raw_rows.extend(part)

            if self._cancel_event.is_set():
                return

            self._set_status("Indexing {} items...".format(len(raw_rows)))
            items = []
            kept_raw = []
            seen_uids = set()
            id_field = "stream_id" if self.media_type == "movie" else "series_id"
            uid_prefix = "vod:" if self.media_type == "movie" else "series:"

            for ch in raw_rows:
                if not isinstance(ch, dict):
                    continue
                sid = str(ch.get(id_field, "")).strip()
                name = str(ch.get("name", "")).strip()
                if not sid or not name or name == "None" or sid in hidden_streams:
                    continue
                if "stream_type" in ch and ch["stream_type"] and ch["stream_type"] not in ("movie", "series"):
                    continue
                uid = uid_prefix + sid
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)

                yr = str(ch.get("year", "")).strip()
                if not yr and self.media_type == "tv":
                    rd = str(ch.get("releaseDate") or ch.get("release_date") or "")
                    if len(rd) >= 4 and rd[:4].isdigit():
                        yr = rd[:4]
                if not yr:
                    m = re.findall(r"\b(19\d{2}|20\d{2})\b", name)
                    if m:
                        yr = m[-1]

                items.append({
                    "uid": uid,
                    "title": name,
                    "year": yr,
                    "tmdb_id": str(ch.get("tmdb", "") or "").strip(),
                })
                if self.return_raw:
                    kept_raw.append(ch)

            with self._lock:
                self._state["items"] = items
                self._state["raw_rows"] = kept_raw
                self._state["done"] = True

        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)
                self._state["done"] = True

    def _poll(self):
        if self._closing:
            return
        with self._lock:
            done = self._state["done"]
            status = self._state["status"]
            items = self._state["items"]
            raw_rows = self._state["raw_rows"]
            error = self._state["error"]

        self["status_label"].setText(status)
        if done:
            self._cleanup()
            if not self._closing:
                self._closing = True
                if self._cancel_event.is_set():
                    self.close(None)
                else:
                    payload = {"items": items, "scope_name": self.scope_name, "error": error}
                    if self.return_raw:
                        payload["raw_rows"] = raw_rows
                        payload["cat_name_map"] = self.cat_name_map
                    self.close(payload)

    def cancelScan(self):
        self._cancel_event.set()
        self._cleanup()
        if not self._closing:
            self._closing = True
            self.close(None)