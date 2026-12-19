# -*- coding: utf-8 -*-
import os

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.Screen import Screen

from ..core.pvr_config import get_setting


class SmartFinderScopeScreen(Screen):
    """
    Step 1: Scope Selector.
    Distinguishes strictly between origin="openvix" (OpenViX bouquets)
    and origin="xstreamity" (active XStreamityPVR playlist categories).
    Supports lock_mode=True and pre-selecting the caller's current category.
    """

    skin = """
    <screen name="XStreamityPVR_SmartFinderScope" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="title" position="110,75" size="1150,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="mode_badge" position="1270,75" size="540,60" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;26" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="items_list" position="110,220" size="1700,665" font="Regular;28" itemHeight="50" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="320,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="450,930" size="440,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="910,930" size="420,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1350,930" size="460,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(
        self,
        session,
        initial_mode="live",
        playlist=None,
        origin="xstreamity",
        lock_mode=False,
        initial_category_id=None,
    ):
        Screen.__init__(self, session)
        self.session = session
        self.mode = initial_mode  # "live" | "vod" | "series"
        self.origin = origin      # "openvix" | "xstreamity"
        self.lock_mode = bool(lock_mode)
        self.playlist = playlist or {}
        self.initial_category_id = str(initial_category_id) if initial_category_id is not None else ""
        self.selected_indices = set()
        self.scopes = []

        orig_lbl = "OpenViX Bouquets" if self.origin == "openvix" else "XStreamityPVR"
        self["title"] = Label("Smart Content Finder - Scope ({})".format(orig_lbl))
        self["mode_badge"] = Label("")
        self["subtitle"] = Label(
            "OK: Mark/Unmark Folder  |  YELLOW: Select/Clear All  |  GREEN: Choose Filters"
            + ("" if self.lock_mode else "  |  BLUE: Switch Mode")
        )
        self["items_list"] = MenuList([])

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Next: Choose Filters")
        self["key_yellow"] = Label("Select / Clear All")
        self["key_blue"] = Label("" if self.lock_mode else "Mode: Live TV")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "ok": self.toggleCurrent,
                "green": self.proceedNext,
                "yellow": self.toggleAll,
                "blue": self.cycleMode,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
                "channelUp": lambda: self._move("pageUp"),
                "channelDown": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self._loadScopes)

    def _move(self, direction):
        ml = self["items_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def cycleMode(self):
        if self.lock_mode:
            return
        modes = ["live", "vod", "series"]
        idx = modes.index(self.mode) if self.mode in modes else 0
        self.mode = modes[(idx + 1) % len(modes)]
        self.initial_category_id = ""
        self._loadScopes()

    def _loadScopes(self):
        mode_lbls = {"live": "Live TV EPG", "vod": "VOD Movies", "series": "TV Series"}
        self["mode_badge"].setText("MODE: {}".format(mode_lbls.get(self.mode, "").upper()))
        if not self.lock_mode:
            self["key_blue"].setText("Mode: {}".format(mode_lbls.get(self.mode, "")))
        self.selected_indices = set()
        self.scopes = []

        if self.mode == "live" and self.origin == "openvix":
            self.scopes.append({"key": "__all__", "name": "[ ALL OPENVIX LIVE BOUQUETS ]", "data": "__all__"})
            from ..core.epg_gap_filler import EPGGapFiller
            gf = EPGGapFiller.get_instance()
            skip_adult = bool(get_setting("gapfill_skip_adult", True))
            for fp in gf._active_bouquet_paths():
                fname = os.path.basename(fp)
                if skip_adult and ("adult" in fname.lower() or "18+" in fname.lower()):
                    continue
                bname = fname.replace("userbouquet.", "").replace(".tv", "").replace("bouquetmakerxtream_live_", "").replace("_", " ")
                self.scopes.append({"key": fp, "name": bname, "data": fp})

        elif self.mode == "live":
            # XStreamityPVR active playlist Live categories
            self.scopes.append({"key": "__all__", "name": "[ ALL LIVE CATEGORIES (PLAYLIST) ]", "data": "0"})
            data_sec = self.playlist.get("data") or {}
            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get("livehidden") or []))
            for c in (data_sec.get("live_categories") or []):
                cid = str(c.get("category_id", "")).strip()
                cname = str(c.get("category_name", "")).strip()
                if cid and cname and cid not in hidden:
                    self.scopes.append({"key": cid, "name": cname, "data": cid})

        elif self.mode == "vod":
            self.scopes.append({"key": "__all__", "name": "[ ALL VOD MOVIES / ALL FOLDERS ]", "data": "0"})
            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get("vodhidden") or []))
            cats = (self.playlist.get("data") or {}).get("vod_categories") or []
            for c in cats:
                cid = str(c.get("category_id", "")).strip()
                cname = str(c.get("category_name", "")).strip()
                if cid and cname and cid not in hidden:
                    self.scopes.append({"key": cid, "name": cname, "data": cid})

        else:
            self.scopes.append({"key": "__all__", "name": "[ ALL TV SERIES / ALL FOLDERS ]", "data": "0"})
            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get("serieshidden") or []))
            cats = (self.playlist.get("data") or {}).get("series_categories") or []
            for c in cats:
                cid = str(c.get("category_id", "")).strip()
                cname = str(c.get("category_name", "")).strip()
                if cid and cname and cid not in hidden:
                    self.scopes.append({"key": cid, "name": cname, "data": cid})

        # Pre-select the caller's highlighted category if provided
        if self.initial_category_id and self.initial_category_id not in ("", "0", "-1", "-2"):
            for idx, sc in enumerate(self.scopes):
                if str(sc.get("data")) == self.initial_category_id:
                    self.selected_indices = {idx}
                    break

        self.refreshList()
        if self.selected_indices:
            self["items_list"].moveToIndex(min(self.selected_indices))

    def refreshList(self):
        cur = self["items_list"].getSelectedIndex()
        rows = []
        for idx, sc in enumerate(self.scopes):
            mark = "[X]" if idx in self.selected_indices else "[ ]"
            rows.append(("{} {}".format(mark, sc["name"]), idx))
        self["items_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["items_list"].moveToIndex(cur)

    def toggleCurrent(self):
        sel = self["items_list"].getCurrent()
        if not sel:
            return
        idx = sel[1]
        if idx == 0:
            if 0 in self.selected_indices:
                self.selected_indices.clear()
            else:
                self.selected_indices = {0}
        else:
            self.selected_indices.discard(0)
            if idx in self.selected_indices:
                self.selected_indices.remove(idx)
            else:
                self.selected_indices.add(idx)
        self.refreshList()

    def toggleAll(self):
        if len(self.selected_indices) == len(self.scopes) - 1:
            self.selected_indices.clear()
        else:
            self.selected_indices = set(range(1, len(self.scopes)))
        self.refreshList()

    def proceedNext(self):
        if not self.selected_indices:
            self.selected_indices = {0}

        chosen_scopes = [self.scopes[i] for i in sorted(self.selected_indices)]
        from .smart_finder_filters import SmartFinderFilterScreen
        self.session.openWithCallback(
            self._onFiltersClosed,
            SmartFinderFilterScreen,
            self.mode,
            chosen_scopes,
            self.playlist,
            origin=self.origin,
            lock_mode=self.lock_mode,
        )

    def _onFiltersClosed(self, res=None):
        if isinstance(res, dict) and res.get("exit_all"):
            self.close(res)