# -*- coding: utf-8 -*-
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Screens.Screen import Screen
from enigma import eTimer

from ..core.pvr_config import get_setting


class ConflictDialog(Screen):
    skin = """
    <screen name="XStreamityPVR_ConflictDialog" position="310,220" size="1300,620" backgroundColor="#0d1117" flags="wfNoBorder" zPosition="20">
        <eLabel position="0,0" size="1300,8" backgroundColor="#d29922" zPosition="1" />
        <eLabel position="0,612" size="1300,8" backgroundColor="#d29922" zPosition="1" />

        <widget name="header" position="50,35" size="1200,55" font="Regular;38" foregroundColor="#d29922" backgroundColor="#0d1117" halign="center" transparent="1" zPosition="2" />
        <widget name="timer_info" position="50,115" size="1200,110" font="Regular;30" foregroundColor="#f0f6fc" backgroundColor="#0d1117" halign="center" transparent="1" zPosition="2" />
        <widget name="conflict_info" position="50,235" size="1200,90" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#0d1117" halign="center" transparent="1" zPosition="2" />
        <widget name="countdown_label" position="50,340" size="1200,90" font="Regular;30" foregroundColor="#58a6ff" backgroundColor="#0d1117" halign="center" transparent="1" zPosition="2" />

        <eLabel position="50,470" size="1200,2" backgroundColor="#30363d" zPosition="2" />
        <widget name="key_red" position="60,505" size="560,70" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#0d1117" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="680,505" size="560,70" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#0d1117" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, timer_dict, conflict_desc):
        Screen.__init__(self, session)
        self.timer_dict = timer_dict
        self.conflict_desc = conflict_desc
        self.remaining = int(get_setting("conflict_dialog_sec", 30) or 30)
        self.default_action = get_setting("conflict_default_action", "prioritize_timer")

        start_str = datetime.fromtimestamp(float(timer_dict["start_ts"])).strftime("%H:%M")
        end_str = datetime.fromtimestamp(float(timer_dict["end_ts"])).strftime("%H:%M")

        self["header"] = Label("⚠ SCHEDULED TIMER CONFLICT (1-CONNECTION MODE)")
        self["timer_info"] = Label(
            "Upcoming Timer: {} - {}\nSchedule: {} -> {}".format(
                timer_dict.get("channel_name", ""),
                timer_dict.get("title", ""),
                start_str,
                end_str,
            )
        )
        self["conflict_info"] = Label("Line Currently Busy: {}".format(conflict_desc))
        self["countdown_label"] = Label("")

        self["key_red"] = Label("RED / EXIT: Keep Current (Skip Timer)")
        self["key_green"] = Label("GREEN / OK: Start Timer Now")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "ok": self.chooseTimer,
                "green": self.chooseTimer,
                "cancel": self.chooseCurrent,
                "red": self.chooseCurrent,
            },
            -2,
        )

        self._tick_timer = eTimer()
        self._tick_timer.callback.append(self._tick)
        self.onLayoutFinish.append(self._start)
        self.onClose.append(self._stop)

    def _start(self):
        self._updateCountdown()
        self._tick_timer.start(1000, False)

    def _stop(self):
        try:
            self._tick_timer.stop()
        except Exception:
            pass

    def _updateCountdown(self):
        def_txt = "START TIMER (pause/stop current)" if self.default_action == "prioritize_timer" else "KEEP CURRENT (skip timer)"
        self["countdown_label"].setText(
            "Default action in {}s: {}".format(self.remaining, def_txt)
        )

    def _tick(self):
        self.remaining -= 1
        if self.remaining <= 0:
            self._stop()
            self.close(self.default_action == "prioritize_timer")
            return
        self._updateCountdown()

    def chooseTimer(self):
        self._stop()
        self.close(True)

    def chooseCurrent(self):
        self._stop()
        self.close(False)