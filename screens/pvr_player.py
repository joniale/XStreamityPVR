# -*- coding: utf-8 -*-
import time

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.ServiceEventTracker import ServiceEventTracker
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eServiceReference, eTimer, iPlayableService

from ..core.pvr_config import get_hdd_free_gb, is_single_connection_enforced


def _fmt_hms(sec):
    sec = max(0, int(sec or 0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return "{:02d}:{:02d}:{:02d}".format(h, m, s)


class PVRPlayerScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_Player" position="0,0" size="1920,1080" backgroundColor="#ff000000" flags="wfNoBorder">
        <widget name="infobar_bg" position="70,795" size="1780,220" backgroundColor="#120d1117" zPosition="2" />
        <widget name="infobar_bar" position="70,795" size="1780,6" backgroundColor="#da3633" zPosition="3" />
        <widget name="badge_label" position="100,815" size="1250,42" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#120d1117" transparent="1" zPosition="4" />
        <widget name="state_label" position="1360,815" size="460,42" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#120d1117" halign="right" transparent="1" zPosition="4" />
        <widget name="title_label" position="100,868" size="1720,48" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#120d1117" transparent="1" zPosition="4" />
        <widget name="time_label" position="100,924" size="1720,38" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#120d1117" transparent="1" zPosition="4" />
        <widget name="hint_label" position="100,968" size="1720,36" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#120d1117" transparent="1" zPosition="4" />
    </screen>
    """

    def __init__(self, session, pvr_session_mgr, on_exit_action=None):
        Screen.__init__(self, session)
        self.session = session
        self.pvr_mgr = pvr_session_mgr
        self.on_exit_action = on_exit_action

        self._paused = False
        self._infobar_visible = True
        self._infobar_hide_ticks = 6
        self._play_offset_sec = 0.0
        self._closing = False
        self._last_byte_offset = 0
        self._play_started_at = 0.0

        self["infobar_bg"] = Label("")
        self["infobar_bar"] = Label("")
        self["badge_label"] = Label("● PVR LOCAL PLAYBACK (RECORDING IN PROGRESS - 1-CONN PROTECTED)")
        self["state_label"] = Label("PLAYING")
        self["title_label"] = Label("")
        self["time_label"] = Label("")
        self["hint_label"] = Label(
            "OK/INFO: InfoBar  |  YELLOW/6: Extra EPG Info  |  LEFT/RIGHT: -/+30s  |  1/3: -/+2m  |  0: Live Edge  |  EXIT: Guard"
        )

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "MediaPlayerActions", "SeekActions"],
            {
                "ok": self.toggleInfobar,
                "info": self.toggleInfobar,
                "yellow": self.openExtraInfo,
                "6": self.openExtraInfo,
                "pause": self.togglePause,
                "play": self.resumePlay,
                "playpauseService": self.togglePause,
                "left": lambda: self.seekRelative(-30),
                "right": lambda: self.seekRelative(30),
                "seekBack": lambda: self.seekRelative(-30),
                "seekFwd": lambda: self.seekRelative(30),
                "1": lambda: self.seekRelative(-120),
                "3": lambda: self.seekRelative(120),
                "0": self.jumpLiveEdge,
                "cancel": lambda: self.guardLeave("exit"),
                "red": lambda: self.guardLeave("exit"),
                "stop": lambda: self.guardLeave("stop"),
                "channelUp": lambda: self.guardLeave("zap"),
                "channelDown": lambda: self.guardLeave("zap"),
                "up": lambda: self.guardLeave("zap"),
                "down": lambda: self.guardLeave("zap"),
            },
            -2,
        )

        self.__event_tracker = ServiceEventTracker(
            screen=self,
            eventmap={
                iPlayableService.evEOF: self._onServiceEOF,
            },
        )

        self._tick_timer = eTimer()
        self._tick_timer.callback.append(self._tick)
        self.onLayoutFinish.append(self._startPlayback)
        self.onClose.append(self._onCloseCleanup)

    def _startPlayback(self):
        self.pvr_mgr.ensure_indicator(self.session)
        self._play_offset_sec = 0.0
        self._playFromByte(0)
        self._showInfobar(6)
        self._tick_timer.start(1000, False)

    def _onCloseCleanup(self):
        self._closing = True
        try:
            self._tick_timer.stop()
        except Exception:
            pass

    def _playFromByte(self, start_byte):
        self._last_byte_offset = max(0, int(start_byte))
        self._play_started_at = time.monotonic()
        url = self.pvr_mgr.get_local_stream_url(start_byte=self._last_byte_offset)
        ch = self.pvr_mgr.channel_info.get("channel_name", "PVR Channel")
        epg = self.pvr_mgr.channel_info.get("epg_title", "")
        sref = eServiceReference(4097, 0, url)
        sref.setName("{} - {}".format(ch, epg) if epg else ch)
        self._paused = False
        print(
            "[XStreamityPVR][PVRPlayer] playFromByte={} offset_sec={:.1f}".format(
                self._last_byte_offset, self._play_offset_sec
            )
        )
        try:
            self.session.nav.playService(sref)
        except Exception as e:
            print("[XStreamityPVR][PVRPlayer] playService error:", e)

    def _onServiceEOF(self):
        if self._closing:
            return
        if self.pvr_mgr.is_recording():
            stats = self.pvr_mgr.get_stats()
            bw = int(stats.get("bytes_written", 0) or 0)
            served = int(getattr(self.pvr_mgr, "last_served_bytes", 0) or 0)
            dt = time.monotonic() - self._play_started_at
            print(
                "[XStreamityPVR][PVRPlayer] evEOF dt={:.2f}s last_start={} served={} written={}".format(
                    dt, self._last_byte_offset, served, bw
                )
            )
            # Ignore spurious EOF shortly after opening; always resume from current position, never live edge
            if dt < 1.5 and self._last_byte_offset == 0:
                resume_byte = 0
            elif served > self._last_byte_offset + 188 * 200:
                resume_byte = max(0, min(served - 188 * 200, max(0, bw - 65536)))
            else:
                resume_byte = self._last_byte_offset
            print("[XStreamityPVR][PVRPlayer] Resuming growing stream at byte", resume_byte)
            self._playFromByte(resume_byte)
        else:
            self._showInfobar(8)
            self["state_label"].setText("END OF RECORDING")

    def _showInfobar(self, auto_hide_sec=6):
        self._infobar_visible = True
        self._infobar_hide_ticks = auto_hide_sec
        for w in ("infobar_bg", "infobar_bar", "badge_label", "state_label", "title_label", "time_label", "hint_label"):
            try:
                self[w].show()
            except Exception:
                pass

    def _hideInfobar(self):
        self._infobar_visible = False
        for w in ("infobar_bg", "infobar_bar", "badge_label", "state_label", "title_label", "time_label", "hint_label"):
            try:
                self[w].hide()
            except Exception:
                pass

    def toggleInfobar(self):
        if self._infobar_visible:
            self._hideInfobar()
        else:
            self._refreshLabels()
            self._showInfobar(6)

    def openExtraInfo(self):
        from ..core.live_pvr_helpers import open_live_extra_info
        ch = self.pvr_mgr.channel_info.get("channel_name", "PVR Channel")
        epg_t = self.pvr_mgr.channel_info.get("epg_title", "")
        epg_d = self.pvr_mgr.channel_info.get("epg_description", "")
        cat = self.pvr_mgr.channel_info.get("category_name", "")
        now_ctx = {
            "channel_name": ch,
            "epg_title": epg_t,
            "epg_desc": epg_d,
            "start_ts": 0,
            "end_ts": 0,
            "picon_url": "",
        }
        open_live_extra_info(self.session, now_ctx, playlist=None, stream_url="", category_name=cat, is_iptv=False)

    def togglePause(self):
        service = self.session.nav.getCurrentService()
        if service:
            pauseable = service.pause()
            if pauseable:
                if self._paused:
                    pauseable.unpause()
                    self._paused = False
                else:
                    pauseable.pause()
                    self._paused = True
        self._refreshLabels()
        self._showInfobar(6)

    def resumePlay(self):
        if self._paused:
            self.togglePause()

    def seekRelative(self, delta_sec):
        stats = self.pvr_mgr.get_stats()
        elapsed = max(1, int(stats.get("elapsed_sec", 0) or 0))
        bw = int(stats.get("bytes_written", 0) or 0)
        if bw <= 65536:
            return
        avg_bps = max(120000.0, float(bw) / float(elapsed))
        target_sec = max(0.0, min(float(max(0, elapsed - 3)), self._play_offset_sec + float(delta_sec)))
        self._play_offset_sec = target_sec
        target_byte = int(target_sec * avg_bps)
        self._playFromByte(target_byte)
        self._refreshLabels()
        self._showInfobar(5)

    def jumpLiveEdge(self):
        stats = self.pvr_mgr.get_stats()
        elapsed = max(0, int(stats.get("elapsed_sec", 0) or 0))
        bw = int(stats.get("bytes_written", 0) or 0)
        target_byte = max(0, bw - 524288)
        self._play_offset_sec = max(0.0, float(elapsed - 3))
        self._playFromByte(target_byte)
        self._refreshLabels()
        self._showInfobar(5)

    def _tick(self):
        if self._closing:
            return
        if not self._paused:
            stats = self.pvr_mgr.get_stats()
            rec_sec = float(stats.get("elapsed_sec", 0) or 0)
            if self.pvr_mgr.is_recording():
                self._play_offset_sec = min(rec_sec, self._play_offset_sec + 1.0)
            else:
                self._play_offset_sec += 1.0

        err = self.pvr_mgr.consume_error_alert()
        if err:
            code, msg = err
            self._showInfobar(10)
            self["state_label"].setText("REC ERROR: {}".format(code))
            self.session.open(MessageBox, "PVR Recording Warning:\n{}".format(msg), MessageBox.TYPE_WARNING, timeout=6)

        self._refreshLabels()
        if self._infobar_visible and not self._paused:
            self._infobar_hide_ticks -= 1
            if self._infobar_hide_ticks <= 0:
                self._hideInfobar()

    def _refreshLabels(self):
        stats = self.pvr_mgr.get_stats()
        is_rec = self.pvr_mgr.is_recording()
        ch = self.pvr_mgr.channel_info.get("channel_name", "PVR Channel")
        cat = self.pvr_mgr.channel_info.get("category_name", "")
        epg = self.pvr_mgr.channel_info.get("epg_title", "")
        mb = float(stats.get("mb_written", 0.0) or 0.0)
        rec_sec = int(stats.get("elapsed_sec", 0) or 0)
        free_gb = get_hdd_free_gb()

        if is_rec:
            self["badge_label"].setText("● PVR LOCAL PLAYBACK (RECORDING IN PROGRESS - 1-CONN PROTECTED)")
        else:
            self["badge_label"].setText("PVR LOCAL PLAYBACK (RECORDING FINISHED)")

        cat_prefix = "[{}] ".format(cat) if cat else ""
        self["state_label"].setText("PAUSED" if self._paused else "PLAYING")
        self["title_label"].setText("{}{}{}".format(cat_prefix, ch, (" - " + epg) if epg else ""))
        self["time_label"].setText(
            "Playback: {}  /  Recorded: {}   |   File: {:.1f} MB   |   HDD Free: {:.1f} GB".format(
                _fmt_hms(self._play_offset_sec), _fmt_hms(rec_sec), mb, free_gb
            )
        )

    def guardLeave(self, action_kind="exit"):
        if not self.pvr_mgr.is_recording():
            try:
                self.session.nav.stopService()
            except Exception:
                pass
            # Return live playback to the channel that was recorded
            self.pvr_mgr.resume_recorded_channel(self.session, delay_sec=0.3)
            self.close("resumed_channel")
            return

        single = is_single_connection_enforced(self.pvr_mgr.playlist)
        if not single:
            try:
                self.session.nav.stopService()
            except Exception:
                pass
            self.close("open_dummy")
            return

        ch = self.pvr_mgr.channel_info.get("channel_name", "current channel")
        title = "Recording Active ({}) - 1-Connection Mode Protected".format(ch)
        choices = [
            ("1. Cancel (Continue watching & recording)", "cancel"),
            ("2. Stop recording and return to live '{}'".format(ch[:28]), "stop_and_exit"),
            ("3. Keep recording in background (0 extra connections -> Safe Mode)", "bg_dummy"),
            ("4. Keep recording in background (put TV in Standby)", "bg_standby"),
        ]
        self.session.openWithCallback(self._onGuardChoice, ChoiceBox, title=title, list=choices)

    def _onGuardChoice(self, ans):
        if not ans or ans[1] == "cancel":
            return
        act = ans[1]
        if act == "stop_and_exit":
            self.pvr_mgr.stop_recording("USER_STOP_EXIT")
            try:
                self.session.nav.stopService()
            except Exception:
                pass
            self.pvr_mgr.resume_recorded_channel(self.session)
            self.close("resumed_channel")
        elif act == "bg_dummy":
            try:
                self.session.nav.stopService()
            except Exception:
                pass
            self.close("open_dummy")
        elif act == "bg_standby":
            try:
                self.session.nav.stopService()
            except Exception:
                pass
            self.close("open_standby")