# -*- coding: utf-8 -*-
import os

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.ProgressBar import ProgressBar
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from ..core.connection_manager import ConnectionManager
from ..core.pvr_config import get_hdd_free_gb, get_setting
from ..core.stream_recorder import TS_SYNC_BYTE

MIN_VALID_BYTES = 65536


class CountdownBufferScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_BufferCountdown" position="360,240" size="1200,560" backgroundColor="#100d1117" flags="wfNoBorder" zPosition="10">
        <eLabel position="0,0" size="1200,6" backgroundColor="#da3633" zPosition="1" />
        <eLabel position="0,554" size="1200,6" backgroundColor="#da3633" zPosition="1" />

        <widget name="header" position="50,35" size="1100,55" font="Regular;38" foregroundColor="#ff7b72" backgroundColor="#100d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="channel_title" position="50,105" size="1100,55" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#100d1117" halign="center" valign="center" transparent="1" zPosition="2" />

        <widget name="countdown_label" position="50,185" size="1100,90" font="Regular;64" foregroundColor="#3fb950" backgroundColor="#100d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="progress" position="120,295" size="960,26" backgroundColor="#21262d" foregroundColor="#2ea043" zPosition="2" />

        <widget name="stats_label" position="50,345" size="1100,50" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#100d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="status_label" position="50,405" size="1100,55" font="Regular;26" foregroundColor="#c9d1d9" backgroundColor="#100d1117" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="footer" position="50,485" size="1100,45" font="Regular;26" foregroundColor="#8b949e" backgroundColor="#100d1117" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, pvr_session_mgr, playlist, stream_url, channel_name, epg_title="", epg_desc="", category_name="", channel_info=None, user_agent=None):
        Screen.__init__(self, session)
        self.pvr_mgr = pvr_session_mgr
        self.playlist = playlist
        self.stream_url = stream_url
        self.channel_name = channel_name
        self.epg_title = epg_title
        self.epg_desc = epg_desc
        self.category_name = category_name
        self.channel_info = channel_info or {}
        self.user_agent = user_agent

        self.total_seconds = max(12, int(get_setting("buffer_countdown_sec", 12) or 12))
        self.remaining = float(self.total_seconds)
        self._extra_wait = 0.0
        self._aborted = False
        self._error_msg = None
        self._finished = False

        self["header"] = Label("● PVR BUFFER-RECORD-PLAY (1-CONNECTION PROTECTED)")
        cat_tag = "[{}] ".format(category_name) if category_name else ""
        display_epg = " - {}".format(epg_title) if epg_title else ""
        self["channel_title"] = Label("{}{}{}".format(cat_tag, channel_name, display_epg))
        self["countdown_label"] = Label("{} s".format(self.total_seconds))
        self["progress"] = ProgressBar()
        self["progress"].setValue(0)
        self["stats_label"] = Label("0.00 MB written  |  HDD free: {:.1f} GB".format(get_hdd_free_gb()))
        self["status_label"] = Label("Closing previous stream & starting safe recording...")
        self["footer"] = Label("Press EXIT / RED to abort recording")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "cancel": self.abortByUser,
                "red": self.abortByUser,
            },
            -2,
        )

        self._tick_timer = eTimer()
        self._tick_timer.callback.append(self._tick)
        self.onLayoutFinish.append(self._startRecording)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        try:
            self._tick_timer.stop()
        except Exception:
            pass

    def _startRecording(self):
        ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)

        ok = self.pvr_mgr.start_live_recording(
            session=self.session,
            playlist=self.playlist,
            stream_url=self.stream_url,
            channel_name=self.channel_name,
            epg_title=self.epg_title,
            epg_description=self.epg_desc,
            category_name=self.category_name,
            channel_info=self.channel_info,
            user_agent=self.user_agent,
            is_timer=False,
            on_error=self._onRecorderError,
            callback_busy=self._onBusy,
        )
        if not ok and not self._aborted:
            self._failAndClose("Could not acquire IPTV connection mutex for recording.")
            return

        self._tick_timer.start(500, False)

    def _onBusy(self, reason, details):
        self._error_msg = "Line busy ({}). Try again in 2 seconds.".format(reason)

    def _onRecorderError(self, code, msg):
        if not self._finished and not self._aborted:
            self._error_msg = "Stream error [{}]: {}".format(code, msg)

    def _has_valid_ts_header(self, filepath):
        if not filepath or not os.path.isfile(filepath):
            return False
        if os.path.getsize(filepath) < MIN_VALID_BYTES:
            return False
        try:
            with open(filepath, "rb") as f:
                buf = f.read(1024)
            return TS_SYNC_BYTE in buf
        except Exception:
            return False

    def _tick(self):
        if self._aborted or self._finished:
            return

        if self._error_msg:
            self._failAndClose(self._error_msg)
            return

        stats = self.pvr_mgr.get_stats()
        mb = float(stats.get("mb_written", 0.0) or 0.0)
        bw = int(stats.get("bytes_written", 0) or 0)
        fpath = stats.get("filepath", "")
        free_gb = get_hdd_free_gb()

        self["stats_label"].setText("{:.2f} MB written  |  HDD free: {:.1f} GB".format(mb, free_gb))

        if self.remaining > 0:
            self.remaining = max(0.0, self.remaining - 0.5)
            pct = int(((self.total_seconds - self.remaining) * 100.0) / float(self.total_seconds))
            self["progress"].setValue(max(0, min(100, pct)))
            self["countdown_label"].setText("{} s".format(int(self.remaining + 0.9)))
            if bw > 0:
                self["status_label"].setText("Stream alive! Buffering safe MPEG-TS recording to HDD...")
            else:
                self["status_label"].setText("Connecting to IPTV server (waiting for first TS packets)...")
            return

        if self._has_valid_ts_header(fpath):
            self._finished = True
            self._tick_timer.stop()
            self.close(True)
            return

        self._extra_wait += 0.5
        self["countdown_label"].setText("0 s")
        self["status_label"].setText("Waiting for valid MPEG-TS packets ({:.0f}/8s)...".format(self._extra_wait))
        if self._extra_wait >= 8.0:
            self._failAndClose("Stream did not deliver enough valid MPEG-TS data in time.")

    def _failAndClose(self, msg):
        self._aborted = True
        try:
            self._tick_timer.stop()
        except Exception:
            pass
        self.pvr_mgr.stop_recording("BUFFER_FAILED")
        self.session.openWithCallback(lambda *a: self.close(False), MessageBox, msg, MessageBox.TYPE_ERROR, timeout=7)

    def abortByUser(self):
        if self._aborted or self._finished:
            return
        self._aborted = True
        try:
            self._tick_timer.stop()
        except Exception:
            pass
        self.pvr_mgr.stop_recording("USER_ABORT_BUFFER")
        self.close(False)