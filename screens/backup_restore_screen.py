# -*- coding: utf-8 -*-
import os
import threading
from datetime import datetime

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.Standby import TryQuitMainloop
from enigma import eTimer

try:
    from Screens.LocationBox import LocationBox
except ImportError:
    LocationBox = None

from ..core.backup_manager import (
    MOD_XSPVR_DATABASES,
    MODULE_META,
    MODULE_ORDER,
    PRESET_COMPLETE,
    PRESET_REFLASH,
    build_default_backup_filename,
    check_missing_plugins_for_restore,
    discover_exportable_modules,
    export_backup_archive,
    get_default_backup_dir,
    get_preset_defaults,
    get_storage_locations,
    inspect_backup_archive,
    list_backup_archives,
    resolve_target_cache_dir,
    restore_backup_archive,
)


class BackupRestoreScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_BackupRestore" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#001f6feb" zPosition="1" />

        <widget name="title" position="110,75" size="1050,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="mode_badge" position="1170,75" size="640,60" font="Regular;25" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="path_label" position="110,142" size="1700,40" font="Regular;24" foregroundColor="#58a6ff" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="subtitle" position="110,185" size="1700,38" font="Regular;22" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,232" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="items_list" position="110,248" size="1700,524" font="Regular;26" itemHeight="46" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,782" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="detail_label" position="110,796" size="1700,98" font="Regular;23" foregroundColor="#c9d1d9" backgroundColor="#00161b22" valign="top" transparent="1" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="280,55" font="Regular;27" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="410,930" size="460,55" font="Regular;27" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="890,930" size="460,55" font="Regular;27" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1370,930" size="440,55" font="Regular;27" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self.mode = "export"  # "export" | "import_pick" | "import_modules"
        self.export_preset = PRESET_REFLASH
        self.include_installer = True
        self.export_dir = get_default_backup_dir()
        self.export_modules = []
        self.export_selected = set()

        self.archive_list = []
        self.import_archive_path = ""
        self.import_manifest = {}
        self.import_modules = []
        self.import_selected = set()

        self._prompted = False
        self._exporting = False
        self._export_lock = threading.Lock()
        self._export_result = None
        self._export_error = None
        self._export_timer = eTimer()
        self._export_timer.callback.append(self._pollExportDone)

        self["title"] = Label("Backup & Restore (Migration & Fresh OpenViX)")
        self["mode_badge"] = Label("PRESET: OPENVIX REFLASH")
        self["path_label"] = Label("")
        self["subtitle"] = Label("")
        self["items_list"] = MenuList([])
        self["detail_label"] = Label("")

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Export Backup Now")
        self["key_yellow"] = Label("Folder (USB / HDD)")
        self["key_blue"] = Label("Mode: Import / Restore")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions", "NumberActions"],
            {
                "cancel": self.handleBack,
                "red": self.handleBack,
                "ok": self.handleOk,
                "green": self.handleGreen,
                "yellow": self.handleYellow,
                "blue": self.toggleMode,
                "0": self.toggleExportPreset,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self._onReady)
        self.onFirstExecBegin.append(self._promptInitialWorkflow)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        try:
            self._export_timer.stop()
        except Exception:
            pass

    def _onReady(self):
        self.setTitle("Backup & Restore")
        self.loadExportMode(preset=PRESET_REFLASH)

    def _promptInitialWorkflow(self):
        if self._prompted:
            return
        self._prompted = True
        choices = [
            ("1. OpenViX Reflash Backup (Flash /etc configs only — keep USB untouched)", "reflash"),
            ("2. Complete Migration Backup (Flash configs + USB/HDD Ratings, Extra EPG & AI DBs)", "complete"),
            ("3. Import / Restore from existing backup (.tar.gz)", "import"),
        ]

        def _on_pick(ans=None):
            if not ans:
                return
            act = ans[1]
            if act == "reflash":
                self.loadExportMode(preset=PRESET_REFLASH)
            elif act == "complete":
                self.loadExportMode(preset=PRESET_COMPLETE)
            elif act == "import":
                self.loadImportPicker()

        self.session.openWithCallback(
            _on_pick,
            ChoiceBox,
            title="Backup & Restore — Choose Migration Goal (Customize anytime afterwards)",
            list=choices,
        )

    def _move(self, direction):
        ml = self["items_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))
        self._updateDetail()

    def loadExportMode(self, preset=None):
        self.mode = "export"
        if preset in (PRESET_REFLASH, PRESET_COMPLETE):
            self.export_preset = preset
        self.export_modules = discover_exportable_modules()
        avail_keys = [m["key"] for m in self.export_modules]
        self.export_selected = get_preset_defaults(self.export_preset, avail_keys)
        self._refreshUI()

    def toggleExportPreset(self):
        if self._exporting or self.mode != "export":
            return
        nxt = PRESET_COMPLETE if self.export_preset == PRESET_REFLASH else PRESET_REFLASH
        self.loadExportMode(preset=nxt)

    def loadImportPicker(self):
        if self._exporting:
            return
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
        self.import_selected = {m["key"] for m in self.import_modules if m["key"].startswith("xstreamitypvr_")}
        self.mode = "import_modules"
        self._refreshUI()

    def _refreshUI(self, keep_idx=None):
        rows = []
        if self.mode == "export":
            preset_lbl = "PRESET: COMPLETE (+USB DBs)" if self.export_preset == PRESET_COMPLETE else "PRESET: OPENVIX REFLASH (FLASH ONLY)"
            self["mode_badge"].setText(preset_lbl)
            fn = build_default_backup_filename()
            self["path_label"].setText("Target: {}/{}".format(self.export_dir.rstrip("/"), fn))
            self["subtitle"].setText(
                "OK: Mark/Unmark  |  [0]: Switch Preset (Reflash/Complete)  |  YELLOW: USB/HDD Folder  |  GREEN: Export"
            )
            self["key_red"].setText("Back")
            self["key_green"].setText("Export Backup Now")
            self["key_yellow"].setText("Folder (USB / HDD)")
            self["key_blue"].setText("Mode: Import / Restore")

            inst_mark = "[X]" if self.include_installer else "[ ]"
            rows.append((
                "{} Offline Self-Installing Recovery Bundle (.ipk + Auto-Restore .sh for fresh OpenViX)".format(inst_mark),
                "__installer__",
            ))
            for m in self.export_modules:
                mark = "[X]" if m["key"] in self.export_selected else "[ ]"
                rows.append(("{} {}  ({})".format(mark, m["title"], m["summary"]), m["key"]))

        elif self.mode == "import_pick":
            self["mode_badge"].setText("MODE: PICK BACKUP FILE")
            self["path_label"].setText("Searching USB / HDD / Flash for XStreamityPVR_Backup_*.tar.gz")
            self["subtitle"].setText("OK: Inspect backup archive  |  YELLOW: Pick USB/HDD Folder  |  BLUE: Switch to Export")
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
            env = self.import_manifest.get("environment") or {}
            orig_st = str(env.get("cache_storage_mode", "usb")).upper()
            self["subtitle"].setText(
                "Created: {} on {} (DB Origin: {})  |  OK: Toggle  |  GREEN: Restore".format(created, host, orig_st)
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
            if val == "__installer__":
                self["detail_label"].setText(
                    "Creates a standalone XStreamityPVR_AutoRestore_*.sh containing a live offline .ipk of XStreamityPVR + your backup.\n"
                    "Use on a freshly flashed OpenViX receiver (before XStreamityPVR is installed) via SSH: sh XStreamityPVR_AutoRestore_*.sh"
                )
                return
            m = next((x for x in self.export_modules if x["key"] == val), None)
            if m:
                extra = ""
                if val == MOD_XSPVR_DATABASES:
                    extra = " (Unchecked by default in Reflash preset because your USB stick already keeps them.)"
                self["detail_label"].setText("{}\nIncludes: {}{}".format(m["title"], m["desc"], extra))
            else:
                self["detail_label"].setText("")
        elif self.mode == "import_pick":
            if val == "__browse__":
                self["detail_label"].setText("Press OK or YELLOW to choose USB, HDD, or browse any folder for a .tar.gz backup archive.")
            else:
                self["detail_label"].setText("Full path: {}\nPress OK or GREEN to inspect contents before restoring.".format(val))
        else:
            m = next((x for x in self.import_modules if x["key"] == val), None)
            if m:
                extra = ""
                if val == MOD_XSPVR_DATABASES:
                    orig_mode = (self.import_manifest.get("environment") or {}).get("cache_storage_mode", "usb")
                    tdir, _am, notice = resolve_target_cache_dir(orig_mode)
                    extra = "\nTarget DB location: {} {}".format(tdir, ("(" + notice + ")") if notice else "")
                self["detail_label"].setText("{}\nDetail: {}{}".format(m["title"], m["desc"], extra))
            else:
                self["detail_label"].setText("")

    def toggleMode(self):
        if self._exporting:
            return
        if self.mode == "export":
            self.loadImportPicker()
        else:
            self.loadExportMode()

    def handleBack(self):
        if self._exporting:
            return
        if self.mode == "import_modules":
            self.loadImportPicker()
        else:
            self.close()

    def handleOk(self):
        if self._exporting:
            return
        sel = self["items_list"].getCurrent()
        if not sel:
            return
        val = sel[1]
        idx = self["items_list"].getSelectedIndex()

        if self.mode == "export":
            if val == "__installer__":
                self.include_installer = not self.include_installer
            elif val in self.export_selected:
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
        if self._exporting:
            return
        if self.mode == "export":
            locs = get_storage_locations()
            choices = [(lbl, path) for _key, lbl, path in locs]
            choices.append(("Browse custom folder...", "__browse__"))

            def _on_pick(ans=None):
                if not ans:
                    return
                if ans[1] == "__browse__":
                    if LocationBox is None:
                        return
                    init_d = self.export_dir.rstrip("/") + "/"
                    if not os.path.isdir(init_d):
                        init_d = "/media/"
                    self.session.openWithCallback(
                        self._onExportFolderChosen,
                        LocationBox,
                        text="Select backup destination folder (USB or HDD)",
                        currDir=init_d,
                    )
                else:
                    self._onExportFolderChosen(ans[1])

            self.session.openWithCallback(
                _on_pick,
                ChoiceBox,
                title="Select Backup Save Location (USB or HDD)",
                list=choices,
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
        if self._exporting:
            return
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
        inst_note = (
            "\n+ Offline Self-Installing Bundle (.ipk + Auto-Restore .sh) for fresh OpenViX"
            if self.include_installer else ""
        )
        preset_note = (
            "Complete Migration (includes USB/HDD databases)"
            if MOD_XSPVR_DATABASES in self.export_selected
            else "OpenViX Reflash (Flash /etc configs only — keeps your existing USB intact)"
        )
        msg = (
            "WARNING: This backup contains sensitive IPTV credentials and/or your AI API key.\n\n"
            "Profile: {}\n"
            "Destination:\n{}/{}{}\n\n"
            "Modules to export:\n• {}\n\n"
            "Create backup now?"
        ).format(preset_note, self.export_dir.rstrip("/"), fname, inst_note, "\n• ".join(names))

        self.session.openWithCallback(
            lambda yes: self._startAsyncExport(fname) if yes else None,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO,
            default=True,
        )

    def _startAsyncExport(self, fname):
        self._exporting = True
        self._export_result = None
        self._export_error = None
        self["mode_badge"].setText("EXPORTING... PLEASE WAIT")
        self["detail_label"].setText(
            "Creating .tar.gz archive" + (" and packaging offline .ipk + Auto-Restore .sh bundle..." if self.include_installer else "...")
        )

        selected_copy = set(self.export_selected)
        dest_dir = self.export_dir
        inc_inst = self.include_installer
        preset = self.export_preset

        def _worker():
            try:
                res = export_backup_archive(
                    selected_copy,
                    dest_dir=dest_dir,
                    filename=fname,
                    include_installer=inc_inst,
                    preset_name=preset,
                )
                with self._export_lock:
                    self._export_result = res
            except Exception as e:
                with self._export_lock:
                    self._export_error = str(e)

        threading.Thread(target=_worker, daemon=True).start()
        self._export_timer.start(250, False)

    def _pollExportDone(self):
        with self._export_lock:
            res = self._export_result
            err = self._export_error
        if res is None and err is None:
            return
        try:
            self._export_timer.stop()
        except Exception:
            pass
        self._exporting = False
        self._refreshUI()

        if err is not None:
            self.session.open(MessageBox, "Export failed:\n{}".format(err), MessageBox.TYPE_ERROR, timeout=8)
            return

        sh_note = ""
        if res.get("bundle_sh_path"):
            sh_note = (
                "\n\nSelf-Installing Bundle (Fresh OpenViX with NO XStreamityPVR):\n{}\n({})\n"
                "Run via SSH: sh {}"
            ).format(res["bundle_sh_path"], res.get("bundle_sh_fmt", ""), os.path.basename(res["bundle_sh_path"]))

        msg = (
            "Backup Exported Successfully!\n\n"
            "GUI Import Archive (.tar.gz):\n{} ({}){}\n\n"
            "Tip: Keep a copy on USB/PC so you can restore everything after a fresh OpenViX flash."
        ).format(res["filepath"], res["size_fmt"], sh_note)
        self.session.open(MessageBox, msg, MessageBox.TYPE_INFO, timeout=15)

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
        env = self.import_manifest.get("environment") or {}
        orig_storage = env.get("cache_storage_mode", "usb")
        tdir, _amode, fallback_notice = resolve_target_cache_dir(orig_storage)
        storage_note = ""
        if MOD_XSPVR_DATABASES in self.import_selected:
            if fallback_notice:
                storage_note = "\n\n⚠ STORAGE FALLBACK:\n{}".format(fallback_notice)
            else:
                storage_note = "\n\nDatabase Target: {}".format(tdir)

        msg = (
            "OVERWRITE WARNING!\n\n"
            "Restoring from:\n{}\n\n"
            "Selected modules (Bouquets are Smart-Appended without deleting Satellite/TDT):\n• {}{}\n\n"
            "An automatic safety snapshot (pre_restore_*.tar.gz) will be saved first.\n\n"
            "Are you SURE you want to restore now?"
        ).format(os.path.basename(self.import_archive_path), "\n• ".join(names), storage_note)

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
            notices = res.get("notices") or []
            snap_note = "\nSafety snapshot saved:\n{}".format(snap) if snap else ""
            notice_block = ("\n\nLocation & Storage Notices:\n• " + "\n• ".join(notices)) if notices else ""

            if res.get("needs_restart"):
                msg = (
                    "Restore Completed!\n\n"
                    "Restored:\n• {}{}{}\n\n"
                    "Enigma2 GUI restart is recommended so all plugin settings take full effect.\n"
                    "Restart Enigma2 GUI now?"
                ).format("\n• ".join(restored), notice_block, snap_note)
                self.session.openWithCallback(
                    self._onRestartChoice,
                    MessageBox,
                    msg,
                    MessageBox.TYPE_YESNO,
                    default=True,
                )
            else:
                msg = "Restore Completed!\n\nRestored:\n• {}{}{}".format(
                    "\n• ".join(restored), notice_block, snap_note
                )
                self.session.open(MessageBox, msg, MessageBox.TYPE_INFO, timeout=10)
        except Exception as e:
            self.session.open(MessageBox, "Restore failed:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=8)

    def _onRestartChoice(self, answer):
        if answer:
            self.session.open(TryQuitMainloop, 3)