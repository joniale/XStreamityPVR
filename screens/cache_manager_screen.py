# -*- coding: utf-8 -*-
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen

from ..core.media_cache import MediaCacheManager
from ..core.pvr_config import (
    clear_picon_cache,
    clear_tmp_and_maps,
    format_bytes,
    get_picon_cache_stats,
)


class CacheManagerScreen(Screen):
    """
    Granular Manual Cache & Media Database Purge Manager.
    Modes:
      - sections : Purge by media type / database (VOD posters, Series posters, Live art,
                   Compressed Backdrops, Logos, Thumbs, Legacy cache, Picons, EPG, Ratings, AI, TVGuide)
      - folders  : Purge posters belonging exclusively to specific playlist folders/categories
      - age      : Manual cleanup of artwork not accessed in > 7 / 21 / 30 / 90 days
      - items    : Browse and delete individual cached posters / backdrops one by one
    """

    skin = """
    <screen name="XStreamityPVR_CacheManager" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#d29922" zPosition="1" />

        <widget name="title" position="110,72" size="1080,55" font="Regular;38" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="space_badge" position="1200,72" size="610,55" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,136" size="1700,40" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,184" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="cache_list" position="110,202" size="1700,680" font="Regular;26" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,900" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,926" size="300,55" font="Regular;27" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="430,926" size="460,55" font="Regular;27" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="910,926" size="440,55" font="Regular;27" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1370,926" size="440,55" font="Regular;27" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    MODES = ("sections", "folders", "age", "items")

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self.mc = MediaCacheManager.get_instance()
        self.mode = "sections"
        self.item_filter_section = "all"

        self["title"] = Label("Cache & Artwork Database Manager")
        self["space_badge"] = Label("")
        self["subtitle"] = Label("")
        self["cache_list"] = MenuList([])

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Purge Selected")
        self["key_yellow"] = Label("View: Sections")
        self["key_blue"] = Label("Purge ALL Caches")

        self["actions"] = ActionMap(
            ["XStreamityActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "ok": self.confirmPurgeCurrent,
                "green": self.confirmPurgeCurrent,
                "yellow": self.cycleMode,
                "blue": self.confirmPurgeAll,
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
        self.setTitle("Cache & Artwork Manager")
        self.refreshList()

    def _move(self, direction):
        ml = self["cache_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def cycleMode(self):
        idx = self.MODES.index(self.mode) if self.mode in self.MODES else 0
        self.mode = self.MODES[(idx + 1) % len(self.MODES)]
        self.refreshList()

    def refreshList(self):
        from ..core.live_epg_enricher import LiveEPGEnricher
        from ..core.ratings_manager import RatingsManager
        from ..core.smart_finder_engine import SmartFinderEngine
        from ..core.tv_guide_providers import TVGuideRepository

        m_st = self.mc.get_stats()
        ap_lbl = "AUTO-PURGE: ON" if m_st["auto_purge"] else "AUTO-PURGE: OFF"
        self["space_badge"].setText(
            "Free: {} MB (Min: {} MB) | {}".format(int(m_st["free_mb"]), int(m_st["min_free_mb"]), ap_lbl)
        )

        mode_names = {
            "sections": "Sections",
            "folders": "Folders",
            "age": "By Age",
            "items": "Individual Items",
        }
        self["key_yellow"].setText("View: {}".format(mode_names.get(self.mode, "Sections")))

        cur = self["cache_list"].getSelectedIndex()
        rows = []

        if self.mode == "sections":
            self["subtitle"].setText(
                "Manual purge by section/database (OK/GREEN). Total artwork: {} items ({})".format(
                    m_st["total_count"], m_st["total_fmt"]
                )
            )
            c = m_st["counts"]
            s = m_st["sizes"]
            live_st = LiveEPGEnricher.get_instance().get_cache_stats()
            rat_st = RatingsManager.get_instance().get_cache_stats()
            pic_st = get_picon_cache_stats()
            tvg_st = TVGuideRepository.get_instance().get_total_cache_stats()
            ai_st = SmartFinderEngine.get_instance().get_cache_stats() if hasattr(SmartFinderEngine.get_instance(), "get_cache_stats") else None

            rows.extend([
                ("VOD Movie Posters  ({} files | {})".format(c["movies"], format_bytes(s["movies"])), ("section", "movies", "VOD Movie Posters")),
                ("TV Series Posters  ({} files | {})".format(c["series"], format_bytes(s["series"])), ("section", "series", "TV Series Posters")),
                ("Live TV Extra Artwork  ({} files | {})".format(c["live"], format_bytes(s["live"])), ("section", "live", "Live TV Extra Artwork")),
                ("Compressed Backdrops  ({} files | {})".format(c["backdrops"], format_bytes(s["backdrops"])), ("section", "backdrops", "Compressed Backdrops")),
                ("TV / Movie Logos  ({} files | {})".format(c["logos"], format_bytes(s["logos"])), ("section", "logos", "TV / Movie Logos")),
                ("Smart Finder Thumbnails (66x92)  ({} files | {})".format(c["thumbs"], format_bytes(s["thumbs"])), ("section", "thumbs", "Smart Finder Thumbnails")),
                ("Legacy poster_cache/  ({} files | {})".format(m_st["legacy_count"], format_bytes(m_st["legacy_bytes"])), ("section", "legacy", "Legacy poster_cache/")),
                ("Channel Picons Cache  ({} files | {})".format(pic_st["count"], pic_st["size_fmt"]), ("ext", "picons", "Channel Picons Cache")),
                ("Live Extra EPG Database (JSON)  ({} shows / {} eps | {})".format(live_st.get("shows_count", 0), live_st.get("episodes_count", 0), live_st["size_fmt"]), ("ext", "live_db", "Live Extra EPG JSON")),
                ("Ratings & Genres Database (JSON)  ({} titles | {})".format(rat_st["records_count"], rat_st["size_fmt"]), ("ext", "ratings_db", "Ratings & Genres JSON")),
                ("Alternative TV Guide Cache (XMLTV/JSON)  ({} files | {})".format(tvg_st["count"], tvg_st["size_fmt"]), ("ext", "tvguide", "Alternative TV Guide Cache")),
            ])
            if ai_st is not None:
                rows.append(("Smart Finder AI Cache  ({} titles | {})".format(ai_st["count"], ai_st["size_fmt"]), ("ext", "ai_cache", "Smart Finder AI Cache")))
            else:
                rows.append(("Smart Finder AI Classification Cache", ("ext", "ai_cache", "Smart Finder AI Cache")))

        elif self.mode == "folders":
            self["subtitle"].setText("Purge posters belonging ONLY to a selected playlist folder (shared movies stay intact).")
            folders = self.mc.get_folders_summary()
            if not folders:
                rows.append(("No categorized artwork cached yet.", None))
            else:
                for fn, cnt, sz in folders:
                    rows.append(("{}  ({} items | {})".format(fn, cnt, format_bytes(sz)), ("folder", fn, "Folder '{}'".format(fn))))

        elif self.mode == "age":
            self["subtitle"].setText("Manually delete cached artwork not accessed recently (nothing is deleted automatically).")
            for days in (7, 21, 30, 60, 90):
                matched = self.mc.get_items_for_browser(older_than_days=days, limit=5000)
                sz = sum(x["size_bytes"] for x in matched)
                rows.append((
                    "Unused for more than {} days  ({} items | {})".format(days, len(matched), format_bytes(sz)),
                    ("age", days, "Artwork unused > {} days".format(days)),
                ))

        else:  # items
            self["subtitle"].setText("Individual cached artwork (oldest accessed first). OK/GREEN deletes that single item.")
            items = self.mc.get_items_for_browser(section=self.item_filter_section, limit=300)
            if not items:
                rows.append(("No individual artwork items cached yet.", None))
            else:
                for it in items:
                    dt_s = datetime.fromtimestamp(it["last_accessed"]).strftime("%d/%m/%y") if it["last_accessed"] > 0 else "--"
                    yr = " ({})".format(it["year"]) if it["year"] else ""
                    rows.append((
                        "[{}] {}{}  |  {}  |  last: {}".format(it["section"].upper(), it["title"][:44], yr, format_bytes(it["size_bytes"]), dt_s),
                        ("item", it["key"], "'{}'".format(it["title"][:40])),
                    ))

        self["cache_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["cache_list"].moveToIndex(cur)

    def confirmPurgeCurrent(self):
        sel = self["cache_list"].getCurrent()
        if not sel or not sel[1]:
            return
        kind, target, label = sel[1]
        msg = "Permanently delete:\n\n{}?\n\nThis cannot be undone.".format(label)
        self.session.openWithCallback(
            lambda yes: self._executePurge(kind, target, label) if yes else None,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=False,
        )

    def _executePurge(self, kind, target, label):
        from ..core.live_epg_enricher import LiveEPGEnricher
        from ..core.ratings_manager import RatingsManager
        from ..core.smart_finder_engine import SmartFinderEngine
        from ..core.tv_guide_providers import TVGuideRepository

        if kind == "section":
            rem, freed = self.mc.purge_by_section(target)
            info = "Removed {} file(s) ({}) from {}.".format(rem, format_bytes(freed), label)
        elif kind == "folder":
            rem, freed = self.mc.purge_by_folder(target)
            info = "Removed {} exclusive file(s) ({}) from {}.".format(rem, format_bytes(freed), label)
        elif kind == "age":
            rem, freed = self.mc.purge_older_than(int(target))
            info = "Removed {} unused file(s) ({}) older than {} days.".format(rem, format_bytes(freed), target)
        elif kind == "item":
            rem, freed = self.mc.purge_by_id(target)
            info = "Removed {} ({}).".format(label, format_bytes(freed)) if rem else "Item already removed."
        elif kind == "ext":
            if target == "picons":
                clear_picon_cache()
            elif target == "live_db":
                LiveEPGEnricher.get_instance().clear_cache()
            elif target == "ratings_db":
                RatingsManager.get_instance().clear_cache()
            elif target == "tvguide":
                TVGuideRepository.get_instance().clear_cache()
            elif target == "ai_cache":
                eng = SmartFinderEngine.get_instance()
                if hasattr(eng, "clear_ai_cache"):
                    eng.clear_ai_cache()
            info = "Cleared {} cleanly.".format(label)
        else:
            return

        self.refreshList()
        self.session.open(MessageBox, info, MessageBox.TYPE_INFO, timeout=4)

    def confirmPurgeAll(self):
        msg = (
            "COMPLETE RESET WARNING!\n\n"
            "This will permanently erase ALL cached artwork (VOD/Series/Live posters, backdrops, logos, thumbs, legacy cache), "
            "Channel Picons, Ratings/Genres JSON, Live Extra EPG JSON, AI Cache, and Alternative TV Guide XMLTV.\n\n"
            "Your playlists, recordings, downloads, timers, and settings will NOT be touched.\n\n"
            "Continue?"
        )
        self.session.openWithCallback(
            lambda yes: self._executePurgeAll() if yes else None,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=False,
        )

    def _executePurgeAll(self):
        from ..core.live_epg_enricher import LiveEPGEnricher
        from ..core.ratings_manager import RatingsManager
        from ..core.smart_finder_engine import SmartFinderEngine
        from ..core.tv_guide_providers import TVGuideRepository

        self.mc.purge_by_section("all")
        clear_picon_cache()
        LiveEPGEnricher.get_instance().clear_cache()
        RatingsManager.get_instance().clear_cache()
        TVGuideRepository.get_instance().clear_cache()
        eng = SmartFinderEngine.get_instance()
        if hasattr(eng, "clear_ai_cache"):
            eng.clear_ai_cache()
        clear_tmp_and_maps()
        self.refreshList()
        self.session.open(MessageBox, "All caches and databases have been completely purged.", MessageBox.TYPE_INFO, timeout=5)