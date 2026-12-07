# -*- coding: utf-8 -*-
import time
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.ConfigList import ConfigListScreen
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.config import (
    ConfigClock,
    ConfigSelection,
    ConfigSelectionNumber,
    ConfigText,
    ConfigYesNo,
    NoSave,
    getConfigListEntry,
)
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen

from ..core.timer_manager import (
    REPEAT_CUSTOM,
    REPEAT_DAILY,
    REPEAT_ONCE,
    REPEAT_WEEKDAYS,
    REPEAT_WEEKLY,
    TimerManager,
)

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class TimerEditorScreen(ConfigListScreen, Screen):
    skin = """
    <screen name="XStreamityPVR_TimerEditor" position="140,80" size="1640,920" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="0,0" size="1640,6" backgroundColor="#2ea043" zPosition="1" />
        <widget name="title" position="40,25" size="1560,55" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#000d1117" transparent="1" zPosition="2" />
        <widget name="channel_label" position="40,85" size="1560,42" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#000d1117" transparent="1" zPosition="2" />
        <eLabel position="40,138" size="1560,2" backgroundColor="#30363d" zPosition="2" />

        <widget name="config" position="40,155" size="1560,650" font="Regular;28" itemHeight="50" foregroundColor="#e6edf3" backgroundColor="#000d1117" scrollbarMode="showOnDemand" zPosition="2" />
        <widget name="HelpWindow" position="0,0" size="1,1" transparent="1" zPosition="3" />

        <eLabel position="40,820" size="1560,2" backgroundColor="#30363d" zPosition="2" />
        <widget name="key_red" position="40,840" size="400,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="1200,840" size="400,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#000d1117" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, timer_data, existing_timer_id=None):
        Screen.__init__(self, session)
        self.session = session
        self.timer_data = dict(timer_data or {})
        self.existing_timer_id = existing_timer_id
        self.mgr = TimerManager.get_instance()

        self["title"] = Label("Edit Recording Timer" if existing_timer_id else "New Recording Timer")
        self["channel_label"] = Label("Channel: {}".format(self.timer_data.get("channel_name", "IPTV Channel")))
        self["HelpWindow"] = Pixmap()
        self["HelpWindow"].hide()
        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Save Timer")

        self.list = []
        ConfigListScreen.__init__(self, self.list, session=self.session)

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "green": self.saveTimer,
            },
            -2,
        )

        self._initConfig()
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Recording Timer")

    def _initConfig(self):
        now = time.time()
        start_ts = float(self.timer_data.get("start_ts") or (now + 120))
        end_ts = float(self.timer_data.get("end_ts") or (start_ts + 3600))
        dur_min = max(5, int(round((end_ts - start_ts) / 60.0)))

        start_dt = datetime.fromtimestamp(start_ts)
        self.titleCfg = NoSave(ConfigText(default=str(self.timer_data.get("title", "Scheduled Recording")), fixed_size=False))
        self.dateCfg = NoSave(ConfigText(default=start_dt.strftime("%Y-%m-%d"), fixed_size=False))
        self.startClockCfg = NoSave(ConfigClock(default=int(start_ts)))
        self.durMinCfg = NoSave(ConfigSelectionNumber(5, 720, 5, default=min(720, dur_min)))
        self.prePadCfg = NoSave(ConfigSelectionNumber(0, 30, 1, default=int(self.timer_data.get("pre_pad_min", 2))))
        self.postPadCfg = NoSave(ConfigSelectionNumber(0, 60, 1, default=int(self.timer_data.get("post_pad_min", 5))))
        self.repeatCfg = NoSave(ConfigSelection(
            default=str(self.timer_data.get("repeat_mode", REPEAT_ONCE)),
            choices=[
                (REPEAT_ONCE, "Once"),
                (REPEAT_DAILY, "Daily"),
                (REPEAT_WEEKLY, "Weekly"),
                (REPEAT_WEEKDAYS, "Monday - Friday"),
                (REPEAT_CUSTOM, "Custom Weekdays"),
            ],
        ))
        cur_days = set(int(d) for d in self.timer_data.get("repeat_days", []))
        self.dayCfgs = [NoSave(ConfigYesNo(default=(i in cur_days))) for i in range(7)]

        self._buildList()

    def _buildList(self):
        self.list = [
            getConfigListEntry("Title:", self.titleCfg),
            getConfigListEntry("Date (YYYY-MM-DD):", self.dateCfg),
            getConfigListEntry("Start Time (HH:MM):", self.startClockCfg),
            getConfigListEntry("Duration (minutes):", self.durMinCfg),
            getConfigListEntry("Pre-Padding (minutes before):", self.prePadCfg),
            getConfigListEntry("Post-Padding (minutes after):", self.postPadCfg),
            getConfigListEntry("Repeat Mode:", self.repeatCfg),
        ]
        if self.repeatCfg.value == REPEAT_CUSTOM:
            for i, name in enumerate(DAY_NAMES):
                self.list.append(getConfigListEntry("  Day - {}:".format(name), self.dayCfgs[i]))

        self["config"].setList(self.list)

    def keyLeft(self):
        ConfigListScreen.keyLeft(self)
        if self["config"].getCurrent() and self["config"].getCurrent()[1] == self.repeatCfg:
            self._buildList()

    def keyRight(self):
        ConfigListScreen.keyRight(self)
        if self["config"].getCurrent() and self["config"].getCurrent()[1] == self.repeatCfg:
            self._buildList()

    def saveTimer(self):
        try:
            base_date = datetime.strptime(self.dateCfg.value.strip(), "%Y-%m-%d")
        except Exception:
            self.session.open(MessageBox, "Invalid date format. Use YYYY-MM-DD.", MessageBox.TYPE_ERROR, timeout=5)
            return

        hh, mm = self.startClockCfg.value
        start_dt = base_date.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        start_ts = start_dt.timestamp()
        end_ts = start_ts + int(self.durMinCfg.value) * 60
        rep_days = [i for i, cfg_d in enumerate(self.dayCfgs) if cfg_d.value]

        if self.repeatCfg.value == REPEAT_CUSTOM and not rep_days:
            self.session.open(MessageBox, "Select at least one weekday for Custom repeat.", MessageBox.TYPE_WARNING, timeout=4)
            return

        overlaps = self.mgr.find_overlapping_timers(
            start_ts,
            end_ts,
            pre_pad_min=int(self.prePadCfg.value),
            post_pad_min=int(self.postPadCfg.value),
            ignore_id=self.existing_timer_id,
        )

        payload = dict(self.timer_data)
        payload.update({
            "title": self.titleCfg.value.strip() or "Scheduled Recording",
            "start_ts": start_ts,
            "end_ts": end_ts,
            "pre_pad_min": int(self.prePadCfg.value),
            "post_pad_min": int(self.postPadCfg.value),
            "repeat_mode": self.repeatCfg.value,
            "repeat_days": rep_days,
        })

        if overlaps:
            ov = overlaps[0]
            ov_start = datetime.fromtimestamp(float(ov["start_ts"])).strftime("%d/%m %H:%M")
            self.session.openWithCallback(
                lambda ans: self._commitSave(payload) if ans else None,
                MessageBox,
                "Time Overlap Warning!\nThis overlaps with: {} - {} ({})\n\nSave anyway?".format(
                    ov.get("channel_name"), ov.get("title"), ov_start
                ),
                MessageBox.TYPE_YESNO,
                default=False,
            )
            return

        self._commitSave(payload)

    def _commitSave(self, payload):
        if self.existing_timer_id:
            self.mgr.update_timer(self.existing_timer_id, payload)
        else:
            self.mgr.add_timer(payload)
        self.close(True)


class AutoTimerEditorScreen(ConfigListScreen, Screen):
    skin = TimerEditorScreen.skin

    def __init__(self, session, playlist):
        Screen.__init__(self, session)
        self.session = session
        self.playlist = playlist or {}
        self.mgr = TimerManager.get_instance()

        self["title"] = Label("New AutoTimer Rule (Keyword Match)")
        self["channel_label"] = Label("Automatically creates timers when EPG updates match your keyword")
        self["HelpWindow"] = Pixmap()
        self["HelpWindow"].hide()
        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Save AutoTimer")

        self.kwCfg = NoSave(ConfigText(default="", fixed_size=False))
        self.inDescCfg = NoSave(ConfigYesNo(default=True))
        self.chFilterCfg = NoSave(ConfigText(default="", fixed_size=False))
        self.prePadCfg = NoSave(ConfigSelectionNumber(0, 30, 1, default=2))
        self.postPadCfg = NoSave(ConfigSelectionNumber(0, 60, 1, default=5))

        self.list = [
            getConfigListEntry("Keyword (title match):", self.kwCfg),
            getConfigListEntry("Also search inside EPG description:", self.inDescCfg),
            getConfigListEntry("Channel filter (optional substring):", self.chFilterCfg),
            getConfigListEntry("Pre-Padding (minutes):", self.prePadCfg),
            getConfigListEntry("Post-Padding (minutes):", self.postPadCfg),
        ]
        ConfigListScreen.__init__(self, self.list, session=self.session)

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "green": self.saveRule,
            },
            -2,
        )
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("New AutoTimer Rule")

    def saveRule(self):
        kw = self.kwCfg.value.strip()
        if len(kw) < 2:
            self.session.open(MessageBox, "Enter a keyword of at least 2 characters.", MessageBox.TYPE_WARNING, timeout=4)
            return
        self.mgr.add_autotimer({
            "keyword": kw,
            "search_in_desc": bool(self.inDescCfg.value),
            "channel_filter": self.chFilterCfg.value.strip(),
            "playlist": self.playlist,
            "pre_pad_min": int(self.prePadCfg.value),
            "post_pad_min": int(self.postPadCfg.value),
        })
        self.close(True)