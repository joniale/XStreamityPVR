#!/usr/bin/python
# -*- coding: utf-8 -*-

import datetime
import json
import os
import sys

from Components.ActionMap import ActionMap
from Components.Sources.List import List
from Components.config import configfile
from enigma import eServiceReference
from Screens.ChoiceBox import ChoiceBox
from Screens.Console import Console
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Tools.LoadPixmap import LoadPixmap
import Tools.Notifications as Notifications

from . import _
from . import processfiles as loadfiles
from . import xstreamity_globals as glob
from .plugin import cfg, common_path, dir_tmp, downloads_json, skin_directory, version
from .utils import _cleanup_epg_folders, _get_current_aspect_ratio, clearCaches
from .xStaticText import StaticText

try:
    from enigma import eAVSwitch
except Exception:
    from enigma import eAVControl as eAVSwitch


class XStreamity_MainMenu(Screen):
    ALLOW_SUSPEND = True

    def __init__(self, session):
        Screen.__init__(self, session)

        clearCaches()
        self.session = session

        if cfg.interface.value == "xstreamity":
            skin_path = os.path.join(skin_directory, cfg.interface.value, cfg.xstreamity_skin.value)
        else:
            skin_path = os.path.join(skin_directory, cfg.interface.value, cfg.xklass_skin.value)

        skin = os.path.join(skin_path, "mainmenu.xml")

        with open(skin, "r") as f:
            self.skin = f.read()

        self.list = []
        self.drawList = []
        self.playlists_all = []
        self.onlineUpdater = None
        self.onlineUpdateStarted = False
        self["list"] = List(self.drawList, enableWrapAround=True)

        self.playlists_json = cfg.playlists_json.value
        self.setup_title = _("XStreamityPVR - Main Menu")
        self["key_red"] = StaticText(_("Back"))
        self["key_green"] = StaticText(_("OK"))
        self["key_blue"] = StaticText(_("Reset JSON"))
        self["version"] = StaticText()

        self["actions"] = ActionMap(["XStreamityActions"], {
            "red": self.quit,
            "green": self.__next__,
            "ok": self.__next__,
            "cancel": self.quit,
            "menu": self.settings,
            "help": self.resetData,
            "blue": self.resetData,
            "0": lambda: self.keyPressed("0"),
            "1": lambda: self.keyPressed("1"),
            "2": lambda: self.keyPressed("2"),
            "3": lambda: self.keyPressed("3"),
            "4": lambda: self.keyPressed("4"),
            "5": lambda: self.keyPressed("5"),
            "6": lambda: self.keyPressed("6"),
            "7": lambda: self.keyPressed("7"),
            "8": lambda: self.keyPressed("8"),
            "9": lambda: self.keyPressed("9"),
        }, -2)

        self["version"].setText("PVR " + str(version))

        self.key_sequence = []
        self.hackavision_added = False

        if self.session.nav.getCurrentlyPlayingServiceReference():
            glob.currentPlayingServiceRef = self.session.nav.getCurrentlyPlayingServiceReference()
            glob.currentPlayingServiceRefString = self.session.nav.getCurrentlyPlayingServiceReference().toString()
            glob.newPlayingServiceRef = self.session.nav.getCurrentlyPlayingServiceReference()
            glob.newPlayingServiceRefString = glob.newPlayingServiceRef.toString()

        glob.original_aspect_ratio = _get_current_aspect_ratio()

        self.onFirstExecBegin.append(self.check_dependencies)
        self.onLayoutFinish.append(self.__layoutFinished)

        if cfg.autoupdateprompt.value:
            self.onClose.append(self.closeOnlineUpdater)

    def __layoutFinished(self):
        self.setTitle(self.setup_title)
        try:
            from .core.live_pvr_session import LivePVRSessionManager
            LivePVRSessionManager.get_instance().ensure_indicator(self.session)
        except Exception:
            pass

    def getDynamicKeyCombo(self):
        today = datetime.date.today()
        day = str(today.day).zfill(2)
        month = str(today.month).zfill(2)
        return day + month

    def keyPressed(self, key):
        self.key_sequence.append(key)
        if "".join(self.key_sequence[-4:]) == self.getDynamicKeyCombo():
            self.showHackAVision()

    def showHackAVision(self):
        if not self.hackavision_added:
            self.hackavision_added = True
            self.createSetup()

    def check_python_dependencies(self):
        try:
            import requests  # noqa: F401
            from PIL import Image  # noqa: F401
            if sys.version_info < (3, 9):
                from multiprocessing.pool import ThreadPool  # noqa: F401
            return True
        except Exception as e:
            print("Failed to import dependencies:", e)
            return False

    def check_dependencies(self):
        try:
            if not cfg.location_valid.value:
                self.session.open(
                    MessageBox,
                    _("Playlists.txt location is invalid and has been reset."),
                    type=MessageBox.TYPE_INFO,
                    timeout=5,
                )
                cfg.location_valid.setValue(True)
                cfg.save()
                configfile.save()
        except Exception as e:
            print("Error checking location validity:", e)

        dependencies = self.check_python_dependencies()

        if not dependencies:
            script_file = os.path.join(os.path.dirname(__file__), "dependencies.sh")
            try:
                os.chmod(script_file, 0o755)
            except Exception as e:
                print(e)

            cmd = ". {}".format(script_file)
            self.session.openWithCallback(
                self.retry_check_dependencies,
                Console,
                title="Checking Python Dependencies",
                cmdlist=[cmd],
                closeOnSuccess=True,
            )
        else:
            self.start()

    def retry_check_dependencies(self):
        dependencies = self.check_python_dependencies()
        if not dependencies:
            self.session.openWithCallback(
                self.close,
                MessageBox,
                _("Dependencies not installed.\n\nTrying installing older version from feeds first..."),
                type=MessageBox.TYPE_INFO,
                timeout=10,
            )
        else:
            self.start()

    def start(self, answer=None):
        self.playlists_json = cfg.playlists_json.value
        self.playlists_all = loadfiles.process_files()
        _cleanup_epg_folders(self.playlists_all, cfg, dir_tmp)
        self.createSetup()

    def closeOnlineUpdater(self):
        if self.onlineUpdater is not None:
            self.onlineUpdater.close()

    def createSetup(self):
        self.list = []

        # Surface active recording controls directly at the top of the main menu
        try:
            from .core.live_pvr_session import LivePVRSessionManager
            pvr_mgr = LivePVRSessionManager.get_instance()
            if pvr_mgr.is_recording():
                stats = pvr_mgr.get_stats()
                ch = str(stats.get("channel") or "Live Channel").strip()
                sec = int(stats.get("elapsed_sec", 0) or 0)
                h, rem = divmod(sec, 3600)
                m, s = divmod(rem, 60)
                mb = float(stats.get("mb_written", 0.0) or 0.0)
                rec_label = "● REC ACTIVE: {} ({:02d}:{:02d}:{:02d} / {:.0f} MB) - Watch / Stop".format(
                    ch[:22], h, m, s, mb
                )
                self.list.append([14, _(rec_label)])
        except Exception:
            pass

        if self.playlists_all:
            self.list.extend([
                [1, _("Playlists")],
                [13, _("Smart Content Finder (Live / VOD / Series)")],
                [10, _("EPG Global Search & Schedule")],
                [11, _("PVR Timers & AutoTimers")],
                [7, _("Download Queue (PVR)")],
                [8, _("Recordings (HDD)")],
                [6, _("Dummy Channel Mode (0 Connections / SSH)")],
                [9, _("PVR Settings")],
                [12, _("Backup & Restore (Export / Import)")],
                [3, _("Add Playlist")],
                [2, _("Main Settings")],
            ])
        else:
            self.list.extend([
                [3, _("Add Playlist")],
                [13, _("Smart Content Finder (Live / VOD / Series)")],
                [12, _("Backup & Restore (Export / Import)")],
                [11, _("PVR Timers & AutoTimers")],
                [7, _("Download Queue (PVR)")],
                [8, _("Recordings (HDD)")],
                [6, _("Dummy Channel Mode (0 Connections / SSH)")],
                [9, _("PVR Settings")],
                [2, _("Main Settings")],
            ])

        if self.hackavision_added:
            self.list.append([5, _("Hack-A-Vision")])

        self.drawList = [buildListEntry(x[0], x[1]) for x in self.list]
        self["list"].setList(self.drawList)

    def activeRecordingMenu(self):
        from .core.live_pvr_session import LivePVRSessionManager
        pvr_mgr = LivePVRSessionManager.get_instance()
        if not pvr_mgr.is_recording():
            self.createSetup()
            return

        ch = pvr_mgr.channel_info.get("channel_name", "Live Channel")
        choices = [
            ("1. Open PVR Player (Watch while recording)", "watch"),
            ("2. Keep recording in background (Safe Mode)", "safe_mode"),
            ("3. Stop recording and return to live '{}'".format(ch[:28]), "stop"),
            ("4. Cancel", "cancel"),
        ]

        def _after_pvr_closed(action=None):
            if action == "open_dummy":
                from .screens.dummy_mode import DummyModeScreen
                Notifications.AddNotification(DummyModeScreen, keep_recording=True)
            elif action == "open_standby":
                try:
                    from Screens import Standby
                    Notifications.AddNotification(Standby.Standby)
                except Exception as e:
                    print("[XStreamityPVR][MainMenu] Standby error:", e)
            self.createSetup()

        def _on_choice(ans=None):
            if not ans or ans[1] == "cancel":
                return
            act = ans[1]
            if act == "watch":
                from .screens.pvr_player import PVRPlayerScreen
                self.session.openWithCallback(_after_pvr_closed, PVRPlayerScreen, pvr_mgr)
            elif act == "safe_mode":
                from .screens.dummy_mode import DummyModeScreen
                self.session.openWithCallback(self.start, DummyModeScreen, keep_recording=True)
            elif act == "stop":
                pvr_mgr.stop_recording("USER_STOP_MENU")
                pvr_mgr.resume_recorded_channel(self.session)
                self.createSetup()

        self.session.openWithCallback(
            _on_choice,
            ChoiceBox,
            title="Active PVR Recording: {}".format(ch[:45]),
            list=choices,
        )

    def playlists(self):
        from . import playlists
        self.session.openWithCallback(self.start, playlists.XStreamity_Playlists)

    def settings(self):
        from . import settings
        self.session.openWithCallback(self.start, settings.XStreamity_Settings)

    def addServer(self):
        from . import server
        self.session.openWithCallback(self.start, server.XStreamity_AddServer)

    def hackavision(self):
        from . import scanner
        self.session.openWithCallback(self.start, scanner.XStreamity_Scanner)

    def dummyMode(self):
        from .screens.dummy_mode import DummyModeScreen
        self.session.openWithCallback(self.start, DummyModeScreen)

    def downloadQueue(self):
        from .screens.download_queue_screen import DownloadQueueScreen
        self.session.openWithCallback(self.start, DownloadQueueScreen)

    def recordingsManager(self):
        from .screens.recordings_manager import open_recordings_browser
        open_recordings_browser(self.session, on_done=self.start)

    def pvrSettings(self):
        from .screens.pvr_settings_screen import PVRSettingsScreen
        self.session.openWithCallback(self.start, PVRSettingsScreen)

    def backupRestore(self):
        from .screens.backup_restore_screen import BackupRestoreScreen
        self.session.openWithCallback(self.start, BackupRestoreScreen)

    def smartFinder(self):
        from .screens.smart_finder_scope import SmartFinderScopeScreen
        choices = [
            ("Live TV EPG (Bouquets / Channels)", "live"),
            ("VOD Movies (Requires Playlist)", "vod"),
            ("TV Series (Requires Playlist)", "series"),
        ]

        def _on_mode(ans):
            if not ans:
                return
            mode = ans[1]
            if mode == "live":
                self._pick_playlist_then(
                    "Select Playlist for Smart Finder (LIVE)",
                    lambda pl: self.session.openWithCallback(self.start, SmartFinderScopeScreen, "live", pl, origin="xstreamity", lock_mode=True),
                )
            else:
                self._pick_playlist_then(
                    "Select Playlist for Smart Finder ({})".format(mode.upper()),
                    lambda pl, m=mode: self.session.openWithCallback(self.start, SmartFinderScopeScreen, m, pl, origin="xstreamity", lock_mode=True),
                )

        self.session.openWithCallback(_on_mode, ChoiceBox, title="Smart Content Finder - Choose Section", list=choices)

    def _pick_playlist_then(self, title, on_chosen):
        if glob.active_playlist and glob.active_playlist.get("playlist_info"):
            on_chosen(glob.active_playlist)
            return
        if not self.playlists_all:
            self.session.open(MessageBox, "No playlists configured yet.", MessageBox.TYPE_INFO, timeout=4)
            return
        if len(self.playlists_all) == 1:
            on_chosen(self.playlists_all[0])
            return
        choices = [((p.get("playlist_info", {}) or {}).get("name", "Playlist"), p) for p in self.playlists_all]
        self.session.openWithCallback(lambda ans: on_chosen(ans[1]) if ans else None, ChoiceBox, title=title, list=choices)

    def epgSearch(self):
        from .screens.epg_search import EPGSearchScreen
        self._pick_playlist_then("Select Playlist for EPG Search", lambda pl: self.session.openWithCallback(self.start, EPGSearchScreen, pl))

    def timersScreen(self):
        from .screens.timers_screen import TimersScreen
        pl = glob.active_playlist if (glob.active_playlist and glob.active_playlist.get("playlist_info")) else (self.playlists_all[0] if self.playlists_all else {})
        self.session.openWithCallback(self.start, TimersScreen, pl)

    def __next__(self):
        current_entry = self["list"].getCurrent()

        if current_entry:
            index = current_entry[0]
            if index == 14:
                self.activeRecordingMenu()
            elif index == 1:
                self.playlists()
            elif index == 2:
                self.settings()
            elif index == 3:
                self.addServer()
            elif index == 5:
                self.hackavision()
            elif index == 6:
                self.dummyMode()
            elif index == 7:
                self.downloadQueue()
            elif index == 8:
                self.recordingsManager()
            elif index == 9:
                self.pvrSettings()
            elif index == 10:
                self.epgSearch()
            elif index == 11:
                self.timersScreen()
            elif index == 12:
                self.backupRestore()
            elif index == 13:
                self.smartFinder()

    def quit(self, data=None):
        try:
            from .core.live_pvr_session import LivePVRSessionManager
            pvr_mgr = LivePVRSessionManager.get_instance()
            if pvr_mgr.is_recording():
                ch = pvr_mgr.channel_info.get("channel_name", "Live Channel")
                choices = [
                    ("1. Cancel (Stay in XStreamityPVR)", "cancel"),
                    ("2. Stop recording and return to live '{}'".format(ch[:28]), "stop_exit"),
                    ("3. Keep recording in background (exit to idle OpenViX)", "bg_exit"),
                ]
                self.session.openWithCallback(
                    self._onQuitWithRecordingChoice,
                    ChoiceBox,
                    title="PVR Recording Active on '{}' - Exit XStreamityPVR?".format(ch),
                    list=choices,
                )
                return
        except Exception:
            pass

        self.clearData()
        self.playOriginalChannel()

    def _onQuitWithRecordingChoice(self, ans):
        if not ans or ans[1] == "cancel":
            return
        if ans[1] == "stop_exit":
            try:
                from .core.live_pvr_session import LivePVRSessionManager
                pvr_mgr = LivePVRSessionManager.get_instance()
                pvr_mgr.stop_recording("USER_EXIT_PLUGIN")
                pvr_mgr.resume_recorded_channel(self.session)
            except Exception:
                pass
            self.clearData()
            clearCaches()
            self.close()
        elif ans[1] == "bg_exit":
            try:
                self.session.nav.stopService()
            except Exception:
                pass
            self.clearData()
            clearCaches()
            self.close()

    def clearData(self):
        for playlist in self.playlists_all:
            playlist["data"]["live_categories"] = []
            playlist["data"]["vod_categories"] = []
            playlist["data"]["series_categories"] = []
            playlist["data"]["live_streams"] = []
            playlist["data"]["data_downloaded"] = False
            playlist["data"]["fail_count"] = 0

        try:
            with open(self.playlists_json, "w") as f:
                json.dump(self.playlists_all, f, indent=4)
        except Exception as e:
            print("JSON write error:", e)

    def playOriginalChannel(self):
        try:
            from .core.connection_manager import ConnectionManager
            summary = ConnectionManager.get_instance().get_status_summary()
            if summary.get("active_count", 0) > 0 or summary.get("dummy_mode"):
                clearCaches()
                self.close()
                return
        except Exception:
            pass

        if glob.currentPlayingServiceRefString:
            if glob.currentPlayingServiceRefString != glob.newPlayingServiceRefString:
                try:
                    # Prefer original eServiceReference object to preserve channel name (avoid filename fallback like 1634.ts)
                    ref_to_play = glob.currentPlayingServiceRef or eServiceReference(glob.currentPlayingServiceRefString)
                    self.session.nav.playService(ref_to_play)
                except Exception:
                    pass
            try:
                if glob.original_aspect_ratio is not None:
                    eAVSwitch.getInstance().setAspectRatio(glob.original_aspect_ratio)
            except Exception:
                pass
        else:
            try:
                self.session.nav.stopService()
            except Exception:
                pass

        clearCaches()
        self.close()

    def resetData(self, answer=None):
        if answer is None:
            self.session.openWithCallback(
                self.resetData,
                MessageBox,
                _("Warning: delete stored json data for all playlists... Settings, favourites etc. \nPlaylists will not be deleted.\nDo you wish to continue?"),
            )
        elif answer:
            try:
                os.remove(self.playlists_json)
                with open(self.playlists_json, "a"):
                    pass
            except OSError as e:
                print("Error deleting or recreating JSON file:", e)
            self.quit()


def buildListEntry(index, title):
    image_mapping = {
        1: "playlists.png",
        2: "settings.png",
        3: "addplaylist.png",
        5: "playlists.png",
        6: "settings.png",
        7: "vod_download.png",
        8: "playlists.png",
        9: "settings.png",
        10: "playlists.png",
        11: "settings.png",
        12: "settings.png",
        13: "playlists.png",
        14: "live.png",
    }

    png = None
    if index in image_mapping:
        png = LoadPixmap(os.path.join(common_path, image_mapping[index]))

    return index, str(title), png