# -*- coding: utf-8 -*-
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from ..core.live_pvr_session import LivePVRSessionManager
from ..core.timer_manager import TIMER_RECORDING, TimerManager
from .pvr_player import PVRPlayerScreen
from .timer_editor import AutoTimerEditorScreen, TimerEditorScreen


class TimersScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_Timers" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#2ea043" zPosition="1" />

        <widget name="title" position="110,75" size="1050,60" font="Regular;42" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="mode_label" position="1180,75" size="580,60" font="Regular;30" foregroundColor="#d29922" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="hint" position="110,145" size="1680,45" font="Regular;25" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1680,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="timer_list" position="110,220" size="1680,665" font="Regular;26" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1680,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="320,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="450,930" size="420,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="890,930" size="440,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1350,930" size="420,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, active_playlist=None):
        Screen.__init__(self, session)
        self.session = session
        self.active_playlist = active_playlist or {}
        self.mgr = TimerManager.get_instance()
        self.view_mode = "timers"

        self["title"] = Label("PVR Recording Timers")
        self["mode_label"] = Label("View: Timers")
        self["hint"] = Label("OK: Edit / Watch Active  |  GREEN: Toggle / New Rule  |  YELLOW: Actions & Scan  |  BLUE: Switch View")
        self["timer_list"] = MenuList([])

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Toggle / Add")
        self["key_yellow"] = Label("Actions / Scan")
        self["key_blue"] = Label("AutoTimer Rules")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions", "MenuActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "ok": self.handleOk,
                "green": self.handleGreen,
                "yellow": self.handleYellow,
                "menu": self.handleYellow,
                "blue": self.switchView,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
            },
            -2,
        )

        self._tick = eTimer()
        self._tick.callback.append(self.refreshList)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._onCloseCleanup)

    def _move(self, direction):
        ml = self["timer_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def _onReady(self):
        self.refreshList()
        self._tick.start(3000, False)

    def _onCloseCleanup(self):
        try:
            self._tick.stop()
        except Exception:
            pass

    def switchView(self):
        self.view_mode = "autotimers" if self.view_mode == "timers" else "timers"
        self.refreshList()

    def refreshList(self):
        cur = self["timer_list"].getSelectedIndex()
        rows = []
        if self.view_mode == "timers":
            self["title"].setText("PVR Recording Timers")
            self["mode_label"].setText("View: Timers")
            self["key_blue"].setText("AutoTimer Rules")
            for t in self.mgr.get_timers():
                en = "ON" if t.get("enabled", True) else "OFF"
                st = str(t.get("status", "scheduled")).upper()
                dt_s = datetime.fromtimestamp(float(t["start_ts"])).strftime("%d/%m %H:%M")
                dt_e = datetime.fromtimestamp(float(t["end_ts"])).strftime("%H:%M")
                rep = t.get("repeat_mode", "once")
                rep_tag = " [{}]".format(rep.upper()) if rep != "once" else ""
                err = " ({})".format(t["error"]) if t.get("error") else ""
                label = "[{} | {}] {} -> {} | {} - {}{}{}".format(
                    en, st, dt_s, dt_e, t.get("channel_name", ""), t.get("title", ""), rep_tag, err
                )
                rows.append((label, t))
        else:
            self["title"].setText("PVR AutoTimer Rules")
            self["mode_label"].setText("View: AutoTimers")
            self["key_blue"].setText("Scheduled Timers")
            for r in self.mgr.get_autotimers():
                en = "ON" if r.get("enabled", True) else "OFF"
                ch_f = r.get("channel_filter") or "Any channel"
                label = "[{}] Keyword: '{}'  |  Channel: {}  |  Pad: -{}m/+{}m".format(
                    en, r.get("keyword", ""), ch_f, r.get("pre_pad_min", 2), r.get("post_pad_min", 5)
                )
                rows.append((label, r))

        self["timer_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["timer_list"].moveToIndex(cur)

    def handleOk(self):
        sel = self["timer_list"].getCurrent()
        if not sel:
            return
        item = sel[1]
        if self.view_mode == "timers":
            if item.get("status") == TIMER_RECORDING:
                pvr_mgr = LivePVRSessionManager.get_instance()
                if pvr_mgr.is_recording():
                    self.session.open(PVRPlayerScreen, pvr_mgr)
                    return
            self.session.openWithCallback(
                lambda *a: self.refreshList(),
                TimerEditorScreen,
                item,
                existing_timer_id=item["id"],
            )
        else:
            self.mgr.toggle_autotimer(item["id"])
            self.refreshList()

    def handleGreen(self):
        if self.view_mode == "autotimers":
            self.session.openWithCallback(
                lambda *a: self.refreshList(),
                AutoTimerEditorScreen,
                self.active_playlist,
            )
            return
        sel = self["timer_list"].getCurrent()
        if sel:
            self.mgr.toggle_timer(sel[1]["id"])
            self.refreshList()

    def handleYellow(self):
        sel = self["timer_list"].getCurrent()
        choices = []
        if self.view_mode == "timers":
            choices.append(("New Manual Timer (pick channel)...", "new_manual"))
            if sel:
                choices.append(("Delete selected timer", "delete_one"))
            choices.append(("Clear completed / cancelled timers", "clear_done"))
        else:
            choices.append(("Add new AutoTimer rule", "add_rule"))
            if sel:
                choices.append(("Delete selected AutoTimer rule", "delete_rule"))
        choices.append(("Run AutoTimer EPG Scan Now", "run_scan"))
        choices.append(("Cancel", "cancel"))

        def _cb(ans):
            if not ans:
                return
            act = ans[1]
            if act == "new_manual":
                self._openManualChannelPicker()
                return
            elif act == "delete_one" and sel:
                self.mgr.delete_timer(sel[1]["id"])
            elif act == "clear_done":
                self.mgr.clear_finished_timers()
            elif act == "add_rule":
                self.session.openWithCallback(lambda *a: self.refreshList(), AutoTimerEditorScreen, self.active_playlist)
                return
            elif act == "delete_rule" and sel:
                self.mgr.delete_autotimer(sel[1]["id"])
            elif act == "run_scan":
                created = self.mgr.evaluate_autotimers()
                self.session.open(
                    MessageBox,
                    "AutoTimer EPG Scan complete: {} new timer(s) scheduled.".format(created),
                    MessageBox.TYPE_INFO,
                    timeout=5,
                )
            self.refreshList()

        self.session.openWithCallback(_cb, ChoiceBox, title="Timer Actions", list=choices)

    def _openManualChannelPicker(self):
        if not self.active_playlist:
            self.session.open(MessageBox, "Open a playlist first or use EPG Search.", MessageBox.TYPE_INFO, timeout=4)
            return
        from .epg_search import _load_visible_channels
        epg_to_ch = _load_visible_channels(self.active_playlist)
        flat = []
        seen_urls = set()
        for ch_list in epg_to_ch.values():
            for ch in ch_list:
                if ch["stream_url"] not in seen_urls:
                    seen_urls.add(ch["stream_url"])
                    flat.append(ch)
        flat.sort(key=lambda x: x["channel_name"].lower())
        if not flat:
            self.session.open(MessageBox, "No visible channels loaded for this playlist.", MessageBox.TYPE_INFO, timeout=4)
            return

        ch_choices = [("[{}] {}".format(c["category_name"], c["channel_name"]) if c["category_name"] else c["channel_name"], c) for c in flat[:250]]

        def _on_ch(ans):
            if not ans:
                return
            ch = ans[1]
            self.session.openWithCallback(
                lambda *a: self.refreshList(),
                TimerEditorScreen,
                {
                    "playlist": self.active_playlist,
                    "channel_name": ch["channel_name"],
                    "category_name": ch["category_name"],
                    "stream_url": ch["stream_url"],
                    "epg_channel_id": ch["epg_channel_id"],
                    "title": ch["channel_name"] + " Manual Recording",
                },
            )

        self.session.openWithCallback(_on_ch, ChoiceBox, title="Select Channel for Manual Timer", list=ch_choices)