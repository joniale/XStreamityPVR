# -*- coding: utf-8 -*-
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from ServiceReference import ServiceReference
from enigma import eEPGCache, eTimer

from ..core.live_pvr_session import LivePVRSessionManager
from .pvr_player import PVRPlayerScreen


class FullscreenTVScreen(Screen):
    # Enigma2 ARGB: #ff000000 = 100% transparent so full-screen video shows behind
    skin = """
    <screen name="XStreamityPVR_FullscreenTV" position="0,0" size="1920,1080" backgroundColor="#ff000000" flags="wfNoBorder" zPosition="5">
        <widget name="infobar_bg" position="90,860" size="1740,155" backgroundColor="#100d1117" zPosition="1" />
        <widget name="infobar_bar" position="90,860" size="1740,5" backgroundColor="#2ea043" zPosition="2" />
        <widget name="channel_label" position="120,876" size="1320,46" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="clock_label" position="1460,876" size="340,46" font="Regular;32" foregroundColor="#58a6ff" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />
        <widget name="epg_label" position="120,928" size="1680,38" font="Regular;26" foregroundColor="#c9d1d9" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="hint_label" position="120,972" size="1680,32" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self._infobar_visible = True
        self._hide_ticks = 4

        self["infobar_bg"] = Label("")
        self["infobar_bar"] = Label("")
        self["channel_label"] = Label("Live TV")
        self["clock_label"] = Label("")
        self["epg_label"] = Label("")
        self["hint_label"] = Label("OK/INFO: Toggle Info  |  YELLOW / 6: Extra EPG Info  |  EXIT / RED / SUB / 9: Return")

        self["actions"] = ActionMap(
            ["XStreamityActions", "OkCancelActions", "ColorActions", "NumberActions"],
            {
                "cancel": self.returnToMenu,
                "red": self.returnToMenu,
                "subtitleSelection": self.returnToMenu,
                "greenlong": self.returnToMenu,
                "9": self.returnToMenu,
                "yellow": self.openExtraInfo,
                "6": self.openExtraInfo,
                "ok": self.toggleInfobar,
                "info": self.toggleInfobar,
                "epg": self.toggleInfobar,
            },
            -2,
        )

        self._tick_timer = eTimer()
        self._tick_timer.callback.append(self._tick)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._cleanup)

    def _onReady(self):
        self.setTitle("Live TV Fullscreen")
        self._refreshInfo()
        self._showInfobar(4)
        self._tick_timer.start(1000, False)

    def _cleanup(self):
        try:
            self._tick_timer.stop()
        except Exception:
            pass

    def _refreshInfo(self):
        self["clock_label"].setText(datetime.now().strftime("%H:%M:%S"))
        ch_name = "Live TV"
        epg_txt = ""
        try:
            sref = self.session.nav.getCurrentlyPlayingServiceReference()
            if sref is not None:
                name = ServiceReference(sref).getServiceName()
                if name:
                    ch_name = str(name).strip()
                epg_cache = eEPGCache.getInstance()
                if epg_cache is not None:
                    evt = epg_cache.lookupEventTime(sref, -1, 0)
                    if evt is not None:
                        ev_title = str(evt.getEventName() or "").strip()
                        begin = int(evt.getBeginTime() or 0)
                        dur = int(evt.getDuration() or 0)
                        if ev_title:
                            if begin > 0 and dur > 0:
                                s_str = datetime.fromtimestamp(begin).strftime("%H:%M")
                                e_str = datetime.fromtimestamp(begin + dur).strftime("%H:%M")
                                epg_txt = "{} - {}  {}".format(s_str, e_str, ev_title)
                            else:
                                epg_txt = ev_title
        except Exception:
            pass

        self["channel_label"].setText(ch_name)
        self["epg_label"].setText(epg_txt or "Playing current OpenViX / TV service (0 extra IPTV connections)")

    def _showInfobar(self, seconds=4):
        self._infobar_visible = True
        self._hide_ticks = int(seconds)
        for w in ("infobar_bg", "infobar_bar", "channel_label", "clock_label", "epg_label", "hint_label"):
            try:
                self[w].show()
            except Exception:
                pass

    def _hideInfobar(self):
        self._infobar_visible = False
        for w in ("infobar_bg", "infobar_bar", "channel_label", "clock_label", "epg_label", "hint_label"):
            try:
                self[w].hide()
            except Exception:
                pass

    def toggleInfobar(self):
        if self._infobar_visible:
            self._hideInfobar()
        else:
            self._refreshInfo()
            self._showInfobar(4)

    def _tick(self):
        if self._infobar_visible:
            self["clock_label"].setText(datetime.now().strftime("%H:%M:%S"))
            self._hide_ticks -= 1
            if self._hide_ticks <= 0:
                self._hideInfobar()

    def openExtraInfo(self):
        sref = self.session.nav.getCurrentlyPlayingServiceReference()
        if sref is not None:
            from ..core.live_pvr_helpers import open_live_extra_info_from_sref
            open_live_extra_info_from_sref(self.session, sref)

    def returnToMenu(self):
        self._cleanup()
        self.close()


def open_fullscreen_tv(session, on_closed=None, fallback_liveplayer=None):
    pvr_mgr = LivePVRSessionManager.get_instance()
    if pvr_mgr.is_recording():
        if on_closed:
            session.openWithCallback(lambda *a: on_closed(), PVRPlayerScreen, pvr_mgr)
        else:
            session.open(PVRPlayerScreen, pvr_mgr)
        return

    sref = None
    try:
        sref = session.nav.getCurrentlyPlayingServiceReference()
    except Exception:
        sref = None

    if sref is None:
        session.open(
            MessageBox,
            "No TV channel or stream is currently playing in the preview window.",
            MessageBox.TYPE_INFO,
            timeout=4,
        )
        return

    if fallback_liveplayer is not None:
        fallback_liveplayer()
        return

    if on_closed:
        session.openWithCallback(lambda *a: on_closed(), FullscreenTVScreen)
    else:
        session.open(FullscreenTVScreen)