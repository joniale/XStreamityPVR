# -*- coding: utf-8 -*-
import os

from Components.ActionMap import ActionMap
from Components.ConfigList import ConfigListScreen
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.config import (
    ConfigDirectory,
    ConfigSelection,
    ConfigSelectionNumber,
    ConfigText,
    ConfigYesNo,
    NoSave,
    getConfigListEntry,
)
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.VirtualKeyBoard import VirtualKeyBoard
import Tools.Notifications as Notifications

try:
    from Screens.LocationBox import LocationBox
except ImportError:
    LocationBox = None

from ..core.pvr_config import (
    AI_PROVIDER_DISABLED,
    AI_PROVIDER_GEMINI,
    AI_PROVIDER_GROQ_AUTO,
    AI_PROVIDER_GROQ_GPT120B,
    AI_PROVIDER_GROQ_GPT20B,
    AI_PROVIDER_GROQ_QWEN,
    CACHE_MIN_FREE_MB_DEFAULT,
    CACHE_STORAGE_FLASH,
    CACHE_STORAGE_HDD,
    CACHE_STORAGE_USB,
    DESC_SOURCE_FA,
    DESC_SOURCE_IMDB,
    DESC_SOURCE_RT,
    DESC_SOURCE_TMDB,
    EPG_GAPFILL_AUTO,
    EPG_GAPFILL_DISABLED,
    EPG_GAPFILL_ONDEMAND,
    PVR_ROOT_DIR,
    QUEUE_AUTOSTART_ASK,
    QUEUE_AUTOSTART_AUTO,
    QUEUE_AUTOSTART_MANUAL,
    RATING_SOURCE_FA,
    RATING_SOURCE_IMDB,
    RATING_SOURCE_RT_AUDIENCE,
    RATING_SOURCE_RT_CRITIC,
    RATING_SOURCE_TMDB,
    load_pvr_settings,
    save_pvr_settings,
)

# 6 focused functional tabs + 1 combined ALL view (every single setting preserved)
TAB_DEFS = [
    ("recording", "1: Recording", "Recording, Timers & Conflicts"),
    ("downloads", "2: Downloads", "Download Queue & Recordings Browser"),
    ("extra_epg", "3: Extra EPG", "Extra EPG Info, Hotkeys & Smart Finder"),
    ("gapfill", "4: Gap-Fill", "OpenViX EPG Gap-Filler & TV Guide Sources"),
    ("ai_ratings", "5: AI & Ratings", "AI EPG Assistant & Multi-Source Ratings"),
    ("cache_tools", "6: Cache & Tools", "Storage, Cache Retention & Backup Tools"),
    ("all", "7: All (49)", "All Settings (Grouped View)"),
]


class PVRSettingsScreen(ConfigListScreen, Screen):
    skin = """
    <screen name="XStreamityPVR_Settings" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,40" size="1780,1000" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,40" size="1780,6" backgroundColor="#001f6feb" zPosition="1" />

        <!-- Header -->
        <widget name="title" position="100,56" size="1000,44" font="Regular;34" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="section_badge" position="1110,56" size="710,44" font="Regular;22" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <!-- Horizontal Category Tabs (1..7) -->
        <widget name="tab_bg_a_0" position="100,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_0" position="100,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_0" position="100,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <widget name="tab_bg_a_1" position="346,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_1" position="346,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_1" position="346,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <widget name="tab_bg_a_2" position="592,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_2" position="592,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_2" position="592,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <widget name="tab_bg_a_3" position="838,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_3" position="838,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_3" position="838,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <widget name="tab_bg_a_4" position="1084,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_4" position="1084,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_4" position="1084,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <widget name="tab_bg_a_5" position="1330,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_5" position="1330,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_5" position="1330,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <widget name="tab_bg_a_6" position="1576,108" size="240,40" backgroundColor="#001f6feb" zPosition="1" />
        <widget name="tab_bg_i_6" position="1576,108" size="240,40" backgroundColor="#0021262d" zPosition="1" />
        <widget name="tab_lbl_6" position="1576,108" size="240,40" font="Regular;20" foregroundColor="#f0f6fc" backgroundColor="#0021262d" halign="center" valign="center" transparent="1" zPosition="3" />

        <eLabel position="100,154" size="1720,2" backgroundColor="#0030363d" zPosition="2" />

        <!-- Config List (fits 11 rows comfortably without scrolling on every single tab) -->
        <widget name="config" position="100,164" size="1720,468" font="Regular;25" itemHeight="42" foregroundColor="#e6edf3" backgroundColor="#00161b22" scrollbarMode="showOnDemand" zPosition="2" />
        <widget name="HelpWindow" position="0,0" size="1,1" transparent="1" zPosition="3" />

        <!-- Dedicated Live Help Panel -->
        <eLabel position="100,644" size="1720,256" backgroundColor="#000d1117" zPosition="1" />
        <eLabel position="100,644" size="1720,2" backgroundColor="#0030363d" zPosition="2" />
        <eLabel position="100,644" size="6,256" backgroundColor="#001f6feb" zPosition="2" />
        <widget name="help_title" position="122,654" size="1180,34" font="Regular;24" foregroundColor="#58a6ff" backgroundColor="#000d1117" transparent="1" zPosition="3" />
        <widget name="help_default" position="1310,654" size="490,34" font="Regular;20" foregroundColor="#3fb950" backgroundColor="#000d1117" halign="right" valign="center" transparent="1" zPosition="3" />
        <widget name="help_body" position="122,694" size="1676,142" font="Regular;22" foregroundColor="#e6edf3" backgroundColor="#000d1117" valign="top" transparent="1" zPosition="3" />
        <eLabel position="122,840" size="1676,1" backgroundColor="#0021262d" zPosition="2" />
        <widget name="help_current" position="122,848" size="1676,42" font="Regular;21" foregroundColor="#ffd33d" backgroundColor="#000d1117" valign="center" transparent="1" zPosition="3" />

        <!-- Shortcuts & Color Buttons -->
        <eLabel position="100,912" size="1720,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="hint" position="100,919" size="1720,28" font="Regular;19" foregroundColor="#8b949e" backgroundColor="#00161b22" halign="center" transparent="1" zPosition="2" />

        <widget name="key_red" position="100,956" size="280,52" font="Regular;26" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="400,956" size="380,52" font="Regular;26" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="800,956" size="500,52" font="Regular;26" foregroundColor="#d29922" backgroundColor="#00161b22" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1320,956" size="500,52" font="Regular;26" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self.pvr_cfg = load_pvr_settings()
        self._tab_index = 0
        self._help_map = {}
        self._sep_items = set()
        self._groups = {}

        self["title"] = Label("PVR & Download Settings")
        self["section_badge"] = Label("")
        self["HelpWindow"] = Pixmap()
        self["HelpWindow"].hide()

        for i, (_key, short_lbl, _full_lbl) in enumerate(TAB_DEFS):
            self["tab_bg_a_{}".format(i)] = Label("")
            self["tab_bg_i_{}".format(i)] = Label("")
            self["tab_lbl_{}".format(i)] = Label(short_lbl)

        self["help_title"] = Label("")
        self["help_default"] = Label("")
        self["help_body"] = Label("")
        self["help_current"] = Label("")
        self["hint"] = Label(
            "UP/DOWN: Select  |  LEFT/RIGHT: Change Value  |  CH-/CH+: Switch Tab  |  [1-6]: Group  [7]: All  [0]: Backup & Restore  |  OK: Run/Browse"
        )

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Save All Settings")
        self["key_yellow"] = Label("Cache & Artwork Manager")
        self["key_blue"] = Label("Update Alt TV Guide Now")

        self.list = []
        ConfigListScreen.__init__(self, self.list, session=self.session, on_change=self._updateHelp)

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "NumberActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.cancel,
                "red": self.cancel,
                "green": self.save,
                "yellow": self.openCacheCleanupMenu,
                "blue": self.updateAltGuideNow,
                "ok": self.handleOk,
                "0": self.openBackupRestore,
                "1": lambda: self.selectTab(0),
                "2": lambda: self.selectTab(1),
                "3": lambda: self.selectTab(2),
                "4": lambda: self.selectTab(3),
                "5": lambda: self.selectTab(4),
                "6": lambda: self.selectTab(5),
                "7": lambda: self.selectTab(6),
                "channelUp": lambda: self.cycleTab(1),
                "nextBouquet": lambda: self.cycleTab(1),
                "channelDown": lambda: self.cycleTab(-1),
                "prevBouquet": lambda: self.cycleTab(-1),
            },
            -2,
        )

        self._initConfig()
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("PVR & Download Settings")
        try:
            if self._updateHelp not in self["config"].onSelectionChanged:
                self["config"].onSelectionChanged.append(self._updateHelp)
        except Exception:
            pass
        self._applyTab()

    def _make_sep(self, title_text):
        sep_cfg = NoSave(ConfigSelection(default="", choices=[("", "")]))
        self._sep_items.add(id(sep_cfg))
        return getConfigListEntry("── {} ──".format(title_text), sep_cfg)

    def _reg_help(self, cfg_item, title, default_text, purpose, values=None, dynamic_fn=None):
        self._help_map[id(cfg_item)] = {
            "title": title,
            "default": default_text,
            "purpose": purpose,
            "values": values or {},
            "dynamic_fn": dynamic_fn,
        }

    def _initConfig(self):
        # ------------------------------------------------------------------
        # Create all 49 Config objects once (so switching tabs preserves edits)
        # ------------------------------------------------------------------
        self.backupActionCfg = NoSave(ConfigSelection(default="open", choices=[("open", "Press OK to Open Export / Import Tool")]))
        self.cacheMgrActionCfg = NoSave(ConfigSelection(default="open", choices=[("open", "Press OK to Manage / Purge Artwork & DB Caches")]))
        self.gapFillNowCfg = NoSave(ConfigSelection(default="run", choices=[("run", "Press OK to Audit & Fill Empty OpenViX EPG Slots")]))

        # Directories
        rec_dir = str(self.pvr_cfg.get("record_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR)
        dl_dir = str(self.pvr_cfg.get("download_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR)
        browser_dir = str(self.pvr_cfg.get("recordings_browser_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR)
        self.recordDirCfg = NoSave(ConfigDirectory(default=rec_dir))
        self.downloadDirCfg = NoSave(ConfigDirectory(default=dl_dir))
        self.browserDirCfg = NoSave(ConfigDirectory(default=browser_dir))

        # Recording & Timers
        meta_choices = [
            ("epg_first", "Program - Channel (Best for OpenViX MovieList)"),
            ("full_dated", "Date - [Category] Channel - Program"),
        ]
        cur_meta = str(self.pvr_cfg.get("meta_title_style", "epg_first"))
        if cur_meta not in [c[0] for c in meta_choices]:
            cur_meta = "epg_first"
        self.metaStyleCfg = NoSave(ConfigSelection(default=cur_meta, choices=meta_choices))

        self.interceptOpenViXCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("intercept_openvix_iptv_rec", False))))

        comp_choices = [
            ("copy", "None - Original .ts Copy (0% CPU, 100% Quality)"),
            ("strip_tracks", "Strip Extra Audio/Teletext PIDs (0% Loss, -5..15%)"),
            ("x264_720p25", "Re-encode 720p25 H.264 (CPU, High Load)"),
            ("x264_480p25", "Re-encode 480p25 H.264 (CPU, Smaller File)"),
        ]
        cur_comp = str(self.pvr_cfg.get("live_record_compression", "copy"))
        if cur_comp not in [c[0] for c in comp_choices]:
            cur_comp = "copy"
        self.liveCompCfg = NoSave(ConfigSelection(default=cur_comp, choices=comp_choices))

        delay_choices = [("0.5", "0.5 s"), ("1.0", "1.0 s"), ("1.5", "1.5 s (Recommended)"), ("2.0", "2.0 s"), ("3.0", "3.0 s")]
        cur_delay = str(self.pvr_cfg.get("release_delay_sec", 1.5))
        if cur_delay not in [c[0] for c in delay_choices]:
            cur_delay = "1.5"
        self.releaseDelayCfg = NoSave(ConfigSelection(default=cur_delay, choices=delay_choices))

        self.bufferSecCfg = NoSave(ConfigSelectionNumber(12, 60, 2, default=max(12, int(self.pvr_cfg.get("buffer_countdown_sec", 12)))))
        self.maxRecMinCfg = NoSave(ConfigSelectionNumber(30, 720, 30, default=int(self.pvr_cfg.get("max_record_minutes", 180))))

        free_choices = [("1.0", "1.0 GB"), ("2.0", "2.0 GB (Recommended)"), ("5.0", "5.0 GB"), ("10.0", "10.0 GB")]
        cur_free = str(float(self.pvr_cfg.get("min_free_gb", 2.0)))
        if cur_free not in [c[0] for c in free_choices]:
            cur_free = "2.0"
        self.minFreeGbCfg = NoSave(ConfigSelection(default=cur_free, choices=free_choices))

        self.precheckSecCfg = NoSave(ConfigSelectionNumber(30, 180, 15, default=int(self.pvr_cfg.get("conflict_precheck_sec", 60))))
        self.conflictDefaultCfg = NoSave(ConfigSelection(
            default=str(self.pvr_cfg.get("conflict_default_action", "prioritize_timer")),
            choices=[
                ("prioritize_timer", "Prioritize scheduled timer (stop live / pause queue)"),
                ("prioritize_current", "Prioritize current watching/download (skip timer)"),
            ],
        ))

        # Download Queue
        self.autostartCfg = NoSave(ConfigSelection(
            default=str(self.pvr_cfg.get("queue_autostart_mode", QUEUE_AUTOSTART_ASK)),
            choices=[
                (QUEUE_AUTOSTART_ASK, "Ask every time (do not auto-start unless confirmed)"),
                (QUEUE_AUTOSTART_AUTO, "Auto-start queue immediately when added"),
                (QUEUE_AUTOSTART_MANUAL, "Add paused (start manually in Download Queue)"),
            ],
        ))
        self.autoRemoveDoneCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("auto_remove_completed_queue", False))))

        # Extra EPG & OpenViX Hotkeys
        self.enableOpenViXFinderCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("enable_openvix_live_epg_finder", True))))
        self.enableOpenViXLiveInfoCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("enable_openvix_live_info", True))))
        ovix_key_choices = [
            ("stop_live", "STOP Button (Live TV & Bouquets - Recommended)"),
            ("info_long", "Long-INFO Button (Direct, bypasses plugin list)"),
            ("epg_long", "Long-EPG Button (Direct, bypasses plugin list)"),
            ("subtitle_long", "Long-SUBTITLE Button (Live TV & Bouquets)"),
            ("help_long", "Long-HELP Button (Live TV & Bouquets)"),
            ("text_btn", "TEXT Button (Replaces Teletext)"),
            ("yellow_long", "Long-YELLOW Button on Live TV (Replaces IMDb)"),
            ("yellow_infobar", "YELLOW Button on Live TV (Replaces EPGSearch)"),
            ("channel_providers", "Channel List YELLOW Button (Replaces Providers)"),
            ("extensions_only", "Extensions / EventInfo Menu Only (No direct button)"),
        ]
        cur_okey = str(self.pvr_cfg.get("openvix_live_info_key", "stop_live"))
        if cur_okey == "both_yellow":
            cur_okey = "channel_providers"
        if cur_okey not in [c[0] for c in ovix_key_choices]:
            cur_okey = "stop_live"
        self.openViXLiveKeyCfg = NoSave(ConfigSelection(default=cur_okey, choices=ovix_key_choices))
        self.bgPrecacheCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("live_info_bg_precache", True))))
        self.liveInfoAutoScrollCfg = NoSave(ConfigSelectionNumber(0, 20, 2, default=int(self.pvr_cfg.get("live_info_autoscroll_sec", 6) or 0)))

        # EPG Gap-Fill & TV Guides
        gap_choices = [
            (EPG_GAPFILL_AUTO, "Automatic (Audit bouquets + post-EPGImport + periodic)"),
            (EPG_GAPFILL_ONDEMAND, "On-Demand Only (When opening Extra Info / zapping)"),
            (EPG_GAPFILL_DISABLED, "Disabled (Never write to OpenViX eEPGCache)"),
        ]
        cur_gap = str(self.pvr_cfg.get("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO))
        if cur_gap not in [c[0] for c in gap_choices]:
            cur_gap = EPG_GAPFILL_AUTO
        self.gapFillModeCfg = NoSave(ConfigSelection(default=cur_gap, choices=gap_choices))

        gap_int_choices = [
            ("6", "Every 6 hours + Boot + Post-EPGImport (Recommended)"),
            ("12", "Every 12 hours + Boot + Post-EPGImport"),
            ("24", "Every 24 hours + Boot + Post-EPGImport"),
            ("0", "Boot & Post-EPGImport only"),
        ]
        cur_gint = str(int(self.pvr_cfg.get("gapfill_interval_hours", 6) or 0))
        if cur_gint not in [c[0] for c in gap_int_choices]:
            cur_gint = "6"
        self.gapFillIntervalCfg = NoSave(ConfigSelection(default=cur_gint, choices=gap_int_choices))
        self.gapFillSkipAdultCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("gapfill_skip_adult", True))))

        self.useKoalaCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("gapfill_use_koala", True))))
        self.useEpgShareCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("gapfill_use_epgshare", True))))
        self.useEpgPwCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("gapfill_use_epgpw", True))))
        self.useRytecCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("gapfill_use_rytec", True))))

        region_choices = [
            ("auto", "Auto (Detect Spanish / German by channel)"),
            ("es", "Spain (Koala 15d + TDTChannels + EPGShare ES + EPG.pw)"),
            ("de", "Germany / DACH (EPGShare DE/AT + EPG.pw)"),
            ("all", "All Regions Combined"),
            ("disabled", "Disabled (Use native EPG only)"),
        ]
        cur_reg = str(self.pvr_cfg.get("tv_guide_region", "auto"))
        if cur_reg not in [c[0] for c in region_choices]:
            cur_reg = "auto"
        self.tvGuideRegionCfg = NoSave(ConfigSelection(default=cur_reg, choices=region_choices))

        refresh_choices = [
            ("1", "Daily (Every 24 hours - Recommended)"),
            ("2", "Every 2 days"),
            ("3", "Every 3 days"),
            ("7", "Weekly (Every 7 days)"),
            ("0", "Manual only (Never auto-refresh)"),
        ]
        cur_ref = str(int(self.pvr_cfg.get("alt_epg_refresh_days", 1) or 0))
        if cur_ref not in [c[0] for c in refresh_choices]:
            cur_ref = "1"
        self.altEpgRefreshDaysCfg = NoSave(ConfigSelection(default=cur_ref, choices=refresh_choices))
        self.altEpgAutoBgCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("alt_epg_auto_bg", True))))

        # AI & Multi-Source Ratings
        ai_choices = [
            (AI_PROVIDER_DISABLED, "Disabled (Deterministic EN/DE/ES Parser Only)"),
            (AI_PROVIDER_GROQ_AUTO, "Groq Cloud - Auto (Fastest Available ~380ms)"),
            (AI_PROVIDER_GROQ_QWEN, "Groq Cloud - Qwen 3.8 27B (Ultra-fast ~380ms)"),
            (AI_PROVIDER_GROQ_GPT120B, "Groq Cloud - OpenAI GPT-OSS 120B (High Quality)"),
            (AI_PROVIDER_GROQ_GPT20B, "Groq Cloud - OpenAI GPT-OSS 20B"),
            (AI_PROVIDER_GEMINI, "Google Gemini 2.0 Flash (Free Tier)"),
        ]
        cur_ai = str(self.pvr_cfg.get("ai_epg_provider", AI_PROVIDER_GROQ_AUTO))
        if cur_ai in ("groq_70b", "groq_8b"):
            cur_ai = AI_PROVIDER_GROQ_AUTO
        if cur_ai not in [c[0] for c in ai_choices]:
            cur_ai = AI_PROVIDER_GROQ_AUTO
        self.aiProviderCfg = NoSave(ConfigSelection(default=cur_ai, choices=ai_choices))

        ai_lang_choices = [
            ("auto", "Auto (Follow Ratings/TMDB/Enigma2 Language)"),
            ("es", "Spanish (Español)"),
            ("de", "German (Deutsch)"),
            ("en", "English"),
            ("fr", "French (Français)"),
            ("it", "Italian (Italiano)"),
            ("pt", "Portuguese (Português)"),
        ]
        cur_ail = str(self.pvr_cfg.get("ai_epg_language", "auto"))
        if cur_ail not in [c[0] for c in ai_lang_choices]:
            cur_ail = "auto"
        self.aiLangCfg = NoSave(ConfigSelection(default=cur_ail, choices=ai_lang_choices))
        self.aiApiKeyCfg = NoSave(ConfigText(default=str(self.pvr_cfg.get("ai_api_key", "") or ""), fixed_size=False))
        self.omdbApiKeyCfg = NoSave(ConfigText(default=str(self.pvr_cfg.get("omdb_api_key", "") or ""), fixed_size=False))
        self.mdblistApiKeyCfg = NoSave(ConfigText(default=str(self.pvr_cfg.get("mdblist_api_key", "") or ""), fixed_size=False))

        rating_choices = [
            (RATING_SOURCE_TMDB, "TMDB (0-10)"),
            (RATING_SOURCE_IMDB, "IMDb (0-10)"),
            (RATING_SOURCE_RT_CRITIC, "Rotten Tomatoes Critics (%)"),
            (RATING_SOURCE_RT_AUDIENCE, "Rotten Tomatoes Audience (%)"),
            (RATING_SOURCE_FA, "FilmAffinity (0-10)"),
        ]
        cur_rat = str(self.pvr_cfg.get("rating_source", RATING_SOURCE_TMDB))
        if cur_rat not in [c[0] for c in rating_choices]:
            cur_rat = RATING_SOURCE_TMDB
        self.ratingSourceCfg = NoSave(ConfigSelection(default=cur_rat, choices=rating_choices))

        desc_choices = [
            (DESC_SOURCE_TMDB, "TMDB"),
            (DESC_SOURCE_IMDB, "IMDb (Cinemeta)"),
            (DESC_SOURCE_RT, "Rotten Tomatoes"),
            (DESC_SOURCE_FA, "FilmAffinity"),
        ]
        cur_desc = str(self.pvr_cfg.get("desc_source", DESC_SOURCE_TMDB))
        if cur_desc not in [c[0] for c in desc_choices]:
            cur_desc = DESC_SOURCE_TMDB
        self.descSourceCfg = NoSave(ConfigSelection(default=cur_desc, choices=desc_choices))

        rlang_choices = [
            ("auto", "Auto (Follow TMDB Language)"),
            ("es", "Spanish (FilmAffinity ES + TMDB ES)"),
            ("de", "German (Deutsch)"),
            ("en", "English (FilmAffinity EN + TMDB EN)"),
        ]
        cur_rlang = str(self.pvr_cfg.get("ratings_language", "auto"))
        if cur_rlang not in [c[0] for c in rlang_choices]:
            cur_rlang = "auto"
        self.ratingsLangCfg = NoSave(ConfigSelection(default=cur_rlang, choices=rlang_choices))

        self.fetchImdbCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("ratings_fetch_imdb", True))))
        self.fetchRtCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("ratings_fetch_rt", True))))
        self.fetchFaCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("ratings_fetch_fa", True))))

        # Storage, Cache & Tools
        cache_choices = [
            (CACHE_STORAGE_USB, "USB (/media/usb/xstreamitypvr) [Recommended, HDD stays asleep]"),
            (CACHE_STORAGE_HDD, "HDD (/media/hdd/xstreamitypvr) [If no USB drive]"),
            (CACHE_STORAGE_FLASH, "Flash (/etc/enigma2/xstreamitypvr) [Fallback]"),
        ]
        cur_cstorage = str(self.pvr_cfg.get("cache_storage_mode", CACHE_STORAGE_USB))
        if cur_cstorage not in [c[0] for c in cache_choices]:
            cur_cstorage = CACHE_STORAGE_USB
        self.cacheStorageCfg = NoSave(ConfigSelection(default=cur_cstorage, choices=cache_choices))
        self.cacheAutoPurgeCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("cache_auto_purge_enabled", False))))

        min_free_choices = [
            ("200", "200 MB"),
            ("400", "400 MB"),
            ("800", "800 MB (Recommended)"),
            ("1500", "1500 MB"),
            ("3000", "3000 MB"),
        ]
        cur_mfree = str(int(self.pvr_cfg.get("cache_min_free_mb", CACHE_MIN_FREE_MB_DEFAULT) or CACHE_MIN_FREE_MB_DEFAULT))
        if cur_mfree not in [c[0] for c in min_free_choices]:
            cur_mfree = str(CACHE_MIN_FREE_MB_DEFAULT)
        self.cacheMinFreeCfg = NoSave(ConfigSelection(default=cur_mfree, choices=min_free_choices))

        poster_ret_choices = [
            ("0", "Never (Keep all artwork permanently - Default)"),
            ("21", "3 Weeks (21 days unused, requires Auto-Purge ON)"),
            ("30", "1 Month (30 days unused, requires Auto-Purge ON)"),
            ("60", "2 Months (60 days unused, requires Auto-Purge ON)"),
            ("90", "3 Months (90 days unused, requires Auto-Purge ON)"),
        ]
        cur_pret = str(int(self.pvr_cfg.get("poster_cache_retention_days", 0) or 0))
        if cur_pret not in [c[0] for c in poster_ret_choices]:
            cur_pret = "0"
        self.posterRetentionCfg = NoSave(ConfigSelection(default=cur_pret, choices=poster_ret_choices))

        ret_choices = [
            ("0", "Never (Manual Purge Only - Default)"),
            ("7", "1 Week (7 days unused, requires Auto-Purge ON)"),
            ("14", "2 Weeks (14 days unused, requires Auto-Purge ON)"),
            ("21", "3 Weeks (21 days unused, requires Auto-Purge ON)"),
            ("30", "1 Month (30 days unused, requires Auto-Purge ON)"),
        ]
        cur_ret = str(int(self.pvr_cfg.get("epg_cache_retention_days", 0) or 0))
        if cur_ret not in [c[0] for c in ret_choices]:
            cur_ret = "0"
        self.retentionCfg = NoSave(ConfigSelection(default=cur_ret, choices=ret_choices))

        ai_ret_choices = [
            ("0", "Never (Keep AI classifications - Default)"),
            ("7", "1 Week (7 days, requires Auto-Purge ON)"),
            ("14", "2 Weeks (14 days, requires Auto-Purge ON)"),
            ("30", "1 Month (30 days, requires Auto-Purge ON)"),
            ("60", "2 Months (60 days, requires Auto-Purge ON)"),
        ]
        cur_airet = str(int(self.pvr_cfg.get("ai_cache_retention_days", 0) or 0))
        if cur_airet not in [c[0] for c in ai_ret_choices]:
            cur_airet = "0"
        self.aiRetentionCfg = NoSave(ConfigSelection(default=cur_airet, choices=ai_ret_choices))

        # ------------------------------------------------------------------
        # Register detailed help documentation for ALL 49 entries
        # ------------------------------------------------------------------
        self._registerAllHelp()

        # ------------------------------------------------------------------
        # Group entries logically into 6 functional tabs (49 total entries)
        # ------------------------------------------------------------------
        self._groups = {
            "recording": [
                getConfigListEntry("Live Recordings Folder (.ts):", self.recordDirCfg),
                getConfigListEntry("MovieList Meta Title Format:", self.metaStyleCfg),
                getConfigListEntry("Live Recording Compression:", self.liveCompCfg),
                getConfigListEntry("Live Buffer Countdown (min 12s):", self.bufferSecCfg),
                getConfigListEntry("Max Live Recording Limit (minutes):", self.maxRecMinCfg),
                getConfigListEntry("Minimum Free HDD Space Guard:", self.minFreeGbCfg),
                getConfigListEntry("Socket Release Courtesy Delay:", self.releaseDelayCfg),
                getConfigListEntry("Intercept OpenViX Bouquet IPTV REC/Timers:", self.interceptOpenViXCfg),
                getConfigListEntry("Timer Conflict Pre-Check Lead (sec):", self.precheckSecCfg),
                getConfigListEntry("Default Action on Timer Conflict:", self.conflictDefaultCfg),
            ],
            "downloads": [
                getConfigListEntry("VOD / Series / Catch-Up Root Folder:", self.downloadDirCfg),
                getConfigListEntry("Recordings Browser Start Folder:", self.browserDirCfg),
                getConfigListEntry("When Adding Items to Download Queue:", self.autostartCfg),
                getConfigListEntry("Auto-remove Completed Items from Queue:", self.autoRemoveDoneCfg),
            ],
            "extra_epg": [
                getConfigListEntry("Enable 1-Button Extra EPG Info in OpenViX TV:", self.enableOpenViXLiveInfoCfg),
                getConfigListEntry("OpenViX Extra EPG Info Hotkey (Direct 1-Press):", self.openViXLiveKeyCfg),
                getConfigListEntry("Enable Smart Live EPG Finder in OpenViX:", self.enableOpenViXFinderCfg),
                getConfigListEntry("Background Pre-Cache Extra EPG on Channel Visit:", self.bgPrecacheCfg),
                getConfigListEntry("Live Extra Info Auto-Scroll Speed (sec, 0=Off):", self.liveInfoAutoScrollCfg),
            ],
            "gapfill": [
                getConfigListEntry("OpenViX Central EPG Gap-Filler (Empty Slots Only):", self.gapFillModeCfg),
                getConfigListEntry("OpenViX EPG Gap-Fill Periodic Schedule:", self.gapFillIntervalCfg),
                getConfigListEntry("Run OpenViX EPG Gap-Fill Now (0 IPTV conn):", self.gapFillNowCfg),
                getConfigListEntry("Skip +18 / Adult Categories in Gap-Fill Audit:", self.gapFillSkipAdultCfg),
                getConfigListEntry("Alternative TV Guide Region (Missing/Rich EPG):", self.tvGuideRegionCfg),
                getConfigListEntry("Alternative TV Guide Refresh Frequency:", self.altEpgRefreshDaysCfg),
                getConfigListEntry("Auto-Update Alternative TV Guide in Background:", self.altEpgAutoBgCfg),
                getConfigListEntry("  Use Koala 15d EPG (Movistar+ / ES):", self.useKoalaCfg),
                getConfigListEntry("  Use EPGShare01 (DE / AT / ES):", self.useEpgShareCfg),
                getConfigListEntry("  Use EPG.pw (DE / ES):", self.useEpgPwCfg),
                getConfigListEntry("  Use Rytec Local Feeds (/etc/epgimport/):", self.useRytecCfg),
            ],
            "ai_ratings": [
                getConfigListEntry("AI EPG Assistant (Priority Parser when enabled):", self.aiProviderCfg),
                getConfigListEntry("AI & Extra EPG Language:", self.aiLangCfg),
                getConfigListEntry("AI API Key (OK to type or /etc/.../ai_key.txt):", self.aiApiKeyCfg),
                getConfigListEntry("OMDb API Key (VPN-safe IMDb/RT, optional):", self.omdbApiKeyCfg),
                getConfigListEntry("MDBList API Key (VPN-safe Multi-Ratings, optional):", self.mdblistApiKeyCfg),
                getConfigListEntry("Default VOD/Series Rating Source:", self.ratingSourceCfg),
                getConfigListEntry("Default VOD/Series Description Source:", self.descSourceCfg),
                getConfigListEntry("Ratings & Descriptions Language:", self.ratingsLangCfg),
                getConfigListEntry("Fetch IMDb Scores in Multi-Source Batch:", self.fetchImdbCfg),
                getConfigListEntry("Fetch Rotten Tomatoes (Critics & Audience):", self.fetchRtCfg),
                getConfigListEntry("Fetch FilmAffinity Scores & Synopsis:", self.fetchFaCfg),
            ],
            "cache_tools": [
                getConfigListEntry("Cache, Artwork, EPG & Picons Storage:", self.cacheStorageCfg),
                getConfigListEntry("Minimum Free Space Guard for Artwork Cache:", self.cacheMinFreeCfg),
                getConfigListEntry("Enable Automatic Cache Purge:", self.cacheAutoPurgeCfg),
                getConfigListEntry("Artwork Poster Retention (if Auto-Purge ON):", self.posterRetentionCfg),
                getConfigListEntry("Extra EPG Cache Retention (if Auto-Purge ON):", self.retentionCfg),
                getConfigListEntry("Smart Finder AI Cache Retention (if Auto-Purge ON):", self.aiRetentionCfg),
                getConfigListEntry("Cache & Artwork Manager (Manual Purge):", self.cacheMgrActionCfg),
                getConfigListEntry("Backup & Restore (Playlists, Keys & Plugins):", self.backupActionCfg),
            ],
        }

    def _registerAllHelp(self):
        # --- 1. Recording, Timers & Conflicts ---
        self._reg_help(
            self.recordDirCfg,
            "Live Recordings Folder (.ts)",
            "Default: /media/hdd/movie/pvrstreamity",
            "Destination directory where Live TV PVR recordings (.ts + .ts.meta) are written. Press OK to browse folders.\n"
            "• Recommended: a fast HDD/SSD mount (avoid Flash storage so the box never fills up).",
            dynamic_fn=lambda c: "Current path: {}".format(c.value),
        )
        self._reg_help(
            self.metaStyleCfg,
            "MovieList Meta Title Format",
            "Default: Program - Channel",
            "Controls how the recording title is displayed inside OpenViX's native MovieList (.ts.meta file).\n"
            "• Program - Channel: Cleanest reading order (e.g. 'The Running Man - Warner TV Film').\n"
            "• Date - [Category] Channel - Program: Full timestamped label useful when sorting long archives.",
            values={
                "epg_first": "Shows program title first, followed by channel name (best for OpenViX MovieList).",
                "full_dated": "Prepends recording date and [Category] before channel and program name.",
            },
        )
        self._reg_help(
            self.liveCompCfg,
            "Live Recording Compression",
            "Default: None - Original .ts Copy",
            "Chooses whether live HTTP MPEG-TS streams are saved raw or processed through ffmpeg while recording.\n"
            "• Copy: 0% CPU load, lossless original quality, instant seek & lowest drop risk.  • Strip PIDs: removes extra audio/teletext tracks losslessly.\n"
            "• 720p25 / 480p25 H.264: software CPU re-encoding on ARM (heavy CPU usage; use only if disk space is critical).",
            values={
                "copy": "Lossless MPEG-TS copy (0% CPU, maximum stability — recommended).",
                "strip_tracks": "Remuxes with ffmpeg -c copy keeping main video/audio only (~5-15% smaller, lossless).",
                "x264_720p25": "Software libx264 720p25 transcode. Heavy CPU load on Vu+ Solo 4K.",
                "x264_480p25": "Software libx264 480p25 transcode. Smallest files, lower quality, heavy CPU load.",
            },
        )
        self._reg_help(
            self.bufferSecCfg,
            "Live Buffer Countdown (min 12s)",
            "Default: 12 s",
            "Seconds recorded to HDD before PVR Player starts local playback (Buffer-Record-Play for 1-connection lines).\n"
            "• Acts as a shock absorber against provider micro-drops and automatic HTTP reconnects.\n"
            "• Range: 12–60 seconds (higher values increase safety against unstable servers at the cost of a slightly longer startup).",
            dynamic_fn=lambda c: "Waits {} seconds buffering to HDD before opening PVR Player from byte 0.".format(c.value),
        )
        self._reg_help(
            self.maxRecMinCfg,
            "Max Live Recording Limit (minutes)",
            "Default: 180 min (3 h)",
            "Anti-forget safety limit for live recordings. When reached, a confirmation prompt asks if you want to extend by +1 hour;\n"
            "if unanswered within 60 seconds, the recording stops safely so your HDD never fills up overnight.\n"
            "• Range: 30–720 minutes (0.5 h to 12 h).",
            dynamic_fn=lambda c: "Prompts after {} min ({:.1f} hours) before auto-stopping.".format(int(c.value), int(c.value) / 60.0),
        )
        self._reg_help(
            self.minFreeGbCfg,
            "Minimum Free HDD Space Guard",
            "Default: 2.0 GB",
            "Safety threshold checked before and during every recording or queued download. Stops writing cleanly if free space\n"
            "falls below this limit to prevent corrupt files or system hangs.\n"
            "• Options: 1.0 GB, 2.0 GB (recommended), 5.0 GB, or 10.0 GB.",
            dynamic_fn=lambda c: "Recording/downloading stops automatically below {} GB free disk space.".format(c.value),
        )
        self._reg_help(
            self.releaseDelayCfg,
            "Socket Release Courtesy Delay",
            "Default: 1.5 s",
            "Pause between closing one HTTP IPTV socket and opening the next in single-connection mode.\n"
            "• Many Xtream providers take ~1–2 seconds to notice a disconnect; without this delay they may reject or ban the new stream.\n"
            "• Lower to 0.5–1.0 s only if your provider releases instantly; raise to 2.0–3.0 s if you see HTTP 403/503 on zap.",
            dynamic_fn=lambda c: "Waits {} seconds between closing a stream and opening the next one.".format(c.value),
        )
        self._reg_help(
            self.interceptOpenViXCfg,
            "Intercept OpenViX Bouquet IPTV REC/Timers",
            "Default: False (OFF)",
            "Intercepts native OpenViX REC button and RecordTimer events ONLY on IPTV bouquet channels (4097/5001/5002/http://),\n"
            "redirecting them to XStreamityPVR's 1-connection-safe Buffer-Record-Play engine. Satellite DVB-S2 and TDT remain untouched.\n"
            "• Pure RAM hook (modifies zero OpenViX flash files; fully reversible anytime).",
            values={
                "True": "ON — IPTV bouquet REC and timers are routed through XStreamityPVR (1-connection safe).",
                "False": "OFF — OpenViX handles native REC and timers directly without interception.",
            },
        )
        self._reg_help(
            self.precheckSecCfg,
            "Timer Conflict Pre-Check Lead (sec)",
            "Default: 60 s",
            "How many seconds before a scheduled PVR timer starts the daemon checks whether your IPTV line is busy.\n"
            "• If another stream or download queue is active, a modal Conflict Dialog appears giving you time to choose.\n"
            "• Range: 30–180 seconds.",
            dynamic_fn=lambda c: "Checks for line conflicts {} seconds before each timer starts.".format(c.value),
        )
        self._reg_help(
            self.conflictDefaultCfg,
            "Default Action on Timer Conflict",
            "Default: Prioritize Timer",
            "Automatic action executed when a timer conflict dialog times out unanswered (e.g. while you are away).\n"
            "• Prioritize timer: pauses Download Queue / stops live playback and records the scheduled show.\n"
            "• Prioritize current: skips the scheduled timer so whatever you are watching/downloading continues uninterrupted.",
            values={
                "prioritize_timer": "Unanswered conflicts stop live/pause queue so the scheduled recording is never missed.",
                "prioritize_current": "Unanswered conflicts keep the current stream/download running and skip the timer.",
            },
        )

        # --- 2. Download Queue & Browser ---
        self._reg_help(
            self.downloadDirCfg,
            "VOD / Series / Catch-Up Root Folder",
            "Default: /media/hdd/movie/pvrstreamity",
            "Base directory for the sequential Download Queue. Subfolders are created automatically:\n"
            "Movies/<Category>/, Series/<Category>/<Series Name>/Season XX/, and CatchUp/.\n"
            "• Press OK to browse and select a different HDD/NAS folder.",
            dynamic_fn=lambda c: "Current queue root: {}".format(c.value),
        )
        self._reg_help(
            self.browserDirCfg,
            "Recordings Browser Start Folder",
            "Default: /media/hdd/movie/pvrstreamity",
            "Starting directory when you open 'Recordings (HDD)' from the XStreamityPVR main menu (uses OpenViX's native MovieSelection).\n"
            "• Your regular OpenViX MovieList folder is always restored automatically when exiting back to XStreamityPVR.",
            dynamic_fn=lambda c: "Opens MovieSelection in: {}".format(c.value),
        )
        self._reg_help(
            self.autostartCfg,
            "When Adding Items to Download Queue",
            "Default: Ask every time",
            "Controls what happens immediately after you queue movies, episodes, or catch-up shows with REC / Batch Select.\n"
            "• Ask: confirms before interrupting playback or starting downloads.  • Auto-start: starts immediately if line is free.\n"
            "• Add paused: keeps items queued so you can start them later (e.g. overnight with Standby on finish).",
            values={
                "ask": "Prompts you each time before opening the queue or starting downloads.",
                "auto": "Starts downloading immediately when the line is free (asks if line is busy).",
                "manual": "Queues items paused so playback is never interrupted until you start them.",
            },
        )
        self._reg_help(
            self.autoRemoveDoneCfg,
            "Auto-remove Completed Items from Queue",
            "Default: False (OFF)",
            "Decides whether finished downloads stay listed as [DOWNLOADED] in the queue history or disappear automatically.\n"
            "• OFF: lets you review completed files in the queue list.  • ON: keeps the queue clean with pending/active items only.\n"
            "• The downloaded video files on HDD are never deleted by this setting.",
            values={
                "True": "ON — Completed items are cleared from queue.json automatically (files stay safe on HDD).",
                "False": "OFF — Completed items remain visible in queue history until manually cleared.",
            },
        )

        # --- 3. Extra EPG & OpenViX Hotkeys ---
        self._reg_help(
            self.enableOpenViXLiveInfoCfg,
            "Enable 1-Button Extra EPG Info in OpenViX TV",
            "Default: True (ON)",
            "Enables the direct remote shortcut to open XStreamityPVR's enriched TV-magazine panel (posters, ratings, cast, AI synopsis)\n"
            "while watching Live TV or browsing OpenViX bouquets — without changing channel.\n"
            "• Applies live on save (no Enigma2 restart required).",
            values={
                "True": "ON — Your chosen hotkey opens Extra EPG Info on InfoBar and ChannelSelection.",
                "False": "OFF — Direct hotkey disabled (still accessible from Extensions / EventInfo menu).",
            },
        )
        self._reg_help(
            self.openViXLiveKeyCfg,
            "OpenViX Extra EPG Info Hotkey",
            "Default: STOP Button",
            "Selects which remote button opens Extra EPG Info on OpenViX Live TV and inside bouquets (ChannelSelection).\n"
            "• STOP (recommended): unused when no Timeshift is active; lets you inspect highlighted bouquet channels without zapping.\n"
            "• Long-INFO / Long-EPG / Long-SUBTITLE / Long-HELP / TEXT / Yellow options override their respective key cleanly.",
            values={
                "stop_live": "STOP opens Extra Info on Live TV (if no Timeshift) and on highlighted bouquet channels.",
                "info_long": "Long-INFO opens Extra Info directly (bypasses OpenViX event info menu).",
                "epg_long": "Long-EPG opens Extra Info directly on Live TV & bouquets.",
                "subtitle_long": "Long-SUBTITLE opens Extra Info on Live TV & bouquets.",
                "help_long": "Long-HELP opens Extra Info on Live TV & bouquets.",
                "text_btn": "TEXT replaces Teletext to open Extra Info on Live TV & bouquets.",
                "yellow_long": "Long-YELLOW on Live TV opens Extra Info (replaces IMDb shortcut).",
                "yellow_infobar": "YELLOW on Live TV opens Extra Info (replaces EPGSearch).",
                "channel_providers": "YELLOW inside OpenViX ChannelSelection opens Extra Info (replaces Providers).",
                "extensions_only": "No direct key bound; open from Extensions or EventInfo menu only.",
            },
        )
        self._reg_help(
            self.enableOpenViXFinderCfg,
            "Enable Smart Live EPG Finder in OpenViX",
            "Default: True (ON)",
            "Controls whether the 'Smart Live EPG Finder' entry in OpenViX's Extensions menu is active.\n"
            "• Lets you filter all OpenViX bouquets by content type (Movie/Series/Sports/News), genre, and rating using AND/OR/OPT logic.\n"
            "• Uses 0 extra IPTV connections while scanning local eEPGCache and TV guides.",
            values={
                "True": "ON — Smart Live EPG Finder can be launched from the OpenViX Extensions menu.",
                "False": "OFF — Blocks launching Smart Live EPG Finder from Extensions.",
            },
        )
        self._reg_help(
            self.bgPrecacheCfg,
            "Background Pre-Cache Extra EPG on Channel Visit",
            "Default: True (ON)",
            "Silently fetches posters, metadata, and ratings in the background ~1.5s after you pause on a channel in XStreamityPVR Live.\n"
            "• Makes opening Extra EPG Info instant on already-visited channels. Uses 0 IPTV video connections.\n"
            "• Turn OFF only if you prefer zero background HTTP lookups while zapping.",
            values={
                "True": "ON — Quietly pre-caches Extra Info metadata when browsing channels.",
                "False": "OFF — Metadata is fetched only when you explicitly open Extra EPG Info.",
            },
        )
        self._reg_help(
            self.liveInfoAutoScrollCfg,
            "Live Extra Info Auto-Scroll Speed (sec)",
            "Default: 6 s (0 = Off)",
            "Seconds between automatic page rotations for long synopses inside the Extra EPG Info panel.\n"
            "• Set to 0 to disable auto-rotation and scroll manually with UP/DOWN.\n"
            "• Press OK or [0] inside Extra EPG Info anytime to pause/resume auto-scrolling.",
            dynamic_fn=lambda c: "Auto-scroll disabled (manual UP/DOWN only)." if int(c.value) == 0 else "Rotates long descriptions every {} seconds.".format(c.value),
        )

        # --- 4. EPG Gap-Fill & TV Guides ---
        self._reg_help(
            self.gapFillModeCfg,
            "OpenViX Central EPG Gap-Filler",
            "Default: Automatic",
            "Audits active OpenViX TV bouquets and fills ONLY empty slots or gaps > 3h in eEPGCache using alternative XMLTV/JSON guides.\n"
            "• Official server/DVB/EPGImport events are always preserved untouched — never overwritten.\n"
            "• Automatic runs ~35s after boot, after every EPGImport completion, and on the periodic schedule below.",
            values={
                "auto": "Runs automatically at boot, after EPGImport, and periodically (empty slots only).",
                "on_demand": "Fills empty slots only when you open Extra Info on a channel missing EPG.",
                "disabled": "Never injects events into OpenViX eEPGCache.",
            },
        )
        self._reg_help(
            self.gapFillIntervalCfg,
            "OpenViX EPG Gap-Fill Periodic Schedule",
            "Default: Every 6 hours",
            "How often the background daemon checks active bouquets for missing/expired EPG gaps (in addition to boot and post-EPGImport).\n"
            "• Recommended: Every 6 hours for short-horizon channels so multi-day grids stay populated.\n"
            "• Set to 0 to run only after Enigma2 boot and after EPGImport finishes.",
            values={
                "6": "Audits and fills gaps every 6 hours + boot + post-EPGImport.",
                "12": "Audits and fills gaps every 12 hours + boot + post-EPGImport.",
                "24": "Audits and fills gaps every 24 hours + boot + post-EPGImport.",
                "0": "Runs on boot and post-EPGImport only (no periodic timer).",
            },
        )
        self._reg_help(
            self.gapFillNowCfg,
            "Run OpenViX EPG Gap-Fill Now",
            "Action (Press OK)",
            "Triggers an immediate background audit of all active OpenViX bouquets against your cached multi-source TV guides.\n"
            "• Injects missing events only into empty eEPGCache slots and displays a summary popup when finished (0 IPTV connections).\n"
            "• Press OK to start right now.",
        )
        self._reg_help(
            self.gapFillSkipAdultCfg,
            "Skip +18 / Adult Categories in Gap-Fill Audit",
            "Default: True (ON)",
            "Ignores adult / +18 / XXX bouquets and channels during automatic EPG gap-fill audits and Smart Live Finder scans.\n"
            "• Keeps audits faster and avoids unnecessary lookups on adult channels.",
            values={
                "True": "ON — Adult/XXX/+18 bouquets and channels are skipped.",
                "False": "OFF — All active bouquets and channels are audited.",
            },
        )
        self._reg_help(
            self.tvGuideRegionCfg,
            "Alternative TV Guide Region",
            "Default: Auto",
            "Chooses which regional XMLTV/JSON guides are loaded for missing/richer EPG and multi-source merging (year, director, cast).\n"
            "• Auto detects Spain vs Germany/DACH per channel name automatically.\n"
            "• Disabled relies exclusively on OpenViX/provider native EPG (no alternative guides downloaded).",
            values={
                "auto": "Automatically picks Spanish or German guides based on channel name/tags.",
                "es": "Uses Spanish guides only (Koala 15d, TDTChannels, EPGShare ES, EPG.pw ES, Rytec ES).",
                "de": "Uses German/DACH guides only (EPGShare DE/AT, EPG.pw DE, Rytec DE).",
                "all": "Combines all Spanish and German/DACH sources.",
                "disabled": "Disables alternative TV guides completely (native EPG only).",
            },
        )
        self._reg_help(
            self.altEpgRefreshDaysCfg,
            "Alternative TV Guide Refresh Frequency",
            "Default: Daily (24 h)",
            "Maximum age before cached TV guide JSON files on USB are refreshed in the background (atomic swap, zero UI freeze).\n"
            "• Short-horizon guides (<24h left) auto-refresh earlier if more than 6h old.\n"
            "• Manual only relies on pressing BLUE ('Update Alt TV Guide Now').",
            values={
                "1": "Refreshes cached guides once per day (recommended).",
                "2": "Refreshes cached guides every 2 days.",
                "3": "Refreshes cached guides every 3 days.",
                "7": "Refreshes cached guides once per week.",
                "0": "Never refreshes automatically (use BLUE button when needed).",
            },
        )
        self._reg_help(
            self.altEpgAutoBgCfg,
            "Auto-Update Alternative TV Guide in Background",
            "Default: True (ON)",
            "Allows the background daemon to download and parse updated XMLTV/JSON guides into staging files silently.\n"
            "• Uses 0 IPTV video connections and swaps atomically so TV viewing is never interrupted.\n"
            "• Turn OFF to update only manually via the BLUE button.",
            values={
                "True": "ON — Stale TV guides update silently in the background.",
                "False": "OFF — Update guides manually using BLUE ('Update Alt TV Guide Now').",
            },
        )
        self._reg_help(
            self.useKoalaCfg,
            "Use Koala 15d EPG (Movistar+ / ES)",
            "Default: True (ON)",
            "Includes jungle-team Koala 15-day / 7-day XMLTV feeds for Spanish channels (Movistar+ and TDT).\n"
            "• Streams and decompresses .xz/.gz directly onto USB cache (never fills RAM).",
            values={
                "True": "ON — Koala 15d/7d XMLTV feed is included for Spanish channels.",
                "False": "OFF — Koala feed is skipped.",
            },
        )
        self._reg_help(
            self.useEpgShareCfg,
            "Use EPGShare01 (DE / AT / ES)",
            "Default: True (ON)",
            "Includes EPGShare01 XMLTV feeds for Germany (DE1), Austria (AT1), and Spain (ES1).\n"
            "• Rich source providing <date> release years, <credits> (director/cast), genres, and episode numbers.",
            values={
                "True": "ON — EPGShare01 DE/AT/ES feeds are included (highly recommended).",
                "False": "OFF — EPGShare01 feeds are skipped.",
            },
        )
        self._reg_help(
            self.useEpgPwCfg,
            "Use EPG.pw (DE / ES)",
            "Default: True (ON)",
            "Includes EPG.pw XMLTV feeds as a secondary fallback/merge source for German and Spanish channels.\n"
            "• Useful to fill descriptions or slots missing from EPGShare01 / TDTChannels.",
            values={
                "True": "ON — EPG.pw feeds are included for multi-source merging and gap-fill.",
                "False": "OFF — EPG.pw feeds are skipped.",
            },
        )
        self._reg_help(
            self.useRytecCfg,
            "Use Rytec Local Feeds (/etc/epgimport/)",
            "Default: True (ON)",
            "Reads Rytec ES/DE source URLs already configured on your box in /etc/epgimport/rytec*.sources.xml.\n"
            "• Reuses existing Enigma2 EPGImport mirror URLs without altering any OpenViX config file.",
            values={
                "True": "ON — Local Rytec source URLs from /etc/epgimport/ are included.",
                "False": "OFF — Local Rytec sources are skipped.",
            },
        )

        # --- 5. AI & Ratings ---
        self._reg_help(
            self.aiProviderCfg,
            "AI EPG Assistant (Priority Parser)",
            "Default: Groq Cloud - Auto",
            "Uses an LLM to disambiguate homonyms, translate localized DE/ES titles to English originals, identify SxxExx episodes,\n"
            "and write accurate synopses in your chosen language. Requires an API key below or in /etc/enigma2/xstreamitypvr/ai_key.txt.\n"
            "• Deterministic DB checks always verify AI suggestions so hallucinated posters/IDs are blocked.",
            values={
                "disabled": "Uses deterministic regex/EPG parser only (no external AI calls).",
                "groq_auto": "Groq Cloud with automatic fallback (Qwen 3.8 -> GPT-OSS 20B -> 120B, fastest).",
                "groq_qwen": "Groq Cloud preferring Qwen 3.8 27B (~380ms latency, ideal for quick zapping).",
                "groq_gpt120b": "Groq Cloud preferring GPT-OSS 120B (strongest reasoning on obscure titles).",
                "groq_gpt20b": "Groq Cloud preferring GPT-OSS 20B (balanced speed and quality).",
                "gemini": "Google Gemini 2.0 Flash (free tier API key from Google AI Studio).",
            },
        )
        self._reg_help(
            self.aiLangCfg,
            "AI & Extra EPG Language",
            "Default: Auto",
            "Target language for AI synopses, TMDB metadata lookups, and Extra EPG Info cache keys.\n"
            "• Auto follows: Ratings Language -> X-Streamity TMDB Language -> Enigma2 GUI Language -> English.",
            dynamic_fn=lambda c: "Current target language mode: {}.".format(c.getText()),
        )
        self._reg_help(
            self.aiApiKeyCfg,
            "AI API Key",
            "Optional (Hidden for privacy)",
            "Groq (gsk_...) or Google Gemini API key used by the AI EPG Assistant and Smart Content Finder batch classifier.\n"
            "• Press OK to enter via virtual keyboard, or store it safely in /etc/enigma2/xstreamitypvr/ai_key.txt.\n"
            "• Key text is intentionally masked in this help panel.",
            dynamic_fn=lambda c: "Status: API key set in settings (hidden)." if str(c.value or "").strip() else "Status: Empty (falls back to ai_key.txt if present).",
        )
        self._reg_help(
            self.omdbApiKeyCfg,
            "OMDb API Key (VPN-safe IMDb / RT)",
            "Optional (Free at omdbapi.com)",
            "Free OMDb API key (1,000 req/day). Responds directly behind VPNs where TMDB/IMDb/RT scraping time out.\n"
            "• Adds IMDb rating, Rotten Tomatoes Critics %, official poster & plot by IMDb ID (or rescues unmatched titles).\n"
            "• Press OK to enter via virtual keyboard, or save in /etc/enigma2/xstreamitypvr/omdb_key.txt.",
            dynamic_fn=lambda c: "Status: OMDb key set in settings (hidden)." if str(c.value or "").strip() else "Status: Empty (falls back to omdb_key.txt if present).",
        )
        self._reg_help(
            self.mdblistApiKeyCfg,
            "MDBList API Key (VPN-safe Multi-Ratings)",
            "Optional (Free at mdblist.com)",
            "Free MDBList API key (1,000 req/day). Responds directly behind VPNs where TMDB and scrapers are blocked.\n"
            "• Fetches aggregated IMDb, TMDB, Rotten Tomatoes Critics & Audience scores in a single fast request.\n"
            "• Press OK to enter via virtual keyboard, or save in /etc/enigma2/xstreamitypvr/mdblist_key.txt.",
            dynamic_fn=lambda c: "Status: MDBList key set in settings (hidden)." if str(c.value or "").strip() else "Status: Empty (falls back to mdblist_key.txt if present).",
        )
        self._reg_help(
            self.ratingSourceCfg,
            "Default VOD/Series Rating Source",
            "Default: TMDB (0-10)",
            "Primary rating database used for sorting VOD/Series lists, displaying scores in Smart Finder, and highlighting the main dial.\n"
            "• If the preferred source has no score for an item, other cached sources can still appear as fallback.",
            values={
                "tmdb": "The Movie Database community score (0.0–10.0).",
                "imdb": "IMDb score via Cinemeta / OMDb / MDBList (0.0–10.0).",
                "rt_critic": "Rotten Tomatoes Tomatometer critics percentage (0–100%).",
                "rt_audience": "Rotten Tomatoes Popcornmeter audience percentage (0–100%).",
                "filmaffinity": "FilmAffinity user rating (0.0–10.0).",
            },
        )
        self._reg_help(
            self.descSourceCfg,
            "Default VOD/Series Description Source",
            "Default: TMDB",
            "Preferred synopsis provider shown in VOD/Series overlays, Ratings Comparison, and Extra Info (when no episode/AI text overrides it).\n"
            "• Automatically falls back to another cached provider if the preferred one has no description.",
            values={
                "tmdb": "Localized TMDB synopsis (matches your TMDB/Ratings language).",
                "imdb": "IMDb / Cinemeta / OMDb synopsis (usually English).",
                "rt": "Rotten Tomatoes synopsis (English).",
                "filmaffinity": "FilmAffinity synopsis (Spanish or English depending on language).",
            },
        )
        self._reg_help(
            self.ratingsLangCfg,
            "Ratings & Descriptions Language",
            "Default: Auto",
            "Language used when batch-downloading multi-source ratings, genres, and descriptions for VOD/Series categories.\n"
            "• Choosing Spanish queries FilmAffinity ES + TMDB ES; English queries FilmAffinity EN + TMDB EN.",
            values={
                "auto": "Follows X-Streamity's TMDBLanguage2 setting.",
                "es": "Forces Spanish (FilmAffinity ES + TMDB ES).",
                "de": "Forces German (TMDB DE + FilmAffinity EN fallback).",
                "en": "Forces English (FilmAffinity EN + TMDB EN).",
            },
        )
        self._reg_help(
            self.fetchImdbCfg,
            "Fetch IMDb Scores in Multi-Source Batch",
            "Default: True (ON)",
            "Includes IMDb ratings and descriptions (via Cinemeta) during VOD/Series batch rating downloads.\n"
            "• Fast and reliable even when TMDB/TVMaze are blocked by ISP/network routing.",
            values={
                "True": "ON — Queries IMDb/Cinemeta in batch downloads.",
                "False": "OFF — Skips IMDb/Cinemeta during batch downloads.",
            },
        )
        self._reg_help(
            self.fetchRtCfg,
            "Fetch Rotten Tomatoes (Critics & Audience)",
            "Default: True (ON)",
            "Scrapes Rotten Tomatoes Critics & Audience percentages during batch ratings and Live Extra Info phase 2.\n"
            "• Protected by adaptive rate-limiting/circuit-breaker. Turn OFF to speed up large batch scans.",
            values={
                "True": "ON — Fetches RT Critics & Audience scores when available.",
                "False": "OFF — Skips Rotten Tomatoes lookups (faster batch scans).",
            },
        )
        self._reg_help(
            self.fetchFaCfg,
            "Fetch FilmAffinity Scores & Synopsis",
            "Default: True (ON)",
            "Fetches FilmAffinity scores, synopsis, and fallback posters during batch ratings and Live Extra Info phase 2.\n"
            "• Great for Spanish and European cinema; turn OFF if you don't use FilmAffinity.",
            values={
                "True": "ON — Fetches FilmAffinity scores, descriptions and posters.",
                "False": "OFF — Skips FilmAffinity lookups (faster batch scans).",
            },
        )

        # --- 6. Storage, Cache & Tools ---
        self._reg_help(
            self.cacheStorageCfg,
            "Cache, Artwork, EPG & Picons Storage",
            "Default: USB (Recommended)",
            "Location for posters, compressed backdrops, logos, thumbnails, EPG JSON, TV guides, ratings, AI cache, and picons.\n"
            "• USB keeps your spinning SATA HDD asleep when browsing menus. Falls back automatically to Flash if no USB stick is mounted.",
            values={
                "usb": "Stores all caches in /media/usb/xstreamitypvr (keeps HDD asleep — recommended).",
                "hdd": "Stores all caches in /media/hdd/xstreamitypvr (use if you have no USB drive).",
                "flash": "Stores all caches in /etc/enigma2/xstreamitypvr (watch free Flash space!).",
            },
        )
        self._reg_help(
            self.cacheMinFreeCfg,
            "Minimum Free Space Guard for Artwork Cache",
            "Default: 800 MB",
            "Pauses writing NEW posters/backdrops/logos into the cache if free space on the selected storage drops below this threshold.\n"
            "• Never deletes any existing cached files — it only stops adding new ones until space is freed.",
            dynamic_fn=lambda c: "Stops caching new artwork if free space drops below {} MB.".format(c.value),
        )
        self._reg_help(
            self.cacheAutoPurgeCfg,
            "Enable Automatic Cache Purge",
            "Default: False (OFF)",
            "Master switch controlling whether the three retention timers below are allowed to delete old cache entries automatically.\n"
            "• OFF (default): keeps every cached poster, rating, EPG info, and AI entry permanently until you purge manually.",
            values={
                "True": "ON — Allows automatic deletion according to the retention limits below.",
                "False": "OFF — Zero automatic deletion (everything kept permanently unless purged manually).",
            },
        )
        self._reg_help(
            self.posterRetentionCfg,
            "Artwork Poster Retention (if Auto-Purge ON)",
            "Default: Never (0)",
            "Deletes unused cached posters/backdrops/logos older than this many days — ONLY active when Automatic Cache Purge is ON.\n"
            "• Shared artwork accessed recently stays protected.",
            dynamic_fn=lambda c: "Never deletes artwork automatically." if str(c.value) == "0" else "Deletes artwork unused for > {} days (only if Auto-Purge is ON).".format(c.value),
        )
        self._reg_help(
            self.retentionCfg,
            "Extra EPG Cache Retention (if Auto-Purge ON)",
            "Default: Never (0)",
            "Deletes unused show/episode metadata from live_info_cache.json older than this limit — ONLY active when Auto-Purge is ON.\n"
            "• Set to Never to keep all enriched Extra Info instant offline.",
            dynamic_fn=lambda c: "Never expires Extra EPG entries automatically." if str(c.value) == "0" else "Expires Extra EPG entries unused for > {} days (only if Auto-Purge is ON).".format(c.value),
        )
        self._reg_help(
            self.aiRetentionCfg,
            "Smart Finder AI Cache Retention (if Auto-Purge ON)",
            "Default: Never (0)",
            "Expires Smart Content Finder AI classifications (smart_finder_ai_cache.json) after N days — ONLY active when Auto-Purge is ON.\n"
            "• Keeping classifications avoids repeating AI API tokens on recurring shows.",
            dynamic_fn=lambda c: "Never expires AI classifications automatically." if str(c.value) == "0" else "Re-classifies AI cache entries older than {} days (only if Auto-Purge is ON).".format(c.value),
        )
        self._reg_help(
            self.cacheMgrActionCfg,
            "Cache & Artwork Manager",
            "Action (Press OK / YELLOW)",
            "Opens the granular manual purge manager where you can inspect disk usage and delete caches by section\n"
            "(VOD/Series/Live posters, backdrops, logos, thumbs, picons, Ratings DB, Extra EPG DB, AI cache, TV guides), folder, age, or item.",
        )
        self._reg_help(
            self.backupActionCfg,
            "Backup & Restore",
            "Action (Press OK / Key 0)",
            "Opens the selective export/import tool (.tar.gz) for XStreamityPVR playlists, settings, AI key, timers, download queue,\n"
            "BouquetMakerXtream, IPTV bouquets (smart append), EPGImport, and ServiceApp — with automatic pre_restore snapshots.",
        )

    # ------------------------------------------------------------------
    # Tab Switching & Live Help Rendering
    # ------------------------------------------------------------------
    def _buildAllEntries(self):
        rows = []
        section_headers = [
            ("recording", "1. RECORDING, TIMERS & CONFLICTS"),
            ("downloads", "2. DOWNLOAD QUEUE & RECORDINGS BROWSER"),
            ("extra_epg", "3. EXTRA EPG INFO, HOTKEYS & SMART FINDER"),
            ("gapfill", "4. OPENVIX EPG GAP-FILLER & TV GUIDES"),
            ("ai_ratings", "5. AI EPG ASSISTANT & MULTI-SOURCE RATINGS"),
            ("cache_tools", "6. STORAGE, CACHE RETENTION & TOOLS"),
        ]
        for key, header_txt in section_headers:
            rows.append(self._make_sep(header_txt))
            rows.extend(self._groups[key])
        return rows

    def selectTab(self, index):
        idx = int(index) % len(TAB_DEFS)
        if idx == self._tab_index and self.list:
            return
        self._tab_index = idx
        self._applyTab()

    def cycleTab(self, delta):
        self._tab_index = (self._tab_index + int(delta)) % len(TAB_DEFS)
        self._applyTab()

    def _resetConfigIndex(self):
        cfg_w = self["config"]
        try:
            cfg_w.setCurrentIndex(0)
        except Exception:
            try:
                if cfg_w.instance:
                    cfg_w.instance.moveSelectionTo(0)
            except Exception:
                pass

    def _applyTab(self):
        tab_key, _short_lbl, full_lbl = TAB_DEFS[self._tab_index]
        for i in range(len(TAB_DEFS)):
            if i == self._tab_index:
                self["tab_bg_i_{}".format(i)].hide()
                self["tab_bg_a_{}".format(i)].show()
            else:
                self["tab_bg_a_{}".format(i)].hide()
                self["tab_bg_i_{}".format(i)].show()

        if tab_key == "all":
            self.list = self._buildAllEntries()
            count_txt = "49 settings"
        else:
            self.list = list(self._groups.get(tab_key, []))
            count_txt = "{} item(s)".format(len(self.list))

        self["section_badge"].setText("Section {}/{}: {} ({})".format(self._tab_index + 1, len(TAB_DEFS), full_lbl, count_txt))
        self["config"].setList(self.list)
        self._resetConfigIndex()
        self._updateHelp()

    def _updateHelp(self):
        curr = self["config"].getCurrent()
        if not curr or len(curr) < 2:
            self["help_title"].setText("PVR & Download Settings")
            self["help_default"].setText("")
            self["help_body"].setText("Use UP/DOWN to highlight a setting and see its full explanation here.")
            self["help_current"].setText("")
            return

        cfg_item = curr[1]
        if id(cfg_item) in self._sep_items:
            self["help_title"].setText(str(curr[0]).strip("─ "))
            self["help_default"].setText("Section Header")
            self["help_body"].setText(
                "This line groups related settings together inside the 'All (49)' view.\n"
                "Use UP/DOWN to move to a setting, or press [1]-[6] / CH- / CH+ to switch directly to a focused category tab."
            )
            self["help_current"].setText("▶ Header row (no editable value)")
            return

        meta = self._help_map.get(id(cfg_item))
        if not meta:
            self["help_title"].setText(str(curr[0]).rstrip(":"))
            self["help_default"].setText("")
            self["help_body"].setText("Use LEFT/RIGHT or OK to edit this setting. Press GREEN to save all changes.")
            self["help_current"].setText("")
            return

        self["help_title"].setText(meta["title"])
        self["help_default"].setText(meta.get("default", ""))
        self["help_body"].setText(meta.get("purpose", ""))

        dyn_fn = meta.get("dynamic_fn")
        val_map = meta.get("values") or {}
        raw_val = str(cfg_item.value)
        if callable(dyn_fn):
            cur_txt = dyn_fn(cfg_item)
        elif raw_val in val_map:
            cur_txt = val_map[raw_val]
        elif cfg_item is self.backupActionCfg or cfg_item is self.cacheMgrActionCfg or cfg_item is self.gapFillNowCfg:
            cur_txt = "Press OK to launch this action now."
        else:
            cur_txt = str(cfg_item.getText())
        self["help_current"].setText("▶ Current value: {}".format(cur_txt))

    # ------------------------------------------------------------------
    # Actions & Persistence (100% unchanged JSON schema + OMDb/MDBList keys)
    # ------------------------------------------------------------------
    def openBackupRestore(self):
        from .backup_restore_screen import BackupRestoreScreen
        self.session.open(BackupRestoreScreen)

    def runGapFillNow(self):
        from ..core.epg_gap_filler import EPGGapFiller
        from ..core.tv_guide_providers import TVGuideRepository

        repo = TVGuideRepository.get_instance()
        repo.schedule_background_refresh_if_due(force=False)

        def _on_finished(res):
            if res.get("busy"):
                msg = "OpenViX EPG Gap-Fill is already running in background."
            else:
                msg = (
                    "OpenViX Bouquet EPG Audit & Gap-Fill Complete!\n\n"
                    "• Total bouquet channels checked: {channels}\n"
                    "• Channels needing EPG / gap filling: {orphans}\n"
                    "• New events added to empty slots: {injected}\n"
                    "• Existing official events preserved untouched: {preserved}"
                ).format(
                    channels=res.get("channels", 0),
                    orphans=res.get("orphans", 0),
                    injected=res.get("injected", 0),
                    preserved=res.get("preserved", 0),
                )
            Notifications.AddNotification(MessageBox, msg, MessageBox.TYPE_INFO, timeout=8)

        EPGGapFiller.get_instance().fill_all_bouquet_gaps_async(on_done=_on_finished, respect_setting=False)
        self.session.open(
            MessageBox,
            "Auditing active bouquets and filling empty OpenViX EPG slots in background...\n\n"
            "Official server/DVB EPG is checked first and will NEVER be overwritten.",
            MessageBox.TYPE_INFO,
            timeout=5,
        )

    def handleOk(self):
        curr = self["config"].getCurrent()
        if not curr or len(curr) < 2:
            return
        cfg_item = curr[1]
        if id(cfg_item) in self._sep_items:
            return
        if cfg_item is self.backupActionCfg:
            self.openBackupRestore()
            return
        if cfg_item is self.cacheMgrActionCfg:
            self.openCacheCleanupMenu()
            return
        if cfg_item is self.gapFillNowCfg:
            self.runGapFillNow()
            return
        if isinstance(cfg_item, ConfigDirectory) and LocationBox is not None:
            init_dir = cfg_item.value
            if not init_dir.endswith("/"):
                init_dir += "/"
            if not os.path.isdir(init_dir):
                init_dir = "/media/hdd/movie/" if os.path.isdir("/media/hdd/movie/") else "/media/"
            self.session.openWithCallback(
                lambda path: self._onFolderChosen(cfg_item, path),
                LocationBox,
                text="Select destination directory",
                currDir=init_dir,
            )
        elif isinstance(cfg_item, ConfigText):
            self.session.openWithCallback(
                lambda val: self._onTextEntered(cfg_item, val),
                VirtualKeyBoard,
                title=str(curr[0]),
                text=str(cfg_item.value or ""),
            )

    def _onTextEntered(self, cfg_item, val):
        if val is not None:
            cfg_item.setValue(str(val).strip())
            self["config"].invalidateCurrent()
            self._updateHelp()

    def _onFolderChosen(self, cfg_item, path):
        if path:
            clean = path.rstrip("/") or "/"
            try:
                os.makedirs(clean, exist_ok=True)
                cfg_item.setValue(clean)
                self["config"].invalidateCurrent()
                self._updateHelp()
            except Exception as e:
                self.session.open(MessageBox, "Cannot use folder:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=5)

    def updateAltGuideNow(self):
        from ..core.tv_guide_providers import TVGuideRepository
        repo = TVGuideRepository.get_instance()
        status = repo.get_cache_status()
        triggered = repo.schedule_background_refresh_if_due(force=True)
        lines = ["Alternative TV Guide Multi-Source Cache Status (0 IPTV conn):\n"]
        for k, st in status.items():
            if st["exists"]:
                lines.append("• {}: {} KB (age {:.1f}h)".format(k, st["size_kb"], st["age_hours"]))
            else:
                lines.append("• {}: Not downloaded yet".format(k))
        if triggered:
            lines.append("\nBackground staging update STARTED for: {}.".format(", ".join(triggered)))
            lines.append("You can keep using the TV normally; files swap atomically when ready.")
        else:
            lines.append("\nAlternative TV Guide region is currently set to Disabled.")
        self.session.open(MessageBox, "\n".join(lines), MessageBox.TYPE_INFO, timeout=7)

    def openCacheCleanupMenu(self):
        from .cache_manager_screen import CacheManagerScreen
        self.session.open(CacheManagerScreen)

    def save(self):
        self.pvr_cfg["enable_openvix_live_epg_finder"] = bool(self.enableOpenViXFinderCfg.value)
        self.pvr_cfg["openvix_epg_gapfill_mode"] = self.gapFillModeCfg.value
        self.pvr_cfg["gapfill_interval_hours"] = int(self.gapFillIntervalCfg.value)
        self.pvr_cfg["gapfill_skip_adult"] = bool(self.gapFillSkipAdultCfg.value)
        self.pvr_cfg["gapfill_use_koala"] = bool(self.useKoalaCfg.value)
        self.pvr_cfg["gapfill_use_epgshare"] = bool(self.useEpgShareCfg.value)
        self.pvr_cfg["gapfill_use_epgpw"] = bool(self.useEpgPwCfg.value)
        self.pvr_cfg["gapfill_use_rytec"] = bool(self.useRytecCfg.value)

        self.pvr_cfg["cache_storage_mode"] = self.cacheStorageCfg.value
        self.pvr_cfg["cache_auto_purge_enabled"] = bool(self.cacheAutoPurgeCfg.value)
        self.pvr_cfg["cache_min_free_mb"] = int(self.cacheMinFreeCfg.value)
        self.pvr_cfg["poster_cache_retention_days"] = int(self.posterRetentionCfg.value)
        self.pvr_cfg["ai_cache_retention_days"] = int(self.aiRetentionCfg.value)
        self.pvr_cfg["live_info_bg_precache"] = bool(self.bgPrecacheCfg.value)
        self.pvr_cfg["epg_cache_retention_days"] = int(self.retentionCfg.value)
        self.pvr_cfg["ai_epg_provider"] = self.aiProviderCfg.value
        self.pvr_cfg["ai_epg_language"] = self.aiLangCfg.value
        self.pvr_cfg["ai_api_key"] = str(self.aiApiKeyCfg.value or "").strip()
        self.pvr_cfg["omdb_api_key"] = str(self.omdbApiKeyCfg.value or "").strip()
        self.pvr_cfg["mdblist_api_key"] = str(self.mdblistApiKeyCfg.value or "").strip()

        self.pvr_cfg["enable_openvix_live_info"] = bool(self.enableOpenViXLiveInfoCfg.value)
        self.pvr_cfg["openvix_live_info_key"] = self.openViXLiveKeyCfg.value
        self.pvr_cfg["tv_guide_region"] = self.tvGuideRegionCfg.value
        self.pvr_cfg["alt_epg_refresh_days"] = int(self.altEpgRefreshDaysCfg.value)
        self.pvr_cfg["alt_epg_auto_bg"] = bool(self.altEpgAutoBgCfg.value)
        self.pvr_cfg["live_info_autoscroll_sec"] = int(self.liveInfoAutoScrollCfg.value)

        self.pvr_cfg["rating_source"] = self.ratingSourceCfg.value
        self.pvr_cfg["desc_source"] = self.descSourceCfg.value
        self.pvr_cfg["ratings_language"] = self.ratingsLangCfg.value
        self.pvr_cfg["ratings_fetch_imdb"] = bool(self.fetchImdbCfg.value)
        self.pvr_cfg["ratings_fetch_rt"] = bool(self.fetchRtCfg.value)
        self.pvr_cfg["ratings_fetch_fa"] = bool(self.fetchFaCfg.value)

        self.pvr_cfg["record_dir"] = self.recordDirCfg.value.rstrip("/") or PVR_ROOT_DIR
        self.pvr_cfg["download_dir"] = self.downloadDirCfg.value.rstrip("/") or PVR_ROOT_DIR
        self.pvr_cfg["recordings_browser_dir"] = self.browserDirCfg.value.rstrip("/") or PVR_ROOT_DIR
        self.pvr_cfg["meta_title_style"] = self.metaStyleCfg.value
        self.pvr_cfg["queue_autostart_mode"] = self.autostartCfg.value
        self.pvr_cfg["auto_remove_completed_queue"] = bool(self.autoRemoveDoneCfg.value)
        self.pvr_cfg["intercept_openvix_iptv_rec"] = bool(self.interceptOpenViXCfg.value)
        self.pvr_cfg["live_record_compression"] = self.liveCompCfg.value
        self.pvr_cfg["release_delay_sec"] = float(self.releaseDelayCfg.value)
        self.pvr_cfg["buffer_countdown_sec"] = max(12, int(self.bufferSecCfg.value))
        self.pvr_cfg["max_record_minutes"] = int(self.maxRecMinCfg.value)
        self.pvr_cfg["min_free_gb"] = float(self.minFreeGbCfg.value)
        self.pvr_cfg["conflict_precheck_sec"] = int(self.precheckSecCfg.value)
        self.pvr_cfg["conflict_default_action"] = self.conflictDefaultCfg.value

        save_pvr_settings(self.pvr_cfg)
        try:
            from ..core.tv_guide_providers import GLOBAL_HOST_BREAKER
            GLOBAL_HOST_BREAKER.clear_all()
        except Exception:
            pass
        try:
            from ..core.openvix_hook import refresh_openvix_infobar_hotkeys
            refresh_openvix_infobar_hotkeys()
        except Exception:
            pass
        self.close()

    def cancel(self):
        self.close()
# EOF