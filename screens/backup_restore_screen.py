# -*- coding: utf-8 -*-
import os
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.Standby import TryQuitMainloop

try:
    from Screens.LocationBox import LocationBox
except ImportError:
    LocationBox = None

from ..core.backup_manager import (
    MODULE_META,
    MODULE_ORDER,
    build_default_backup_filename,
    check_missing_plugins_for_restore,
    discover_exportable_modules,
    export_backup_archive,
    get_default_backup_dir,
    inspect_backup_archive,
    list_backup_archives,
    restore_backup_archive,
)


class BackupRestoreScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_BackupRestore" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="title" position="110,75" size="1100,60" font="Regular;42" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="mode_badge" position="1220,75" size="590,60" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="path_label" position="110,142" size="1700,40" font="Regular;25" foregroundColor="#58a6ff" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="subtitle" position="110,185" size="1700,38" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,232" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="items_list" position="110,250" size="1700,520" font="Regular;27" itemHeight="50" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,782" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="detail_label" position="110,796" size="1700,96" font="Regular;24" foregroundColor="#c9d1d9" backgroundColor="#00161b22" valign="top" transparent="1" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="300,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="430,930" size="460,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="910,930" size="440,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1370,930" size="440,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self.mode = "export"  # "export" | "import_pick" | "import_modules"
        self.export_dir = get_default_backup_dir()
        self.export_modules = []
        self.export_selected = set()

        self.archive_list = []
        self.import_archive_path = ""
        self.import_manifest = {}
        self.import_modules = []
        self.import_selected = set()

        self["title"] = Label("Backup & Restore (Playlists, Settings & Plugins)")
        self["mode_badge"] = Label("MODE: EXPORT")
        self["path_label"] = Label("")
        self["subtitle"] = Label("")
        self["items_list"] = MenuList([])
        self["detail_label"] = Label("")

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Export Backup Now")
        self["key_yellow"] = Label("Change Folder")
        self["key_blue"] = Label("Switch to Import")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions", "NumberActions"],
            {
                "cancel": self.handleBack,
                "red": self.handleBack,
                "ok": self.handleOk,
                "green": self.handleGreen,
                "yellow": self.handleYellow,
                "blue": self.toggleMode,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self.setTitle("Backup & Restore")
        self.loadExportMode()

    def _move(self, direction):
        ml = self["items_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))
        self._updateDetail()

    def loadExportMode(self):
        self.mode = "export"
        self.export_modules = discover_exportable_modules()
        self.export_selected = {m["key"] for m in self.export_modules if m.get("default")}
        self._refreshUI()

    def loadImportPicker(self):
        self.mode = "import_pick"
        self.archive_list = list_backup_archives()
        self._refreshUI()

    def loadImportModules(self, archive_path):
        try:
            manifest = inspect_backup_archive(archive_path)
        except Exception as e:
            self.session.open(MessageBox, "Invalid or corrupted backup file:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=6)
            return

        mods_dict = manifest.get("modules") or {}
        if not mods_dict:
            self.session.open(MessageBox, "No restorable modules found inside this backup archive.", MessageBox.TYPE_INFO, timeout=5)
            return

        self.import_archive_path = archive_path
        self.import_manifest = manifest
        self.import_modules = []
        for k in MODULE_ORDER:
            if k in mods_dict:
                meta = MODULE_META.get(k) or {}
                info = mods_dict[k] or {}
                parts = []
                if info.get("file_count"):
                    parts.append("{} file(s)".format(info["file_count"]))
                if info.get("settings_count"):
                    parts.append("{} settings".format(info["settings_count"]))
                if info.get("bouquet_count"):
                    parts.append("{} bouquet(s)".format(info["bouquet_count"]))
                self.import_modules.append({
                    "key": k,
                    "title": meta.get("title", k),
                    "desc": meta.get("desc", ""),
                    "summary": ", ".join(parts) or "Available",
                })
        # Pre-select core XStreamityPVR modules only; user explicitly decides external plugins/bouquets
        self.import_selected = {m["key"] for m in self.import_modules if m["key"].startswith("xstreamitypvr_")}
        self.mode = "import_modules"
        self._refreshUI()

    def _refreshUI(self, keep_idx=None):
        rows = []
        if self.mode == "export":
            self["mode_badge"].setText("MODE: EXPORT BACKUP")
            fn = build_default_backup_filename()
            self["path_label"].setText("Target: {}/{}".format(self.export_dir.rstrip("/"), fn))
            self["subtitle"].setText("OK: Mark/Unmark items to include  |  YELLOW: Change Target Folder  |  GREEN: Create .tar.gz Backup")
            self["key_red"].setText("Back")
            self["key_green"].setText("Export Backup Now")
            self["key_yellow"].setText("Change Folder")
            self["key_blue"].setText("Mode: Import / Restore")

            for m in self.export_modules:
                mark = "[X]" if m["key"] in self.export_selected else "[ ]"
                rows.append(("{} {}  ({})".format(mark, m["title"], m["summary"]), m["key"]))

        elif self.mode == "import_pick":
            self["mode_badge"].setText("MODE: PICK BACKUP FILE")
            self["path_label"].setText("Searching USB / HDD / Flash for XStreamityPVR_Backup_*.tar.gz")
            self["subtitle"].setText("OK: Inspect backup archive  |  YELLOW: Browse any folder  |  BLUE: Switch to Export")
            self["key_red"].setText("Back")
            self["key_green"].setText("Open Selected")
            self["key_yellow"].setText("Browse Folder...")
            self["key_blue"].setText("Mode: Export Backup")

            if not self.archive_list:
                rows.append(("No backup .tar.gz archives found automatically (Press YELLOW to browse)", "__browse__"))
            else:
                for a in self.archive_list:
                    dt_str = datetime.fromtimestamp(a["mtime"]).strftime("%Y-%m-%d %H:%M")
                    rows.append(("{}  |  {}  |  {}".format(a["filename"], dt_str, a["size_fmt"]), a["filepath"]))

        else:  # import_modules
            self["mode_badge"].setText("MODE: SELECT RESTORE ITEMS")
            self["path_label"].setText("Archive: {}".format(self.import_archive_path))
            created = str(self.import_manifest.get("created_at", ""))[:19].replace("T", " ")
            host = str(self.import_manifest.get("hostname", ""))
            self["subtitle"].setText(
                "Created: {} on {}  |  OK: Choose what to restore  |  GREEN: Restore Selected".format(created, host)
            )
            self["key_red"].setText("Back to Files")
            self["key_green"].setText("Restore Selected")
            self["key_yellow"].setText("Select / Clear All")
            self["key_blue"].setText("Mode: Export Backup")

            for m in self.import_modules:
                mark = "[X]" if m["key"] in self.import_selected else "[ ]"
                rows.append(("{} {}  ({})".format(mark, m["title"], m["summary"]), m["key"]))

        cur = keep_idx if keep_idx is not None else self["items_list"].getSelectedIndex()
        self["items_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["items_list"].moveToIndex(cur)
        self._updateDetail()

    def _updateDetail(self):
        sel = self["items_list"].getCurrent()
        if not sel:
            self["detail_label"].setText("")
            return
        val = sel[1]
        if self.mode == "export":
            m = next((x for x in self.export_modules if x["key"] == val), None)
            self["detail_label"].setText(
                "{}\nIncludes: {}".format(m["title"], m["desc"]) if m else ""
            )
        elif self.mode == "import_pick":
            if val == "__browse__":
                self["detail_label"].setText("Press OK or YELLOW to browse USB/HDD folders for a .tar.gz backup file.")
            else:
                self["detail_label"].setText("Full path: {}\nPress OK or GREEN to inspect contents before restoring.".format(val))
        else:
            m = next((x for x in self.import_modules if x["key"] == val), None)
            self["detail_label"].setText(
                "{}\nWarning: Restoring this item overwrites/merges its configuration on this receiver.\nDetail: {}".format(
                    m["title"], m["desc"]
                ) if m else ""
            )

    def toggleMode(self):
        if self.mode == "export":
            self.loadImportPicker()
        else:
            self.loadExportMode()

    def handleBack(self):
        if self.mode == "import_modules":
            self.loadImportPicker()
        else:
            self.close()

    def handleOk(self):
        sel = self["items_list"].getCurrent()
        if not sel:
            return
        val = sel[1]
        idx = self["items_list"].getSelectedIndex()

        if self.mode == "export":
            if val in self.export_selected:
                self.export_selected.remove(val)
            else:
                self.export_selected.add(val)
            self._refreshUI(keep_idx=idx)
        elif self.mode == "import_pick":
            if val == "__browse__":
                self.handleYellow()
            else:
                self.loadImportModules(val)
        else:
            if val in self.import_selected:
                self.import_selected.remove(val)
            else:
                self.import_selected.add(val)
            self._refreshUI(keep_idx=idx)

    def handleYellow(self):
        if self.mode == "export":
            if LocationBox is None:
                return
            init_d = self.export_dir.rstrip("/") + "/"
            if not os.path.isdir(init_d):
                init_d = "/media/"
            self.session.openWithCallback(
                self._onExportFolderChosen,
                LocationBox,
                text="Select backup destination folder (USB recommended)",
                currDir=init_d,
            )
        elif self.mode == "import_pick":
            if LocationBox is None:
                return
            init_d = get_default_backup_dir().rstrip("/") + "/"
            if not os.path.isdir(init_d):
                init_d = "/media/"
            self.session.openWithCallback(
                self._onBrowseBackupFolder,
                LocationBox,
                text="Select folder containing .tar.gz backup files",
                currDir=init_d,
            )
        else:
            if len(self.import_selected) == len(self.import_modules):
                self.import_selected.clear()
            else:
                self.import_selected = {m["key"] for m in self.import_modules}
            self._refreshUI(keep_idx=self["items_list"].getSelectedIndex())

    def _onExportFolderChosen(self, path):
        if path:
            clean = path.rstrip("/") or "/"
            try:
                os.makedirs(clean, exist_ok=True)
                self.export_dir = clean
                self._refreshUI()
            except Exception as e:
                self.session.open(MessageBox, "Cannot use folder:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=5)

    def _onBrowseBackupFolder(self, path):
        if not path or not os.path.isdir(path):
            return
        files = sorted(
            [fn for fn in os.listdir(path) if fn.endswith(".tar.gz") and os.path.isfile(os.path.join(path, fn))],
            reverse=True,
        )
        if not files:
            self.session.open(MessageBox, "No .tar.gz files found in:\n{}".format(path), MessageBox.TYPE_INFO, timeout=4)
            return
        choices = [(fn, os.path.join(path, fn)) for fn in files]
        self.session.openWithCallback(
            lambda ans: self.loadImportModules(ans[1]) if ans else None,
            ChoiceBox,
            title="Select backup archive from {}".format(path),
            list=choices,
        )

    def handleGreen(self):
        if self.mode == "export":
            if not self.export_selected:
                self.session.open(MessageBox, "Select at least one module to export.", MessageBox.TYPE_INFO, timeout=4)
                return
            self._confirmExport()
        elif self.mode == "import_pick":
            self.handleOk()
        else:
            if not self.import_selected:
                self.session.open(MessageBox, "Select at least one module to restore.", MessageBox.TYPE_INFO, timeout=4)
                return
            self._confirmRestoreWarnings()

    def _confirmExport(self):
        names = [m["title"] for m in self.export_modules if m["key"] in self.export_selected]
        fname = build_default_backup_filename()
        msg = (
            "WARNING: This backup contains sensitive IPTV credentials (usernames, passwords) "
            "and/or your AI API key.\n\n"
            "Destination:\n{}/{}\n\n"
            "Modules to export:\n• {}\n\n"
            "Create backup archive now?"
        ).format(self.export_dir.rstrip("/"), fname, "\n• ".join(names))

        self.session.openWithCallback(
            lambda yes: self._runExport(fname) if yes else None,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=True,
        )

    def _runExport(self, fname):
        try:
            res = export_backup_archive(self.export_selected, dest_dir=self.export_dir, filename=fname)
            msg = (
                "Backup Exported Successfully!\n\n"
                "File Location:\n{}\n"
                "Archive Size: {}\n\n"
                "Tip: Keep a copy of this .tar.gz file on your USB drive or PC so you can restore "
                "all IPTV lines, AI keys, timers & settings after a fresh OpenViX install."
            ).format(res["filepath"], res["size_fmt"])
            self.session.open(MessageBox, msg, MessageBox.TYPE_INFO, timeout=12)
        except Exception as e:
            self.session.open(MessageBox, "Export failed:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=7)

    def _confirmRestoreWarnings(self):
        missing = check_missing_plugins_for_restore(self.import_selected)
        if missing:
            msg = (
                "Notice: These external plugin(s) are NOT currently installed on this receiver:\n• {}\n\n"
                "You can still pre-seed their configuration files into /etc/enigma2/ so they are ready "
                "when you install them later.\n\nContinue to restore confirmation?"
            ).format("\n• ".join(missing))
            self.session.openWithCallback(
                lambda yes: self._confirmOverwriteFinal() if yes else None,
                MessageBox,
                msg,
                MessageBox.TYPE_YESNO,
                default=False,
            )
        else:
            self._confirmOverwriteFinal()

    def _confirmOverwriteFinal(self):
        names = [m["title"] for m in self.import_modules if m["key"] in self.import_selected]
        msg = (
            "OVERWRITE WARNING!\n\n"
            "Restoring from:\n{}\n\n"
            "The following existing settings/files will be OVERWRITTEN "
            "(Bouquets will be safely Smart-Appended without deleting Satellite/TDT channels):\n• {}\n\n"
            "An automatic safety backup (pre_restore_*.tar.gz) will be saved first.\n\n"
            "Are you SURE you want to restore now?"
        ).format(os.path.basename(self.import_archive_path), "\n• ".join(names))

        self.session.openWithCallback(
            lambda yes: self._runRestore() if yes else None,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=False,
        )

    def _runRestore(self):
        try:
            res = restore_backup_archive(self.import_archive_path, self.import_selected)
            restored = res.get("restored") or []
            snap = res.get("snapshot") or ""
            snap_note = "\nSafety snapshot saved:\n{}".format(snap) if snap else ""

            if res.get("needs_restart"):
                msg = (
                    "Restore Completed!\n\n"
                    "Restored:\n• {}{}\n\n"
                    "Enigma2 GUI restart is recommended so all plugin settings take full effect.\n"
                    "Restart Enigma2 GUI now?"
                ).format("\n• ".join(restored), snap_note)
                self.session.openWithCallback(
                    self._onRestartChoice,
                    MessageBox,
                    msg,
                    MessageBox.TYPE_YESNO,
                    default=True,
                )
            else:
                msg = "Restore Completed!\n\nRestored:\n• {}{}".format("\n• ".join(restored), snap_note)
                self.session.open(MessageBox, msg, MessageBox.TYPE_INFO, timeout=8)
        except Exception as e:
            self.session.open(MessageBox, "Restore failed:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=8)

    def _onRestartChoice(self, answer):
        if answer:
            self.session.open(TryQuitMainloop, 3)