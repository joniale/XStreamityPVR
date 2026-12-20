# -*- coding: utf-8 -*-
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen

from ..core.ratings_manager import STANDARD_GENRES
from ..core.smart_finder_engine import (
    CONTENT_TYPES,
    RATING_THRESHOLDS,
)


class SmartFinderFilterScreen(Screen):
    """
    Step 2: Tag & Criteria Selector with 4-State Toggle:
    [   ] -> [AND] (Mandatory) -> [OR ] (At least 1 OR) -> [OPT] (Optional boost, never hides) -> [   ]
    Supports [0] Expand Scope when opened straight inside a specific folder.
    """

    skin = """
    <screen name="XStreamityPVR_SmartFinderFilter" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#d29922" zPosition="1" />

        <widget name="title" position="110,75" size="1060,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="status_badge" position="1180,75" size="600,60" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;23" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="filter_list" position="110,218" size="1700,668" font="Regular;28" itemHeight="46" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="300,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="430,930" size="460,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="910,930" size="420,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1350,930" size="430,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, mode, scopes, playlist, origin="xstreamity", lock_mode=False, can_expand_scope=False):
        Screen.__init__(self, session)
        self.session = session
        self.mode = mode  # "live" | "vod" | "series"
        self.origin = origin
        self.lock_mode = bool(lock_mode)
        self.can_expand_scope = bool(can_expand_scope)
        self.scopes = list(scopes or [])
        self.playlist = playlist or {}
        self.criteria_states = {}  # key -> "AND" | "OR" | "OPT"
        self.use_ai = True

        self._updateHeader()
        self["status_badge"] = Label("")
        expand_hint = " | [0]: Folders" if self.can_expand_scope else ""
        ai_hint = " | BLUE: AI" if self.mode == "live" else ""
        self["subtitle"] = Label(
            "OK: [ ]->[AND]->[OR]->[OPT] (OPT=optional boost) | YELLOW: Clear" + ai_hint + expand_hint + " | GREEN: Search"
        )
        self["filter_list"] = MenuList([])

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Search EPG Now" if self.mode == "live" else "Search Catalog Now")
        self["key_yellow"] = Label("Clear All Filters")
        self["key_blue"] = Label("AI Batch: ON" if self.mode == "live" else "")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "ok": self.cycleCurrent,
                "green": self.startSearch,
                "yellow": self.clearAll,
                "blue": self.toggleAI,
                "0": self.expandScope,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
                "channelUp": lambda: self._move("pageUp"),
                "channelDown": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.all_items = self._buildItems()
        self.onLayoutFinish.append(self.refreshList)

    def _updateHeader(self):
        scope_desc = self.scopes[0]["name"] if len(self.scopes) == 1 else "{} Folders".format(len(self.scopes))
        self["title"] = Label("Filters: {} ({})".format(scope_desc[:38], self.mode.upper()))

    def _move(self, direction):
        ml = self["filter_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def _buildItems(self):
        items = []
        if self.mode == "live":
            items.append({"header": "--- CONTENT TYPE / FORMAT ---"})
            for c in CONTENT_TYPES:
                items.append({"key": c["key"], "label": c["label"], "type": "type"})

        items.append({"header": "--- MINIMUM RATING ---"})
        for r in RATING_THRESHOLDS:
            items.append({"key": r["key"], "label": r["label"], "type": "rating"})

        items.append({"header": "--- GENRES & TONES ---"})
        for g in STANDARD_GENRES:
            items.append({"key": g["key"], "label": g["label"], "type": "genre"})

        return items

    def toggleAI(self):
        if self.mode != "live":
            return
        self.use_ai = not self.use_ai
        self["key_blue"].setText("AI Batch: {}".format("ON" if self.use_ai else "OFF"))

    def expandScope(self):
        if not self.can_expand_scope:
            return
        from .smart_finder_scope import SmartFinderScopeScreen
        init_cid = str(self.scopes[0].get("data", "")) if self.scopes else ""
        self.session.openWithCallback(
            self._onScopeClosed,
            SmartFinderScopeScreen,
            self.mode,
            self.playlist,
            origin=self.origin,
            lock_mode=True,
            initial_category_id=init_cid,
        )

    def _onScopeClosed(self, res=None):
        if isinstance(res, dict) and res.get("exit_all"):
            self.close(res)

    def cycleCurrent(self):
        sel = self["filter_list"].getCurrent()
        if not sel or not sel[1]:
            return
        key = sel[1]
        cur_state = self.criteria_states.get(key)
        if cur_state is None:
            self.criteria_states[key] = "AND"
        elif cur_state == "AND":
            self.criteria_states[key] = "OR"
        elif cur_state == "OR":
            self.criteria_states[key] = "OPT"
        else:
            self.criteria_states.pop(key, None)
        self.refreshList()

    def clearAll(self):
        self.criteria_states.clear()
        self.refreshList()

    def refreshList(self):
        cur = self["filter_list"].getSelectedIndex()
        rows = []
        and_cnt = sum(1 for v in self.criteria_states.values() if v == "AND")
        or_cnt = sum(1 for v in self.criteria_states.values() if v == "OR")
        opt_cnt = sum(1 for v in self.criteria_states.values() if v == "OPT")

        for it in self.all_items:
            if "header" in it:
                rows.append((it["header"], None))
                continue
            k = it["key"]
            mode = self.criteria_states.get(k)
            if mode == "AND":
                tag = "[AND]"
            elif mode == "OR":
                tag = "[OR ]"
            elif mode == "OPT":
                tag = "[OPT]"
            else:
                tag = "[   ]"
            rows.append(("{} {}".format(tag, it["label"]), k))

        self["filter_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["filter_list"].moveToIndex(cur)

        self["status_badge"].setText("Active: {} AND, {} OR, {} OPT".format(and_cnt, or_cnt, opt_cnt))

    def startSearch(self):
        if not self.criteria_states:
            self.session.open(MessageBox, "Please select at least one criteria ([AND], [OR] or [OPT]).", MessageBox.TYPE_INFO, timeout=4)
            return

        from .smart_finder_results import SmartFinderResultsScreen
        self.session.openWithCallback(
            self._onResultsClosed,
            SmartFinderResultsScreen,
            self.mode,
            self.scopes,
            dict(self.criteria_states),
            self.playlist,
            use_ai=self.use_ai,
            origin=self.origin,
        )

    def _onResultsClosed(self, res=None):
        if isinstance(res, dict) and res.get("exit_all"):
            self.close(res)