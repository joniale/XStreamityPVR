# -*- coding: utf-8 -*-
import os

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Components.ProgressBar import ProgressBar
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from ..core.connection_manager import ConnectionManager
from ..core.download_queue import (
    DownloadQueueManager,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_PAUSED_TIMER,
    STATUS_PENDING,
)


def _fmt_size(n):
    n = float(n or 0)
    gb = n / (1024.0 ** 3)
    if gb >= 1.0:
        return "{:.2f} GB".format(gb)
    return "{:.1f} MB".format(n / (1024.0 ** 2))


def _fmt_dur(minutes):
    m = int(minutes or 0)
    if m <= 0:
        return ""
    h, rm = divmod(m, 60)
    return "{}h{:02d}m".format(h, rm) if h else "{}m".format(rm)


def _fmt_eta(sec):
    sec = int(sec or 0)
    if sec <= 0:
        return "--:--"
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return "{:d}h {:02d}m".format(h, m)
    return "{:02d}:{:02d}".format(m, s)


def _disk_summary(path):
    try:
        st = os.statvfs(path if os.path.exists(path) else "/media/hdd")
        free_b = float(st.f_bavail * st.f_frsize)
        tot_b = float(st.f_blocks * st.f_frsize)
        return "Free Space: {} of {}".format(_fmt_size(free_b), _fmt_size(tot_b))
    except Exception:
        return "Free Space: --"


class DownloadQueueScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_DownloadQueue" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="title" position="110,75" size="1050,60" font="Regular;42" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="hdd_label" position="1170,75" size="640,60" font="Regular;28" foregroundColor="#8b949e" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="active_title" position="110,145" size="1700,45" font="Regular;32" foregroundColor="#58a6ff" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="progress" position="110,198" size="1700,26" backgroundColor="#0021262d" foregroundColor="#2ea043" zPosition="2" />
        <widget name="active_stats" position="110,235" size="1700,38" font="Regular;28" foregroundColor="#c9d1d9" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="active_path" position="110,275" size="1700,34" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />

        <eLabel position="110,320" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="priority_hint" position="110,328" size="1700,36" font="Regular;24" foregroundColor="#3fb950" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="queue_list" position="110,372" size="1700,515" font="Regular;26" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="320,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="450,930" size="420,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="890,930" size="440,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1350,930" size="460,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.queue_mgr = DownloadQueueManager.get_instance()

        self["title"] = Label("Download Queue (PVR)")
        self["hdd_label"] = Label("Free Space: --")
        self["active_title"] = Label("No active download")
        self["progress"] = ProgressBar()
        self["active_stats"] = Label("0.0 MB / 0.0 MB  |  0.00 MB/s  |  ETA --:--")
        self["active_path"] = Label("Folder: {}".format(self.queue_mgr.get_download_dir()))
        self["priority_hint"] = Label(
            "Priority: [1] Top (Next)  |  [2/CH+] Up  |  [8/CH-] Down  |  [9] Bottom  |  [0] Probe Sizes  |  [YELLOW] Menu"
        )
        self["queue_list"] = MenuList([])

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Start / Pause")
        self["key_yellow"] = Label("Actions / Priority")
        self["key_blue"] = Label("Standby on finish: NO")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions", "MenuActions"],
            {
                "cancel": self.closeScreen,
                "red": self.closeScreen,
                "green": self.toggleStartPause,
                "ok": self.toggleStartPause,
                "yellow": self.openActionsMenu,
                "blue": self.toggleStandby,
                "up": lambda: self._moveCursor("moveUp"),
                "down": lambda: self._moveCursor("moveDown"),
                "left": lambda: self._moveCursor("pageUp"),
                "right": lambda: self._moveCursor("pageDown"),
                "nextBouquet": self.moveUp,
                "prevBouquet": self.moveDown,
                "channelUp": self.moveUp,
                "channelDown": self.moveDown,
                "1": self.moveToTop,
                "2": self.moveUp,
                "8": self.moveDown,
                "9": self.moveToBottom,
                "0": self.probeSizes,
                "menu": self.openActionsMenu,
            },
            -2,
        )

        self._refresh_timer = eTimer()
        self._refresh_timer.callback.append(self.refreshUI)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._onCloseCleanup)

    def _moveCursor(self, direction):
        ml = self["queue_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def _onReady(self):
        self.refreshUI()
        self._refresh_timer.start(1000, False)

    def _onCloseCleanup(self):
        try:
            self._refresh_timer.stop()
        except Exception:
            pass

    def refreshUI(self, force_index=None):
        items = self.queue_mgr.get_items()
        dl_dir = self.queue_mgr.get_download_dir()
        total_known = sum(
            int(x.get("total_bytes") or x.get("estimated_bytes") or 0)
            for x in items
            if x["status"] != STATUS_COMPLETED
        )
        pending_count = sum(1 for x in items if x["status"] in (STATUS_PENDING, STATUS_PAUSED, STATUS_PAUSED_TIMER, STATUS_DOWNLOADING))
        self["hdd_label"].setText("{}  |  Queued: {} ({})".format(_disk_summary(dl_dir), pending_count, _fmt_size(total_known) if total_known else "?"))

        standby = self.queue_mgr.get_standby_on_finish()
        self["key_blue"].setText("Standby on finish: {}".format("YES" if standby else "NO"))

        running = self.queue_mgr.is_running() and not self.queue_mgr.is_paused()
        self["key_green"].setText("Pause Queue" if running else "Start / Resume")

        active = next((x for x in items if x["status"] == STATUS_DOWNLOADING), None)
        if active:
            dl = active.get("downloaded_bytes", 0)
            tot = active.get("total_bytes", 0)
            pct = int((dl * 100) / tot) if tot > 0 else 0
            spd = (active.get("speed_bps", 0) or 0) / (1024.0 * 1024.0)
            eta = _fmt_eta(active.get("eta_sec", 0))
            self["active_title"].setText("[{}] {}".format(active.get("dtype", "VOD").upper(), active.get("title", "")))
            self["progress"].setValue(max(0, min(100, pct)))
            self["active_stats"].setText(
                "{} / {} ({}%)  |  {:.2f} MB/s  |  ETA {}".format(
                    _fmt_size(dl), _fmt_size(tot) if tot > 0 else "?", pct, spd, eta
                )
            )
            self["active_path"].setText("Saving to: {}".format(active.get("filepath", dl_dir)))
        else:
            if self.queue_mgr.is_probing():
                self["active_title"].setText("Probing remote file sizes...")
            else:
                self["active_title"].setText(
                    "Queue paused" if self.queue_mgr.is_paused() else "No active download"
                )
            self["progress"].setValue(0)
            self["active_stats"].setText("GREEN/OK: Start/Pause  |  [0]: Probe Missing Sizes  |  YELLOW: Actions")
            self["active_path"].setText("Download folder: {}".format(dl_dir))

        status_tags = {
            STATUS_PENDING: "WAITING",
            STATUS_DOWNLOADING: "DOWNLOADING",
            STATUS_PAUSED: "PAUSED",
            STATUS_PAUSED_TIMER: "TIMER PAUSE",
            STATUS_COMPLETED: "DOWNLOADED",
            STATUS_FAILED: "ERROR",
            STATUS_CANCELLED: "CANCELLED",
        }
        cur_idx = force_index if force_index is not None else self["queue_list"].getSelectedIndex()
        menu_entries = []
        for pos, it in enumerate(items, start=1):
            tag = status_tags.get(it["status"], it["status"])
            dl_sz = _fmt_size(it.get("downloaded_bytes", 0))
            tot = int(it.get("total_bytes", 0) or 0)
            est = int(it.get("estimated_bytes", 0) or 0)
            if tot > 0:
                sz_txt = "{}/{}".format(dl_sz, _fmt_size(tot))
            elif est > 0:
                sz_txt = "{}/~{} est".format(dl_sz, _fmt_size(est))
            else:
                sz_txt = "{}/?".format(dl_sz)
            meta_parts = []
            dur_txt = _fmt_dur(it.get("duration", 0))
            if dur_txt:
                meta_parts.append(dur_txt)
            if it.get("resolution"):
                meta_parts.append(str(it["resolution"]))
            if it.get("year"):
                meta_parts.append(str(it["year"]))
            meta_str = (" | " + " | ".join(meta_parts)) if meta_parts else ""
            s_prefix = (it["series_name"] + " - ") if (it.get("series_name") and not it.get("title", "").lower().startswith(it["series_name"].lower())) else ""
            err = " ({})".format(it["error"]) if it.get("error") else ""
            label = "#{:02d} [{}] [{}] {}{}{} | {}{}".format(
                pos, tag, it.get("dtype", "vod").upper(), s_prefix, it.get("title", ""), meta_str, sz_txt, err
            )
            menu_entries.append((label, it["id"]))

        self["queue_list"].setList(menu_entries)
        if menu_entries and 0 <= cur_idx < len(menu_entries):
            self["queue_list"].moveToIndex(cur_idx)

    def probeSizes(self):
        cm = ConnectionManager.get_instance()
        summary = cm.get_status_summary()
        if summary.get("active_count", 0) > 0 or summary.get("external_iptv"):
            self.session.openWithCallback(
                self._onStopAndProbe,
                MessageBox,
                "An active IPTV playback/download is using the line.\nStop playback and probe missing sizes now?",
                MessageBox.TYPE_YESNO,
                default=True,
            )
            return
        self.queue_mgr.probe_missing_sizes_async(on_done=lambda: None)
        self.refreshUI()

    def _onStopAndProbe(self, answer):
        if answer:
            ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)
            self.queue_mgr.probe_missing_sizes_async(on_done=lambda: None)
            self.refreshUI()

    def toggleStartPause(self):
        if self.queue_mgr.is_running() and not self.queue_mgr.is_paused():
            self.queue_mgr.pause_all(by_timer=False)
            self.refreshUI()
            return

        cm = ConnectionManager.get_instance()
        ext = cm.check_external_iptv_service()
        summary = cm.get_status_summary()
        if summary.get("active_count", 0) > 0 or ext:
            self.session.openWithCallback(
                self._onStopLiveConfirm,
                MessageBox,
                "An active IPTV playback is currently using the line.\nStop playback and start the Download Queue?",
                MessageBox.TYPE_YESNO,
                default=True,
            )
            return

        self.queue_mgr.start_queue()
        self.refreshUI()

    def _onStopLiveConfirm(self, answer):
        if answer:
            ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)
            self.queue_mgr.start_queue()
            self.refreshUI()

    def toggleStandby(self):
        self.queue_mgr.set_standby_on_finish(not self.queue_mgr.get_standby_on_finish())
        self.refreshUI()

    def openActionsMenu(self):
        sel = self["queue_list"].getCurrent()
        items = self.queue_mgr.get_items()
        target = next((x for x in items if sel and x["id"] == sel[1]), None)

        choices = []
        if target and target["status"] == STATUS_DOWNLOADING:
            choices.append(("Cancel current download", "cancel_current"))
        elif target:
            choices.append(("Prioritize & Download NOW (pause current)", "prioritize_now"))
            choices.append(("Move to Top (Download Next) [Key 1]", "move_top"))
            choices.append(("Move Up 1 position [Key 2 / CH+]", "move_up"))
            choices.append(("Move Down 1 position [Key 8 / CH-]", "move_down"))
            choices.append(("Move to Bottom [Key 9]", "move_bottom"))
            choices.append(("Delete this entry (keep file)", "delete_entry"))
            choices.append(("Delete entry AND file on HDD", "delete_entry_file"))

        choices.extend([
            ("Probe missing remote sizes [Key 0]", "probe_sizes"),
            ("Sort queue by status", "sort_queue"),
            ("Delete all finished / failed entries", "clear_finished"),
            ("Cancel", "cancel"),
        ])

        self.session.openWithCallback(
            lambda ans: self._onActionChoice(ans, target),
            ChoiceBox,
            title="Select an action:",
            list=choices,
        )

    def _onActionChoice(self, answer, target):
        if not answer:
            return
        act = answer[1]
        new_idx = None
        if act == "cancel_current":
            self.queue_mgr.cancel_current()
        elif act == "prioritize_now" and target:
            self.queue_mgr.prioritize_now(target["id"])
            new_idx = 0
        elif act == "move_top" and target:
            new_idx = self.queue_mgr.move_to_top(target["id"])
        elif act == "move_up" and target:
            new_idx = self.queue_mgr.move_item(target["id"], -1)
        elif act == "move_down" and target:
            new_idx = self.queue_mgr.move_item(target["id"], 1)
        elif act == "move_bottom" and target:
            new_idx = self.queue_mgr.move_to_bottom(target["id"])
        elif act == "delete_entry" and target:
            self.queue_mgr.remove_item(target["id"], delete_file=False)
        elif act == "delete_entry_file" and target:
            self.queue_mgr.remove_item(target["id"], delete_file=True)
        elif act == "probe_sizes":
            self.probeSizes()
        elif act == "sort_queue":
            self.queue_mgr.sort_items()
        elif act == "clear_finished":
            self.queue_mgr.clear_finished()
        self.refreshUI(force_index=new_idx)

    def moveToTop(self):
        sel = self["queue_list"].getCurrent()
        if sel:
            new_idx = self.queue_mgr.move_to_top(sel[1])
            if new_idx is not None:
                self.refreshUI(force_index=new_idx)

    def moveToBottom(self):
        sel = self["queue_list"].getCurrent()
        if sel:
            new_idx = self.queue_mgr.move_to_bottom(sel[1])
            if new_idx is not None:
                self.refreshUI(force_index=new_idx)

    def moveUp(self):
        sel = self["queue_list"].getCurrent()
        if sel:
            new_idx = self.queue_mgr.move_item(sel[1], -1)
            if new_idx is not None:
                self.refreshUI(force_index=new_idx)

    def moveDown(self):
        sel = self["queue_list"].getCurrent()
        if sel:
            new_idx = self.queue_mgr.move_item(sel[1], 1)
            if new_idx is not None:
                self.refreshUI(force_index=new_idx)

    def closeScreen(self):
        self.close()