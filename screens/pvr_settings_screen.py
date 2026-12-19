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


class PVRSettingsScreen(ConfigListScreen, Screen):
    skin = """
    <screen name="XStreamityPVR_Settings" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="120,70" size="1680,940" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="120,70" size="1680,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="title" position="160,95" size="1600,60" font="Regular;42" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="hint" position="160,160" size="1600,45" font="Regular;25" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="160,215" size="1600,2" backgroundColor="#30363d" zPosition="2" />

        <widget name="config" position="160,235" size="1600,640" font="Regular;30" itemHeight="52" foregroundColor="#e6edf3" backgroundColor="#00161b22" scrollbarMode="showOnDemand" zPosition="2" />
        <widget name="HelpWindow" position="0,0" size="1,1" transparent="1" zPosition="3" />

        <eLabel position="160,895" size="1600,2" backgroundColor="#30363d" zPosition="2" />
        <widget name="key_red" position="160,920" size="300,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="480,920" size="320,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="820,920" size="460,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1300,920" size="460,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self.pvr_cfg = load_pvr_settings()

        self["title"] = Label("PVR & Download Settings")
        self["hint"] = Label("OK: edit/run action. [0]: Backup & Restore. YELLOW: Artwork & Cache Manager. BLUE: Alt TV Guide. GREEN: Save.")
        self["HelpWindow"] = Pixmap()
        self["HelpWindow"].hide()
        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Save")
        self["key_yellow"] = Label("Cache & Artwork Manager")
        self["key_blue"] = Label("Update Alt TV Guide Now")

        self.list = []
        ConfigListScreen.__init__(self, self.list, session=self.session)

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "NumberActions"],
            {
                "cancel": self.cancel,
                "red": self.cancel,
                "green": self.save,
                "yellow": self.openCacheCleanupMenu,
                "blue": self.updateAltGuideNow,
                "ok": self.handleOk,
                "0": self.openBackupRestore,
            },
            -2,
        )

        self._initConfig()
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("PVR & Download Settings")

    def _initConfig(self):
        self.backupActionCfg = NoSave(ConfigSelection(default="open", choices=[("open", "Press OK to Open Export / Import Tool")]))
        self.cacheMgrActionCfg = NoSave(ConfigSelection(default="open", choices=[("open", "Press OK to Manage / Purge Artwork & DB Caches")]))
        self.gapFillNowCfg = NoSave(ConfigSelection(default="run", choices=[("run", "Press OK to Audit & Fill Empty OpenViX EPG Slots")]))

        rec_dir = str(self.pvr_cfg.get("record_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR)
        dl_dir = str(self.pvr_cfg.get("download_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR)
        browser_dir = str(self.pvr_cfg.get("recordings_browser_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR)

        self.recordDirCfg = NoSave(ConfigDirectory(default=rec_dir))
        self.downloadDirCfg = NoSave(ConfigDirectory(default=dl_dir))
        self.browserDirCfg = NoSave(ConfigDirectory(default=browser_dir))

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

        self.bgPrecacheCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("live_info_bg_precache", True))))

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

        self.enableOpenViXFinderCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("enable_openvix_live_epg_finder", True))))
        self.enableOpenViXLiveInfoCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("enable_openvix_live_info", True))))
        ovix_key_choices = [
            ("stop_live", "STOP Button on Live TV (Idle when no Timeshift - Recommended)"),
            ("info_long", "Long-INFO Button on Live TV (Direct, bypasses plugin list)"),
            ("epg_long", "Long-EPG Button on Live TV (Direct, bypasses plugin list)"),
            ("subtitle_long", "Long-SUBTITLE Button on Live TV"),
            ("help_long", "Long-HELP Button on Live TV"),
            ("text_btn", "TEXT Button on Live TV (Replaces Teletext)"),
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
        self.liveInfoAutoScrollCfg = NoSave(ConfigSelectionNumber(0, 20, 2, default=int(self.pvr_cfg.get("live_info_autoscroll_sec", 6) or 0)))

        self.autostartCfg = NoSave(ConfigSelection(
            default=str(self.pvr_cfg.get("queue_autostart_mode", QUEUE_AUTOSTART_ASK)),
            choices=[
                (QUEUE_AUTOSTART_ASK, "Ask every time (do not auto-start unless confirmed)"),
                (QUEUE_AUTOSTART_AUTO, "Auto-start queue immediately when added"),
                (QUEUE_AUTOSTART_MANUAL, "Add paused (start manually in Download Queue)"),
            ],
        ))
        self.autoRemoveDoneCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("auto_remove_completed_queue", False))))
        self.interceptOpenViXCfg = NoSave(ConfigYesNo(default=bool(self.pvr_cfg.get("intercept_openvix_iptv_rec", False))))

        meta_choices = [
            ("epg_first", "Program - Channel (Best for OpenViX MovieList)"),
            ("full_dated", "Date - [Category] Channel - Program"),
        ]
        cur_meta = str(self.pvr_cfg.get("meta_title_style", "epg_first"))
        if cur_meta not in [c[0] for c in meta_choices]:
            cur_meta = "epg_first"
        self.metaStyleCfg = NoSave(ConfigSelection(default=cur_meta, choices=meta_choices))

        comp_choices = [
            ("copy", "None - Original .ts Copy (0% CPU, 100% Quality, Recommended)"),
            ("strip_tracks", "[Experimental] Strip Extra Audio/Teletext PIDs (0% Loss, -5..15%)"),
            ("x264_720p25", "[Experimental CPU] Re-encode 720p25 H.264 (High CPU load)"),
            ("x264_480p25", "[Experimental CPU] Re-encode 480p25 H.264 (Small Size, Lower Quality)"),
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

        self.list = [
            getConfigListEntry("Backup & Restore (Export/Import Playlists, Keys & Plugins):", self.backupActionCfg),
            getConfigListEntry("Cache & Artwork Manager (Manual Purge by Section/Folder/Item):", self.cacheMgrActionCfg),
            getConfigListEntry("Cache, Artwork, EPG & Picons Storage (avoid waking HDD):", self.cacheStorageCfg),
            getConfigListEntry("Minimum Free Space Guard for Artwork Cache (USB/HDD):", self.cacheMinFreeCfg),
            getConfigListEntry("Enable Automatic Cache Purge (Default OFF - Keep Everything):", self.cacheAutoPurgeCfg),
            getConfigListEntry("Artwork Poster Retention (if Auto-Purge ON):", self.posterRetentionCfg),
            getConfigListEntry("Extra EPG Cache Retention (if Auto-Purge ON):", self.retentionCfg),
            getConfigListEntry("Smart Finder AI Cache Retention (if Auto-Purge ON):", self.aiRetentionCfg),
            getConfigListEntry("[Experimental] Enable Smart Live EPG Finder in OpenViX:", self.enableOpenViXFinderCfg),
            getConfigListEntry("Enable 1-Button Extra EPG Info in OpenViX TV:", self.enableOpenViXLiveInfoCfg),
            getConfigListEntry("OpenViX Extra EPG Info Hotkey (Direct 1-Press):", self.openViXLiveKeyCfg),
            getConfigListEntry("OpenViX Central EPG Gap-Filler (Empty Slots Only):", self.gapFillModeCfg),
            getConfigListEntry("OpenViX EPG Gap-Fill Periodic Schedule:", self.gapFillIntervalCfg),
            getConfigListEntry("Run OpenViX EPG Gap-Fill Now (0 IPTV conn):", self.gapFillNowCfg),
            getConfigListEntry("Skip +18 / Adult Categories in Gap-Fill Audit:", self.gapFillSkipAdultCfg),
            getConfigListEntry("  Use Koala 15d EPG (Movistar+ / ES):", self.useKoalaCfg),
            getConfigListEntry("  Use EPGShare01 (DE / AT / ES):", self.useEpgShareCfg),
            getConfigListEntry("  Use EPG.pw (DE / ES):", self.useEpgPwCfg),
            getConfigListEntry("  Use Rytec Local Feeds (/etc/epgimport/):", self.useRytecCfg),
            getConfigListEntry("Background Pre-Cache Extra EPG on Channel Visit:", self.bgPrecacheCfg),
            getConfigListEntry("AI EPG Assistant (Priority Parser when enabled):", self.aiProviderCfg),
            getConfigListEntry("AI & Extra EPG Language:", self.aiLangCfg),
            getConfigListEntry("AI API Key (OK to type or /etc/.../ai_key.txt):", self.aiApiKeyCfg),
            getConfigListEntry("Alternative TV Guide Region (Missing/Rich EPG):", self.tvGuideRegionCfg),
            getConfigListEntry("Alternative TV Guide Refresh Frequency:", self.altEpgRefreshDaysCfg),
            getConfigListEntry("Auto-Update Alternative TV Guide in Background:", self.altEpgAutoBgCfg),
            getConfigListEntry("Live Extra Info Auto-Scroll Speed (sec, 0=Off):", self.liveInfoAutoScrollCfg),
            getConfigListEntry("Default VOD/Series Rating Source:", self.ratingSourceCfg),
            getConfigListEntry("Default VOD/Series Description Source:", self.descSourceCfg),
            getConfigListEntry("Ratings & Descriptions Language:", self.ratingsLangCfg),
            getConfigListEntry("Fetch IMDb Scores in Multi-Source Batch:", self.fetchImdbCfg),
            getConfigListEntry("Fetch Rotten Tomatoes (Critics & Audience):", self.fetchRtCfg),
            getConfigListEntry("Fetch FilmAffinity Scores & Synopsis:", self.fetchFaCfg),
            getConfigListEntry("Live Recordings Folder (.ts):", self.recordDirCfg),
            getConfigListEntry("VOD / Series / Catch-Up Root Folder:", self.downloadDirCfg),
            getConfigListEntry("Recordings Browser Start Folder:", self.browserDirCfg),
            getConfigListEntry("MovieList Meta Title Format:", self.metaStyleCfg),
            getConfigListEntry("When Adding Items to Download Queue:", self.autostartCfg),
            getConfigListEntry("Auto-remove Completed Items from Queue:", self.autoRemoveDoneCfg),
            getConfigListEntry("[Experimental] Intercept OpenViX Bouquet IPTV REC/Timers:", self.interceptOpenViXCfg),
            getConfigListEntry("Live Recording Compression [Experimental]:", self.liveCompCfg),
            getConfigListEntry("Socket Release Courtesy Delay:", self.releaseDelayCfg),
            getConfigListEntry("Live Buffer Countdown (min 12s):", self.bufferSecCfg),
            getConfigListEntry("Max Live Recording Limit (minutes):", self.maxRecMinCfg),
            getConfigListEntry("Minimum Free HDD Space Guard:", self.minFreeGbCfg),
            getConfigListEntry("Timer Conflict Pre-Check Lead (sec):", self.precheckSecCfg),
            getConfigListEntry("Default Action on Timer Conflict:", self.conflictDefaultCfg),
        ]
        self["config"].setList(self.list)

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
        if not curr:
            return
        cfg_item = curr[1]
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

    def _onFolderChosen(self, cfg_item, path):
        if path:
            clean = path.rstrip("/") or "/"
            try:
                os.makedirs(clean, exist_ok=True)
                cfg_item.setValue(clean)
                self["config"].invalidateCurrent()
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
            from ..core.openvix_hook import refresh_openvix_infobar_hotkeys
            refresh_openvix_infobar_hotkeys()
        except Exception:
            pass
        self.close()

    def cancel(self):
        self.close()