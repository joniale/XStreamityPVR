# -*- coding: utf-8 -*-
from Components.Label import Label
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer
import Tools.Notifications as Notifications

from ..core.connection_manager import ConnectionManager
from ..core.pvr_config import get_setting, is_single_connection_enforced


class RecIndicatorOverlay(Screen):
    skin = """
    <screen name="XStreamityPVR_RecIndicator" position="1510,24" size="370,48" backgroundColor="#cc8b0000" flags="wfNoBorder" zPosition="15">
        <eLabel position="0,0" size="370,2" backgroundColor="#ff4d4d" zPosition="1" />
        <eLabel position="0,46" size="370,2" backgroundColor="#ff4d4d" zPosition="1" />
        <widget name="rec_text" position="10,4" size="350,40" font="Regular;23" foregroundColor="#ffffff" backgroundColor="#cc8b0000" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self["rec_text"] = Label("● REC  00:00:00")

    def updateRecText(self, text):
        try:
            self["rec_text"].setText(str(text))
        except Exception:
            pass


def _get_rec_dialog(session):
    dlg = getattr(session, "_xstreamitypvr_rec_dlg", None)
    if dlg is None:
        dlg = session.instantiateDialog(RecIndicatorOverlay)
        session._xstreamitypvr_rec_dlg = dlg
    return dlg


class RecIndicatorController:
    """
    Keeps the red REC pilot visible across all screens, handles max-duration
    prompts, and blocks accidental external OpenViX IPTV zapping in 1-conn mode.
    """

    def __init__(self, session, session_mgr):
        self.session = session
        self.session_mgr = session_mgr
        self._timer = eTimer()
        self._timer.callback.append(self._tick)
        self._visible = False
        self._dialog_open = False
        self._last_ext_warn_ts = 0

    def start(self):
        self._tick()
        try:
            self._timer.start(1000, False)
        except Exception:
            pass

    def stop(self):
        try:
            self._timer.stop()
        except Exception:
            pass
        self._hide()

    def _hide(self):
        if self._visible:
            try:
                dlg = getattr(self.session, "_xstreamitypvr_rec_dlg", None)
                if dlg is not None:
                    dlg.hide()
            except Exception:
                pass
            self._visible = False

    def _tick(self):
        try:
            if self.session_mgr.is_recording():
                stats = self.session_mgr.get_stats()
                sec = int(stats.get("elapsed_sec", 0) or 0)
                h, rem = divmod(sec, 3600)
                m, s = divmod(rem, 60)
                mb = float(stats.get("mb_written", 0.0) or 0.0)
                dlg = _get_rec_dialog(self.session)
                dlg.updateRecText("● REC {:02d}:{:02d}:{:02d} ({:.0f} MB)".format(h, m, s, mb))
                dlg.show()
                self._visible = True

                # Protect 1-connection recording if OpenViX starts an external IPTV bouquet stream
                if is_single_connection_enforced(self.session_mgr.playlist):
                    cm = ConnectionManager.get_instance()
                    ext = cm.check_external_iptv_service()
                    if ext:
                        cm.stop_external_enigma2_service()
                        import time
                        now = time.monotonic()
                        if now - self._last_ext_warn_ts > 5.0:
                            self._last_ext_warn_ts = now
                            ch = self.session_mgr.channel_info.get("channel_name", "Live IPTV")
                            Notifications.AddNotification(
                                MessageBox,
                                "1-Connection PVR Protection:\nExternal IPTV playback was stopped because '{}' is recording.\n"
                                "Open XStreamityPVR to watch or stop the recording.".format(ch),
                                MessageBox.TYPE_WARNING,
                                timeout=6,
                            )

                max_mins = self.session_mgr.consume_max_duration_alert()
                if max_mins is not None and not self._dialog_open:
                    self._open_max_duration_prompt(max_mins)
            else:
                self._hide()
        except Exception:
            pass

    def _open_max_duration_prompt(self, max_mins):
        timeout_sec = int(get_setting("max_record_confirm_sec", 60) or 60)
        self._dialog_open = True
        hrs = max_mins / 60.0
        ch = self.session_mgr.channel_info.get("channel_name", "Live IPTV")
        msg = (
            "PVR Recording Safety Limit Reached!\n\n"
            "Channel: {}\n"
            "You have been recording for {} minutes ({:.1f} h).\n\n"
            "Do you want to CONTINUE recording for 1 more hour?\n"
            "(Recording will STOP automatically if you choose No or do not answer within {}s)"
        ).format(ch, max_mins, hrs, timeout_sec)

        def _cb(ans=None):
            self._dialog_open = False
            if ans is True:
                self.session_mgr.extend_recording_minutes(60)
            else:
                self.session_mgr.stop_recording("MAX_DURATION_TIMEOUT")

        Notifications.AddNotificationWithCallback(
            _cb, MessageBox, msg, MessageBox.TYPE_YESNO, timeout=timeout_sec, default=False
        )