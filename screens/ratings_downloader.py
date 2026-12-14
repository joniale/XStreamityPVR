# -*- coding: utf-8 -*-
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.ProgressBar import ProgressBar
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
    # Enigma2 ARGB hex: 00 = opaque, ff = transparent
    skin = """
    <screen name="XStreamityPVR_RatingsHUD" position="1180,12" size="410,46" backgroundColor="#000d1117" flags="wfNoBorder" zPosition="25">
        <eLabel position="0,0" size="410,2" backgroundColor="#1f6feb" zPosition="1" />
        <eLabel position="0,44" size="410,2" backgroundColor="#1f6feb" zPosition="1" />
        <widget name="hud_text" position="8,4" size="394,38" font="Regular;21" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="center" valign="center" transparent="1" zPosition="2" />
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
        <widget name="key_blue" position="940,530" size="400,60" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#000d1117" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, items, media_type="movie", category_name="", force_refetch=False):
        Screen.__init__(self, session)
        self.session = session
        self.media_items = list(items or [])
        self.media_type = media_type
        self.category_name = str(category_name or "Category").strip()
        self.force_refetch = bool(force_refetch)
        self.mgr = RatingsManager.get_instance()
        self._closing = False
        self._minimized = False

        self["header"] = Label("Downloading Multi-Source Ratings & Descriptions")
        self["category_label"] = Label(
            "{}  |  {} items  (0 IPTV connections used)".format(self.category_name, len(self.media_items))
        )
        self["counter_label"] = Label("0 / {} (0%)".format(len(self.media_items)))
        self["progress"] = ProgressBar()
        self["progress"].setValue(0)
        self["current_label"] = Label("Initializing USB cache & sources...")
        self["latest_label"] = Label("Sources: TMDB + IMDb + Rotten Tomatoes + FilmAffinity")
        self["sources_label"] = Label("ETA: --:--")
        self["bg_hint"] = Label("Press BLUE to minimize to background HUD and continue watching TV / navigating")

        self["key_red"] = Label("Cancel & Stop")
        self["key_blue"] = Label("Minimize to Background")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "cancel": self.cancelJob,
                "red": self.cancelJob,
                "blue": self.minimizeJob,
            },
            -2,
        )

        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._poll)
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Downloading Ratings")
        job = self.mgr.active_job
        if job is None or not job.is_active() or job.items != self.media_items:
            job = self.mgr.start_batch_job(
                self.media_items,
                self.media_type,
                category_name=self.category_name,
                force_refetch=self.force_refetch,
            )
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

        rt_st = "RATE-LIMITED" if snap["rt_blocked"] else "OK"
        fa_st = "RATE-LIMITED" if snap["fa_blocked"] else "OK"
        self["sources_label"].setText(
            "ETA: {}  |  TMDB: OK  |  IMDb: OK  |  RT: {}  |  FilmAffinity: {}  |  Miss: {}".format(
                _fmt_eta(snap["eta_sec"]), rt_st, fa_st, snap["errors"]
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