# -*- coding: utf-8 -*-
import threading

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from ..core.connection_manager import ConnectionManager, STATE_DOWNLOAD_QUEUE
from ..core.download_queue import fetch_remote_content_length
from ..core.pvr_config import get_setting, is_single_connection_enforced


def _fmt_size(n, estimated=False):
    n = float(n or 0)
    if n <= 0:
        return "? size"
    gb = n / (1024.0 ** 3)
    txt = "{:.2f} GB".format(gb) if gb >= 1.0 else "{:.1f} MB".format(n / (1024.0 ** 2))
    return "~{} est".format(txt) if estimated else txt


def _fmt_dur(minutes):
    m = int(minutes or 0)
    if m <= 0:
        return ""
    h, rm = divmod(m, 60)
    return "{}h{:02d}m".format(h, rm) if h else "{}m".format(rm)


class BatchSelectQueueScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_BatchSelect" position="0,0" size="1920,1080" backgroundColor="#0d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#2ea043" zPosition="1" />

        <widget name="title" position="110,75" size="1150,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#161b22" transparent="1" zPosition="2" />
        <widget name="counter" position="1270,75" size="540,60" font="Regular;30" foregroundColor="#3fb950" backgroundColor="#161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;26" foregroundColor="#8b949e" backgroundColor="#161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#30363d" zPosition="2" />

        <widget name="items_list" position="110,220" size="1700,665" font="Regular;26" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#30363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="320,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="450,930" size="420,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="890,930" size="430,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1340,930" size="470,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, entries, playlist, header_title="Batch Select for PVR Download Queue"):
        Screen.__init__(self, session)
        self.entries = [dict(e) for e in (entries or [])]
        self.playlist = playlist or {}
        self.selected = set()
        self._probing = False
        self._probe_status = ""
        self._stop_probe = threading.Event()
        self._probe_lock = threading.RLock()

        self["title"] = Label(header_title)
        self["counter"] = Label("0 selected")
        self["subtitle"] = Label("OK: Mark/Unmark  |  [0]: Fetch highlighted size  |  BLUE: Fetch Sizes / Invert  |  GREEN: Queue")
        self["items_list"] = MenuList([])

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Add to Queue")
        self["key_yellow"] = Label("Select / Clear All")
        self["key_blue"] = Label("Fetch Sizes / Tools")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "MenuActions"],
            {
                "cancel": self.closeScreen,
                "red": self.closeScreen,
                "ok": self.toggleCurrent,
                "yellow": self.toggleAll,
                "blue": self.openToolsMenu,
                "menu": self.openToolsMenu,
                "0": self.probeHighlighted,
                "green": self.confirmEnqueue,
            },
            -2,
        )

        self._refresh_timer = eTimer()
        self._refresh_timer.callback.append(self._onTick)
        self.onLayoutFinish.append(self._onReady)
        self.onClose.append(self._onCloseCleanup)

    def _onReady(self):
        self.refreshList()
        self._refresh_timer.start(1000, False)

    def _onCloseCleanup(self):
        self._stop_probe.set()
        try:
            self._refresh_timer.stop()
        except Exception:
            pass

    def _onTick(self):
        if self._probing or self._probe_status:
            self.refreshList()

    def refreshList(self):
        cur = self["items_list"].getSelectedIndex()
        rows = []
        selected_bytes = 0
        with self._probe_lock:
            for idx, e in enumerate(self.entries):
                mark = "[X]" if idx in self.selected else "[ ]"
                dtype = str(e.get("dtype", "vod")).upper()
                sz = int(e.get("total_bytes", 0) or 0)
                est = int(e.get("estimated_bytes", 0) or 0)
                if idx in self.selected:
                    selected_bytes += (sz if sz > 0 else est)
                parts = []
                dur_txt = _fmt_dur(e.get("duration", 0))
                if dur_txt:
                    parts.append(dur_txt)
                if e.get("resolution"):
                    parts.append(str(e["resolution"]))
                if e.get("year"):
                    parts.append(str(e["year"]))
                if sz > 0:
                    parts.append(_fmt_size(sz, False))
                elif est > 0:
                    parts.append(_fmt_size(est, True))
                if e.get("date_str"):
                    parts.append(str(e["date_str"]))
                meta_txt = " | ".join(parts)
                suffix = "  ({})".format(meta_txt) if meta_txt else ""
                label = "{} [{}] {}{}".format(mark, dtype, e.get("title", ""), suffix)
                rows.append((label, idx))

            status_txt = self._probe_status

        self["items_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["items_list"].moveToIndex(cur)

        size_note = " | Total: {}".format(_fmt_size(selected_bytes)) if selected_bytes > 0 else ""
        self["counter"].setText("{} / {} selected{}".format(len(self.selected), len(self.entries), size_note))
        if status_txt:
            self["subtitle"].setText(status_txt)
        else:
            self["subtitle"].setText("OK: Mark/Unmark  |  [0]: Fetch highlighted size  |  BLUE: Fetch Sizes / Invert  |  GREEN: Queue")

    def toggleCurrent(self):
        sel = self["items_list"].getCurrent()
        if not sel:
            return
        idx = sel[1]
        if idx in self.selected:
            self.selected.remove(idx)
        else:
            self.selected.add(idx)
        self.refreshList()
        next_idx = idx + 1
        if next_idx < len(self.entries):
            self["items_list"].moveToIndex(next_idx)

    def toggleAll(self):
        if len(self.selected) == len(self.entries):
            self.selected.clear()
        else:
            self.selected = set(range(len(self.entries)))
        self.refreshList()

    def invertSelection(self):
        all_idx = set(range(len(self.entries)))
        self.selected = all_idx - self.selected
        self.refreshList()

    def openToolsMenu(self):
        choices = [
            ("Fetch size for highlighted item [Key 0]", "probe_one"),
            ("Fetch sizes for marked [X] items ({})".format(len(self.selected)), "probe_marked"),
            ("Fetch sizes for ALL items ({})".format(len(self.entries)), "probe_all"),
            ("Invert selection", "invert"),
            ("Cancel", "cancel"),
        ]
        self.session.openWithCallback(self._onToolChoice, ChoiceBox, title="Size Lookup & Selection Tools", list=choices)

    def _onToolChoice(self, ans):
        if not ans:
            return
        act = ans[1]
        if act == "invert":
            self.invertSelection()
        elif act == "probe_one":
            self.probeHighlighted()
        elif act == "probe_marked":
            if not self.selected:
                self.session.open(MessageBox, "No items marked [X].", MessageBox.TYPE_INFO, timeout=3)
                return
            self._startProbe(sorted(self.selected))
        elif act == "probe_all":
            self._startProbe(list(range(len(self.entries))))

    def probeHighlighted(self):
        sel = self["items_list"].getCurrent()
        if sel:
            self._startProbe([sel[1]])

    def _startProbe(self, indices):
        if self._probing:
            self._stop_probe.set()
            return

        cm = ConnectionManager.get_instance()
        single = is_single_connection_enforced(self.playlist)
        summary = cm.get_status_summary()
        if single and (summary.get("active_count", 0) > 0 or summary.get("external_iptv")):
            self.session.openWithCallback(
                lambda ans: self._onStopBgAndProbe(ans, indices),
                MessageBox,
                "1-Connection Mode: Background TV/stream is currently using the IPTV line.\n\n"
                "Stop background playback and fetch remote file size(s) now?",
                MessageBox.TYPE_YESNO,
                default=True,
            )
            return

        self._runProbeWorker(indices, single)

    def _onStopBgAndProbe(self, answer, indices):
        if answer:
            ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)
            self._runProbeWorker(indices, is_single_connection_enforced(self.playlist))

    def _runProbeWorker(self, indices, single):
        targets = [i for i in indices if int(self.entries[i].get("total_bytes", 0) or 0) <= 0]
        if not targets:
            self.session.open(MessageBox, "Size already known for selected item(s).", MessageBox.TYPE_INFO, timeout=3)
            return

        self._stop_probe.clear()
        self._probing = True
        cm = ConnectionManager.get_instance()

        def _worker():
            try:
                total_t = len(targets)
                delay = float(get_setting("release_delay_sec", 1.5) or 1.5)
                for n, idx in enumerate(targets, start=1):
                    if self._stop_probe.is_set():
                        break
                    with self._probe_lock:
                        self._probe_status = "Probing remote size {}/{}...".format(n, total_t)
                        url = self.entries[idx].get("url", "")
                    ev = threading.Event()
                    tok_box = {"tok": None}
                    cm.acquire(
                        STATE_DOWNLOAD_QUEUE,
                        self.playlist,
                        "Probe size",
                        callback_ok=lambda t: (tok_box.__setitem__("tok", t), ev.set()),
                        callback_busy=lambda r, d: ev.set(),
                    )
                    ev.wait(8.0)
                    tok = tok_box["tok"]
                    if tok is None:
                        with self._probe_lock:
                            self._probe_status = "Stopped: line became busy."
                        break
                    try:
                        sz = fetch_remote_content_length(url, timeout=(8, 10))
                        if sz > 0:
                            with self._probe_lock:
                                self.entries[idx]["total_bytes"] = sz
                        else:
                            with self._probe_lock:
                                self._probe_status = "Server did not report Content-Length."
                    except Exception as e:
                        print("[XStreamityPVR][Batch] Probe error:", e)
                    finally:
                        cm.release(tok, apply_cooldown=True)
                    if single and n < total_t:
                        self._stop_probe.wait(delay + 0.1)
            finally:
                with self._probe_lock:
                    self._probing = False
                    if "busy" not in self._probe_status and "Content-Length" not in self._probe_status:
                        self._probe_status = ""

        threading.Thread(target=_worker, daemon=True).start()
        self.refreshList()

    def confirmEnqueue(self):
        if not self.selected:
            self.session.open(MessageBox, "No items selected.", MessageBox.TYPE_INFO, timeout=4)
            return
        self._stop_probe.set()
        chosen = [self.entries[i] for i in sorted(self.selected)]
        from ..core.queue_ui_helpers import process_enqueued_items
        process_enqueued_items(self.session, chosen, self.playlist, on_finished=self.close)

    def closeScreen(self):
        self._stop_probe.set()
        self.close()