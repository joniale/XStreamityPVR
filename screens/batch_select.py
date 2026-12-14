# -*- coding: utf-8 -*-
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen


def _fmt_size(n, estimated=False):
    n = float(n or 0)
    if n <= 0:
        return ""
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
    <screen name="XStreamityPVR_BatchSelect" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#2ea043" zPosition="1" />

        <widget name="title" position="110,75" size="1150,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="counter" position="1270,75" size="540,60" font="Regular;30" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;26" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="items_list" position="110,220" size="1700,665" font="Regular;26" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="340,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="470,930" size="440,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="930,930" size="440,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1390,930" size="420,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, entries, playlist, header_title="Batch Select for PVR Download Queue"):
        Screen.__init__(self, session)
        self.entries = [dict(e) for e in (entries or [])]
        self.playlist = playlist or {}
        self.selected = set()

        self["title"] = Label(header_title)
        self["counter"] = Label("0 selected")
        self["subtitle"] = Label("Press OK to mark/unmark items, then GREEN to add them to the PVR Download Queue")
        self["items_list"] = MenuList([])

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Add to Queue")
        self["key_yellow"] = Label("Select / Clear All")
        self["key_blue"] = Label("Invert Selection")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "ok": self.toggleCurrent,
                "yellow": self.toggleAll,
                "blue": self.invertSelection,
                "green": self.confirmEnqueue,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self.refreshList)

    def _move(self, direction):
        ml = self["items_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def refreshList(self):
        cur = self["items_list"].getSelectedIndex()
        rows = []
        selected_bytes = 0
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

        self["items_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["items_list"].moveToIndex(cur)

        size_note = " | Total: {}".format(_fmt_size(selected_bytes)) if selected_bytes > 0 else ""
        self["counter"].setText("{} / {} selected{}".format(len(self.selected), len(self.entries), size_note))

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

    def confirmEnqueue(self):
        if not self.selected:
            self.session.open(MessageBox, "No items selected.", MessageBox.TYPE_INFO, timeout=4)
            return
        chosen = [self.entries[i] for i in sorted(self.selected)]
        from ..core.queue_ui_helpers import process_enqueued_items
        process_enqueued_items(self.session, chosen, self.playlist, on_finished=self.close)