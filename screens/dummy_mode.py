# -*- coding: utf-8 -*-
import json
import os
import time
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from ..core.connection_manager import ConnectionManager
from ..core.live_pvr_session import LivePVRSessionManager
from ..core.pvr_config import TIMERS_FILE


class DummyModeScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_DummyMode" position="0,0" size="1920,1080" backgroundColor="#0d1117" flags="wfNoBorder">
        <eLabel position="120,90" size="1680,900" backgroundColor="#161b22" zPosition="0" />
        <eLabel position="120,90" size="1680,8" backgroundColor="#2ea043" zPosition="1" />

        <widget name="header_title" position="180,140" size="1200,70" font="Regular;46" foregroundColor="#3fb950" backgroundColor="#161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="clock_label" position="1420,140" size="320,70" font="Regular;44" foregroundColor="#f0f6fc" backgroundColor="#161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="conn_badge" position="180,235" size="1560,65" font="Regular;34" foregroundColor="#ffffff" backgroundColor="#1f6feb" halign="center" valign="center" zPosition="2" />

        <widget name="info_body" position="180,340" size="1560,220" font="Regular;32" foregroundColor="#c9d1d9" backgroundColor="#161b22" valign="top" transparent="1" zPosition="2" />

        <eLabel position="180,585" size="1560,2" backgroundColor="#30363d" zPosition="2" />
        <widget name="timer_title" position="180,615" size="1560,50" font="Regular;32" foregroundColor="#d29922" backgroundColor="#161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="timer_detail" position="180,675" size="1560,150" font="Regular;30" foregroundColor="#e6edf3" backgroundColor="#161b22" valign="top" transparent="1" zPosition="2" />

        <widget name="footer_hint" position="180,885" size="1560,60" font="Regular;28" foregroundColor="#8b949e" backgroundColor="#161b22" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, keep_recording=False):
        Screen.__init__(self, session)
        self.conn_mgr = ConnectionManager.get_instance()
        self.pvr_mgr = LivePVRSessionManager.get_instance()
        self.keep_recording = bool(keep_recording)

        self["header_title"] = Label("DUMMY CHANNEL MODE ACTIVE")
        self["clock_label"] = Label("--:--:--")
        self["conn_badge"] = Label("0 IPTV CONNECTIONS IN USE  |  LINE FREE")
        self["info_body"] = Label(
            "Your IPTV line is completely free: you can safely download VODs via SSH from your PC "
            "or leave the receiver waiting for a scheduled recording without risking stream drops.\n\n"
            "All active playback has been stopped and accidental IPTV connections are blocked "
            "while this screen remains open."
        )
        self["timer_title"] = Label("NEXT SCHEDULED RECORDING TIMER")
        self["timer_detail"] = Label("Checking scheduled timers...")
        self["footer_hint"] = Label("Press EXIT / BACK to confirm leaving Dummy Channel Mode")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "ChannelSelectBaseActions", "NumberActions"],
            {
                "cancel": self.confirmExit,
                "red": self.confirmExit,
                "ok": self.handleOk,
                "nextBouquet": self._ignoreKey,
                "prevBouquet": self._ignoreKey,
            },
            -2,
        )

        self._tick_timer = eTimer()
        self._tick_timer.callback.append(self.refreshStatus)

        self.onLayoutFinish.append(self._onEnter)
        self.onClose.append(self._onCloseCleanup)

    def _ignoreKey(self):
        pass

    def _onEnter(self):
        self.conn_mgr.enter_dummy_mode(keep_recordings=self.keep_recording or self.pvr_mgr.is_recording())
        self.refreshStatus()
        self._tick_timer.start(1000, False)

    def _onCloseCleanup(self):
        try:
            self._tick_timer.stop()
        except Exception:
            pass
        if self.conn_mgr.is_dummy_mode():
            self.conn_mgr.exit_dummy_mode()

    def handleOk(self):
        if self.pvr_mgr.is_recording():
            from .pvr_player import PVRPlayerScreen
            self.conn_mgr.exit_dummy_mode()
            self.close()
            self.session.open(PVRPlayerScreen, self.pvr_mgr)
            return
        self.refreshStatus()

    def _load_next_timer(self):
        if not os.path.isfile(TIMERS_FILE):
            return None
        try:
            with open(TIMERS_FILE, "r", encoding="utf-8") as f:
                timers = json.load(f)
            if not isinstance(timers, list):
                return None
            now = time.time()
            upcoming = []
            for t in timers:
                if not isinstance(t, dict):
                    continue
                if t.get("enabled", True) is False:
                    continue
                if t.get("status") in ("completed", "cancelled"):
                    continue
                start_ts = float(t.get("start_ts", 0) or 0)
                if start_ts > now:
                    upcoming.append((start_ts, t))
            if not upcoming:
                return None
            upcoming.sort(key=lambda x: x[0])
            return upcoming[0][1]
        except Exception:
            return None

    def _format_delta(self, seconds):
        seconds = max(0, int(seconds))
        h = seconds // 3600
        m = (seconds % 3600) // 60
        s = seconds % 60
        if h >= 24:
            d = h // 24
            h = h % 24
            return "{}d {:02d}h {:02d}m {:02d}s".format(d, h, m, s)
        return "{:02d}h {:02d}m {:02d}s".format(h, m, s)

    def refreshStatus(self):
        now = time.time()
        self["clock_label"].setText(datetime.now().strftime("%H:%M:%S"))

        if self.pvr_mgr.is_recording():
            stats = self.pvr_mgr.get_stats()
            ch = stats.get("channel", "Channel")
            mb = float(stats.get("mb_written", 0.0) or 0.0)
            elapsed = self._format_delta(stats.get("elapsed_sec", 0))
            self["header_title"].setText("BACKGROUND RECORDING SAFE MODE")
            self["conn_badge"].setText("● RECORDING IN BACKGROUND: {}  |  {} ({:.1f} MB)".format(ch, elapsed, mb))
            self["info_body"].setText(
                "A PVR recording is safely running in the background with 0 extra IPTV connections.\n\n"
                "Press OK at any time to re-open the local PVR Player and watch from the recorded file.\n"
                "Do NOT download VODs via SSH while this recording is active."
            )
            self["footer_hint"].setText("Press OK to watch recording in PVR Player  |  EXIT to leave Safe Mode")
        else:
            self["header_title"].setText("DUMMY CHANNEL MODE ACTIVE")
            summary = self.conn_mgr.get_status_summary()
            active = summary.get("active_count", 0)
            ext = summary.get("external_iptv")
            if active == 0 and not ext:
                self["conn_badge"].setText("0 IPTV CONNECTIONS IN USE  |  LINE FREE FOR SSH / STANDBY WAIT")
            else:
                self["conn_badge"].setText(
                    "WARNING: {} active / external={} - Press OK to re-release".format(active, bool(ext))
                )
            self["info_body"].setText(
                "Your IPTV line is completely free: you can safely download VODs via SSH from your PC "
                "or leave the receiver waiting for a scheduled recording without risking stream drops.\n\n"
                "All active playback has been stopped and accidental IPTV connections are blocked "
                "while this screen remains open."
            )
            self["footer_hint"].setText("Press EXIT / BACK to confirm leaving Dummy Channel Mode")

        nxt = self._load_next_timer()
        if nxt:
            start_ts = float(nxt.get("start_ts", 0))
            end_ts = float(nxt.get("end_ts", start_ts))
            ch = nxt.get("channel_name", "Unknown channel")
            title = nxt.get("title", "Scheduled recording")
            dt_str = datetime.fromtimestamp(start_ts).strftime("%d/%m %H:%M")
            end_str = datetime.fromtimestamp(end_ts).strftime("%H:%M")
            rem = self._format_delta(start_ts - now)
            self["timer_detail"].setText(
                "{}  -  {}\nStart: {} -> End: {}   |   Free line remaining: {}".format(
                    ch, title, dt_str, end_str, rem
                )
            )
        else:
            self["timer_detail"].setText(
                "No pending recording timers in timers.json.\n"
                "Your IPTV line remains free indefinitely until you exit this mode."
            )

    def confirmExit(self):
        msg = "Exit Dummy Channel Mode and return to IPTV menus?"
        if self.pvr_mgr.is_recording():
            msg = "A background PVR recording is still running.\nExit Safe Mode (recording will continue in background)?"
        self.session.openWithCallback(
            self._onExitConfirmed,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=False,
        )

    def _onExitConfirmed(self, answer):
        if answer:
            self.conn_mgr.exit_dummy_mode()
            self.close()