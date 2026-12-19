# -*- coding: utf-8 -*-
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Sources.List import List
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen

from ..core.pvr_config import (
    DESC_SOURCE_TMDB,
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    get_setting,
    set_setting,
)
from ..core.ratings_manager import (
    ALL_DESC_SOURCES,
    ALL_RATING_SOURCES,
    DESC_SOURCE_LABELS,
    RATING_SOURCE_LABELS,
    RatingsManager,
    strip_rating_prefix,
)
from .ratings_downloader import RatingsDownloaderScreen


class RatingsCompareScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_RatingsCompare" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="60,40" size="1800,1000" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="60,40" size="1800,6" backgroundColor="#58a6ff" zPosition="1" />

        <widget name="title" position="90,62" size="1060,52" font="Regular;38" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="active_badge" position="1160,62" size="670,52" font="Regular;24" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <eLabel position="90,122" size="1740,42" backgroundColor="#0021262d" zPosition="1" />
        <widget name="hdr_title" position="102,122" size="948,42" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#0021262d" halign="left" valign="center" transparent="1" zPosition="2" />
        <widget name="hdr_imdb" position="1060,122" size="150,42" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="hdr_rtc" position="1214,122" size="150,42" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="hdr_rta" position="1368,122" size="150,42" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="hdr_fa" position="1522,122" size="150,42" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="hdr_tmdb" position="1676,122" size="150,42" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="2" />

        <widget source="compare_list" render="Listbox" position="90,170" size="1740,460" foregroundColor="#00e6edf3" backgroundColor="#00161b22" foregroundColorSelected="#00ffffff" backgroundColorSelected="#001f6feb" scrollbarMode="showOnDemand" enableWrapAround="1" transparent="0" zPosition="2">
            <convert type="TemplatedMultiContent">{"template": [
                MultiContentEntryText(pos=(12, 0), size=(948, 46), font=0, color=0x00e6edf3, color_sel=0x00ffffff, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=0),
                MultiContentEntryText(pos=(970, 0), size=(150, 46), font=0, color=0x00e6edf3, color_sel=0x00ffffff, flags=RT_HALIGN_CENTER|RT_VALIGN_CENTER, text=1),
                MultiContentEntryText(pos=(1124, 0), size=(150, 46), font=0, color=0x00e6edf3, color_sel=0x00ffffff, flags=RT_HALIGN_CENTER|RT_VALIGN_CENTER, text=2),
                MultiContentEntryText(pos=(1278, 0), size=(150, 46), font=0, color=0x00e6edf3, color_sel=0x00ffffff, flags=RT_HALIGN_CENTER|RT_VALIGN_CENTER, text=3),
                MultiContentEntryText(pos=(1432, 0), size=(150, 46), font=0, color=0x00e6edf3, color_sel=0x00ffffff, flags=RT_HALIGN_CENTER|RT_VALIGN_CENTER, text=4),
                MultiContentEntryText(pos=(1586, 0), size=(150, 46), font=0, color=0x00e6edf3, color_sel=0x00ffffff, flags=RT_HALIGN_CENTER|RT_VALIGN_CENTER, text=5),
                ],
                "fonts": [gFont("Regular", 24)],
                "itemHeight": 46,
                "scrollbarMode": "showOnDemand"
                }</convert>
        </widget>

        <eLabel position="90,645" size="1740,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="detail_title" position="90,658" size="1740,42" font="Regular;27" foregroundColor="#58a6ff" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="detail_desc_hdr" position="90,702" size="1740,34" font="Regular;22" foregroundColor="#d29922" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="detail_desc" position="90,740" size="1740,145" font="Regular;24" foregroundColor="#c9d1d9" backgroundColor="#00161b22" valign="top" transparent="1" zPosition="2" />

        <eLabel position="90,895" size="1740,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="shortcut_bar" position="90,906" size="1740,36" font="Regular;21" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />

        <widget name="key_red" position="90,952" size="280,55" font="Regular;26" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="390,952" size="560,55" font="Regular;26" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="970,952" size="420,55" font="Regular;26" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1410,952" size="420,55" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, items, media_type="movie", category_name=""):
        Screen.__init__(self, session)
        self.session = session
        self.media_items = [dict(x) for x in (items or [])]
        self.media_type = media_type
        self.category_name = str(category_name or "Category").strip()
        self.mgr = RatingsManager.get_instance()

        self.sort_source = str(get_setting("rating_source", RATING_SOURCE_TMDB) or RATING_SOURCE_TMDB)
        if self.sort_source not in ALL_RATING_SOURCES:
            self.sort_source = RATING_SOURCE_TMDB

        self.desc_source = str(get_setting("desc_source", DESC_SOURCE_TMDB) or DESC_SOURCE_TMDB)
        if self.desc_source not in ALL_DESC_SOURCES:
            self.desc_source = DESC_SOURCE_TMDB

        self.sort_desc = str(get_setting("ratings_sort_dir", "desc") or "desc") != "asc"
        self._records = {}
        self._sorted_uids = []

        self["title"] = Label("Ratings Comparison: {}".format(self.category_name[:42]))
        self["active_badge"] = Label("")

        self["hdr_title"] = Label("Title (Year)")
        self["hdr_imdb"] = Label("IMDb")
        self["hdr_rtc"] = Label("RT-C")
        self["hdr_rta"] = Label("RT-A")
        self["hdr_fa"] = Label("FA")
        self["hdr_tmdb"] = Label("TMDB")

        self["compare_list"] = List([], enableWrapAround=True)
        self["compare_list"].onSelectionChanged.append(self.onRowChanged)

        self["detail_title"] = Label("")
        self["detail_desc_hdr"] = Label("")
        self["detail_desc"] = Label("")
        self["shortcut_bar"] = Label(
            "OK: Jump to Item  |  [1] IMDb  [2] RT-Crit  [3] RT-Aud  [4] FA  [5] TMDB  |  [0] Desc Source  |  [REC/6] Fetch Menu"
        )

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Apply Source & Sort Menu")
        self["key_yellow"] = Label("Next Source")
        self["key_blue"] = Label("Order: High -> Low")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.closeWithoutApply,
                "red": self.closeWithoutApply,
                "ok": self.selectAndJumpToItem,
                "OK": self.selectAndJumpToItem,
                "green": self.applyAndClose,
                "yellow": self.cycleSortSource,
                "blue": self.toggleSortDirection,
                "up": self.goUp,
                "down": self.goDown,
                "left": self.pageUp,
                "right": self.pageDown,
                "channelUp": self.pageUp,
                "channelDown": self.pageDown,
                "nextBouquet": self.pageUp,
                "prevBouquet": self.pageDown,
                "1": lambda: self.setSortSource(RATING_SOURCE_IMDB),
                "2": lambda: self.setSortSource(RATING_SOURCE_RT_CRITIC),
                "3": lambda: self.setSortSource(RATING_SOURCE_RT_AUDIENCE),
                "4": lambda: self.setSortSource(RATING_SOURCE_FA),
                "5": lambda: self.setSortSource(RATING_SOURCE_TMDB),
                "0": self.cycleDescSource,
                "rec": self.openFetchMenu,
                "6": self.openFetchMenu,
            },
            -2,
        )

        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Ratings Comparison")
        self.reloadFromCache()

    def reloadFromCache(self):
        uids = [it["uid"] for it in self.media_items]
        self._records = self.mgr.get_records_for_uids(uids)
        self.rebuildTable()

    def _col_title(self, src, text):
        if self.sort_source == src:
            arrow = "v" if self.sort_desc else "^"
            return "[{} {}]".format(text, arrow)
        return text

    def rebuildTable(self):
        r_lbl = RATING_SOURCE_LABELS.get(self.sort_source, "TMDB")
        d_lbl = DESC_SOURCE_LABELS.get(self.desc_source, "TMDB")
        dir_txt = "High -> Low" if self.sort_desc else "Low -> High"

        self["active_badge"].setText("Sort: {} ({})  |  Desc: {}".format(r_lbl, dir_txt, d_lbl))
        self["key_blue"].setText("Order: {}".format(dir_txt))
        self["key_yellow"].setText("Source: {}".format(r_lbl))
        self["key_green"].setText("Apply {} + {} to Menu".format(r_lbl, d_lbl.split(" ")[0]))

        self["hdr_title"].setText("Title (Year) - {} items".format(len(self.media_items)))
        self["hdr_imdb"].setText(self._col_title(RATING_SOURCE_IMDB, "IMDb"))
        self["hdr_rtc"].setText(self._col_title(RATING_SOURCE_RT_CRITIC, "RT-C"))
        self["hdr_rta"].setText(self._col_title(RATING_SOURCE_RT_AUDIENCE, "RT-A"))
        self["hdr_fa"].setText(self._col_title(RATING_SOURCE_FA, "FA"))
        self["hdr_tmdb"].setText(self._col_title(RATING_SOURCE_TMDB, "TMDB"))

        sorted_items = sorted(
            self.media_items,
            key=lambda it: self.mgr.sort_key_for_score(
                self._records.get(it["uid"]),
                self.sort_source,
                it.get("title", ""),
                descending=self.sort_desc,
            ),
        )

        self._sorted_uids = [it["uid"] for it in sorted_items]
        rows = []
        for pos, it in enumerate(sorted_items, start=1):
            uid = it["uid"]
            rec = self._records.get(uid)
            clean_title = strip_rating_prefix(it.get("title", ""))
            yr = str((rec.get("year") if rec else "") or it.get("year", "") or "").strip()
            disp = "#{:03d} {}".format(pos, clean_title)
            if yr and yr not in disp:
                disp = "{} ({})".format(disp, yr)
            if len(disp) > 58:
                disp = disp[:55] + "..."

            s_imdb = self.mgr.format_score(rec, RATING_SOURCE_IMDB)
            s_rtc = self.mgr.format_score(rec, RATING_SOURCE_RT_CRITIC)
            s_rta = self.mgr.format_score(rec, RATING_SOURCE_RT_AUDIENCE)
            s_fa = self.mgr.format_score(rec, RATING_SOURCE_FA)
            s_tmdb = self.mgr.format_score(rec, RATING_SOURCE_TMDB)

            rows.append((disp, s_imdb, s_rtc, s_rta, s_fa, s_tmdb, uid))

        self["compare_list"].setList(rows)
        if rows:
            self["compare_list"].setIndex(0)
        self.onRowChanged()

    def onRowChanged(self):
        sel = self["compare_list"].getCurrent()
        if not sel:
            self["detail_title"].setText("")
            self["detail_desc_hdr"].setText("")
            self["detail_desc"].setText("No items in this list.")
            return

        uid = sel[6]
        rec = self._records.get(uid)
        item = next((x for x in self.media_items if x["uid"] == uid), None)
        title = strip_rating_prefix((item or {}).get("title", "") or sel[0])
        yr = str((rec.get("year") if rec else "") or (item or {}).get("year", "") or "").strip()
        summary = self.mgr.format_compact_summary(rec) if rec else "Not downloaded yet (press REC/6 to fetch)"
        yr_str = " ({})".format(yr) if (yr and yr not in title) else ""
        self["detail_title"].setText("{}{}   |   {}".format(title, yr_str, summary or "No scores available"))

        desc_txt, used_lbl = self.mgr.get_description(rec, self.desc_source, fallback=True)
        sel_lbl = DESC_SOURCE_LABELS.get(self.desc_source, "TMDB")
        self["detail_desc_hdr"].setText(
            "Description [Key 0 to switch] - Selected: {} (Showing: {})".format(sel_lbl, used_lbl or "None")
        )
        self["detail_desc"].setText(desc_txt or "No description cached for this title.")

    def _move(self, direction):
        lst = self["compare_list"]
        try:
            instance = lst.master.master.instance
            instance.moveSelection(getattr(instance, direction))
        except Exception:
            if not self._sorted_uids:
                return
            cur = lst.getIndex() or 0
            delta = -1 if direction == "moveUp" else (1 if direction == "moveDown" else (-10 if direction == "pageUp" else 10))
            nxt = max(0, min(len(self._sorted_uids) - 1, cur + delta))
            lst.setIndex(nxt)
            self.onRowChanged()

    def goUp(self):
        self._move("moveUp")

    def goDown(self):
        self._move("moveDown")

    def pageUp(self):
        self._move("pageUp")

    def pageDown(self):
        self._move("pageDown")

    def setSortSource(self, source):
        if source in ALL_RATING_SOURCES:
            self.sort_source = source
            self.rebuildTable()

    def cycleSortSource(self):
        idx = ALL_RATING_SOURCES.index(self.sort_source) if self.sort_source in ALL_RATING_SOURCES else 0
        self.sort_source = ALL_RATING_SOURCES[(idx + 1) % len(ALL_RATING_SOURCES)]
        self.rebuildTable()

    def toggleSortDirection(self):
        self.sort_desc = not self.sort_desc
        self.rebuildTable()

    def cycleDescSource(self):
        idx = ALL_DESC_SOURCES.index(self.desc_source) if self.desc_source in ALL_DESC_SOURCES else 0
        self.desc_source = ALL_DESC_SOURCES[(idx + 1) % len(ALL_DESC_SOURCES)]
        self.rebuildTable()

    def confirmClearCache(self):
        stats = self.mgr.get_cache_stats()
        msg = (
            "Ratings Cache Status:\n\n"
            "• Total cached titles: {records}\n"
            "• Storage file: {path} ({size})\n\n"
            "Are you sure you want to completely PURGE all stored ratings?"
        ).format(records=stats["records_count"], path=stats["path"], size=stats["size_fmt"])

        def _onClearConfirm(ans):
            if ans:
                self.mgr.clear_cache()
                self.reloadFromCache()
                self.session.open(MessageBox, "Ratings cache completely erased.", MessageBox.TYPE_INFO, timeout=4)

        self.session.openWithCallback(_onClearConfirm, MessageBox, msg, MessageBox.TYPE_YESNO, default=False)

    def openFetchMenu(self):
        choices = [
            ("Fetch missing ratings only (fast)", "missing"),
            ("Force re-fetch all ratings from scratch (in current language)", "refetch"),
            ("Purge / Reset entire ratings cache (all titles)", "clear_cache"),
            ("Cancel", "cancel"),
        ]

        def _onChoice(ans):
            if not ans or ans[1] == "cancel":
                return
            act = ans[1]
            if act == "clear_cache":
                self.confirmClearCache()
                return
            refetch = (act == "refetch")
            self.session.openWithCallback(
                self._onFetchDone,
                RatingsDownloaderScreen,
                self.media_items,
                media_type=self.media_type,
                category_name=self.category_name,
                force_refetch=refetch,
            )

        self.session.openWithCallback(_onChoice, ChoiceBox, title="Ratings Download Options:", list=choices)

    def _onFetchDone(self, result=None):
        self.reloadFromCache()

    def selectAndJumpToItem(self):
        sel = self["compare_list"].getCurrent()
        selected_uid = sel[6] if (sel and len(sel) > 6) else None
        set_setting("rating_source", self.sort_source)
        set_setting("desc_source", self.desc_source)
        set_setting("ratings_sort_dir", "desc" if self.sort_desc else "asc")
        self.close({
            "applied": True,
            "rating_source": self.sort_source,
            "desc_source": self.desc_source,
            "sort_dir": "desc" if self.sort_desc else "asc",
            "selected_uid": selected_uid,
        })

    def applyAndClose(self):
        set_setting("rating_source", self.sort_source)
        set_setting("desc_source", self.desc_source)
        set_setting("ratings_sort_dir", "desc" if self.sort_desc else "asc")
        self.close({
            "applied": True,
            "rating_source": self.sort_source,
            "desc_source": self.desc_source,
            "sort_dir": "desc" if self.sort_desc else "asc",
            "selected_uid": None,
        })

    def closeWithoutApply(self):
        self.close(None)