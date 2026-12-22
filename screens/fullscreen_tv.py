# -*- coding: utf-8 -*-
import time
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from ServiceReference import ServiceReference
from enigma import eEPGCache, eServiceReference, eTimer

from ..core.live_pvr_session import LivePVRSessionManager
from .pvr_player import PVRPlayerScreen


def _get_infobar_timeout_sec():
    """Respect OpenViX infobar timeout (clamped 3..15s), defaulting to 5s."""
    try:
        from Components.config import config
        val = int(config.usage.infobar_timeout.value)
        if val > 0:
            return max(3, min(15, val))
    except Exception:
        pass
    return 5


class FullscreenTVScreen(Screen):
    # Enigma2 ARGB: #ff000000 = 100% transparent so full-screen video shows behind
    skin = """
    <screen name="XStreamityPVR_FullscreenTV" position="0,0" size="1920,1080" backgroundColor="#ff000000" flags="wfNoBorder" zPosition="5">
        <widget name="infobar_bg" position="90,825" size="1740,195" backgroundColor="#100d1117" zPosition="1" />
        <widget name="infobar_bar_std" position="90,825" size="1740,6" backgroundColor="#002ea043" zPosition="2" />
        <widget name="infobar_bar_sf" position="90,825" size="1740,6" backgroundColor="#001f6feb" zPosition="2" />
        <widget name="badge_label" position="120,838" size="1320,30" font="Regular;21" foregroundColor="#58a6ff" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="clock_label" position="1460,838" size="340,42" font="Regular;32" foregroundColor="#f0f6fc" backgroundColor="#100d1117" halign="right" transparent="1" zPosition="3" />
        <widget name="channel_label" position="120,872" size="1680,44" font="Regular;32" foregroundColor="#f0f6fc" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="epg_label" position="120,922" size="1680,38" font="Regular;25" foregroundColor="#c9d1d9" backgroundColor="#100d1117" transparent="1" zPosition="3" />
        <widget name="hint_label" position="120,972" size="1680,34" font="Regular;21" foregroundColor="#8b949e" backgroundColor="#100d1117" transparent="1" zPosition="3" />
    </screen>
    """

    def __init__(self, session, results_pool=None, current_index=0, playlist=None, origin="xstreamity"):
        Screen.__init__(self, session)
        self.session = session
        self._pool = list(results_pool) if results_pool else []
        self._smart_finder_mode = len(self._pool) > 0
        self._current_index = max(0, min(int(current_index or 0), len(self._pool) - 1)) if self._pool else 0
        self._playlist = playlist or {}
        self._origin = origin
        self._infobar_visible = True
        self._infobar_timeout = _get_infobar_timeout_sec()
        self._opened_at = 0.0
        self._closing = False

        self["infobar_bg"] = Label("")
        self["infobar_bar_std"] = Label("")
        self["infobar_bar_sf"] = Label("")
        self["badge_label"] = Label("")
        self["clock_label"] = Label("")
        self["channel_label"] = Label("Live TV")
        self["epg_label"] = Label("")
        if self._smart_finder_mode:
            self["hint_label"] = Label(
                "EXIT/RED: Back to Results  |  CH+/CH-: Next/Prev Hit  |  GREEN: Open Native OpenViX  |  YELLOW/6: Extra Info  |  OK: Info"
            )
        else:
            self["hint_label"] = Label(
                "OK/INFO: Toggle Info  |  YELLOW/6: Extra EPG Info  |  EXIT / RED / SUB / 9: Return"
            )

        # Map ONLY "ok" (press), NOT both "ok" + "OK" (press + release double-fire!)
        actions = {
            "cancel": self.returnToMenu,
            "red": self.returnToMenu,
            "subtitleSelection": self.returnToMenu,
            "9": self.returnToMenu,
            "yellow": self.openExtraInfo,
            "6": self.openExtraInfo,
            "ok": self.toggleInfobar,
            "info": self.toggleInfobar,
            "epg": self.toggleInfobar,
        }
        if self._smart_finder_mode:
            actions.update({
                "green": self.switchToNativeOpenViX,
                "greenlong": self.switchToNativeOpenViX,
                "channelUp": lambda: self.zapDelta(1),
                "down": lambda: self.zapDelta(1),
                "right": lambda: self.zapDelta(1),
                "nextBouquet": lambda: self.zapDelta(1),
                "channelDown": lambda: self.zapDelta(-1),
                "up": lambda: self.zapDelta(-1),
                "left": lambda: self.zapDelta(-1),
                "prevBouquet": lambda: self.zapDelta(-1),
            })
        else:
            actions["greenlong"] = self.returnToMenu

        self["actions"] = ActionMap(
            ["XStreamityActions", "OkCancelActions", "ColorActions", "NumberActions", "DirectionActions", "ChannelSelectBaseActions"],
            actions,
            -2,
        )

        self._hide_timer = eTimer()
        self._hide_timer.callback.append(self._hideInfobar)

        self._tick_timer = eTimer()
        self._tick_timer.callback.append(self._tick)

        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._cleanup)

    def _onReady(self):
        self._opened_at = time.monotonic()
        self._infobar_timeout = _get_infobar_timeout_sec()
        self.setTitle("Smart Finder Fullscreen Preview" if self._smart_finder_mode else "Live TV Fullscreen")
        self._refreshInfo()
        self._showInfobar(self._infobar_timeout)
        self._tick_timer.start(1000, False)

    def _cleanup(self):
        self._closing = True
        try:
            self._hide_timer.stop()
        except Exception:
            pass
        try:
            self._tick_timer.stop()
        except Exception:
            pass

    def _current_pool_item(self):
        if self._pool and 0 <= self._current_index < len(self._pool):
            return self._pool[self._current_index]
        return None

    def _refreshInfo(self):
        self["clock_label"].setText(datetime.now().strftime("%H:%M:%S"))
        it = self._current_pool_item()
        if it is not None:
            self["badge_label"].setText(
                "SMART FINDER PREVIEW [{}/{}]  (Not Native OpenViX - GREEN for Native OpenViX)".format(
                    self._current_index + 1, len(self._pool)
                )
            )
            ch_name = str(it.get("ch_name") or "Live TV").strip()
            title = str(it.get("title") or "").strip()
            self["channel_label"].setText("{}  -  {}".format(ch_name, title) if title else ch_name)

            parts = []
            s_ts = float(it.get("start_ts") or 0)
            e_ts = float(it.get("end_ts") or 0)
            if s_ts > 0 and e_ts > s_ts:
                t1 = datetime.fromtimestamp(s_ts).strftime("%H:%M")
                t2 = datetime.fromtimestamp(e_ts).strftime("%H:%M")
                now = time.time()
                if it.get("slot") == "live" and e_ts > now:
                    rem_m = max(0, int((e_ts - now) // 60))
                    parts.append("LIVE {}-{} ({}m left)".format(t1, t2, rem_m))
                else:
                    parts.append("{} {}-{}".format(str(it.get("slot") or "").upper(), t1, t2).strip())
            if it.get("rating"):
                parts.append("★ {:.1f}".format(float(it["rating"])))
            if it.get("score_lbl"):
                parts.append(str(it["score_lbl"]))
            self["epg_label"].setText("  |  ".join(parts) or "Playing from Smart Finder results")
            return

        self["badge_label"].setText("XSTREAMITYPVR FULLSCREEN PREVIEW")
        ch_name = "Live TV"
        epg_txt = ""
        try:
            sref = self.session.nav.getCurrentlyPlayingServiceReference()
            if sref is not None:
                name = ServiceReference(sref).getServiceName() or sref.getName()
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

    def _showInfobar(self, seconds=None):
        timeout_sec = int(seconds if seconds is not None else self._infobar_timeout)
        self._infobar_visible = True
        try:
            self._hide_timer.stop()
        except Exception:
            pass
        widgets = ["infobar_bg", "badge_label", "channel_label", "clock_label", "epg_label", "hint_label"]
        for w in widgets:
            try:
                self[w].show()
            except Exception:
                pass
        try:
            if self._smart_finder_mode:
                self["infobar_bar_std"].hide()
                self["infobar_bar_sf"].show()
            else:
                self["infobar_bar_sf"].hide()
                self["infobar_bar_std"].show()
        except Exception:
            pass
        if timeout_sec > 0 and not self._closing:
            try:
                self._hide_timer.start(timeout_sec * 1000, True)
            except Exception:
                pass

    def _hideInfobar(self):
        self._infobar_visible = False
        try:
            self._hide_timer.stop()
        except Exception:
            pass
        for w in ("infobar_bg", "infobar_bar_std", "infobar_bar_sf", "badge_label", "channel_label", "clock_label", "epg_label", "hint_label"):
            try:
                self[w].hide()
            except Exception:
                pass

    def toggleInfobar(self):
        # Ignore stray key event right after opening from SmartFinderResultsScreen
        if self._opened_at > 0 and (time.monotonic() - self._opened_at) < 0.45:
            return
        if self._infobar_visible:
            self._hideInfobar()
        else:
            self._refreshInfo()
            self._showInfobar(self._infobar_timeout)

    def _tick(self):
        if self._closing:
            return
        if self._infobar_visible:
            self["clock_label"].setText(datetime.now().strftime("%H:%M:%S"))

    def zapDelta(self, delta):
        if not self._pool:
            return
        pvr_mgr = LivePVRSessionManager.get_instance()
        if pvr_mgr.is_recording():
            self._showInfobar(self._infobar_timeout)
            self.session.open(
                MessageBox,
                "1-Connection PVR recording is active. Stop the recording first before zapping.",
                MessageBox.TYPE_WARNING,
                timeout=5,
            )
            return
        new_idx = (self._current_index + int(delta)) % len(self._pool)
        it = self._pool[new_idx]
        sref_str = str(it.get("sref") or "")
        if not sref_str:
            return
        self._current_index = new_idx
        try:
            sref_obj = eServiceReference(sref_str)
            if it.get("ch_name"):
                sref_obj.setName(str(it["ch_name"]))
            self.session.nav.playService(sref_obj)
        except Exception as e:
            print("[XStreamityPVR][FullscreenTV] zap error:", e)
        self._refreshInfo()
        self._showInfobar(self._infobar_timeout)

    def openExtraInfo(self):
        it = self._current_pool_item()
        if it is not None and it.get("sref"):
            from ..core.live_pvr_helpers import open_live_extra_info
            now_ctx = {
                "channel_name": str(it.get("ch_name") or "Live TV"),
                "epg_title": str(it.get("title") or ""),
                "epg_desc": str(it.get("desc") or ""),
                "start_ts": float(it.get("start_ts") or 0),
                "end_ts": float(it.get("end_ts") or 0),
                "picon_url": str(it.get("stream_icon") or it.get("picon") or ""),
                "service_refs": [str(it["sref"])],
            }
            open_live_extra_info(
                self.session,
                now_ctx,
                playlist=None,
                stream_url="",
                category_name=str(it.get("bouquet") or "Live TV"),
                is_iptv=False,
                dvb_sref=eServiceReference(str(it["sref"])),
            )
            return

        sref = self.session.nav.getCurrentlyPlayingServiceReference()
        if sref is not None:
            from ..core.live_pvr_helpers import open_live_extra_info_from_sref
            open_live_extra_info_from_sref(self.session, sref)

    def switchToNativeOpenViX(self):
        it = self._current_pool_item()
        sref_str = str(it.get("sref") or "") if it else ""
        ch_name = str(it.get("ch_name") or "") if it else ""
        bq_ref = str(it.get("bouquet_ref") or "") if it else ""
        self._cleanup()
        self.close({
            "action": "native_openvix",
            "sref": sref_str,
            "ch_name": ch_name,
            "bouquet_ref": bq_ref,
            "index": self._current_index,
        })

    def returnToMenu(self):
        self._cleanup()
        if self._smart_finder_mode:
            self.close({"action": "back", "index": self._current_index})
        else:
            self.close(None)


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