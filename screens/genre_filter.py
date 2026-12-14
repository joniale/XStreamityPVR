# -*- coding: utf-8 -*-
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen

from ..core.ratings_manager import (
    RatingsManager,
    count_items_per_genre,
    get_genres_for_media_type,
)
from .ratings_downloader import RatingsDownloaderScreen


class GenreFilterScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_GenreFilter" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#d29922" zPosition="1" />

        <widget name="title" position="110,75" size="1120,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="status_badge" position="1240,75" size="570,60" font="Regular;26" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;25" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="genre_list" position="110,218" size="1700,668" font="Regular;28" itemHeight="46" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="300,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="430,930" size="460,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="910,930" size="420,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1350,930" size="460,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(
        self,
        session,
        items,
        media_type="movie",
        category_name="",
        active_genres=None,
        match_mode="any",
        fallback_genres_map=None,
        require_selection=False,
    ):
        Screen.__init__(self, session)
        self.session = session
        self.media_items = list(items or [])
        self.media_type = media_type
        self.category_name = str(category_name or "Category").strip()
        self.selected_keys = set(active_genres or [])
        self.match_mode = "all" if match_mode == "all" else "any"
        self.fallback_genres_map = fallback_genres_map or {}
        self.require_selection = bool(require_selection)
        self.mgr = RatingsManager.get_instance()
        self.genres = get_genres_for_media_type(self.media_type)
        self._counts = {}

        self["title"] = Label("Genre Filter: {}".format(self.category_name[:40]))
        self["status_badge"] = Label("")
        self["subtitle"] = Label("OK: Select/Deselect Genres  |  REC/6: Download Missing Genres & Ratings  |  BLUE: OR/AND Mode")
        self["genre_list"] = MenuList([])

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Show Filtered List" if self.require_selection else "Apply Filter")
        self["key_yellow"] = Label("Clear Checks" if self.require_selection else "Clear Filter (Show All)")
        self["key_blue"] = Label("Match: ANY (OR)")

        self["actions"] = ActionMap(
            ["XStreamityActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.cancel,
                "red": self.cancel,
                "ok": self.toggleCurrent,
                "green": self.applyFilter,
                "yellow": self.clearFilter,
                "blue": self.toggleMode,
                "rec": self.fetchMissingMetadata,
                "6": self.fetchMissingMetadata,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
                "channelUp": lambda: self._move("pageUp"),
                "channelDown": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Genre Filter")
        self.refreshList()

    def _move(self, direction):
        ml = self["genre_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def refreshList(self):
        cur = self["genre_list"].getSelectedIndex()
        self._counts, cached_with_genres = count_items_per_genre(
            self.media_items,
            fallback_genres_map=self.fallback_genres_map,
        )

        rows = []
        for idx, g in enumerate(self.genres):
            key = g["key"]
            mark = "[X]" if key in self.selected_keys else "[ ]"
            cnt = self._counts.get(key, 0)
            rows.append(("{} {}  ({} titles)".format(mark, g["label"], cnt), key))

        self["genre_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["genre_list"].moveToIndex(cur)

        mode_lbl = "ALL (AND)" if self.match_mode == "all" else "ANY (OR)"
        self["key_blue"].setText("Match: {}".format(mode_lbl))
        self["status_badge"].setText(
            "{} selected | Genres cached: {}/{}".format(
                len(self.selected_keys), cached_with_genres, len(self.media_items)
            )
        )

    def toggleCurrent(self):
        sel = self["genre_list"].getCurrent()
        if not sel:
            return
        key = sel[1]
        if key in self.selected_keys:
            self.selected_keys.remove(key)
        else:
            self.selected_keys.add(key)
        self.refreshList()

    def toggleMode(self):
        self.match_mode = "all" if self.match_mode == "any" else "any"
        self.refreshList()

    def fetchMissingMetadata(self):
        missing = self.mgr.get_missing_genre_items(self.media_items)
        if not missing:
            self.session.open(
                MessageBox,
                "All {} titles in this selection already have Genres & Ratings cached!".format(len(self.media_items)),
                MessageBox.TYPE_INFO,
                timeout=4,
            )
            return
        self.session.openWithCallback(
            self._onDownloadFinished,
            RatingsDownloaderScreen,
            self.media_items,
            media_type=self.media_type,
            category_name=self.category_name,
            force_refetch=False,
            require_genres=True,
            include_scrapers=False,
        )

    def _onDownloadFinished(self, res=None):
        self.refreshList()

    def clearFilter(self):
        if self.require_selection:
            self.selected_keys.clear()
            self.refreshList()
            return
        self.close({"applied": True, "genres": [], "mode": self.match_mode})

    def applyFilter(self):
        if not self.selected_keys:
            if self.require_selection:
                self.session.open(
                    MessageBox,
                    "Select at least one genre with OK first, or press RED to cancel.",
                    MessageBox.TYPE_INFO,
                    timeout=4,
                )
                return
            self.clearFilter()
            return
        ordered = [g["key"] for g in self.genres if g["key"] in self.selected_keys]
        self.close({"applied": True, "genres": ordered, "mode": self.match_mode})

    def cancel(self):
        self.close(None)