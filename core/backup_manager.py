# -*- coding: utf-8 -*-
from datetime import datetime
import json
import os
import re
import shutil
import socket
import tarfile
import tempfile

from .pvr_config import (
    AI_KEY_FILE,
    AUTOTIMERS_FILE,
    ETC_DIR,
    HDD_CACHE_DIR,
    PVR_SETTINGS_FILE,
    QUEUE_FILE,
    TIMERS_FILE,
    USB_DIR,
    format_bytes,
    load_pvr_settings,
    save_pvr_settings,
)

BACKUP_FORMAT_VERSION = 1

MOD_XSPVR_PLAYLISTS = "xstreamitypvr_playlists"
MOD_XSPVR_CONFIG = "xstreamitypvr_config"
MOD_XSPVR_QUEUE = "xstreamitypvr_queue"
MOD_BMX = "bouquetmakerxtream"
MOD_BOUQUETS = "enigma2_bouquets"
MOD_EPGIMPORT = "epgimport"
MOD_SERVICEAPP = "serviceapp"
MOD_XSTREAMITY_ORIG = "xstreamity_orig"

MODULE_ORDER = [
    MOD_XSPVR_PLAYLISTS,
    MOD_XSPVR_CONFIG,
    MOD_XSPVR_QUEUE,
    MOD_BMX,
    MOD_BOUQUETS,
    MOD_EPGIMPORT,
    MOD_SERVICEAPP,
    MOD_XSTREAMITY_ORIG,
]

MODULE_META = {
    MOD_XSPVR_PLAYLISTS: {
        "title": "XStreamityPVR Playlists & Favourites",
        "desc": "IPTV servers, usernames, passwords, favourites, recents & hidden items",
        "plugin_path": None,
        "default_export": True,
    },
    MOD_XSPVR_CONFIG: {
        "title": "XStreamityPVR Settings, PVR, AI Key & Timers",
        "desc": "pvr_settings.json, ai_key.txt (Groq/Gemini), timers, autotimers & Enigma2 settings",
        "plugin_path": None,
        "default_export": True,
    },
    MOD_XSPVR_QUEUE: {
        "title": "XStreamityPVR Download Queue",
        "desc": "Pending/paused download items (queue.json)",
        "plugin_path": None,
        "default_export": False,
    },
    MOD_BMX: {
        "title": "BouquetMakerXtream Config & Playlists",
        "desc": "/etc/enigma2/bouquetmakerxtream/ + BouquetMakerXtream settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/BouquetMakerXtream",
        "default_export": True,
    },
    MOD_BOUQUETS: {
        "title": "Enigma2 IPTV Bouquets (Smart Append)",
        "desc": "IPTV userbouquet.*.tv files merged safely without overwriting Satellite/TDT bouquets",
        "plugin_path": None,
        "default_export": True,
    },
    MOD_EPGIMPORT: {
        "title": "EPGImport Plugin Config & Custom Sources",
        "desc": "xstreamity/bouquetmakerxtream XMLTV sources + EPGImport settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/EPGImport",
        "default_export": True,
    },
    MOD_SERVICEAPP: {
        "title": "ServiceApp Player Settings (exteplayer3)",
        "desc": "config.plugins.serviceapp.* from Enigma2 settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/SystemPlugins/ServiceApp",
        "default_export": True,
    },
    MOD_XSTREAMITY_ORIG: {
        "title": "Original X-Streamity Playlists & Settings",
        "desc": "/etc/enigma2/xstreamity/ + config.plugins.XStreamity.*",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/XStreamity",
        "default_export": False,
    },
}

_ENIGMA_SETTINGS_FILE = "/etc/enigma2/settings"
_ENIGMA_DIR = "/etc/enigma2"
_BOUQUETS_TV_FILE = "/etc/enigma2/bouquets.tv"


def get_default_backup_dir():
    if os.path.isdir("/media/usb"):
        d = os.path.join(USB_DIR, "backups")
    elif os.path.isdir("/media/hdd"):
        d = os.path.join(HDD_CACHE_DIR, "backups")
    else:
        d = os.path.join(ETC_DIR, "backups")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def build_default_backup_filename(prefix="XStreamityPVR_Backup"):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return "{}_{}.tar.gz".format(prefix, stamp)


def _read_enigma_settings_by_prefixes(prefixes):
    out = {}
    if not os.path.isfile(_ENIGMA_SETTINGS_FILE):
        return out
    try:
        with open(_ENIGMA_SETTINGS_FILE, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if any(k.startswith(p) for p in prefixes):
                    out[k] = v
    except Exception as e:
        print("[XStreamityPVR][Backup] Read /etc/enigma2/settings error:", e)
    return out


def _flush_enigma_config():
    try:
        from Components.config import configfile
        configfile.save()
    except Exception:
        pass


def _apply_enigma_settings_dict(kv_map):
    if not kv_map:
        return
    try:
        from Components.config import config, configfile
        if hasattr(config, "stored_values") and isinstance(config.stored_values, dict):
            for k, v in kv_map.items():
                config.stored_values[k] = v

        for full_key, raw_val in kv_map.items():
            parts = full_key.split(".")
            obj = config
            found = True
            for p in parts[1:]:
                if hasattr(obj, "content") and hasattr(obj.content, "items") and p in obj.content.items:
                    obj = obj.content.items[p]
                elif hasattr(obj, p):
                    obj = getattr(obj, p)
                else:
                    found = False
                    break
            if found and hasattr(obj, "saved_value") and hasattr(obj, "load"):
                try:
                    obj.saved_value = str(raw_val)
                    obj.load()
                    obj.save()
                except Exception as e:
                    print("[XStreamityPVR][Backup] ConfigElement apply note {}: {}".format(full_key, e))

        configfile.save()
    except Exception as e:
        print("[XStreamityPVR][Backup] _apply_enigma_settings_dict error:", e)


def _find_iptv_userbouquets():
    """Return list of (filename, full_path, line_ref) for IPTV / BMX / XStreamity TV bouquets."""
    found = []
    seen = set()

    # Check ordered entries in bouquets.tv first
    if os.path.isfile(_BOUQUETS_TV_FILE):
        try:
            with open(_BOUQUETS_TV_FILE, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    m = re.search(r'FROM BOUQUET\s+"([^"]+)"', line)
                    if not m:
                        continue
                    fname = m.group(1).strip()
                    fpath = os.path.join(_ENIGMA_DIR, fname)
                    if os.path.isfile(fpath) and fname not in seen:
                        if _is_iptv_bouquet_file(fname, fpath):
                            seen.add(fname)
                            found.append((fname, fpath, line.strip()))
        except Exception:
            pass

    # Also catch any orphaned IPTV userbouquet.*.tv in /etc/enigma2/
    if os.path.isdir(_ENIGMA_DIR):
        for fname in sorted(os.listdir(_ENIGMA_DIR)):
            if not (fname.startswith("userbouquet.") and fname.endswith(".tv")):
                continue
            if fname in seen:
                continue
            fpath = os.path.join(_ENIGMA_DIR, fname)
            if os.path.isfile(fpath) and _is_iptv_bouquet_file(fname, fpath):
                seen.add(fname)
                ref_line = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "{}" ORDER BY bouquet'.format(fname)
                found.append((fname, fpath, ref_line))

    return found


def _is_iptv_bouquet_file(fname, fpath):
    low_n = fname.lower()
    if any(k in low_n for k in ("bouquetmaker", "xstreamity", "iptv", "jedimaker")):
        return True
    try:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(8192).lower()
        if any(p in head for p in ("http%3a", "https%3a", "http://", "https://", "127.0.0.1%3a8888", "127.0.0.1:8888")):
            return True
    except Exception:
        pass
    return False


def _find_epgimport_custom_files():
    out = []
    epg_dir = "/etc/epgimport"
    if os.path.isdir(epg_dir):
        for fn in sorted(os.listdir(epg_dir)):
            low = fn.lower()
            if low.startswith(("xstreamity", "bouquetmakerxtream", "custom")):
                fp = os.path.join(epg_dir, fn)
                if os.path.isfile(fp):
                    out.append((fn, fp))
    return out


def discover_exportable_modules():
    """Scan local receiver and return available backup modules with counts and sizes."""
    _flush_enigma_config()
    available = []

    # 1. XStreamityPVR Playlists
    pl_files = []
    if os.path.isdir(ETC_DIR):
        for fn in sorted(os.listdir(ETC_DIR)):
            if fn.endswith(".txt") and fn != "ai_key.txt":
                pl_files.append(os.path.join(ETC_DIR, fn))
            elif fn == "x-playlists.json" or fn.endswith("-data.json"):
                pl_files.append(os.path.join(ETC_DIR, fn))
    pl_sz = sum(os.path.getsize(p) for p in pl_files if os.path.isfile(p))
    if pl_files:
        available.append({
            "key": MOD_XSPVR_PLAYLISTS,
            "title": MODULE_META[MOD_XSPVR_PLAYLISTS]["title"],
            "desc": MODULE_META[MOD_XSPVR_PLAYLISTS]["desc"],
            "summary": "{} file(s), {}".format(len(pl_files), format_bytes(pl_sz)),
            "default": True,
        })

    # 2. XStreamityPVR Config + AI Key + Timers
    cfg_files = [p for p in (PVR_SETTINGS_FILE, AI_KEY_FILE, TIMERS_FILE, AUTOTIMERS_FILE) if os.path.isfile(p)]
    enigma_xspvr = _read_enigma_settings_by_prefixes(("config.plugins.XStreamityPVR.",))
    cfg_sz = sum(os.path.getsize(p) for p in cfg_files) + sum(len(k) + len(v) + 2 for k, v in enigma_xspvr.items())
    available.append({
        "key": MOD_XSPVR_CONFIG,
        "title": MODULE_META[MOD_XSPVR_CONFIG]["title"],
        "desc": MODULE_META[MOD_XSPVR_CONFIG]["desc"],
        "summary": "{} file(s) + {} settings, {}".format(len(cfg_files), len(enigma_xspvr), format_bytes(cfg_sz)),
        "default": True,
    })

    # 3. Download Queue
    if os.path.isfile(QUEUE_FILE) and os.path.getsize(QUEUE_FILE) > 2:
        available.append({
            "key": MOD_XSPVR_QUEUE,
            "title": MODULE_META[MOD_XSPVR_QUEUE]["title"],
            "desc": MODULE_META[MOD_XSPVR_QUEUE]["desc"],
            "summary": format_bytes(os.path.getsize(QUEUE_FILE)),
            "default": False,
        })

    # 4. BouquetMakerXtream
    bmx_dir = "/etc/enigma2/bouquetmakerxtream"
    bmx_files = [os.path.join(bmx_dir, f) for f in os.listdir(bmx_dir) if os.path.isfile(os.path.join(bmx_dir, f))] if os.path.isdir(bmx_dir) else []
    bmx_cfg = _read_enigma_settings_by_prefixes(("config.plugins.BouquetMakerXtream.",))
    if bmx_files or bmx_cfg:
        bmx_sz = sum(os.path.getsize(p) for p in bmx_files) + sum(len(k) + len(v) + 2 for k, v in bmx_cfg.items())
        available.append({
            "key": MOD_BMX,
            "title": MODULE_META[MOD_BMX]["title"],
            "desc": MODULE_META[MOD_BMX]["desc"],
            "summary": "{} file(s) + {} settings, {}".format(len(bmx_files), len(bmx_cfg), format_bytes(bmx_sz)),
            "default": True,
        })

    # 5. Enigma2 IPTV Bouquets
    bqs = _find_iptv_userbouquets()
    if bqs:
        bq_sz = sum(os.path.getsize(fp) for _, fp, _ in bqs if os.path.isfile(fp))
        available.append({
            "key": MOD_BOUQUETS,
            "title": MODULE_META[MOD_BOUQUETS]["title"],
            "desc": MODULE_META[MOD_BOUQUETS]["desc"],
            "summary": "{} IPTV bouquet(s), {}".format(len(bqs), format_bytes(bq_sz)),
            "default": True,
        })

    # 6. EPGImport
    epgi_files = _find_epgimport_custom_files()
    if os.path.isfile("/etc/enigma2/epgimport.conf"):
        epgi_files.append(("epgimport.conf", "/etc/enigma2/epgimport.conf"))
    epgi_cfg = _read_enigma_settings_by_prefixes(("config.plugins.epgimport.", "config.plugins.extra_epgimport."))
    if epgi_files or epgi_cfg:
        epgi_sz = sum(os.path.getsize(fp) for _, fp in epgi_files if os.path.isfile(fp))
        available.append({
            "key": MOD_EPGIMPORT,
            "title": MODULE_META[MOD_EPGIMPORT]["title"],
            "desc": MODULE_META[MOD_EPGIMPORT]["desc"],
            "summary": "{} file(s) + {} settings, {}".format(len(epgi_files), len(epgi_cfg), format_bytes(epgi_sz)),
            "default": True,
        })

    # 7. ServiceApp
    sa_cfg = _read_enigma_settings_by_prefixes(("config.plugins.serviceapp.",))
    if sa_cfg:
        available.append({
            "key": MOD_SERVICEAPP,
            "title": MODULE_META[MOD_SERVICEAPP]["title"],
            "desc": MODULE_META[MOD_SERVICEAPP]["desc"],
            "summary": "{} setting(s)".format(len(sa_cfg)),
            "default": True,
        })

    # 8. Original X-Streamity
    xst_dir = "/etc/enigma2/xstreamity"
    xst_files = [
        os.path.join(xst_dir, f) for f in ("playlists.txt", "x-playlists.json", "downloads2.json")
        if os.path.isfile(os.path.join(xst_dir, f))
    ] if os.path.isdir(xst_dir) else []
    xst_cfg = _read_enigma_settings_by_prefixes(("config.plugins.XStreamity.",))
    if xst_files or xst_cfg:
        xst_sz = sum(os.path.getsize(p) for p in xst_files)
        available.append({
            "key": MOD_XSTREAMITY_ORIG,
            "title": MODULE_META[MOD_XSTREAMITY_ORIG]["title"],
            "desc": MODULE_META[MOD_XSTREAMITY_ORIG]["desc"],
            "summary": "{} file(s) + {} settings, {}".format(len(xst_files), len(xst_cfg), format_bytes(xst_sz)),
            "default": False,
        })

    return available


def export_backup_archive(selected_keys, dest_dir=None, filename=None):
    """Create a self-contained dated .tar.gz backup archive containing all chosen modules."""
    _flush_enigma_config()
    dest_dir = (dest_dir or get_default_backup_dir()).rstrip("/") or get_default_backup_dir()
    os.makedirs(dest_dir, exist_ok=True)
    fname = filename or build_default_backup_filename()
    if not fname.endswith(".tar.gz"):
        fname += ".tar.gz"
    out_path = os.path.join(dest_dir, fname)
    tmp_archive = out_path + ".tmp"

    selected = set(selected_keys or [])
    staging = tempfile.mkdtemp(prefix="xspvr_bkp_")
    manifest_mods = {}

    try:
        if MOD_XSPVR_PLAYLISTS in selected and os.path.isdir(ETC_DIR):
            mod_dir = os.path.join(staging, "xstreamitypvr_playlists")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = 0
            for fn in sorted(os.listdir(ETC_DIR)):
                if (fn.endswith(".txt") and fn != "ai_key.txt") or fn == "x-playlists.json" or fn.endswith("-data.json"):
                    src = os.path.join(ETC_DIR, fn)
                    if os.path.isfile(src):
                        shutil.copy2(src, os.path.join(mod_dir, fn))
                        cnt += 1
            if cnt:
                manifest_mods[MOD_XSPVR_PLAYLISTS] = {"file_count": cnt}

        if MOD_XSPVR_CONFIG in selected:
            mod_dir = os.path.join(staging, "xstreamitypvr_config")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = 0
            for src in (PVR_SETTINGS_FILE, AI_KEY_FILE, TIMERS_FILE, AUTOTIMERS_FILE):
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(mod_dir, os.path.basename(src)))
                    cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.XStreamityPVR.",))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            manifest_mods[MOD_XSPVR_CONFIG] = {"file_count": cnt, "settings_count": len(kv)}

        if MOD_XSPVR_QUEUE in selected and os.path.isfile(QUEUE_FILE):
            mod_dir = os.path.join(staging, "xstreamitypvr_queue")
            os.makedirs(mod_dir, exist_ok=True)
            shutil.copy2(QUEUE_FILE, os.path.join(mod_dir, "queue.json"))
            manifest_mods[MOD_XSPVR_QUEUE] = {"file_count": 1}

        if MOD_BMX in selected:
            mod_dir = os.path.join(staging, "bouquetmakerxtream")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = 0
            bmx_dir = "/etc/enigma2/bouquetmakerxtream"
            if os.path.isdir(bmx_dir):
                for fn in sorted(os.listdir(bmx_dir)):
                    src = os.path.join(bmx_dir, fn)
                    if os.path.isfile(src):
                        shutil.copy2(src, os.path.join(mod_dir, fn))
                        cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.BouquetMakerXtream.",))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            if cnt or kv:
                manifest_mods[MOD_BMX] = {"file_count": cnt, "settings_count": len(kv)}

        if MOD_BOUQUETS in selected:
            bqs = _find_iptv_userbouquets()
            if bqs:
                mod_dir = os.path.join(staging, "enigma2_bouquets")
                os.makedirs(mod_dir, exist_ok=True)
                refs = []
                for fn, fp, ref_line in bqs:
                    shutil.copy2(fp, os.path.join(mod_dir, fn))
                    refs.append({"filename": fn, "ref_line": ref_line})
                with open(os.path.join(mod_dir, "bouquet_refs.json"), "w", encoding="utf-8") as f:
                    json.dump(refs, f, ensure_ascii=False, indent=2)
                manifest_mods[MOD_BOUQUETS] = {"bouquet_count": len(refs)}

        if MOD_EPGIMPORT in selected:
            mod_dir = os.path.join(staging, "epgimport")
            os.makedirs(mod_dir, exist_ok=True)
            epg_files_dir = os.path.join(mod_dir, "etc_epgimport")
            os.makedirs(epg_files_dir, exist_ok=True)
            cnt = 0
            for fn, fp in _find_epgimport_custom_files():
                shutil.copy2(fp, os.path.join(epg_files_dir, fn))
                cnt += 1
            if os.path.isfile("/etc/enigma2/epgimport.conf"):
                shutil.copy2("/etc/enigma2/epgimport.conf", os.path.join(mod_dir, "epgimport.conf"))
                cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.epgimport.", "config.plugins.extra_epgimport."))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            if cnt or kv:
                manifest_mods[MOD_EPGIMPORT] = {"file_count": cnt, "settings_count": len(kv)}

        if MOD_SERVICEAPP in selected:
            kv = _read_enigma_settings_by_prefixes(("config.plugins.serviceapp.",))
            if kv:
                mod_dir = os.path.join(staging, "serviceapp")
                os.makedirs(mod_dir, exist_ok=True)
                with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                    json.dump(kv, f, ensure_ascii=False, indent=2)
                manifest_mods[MOD_SERVICEAPP] = {"settings_count": len(kv)}

        if MOD_XSTREAMITY_ORIG in selected:
            mod_dir = os.path.join(staging, "xstreamity_orig")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = 0
            xst_dir = "/etc/enigma2/xstreamity"
            if os.path.isdir(xst_dir):
                for fn in ("playlists.txt", "x-playlists.json", "downloads2.json"):
                    src = os.path.join(xst_dir, fn)
                    if os.path.isfile(src):
                        shutil.copy2(src, os.path.join(mod_dir, fn))
                        cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.XStreamity.",))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            if cnt or kv:
                manifest_mods[MOD_XSTREAMITY_ORIG] = {"file_count": cnt, "settings_count": len(kv)}

        manifest = {
            "format_version": BACKUP_FORMAT_VERSION,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "hostname": socket.gethostname(),
            "modules": manifest_mods,
        }
        with open(os.path.join(staging, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        with tarfile.open(tmp_archive, "w:gz") as tf:
            for item in sorted(os.listdir(staging)):
                tf.add(os.path.join(staging, item), arcname=item)
        os.replace(tmp_archive, out_path)
        return {
            "filepath": out_path,
            "size_bytes": os.path.getsize(out_path),
            "size_fmt": format_bytes(os.path.getsize(out_path)),
            "manifest": manifest,
        }
    finally:
        if os.path.isfile(tmp_archive):
            try:
                os.remove(tmp_archive)
            except Exception:
                pass
        shutil.rmtree(staging, ignore_errors=True)


def list_backup_archives():
    search_dirs = [
        get_default_backup_dir(),
        os.path.join(USB_DIR, "backups"),
        os.path.join(HDD_CACHE_DIR, "backups"),
        os.path.join(ETC_DIR, "backups"),
        "/media/usb",
        "/media/hdd",
        "/tmp",
    ]
    found = []
    seen = set()
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for fn in sorted(os.listdir(d), reverse=True):
                if not fn.endswith(".tar.gz"):
                    continue
                if "Backup" not in fn and "pre_restore" not in fn and "xstreamity" not in fn.lower():
                    continue
                fp = os.path.join(d, fn)
                if fp in seen or not os.path.isfile(fp):
                    continue
                seen.add(fp)
                found.append({
                    "filename": fn,
                    "filepath": fp,
                    "mtime": os.path.getmtime(fp),
                    "size_fmt": format_bytes(os.path.getsize(fp)),
                })
        except Exception:
            continue
    found.sort(key=lambda x: x["mtime"], reverse=True)
    return found


def inspect_backup_archive(archive_path):
    """Safely read manifest.json from a backup .tar.gz without extracting everything."""
    with tarfile.open(archive_path, "r:gz") as tf:
        member = tf.getmember("manifest.json")
        f = tf.extractfile(member)
        manifest = json.loads(f.read().decode("utf-8"))
        return manifest


def check_missing_plugins_for_restore(selected_keys):
    missing = []
    for k in selected_keys:
        meta = MODULE_META.get(k) or {}
        pp = meta.get("plugin_path")
        if pp and not os.path.isdir(pp):
            missing.append(meta.get("title", k))
    return missing


def _safe_extract_tar(archive_path, target_dir):
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.islnk() or member.issym():
                continue
            rel = os.path.normpath(member.name)
            if rel.startswith("..") or os.path.isabs(rel):
                raise ValueError("Unsafe archive path: {}".format(member.name))
            tf.extract(member, target_dir)


def _smart_append_bouquets(bouquet_dir):
    refs_file = os.path.join(bouquet_dir, "bouquet_refs.json")
    if not os.path.isfile(refs_file):
        return 0
    with open(refs_file, "r", encoding="utf-8") as f:
        refs = json.load(f) or []

    copied = 0
    for item in refs:
        fn = os.path.basename(item.get("filename", ""))
        src = os.path.join(bouquet_dir, fn)
        if fn and os.path.isfile(src):
            shutil.copy2(src, os.path.join(_ENIGMA_DIR, fn))
            copied += 1

    existing_lines = []
    if os.path.isfile(_BOUQUETS_TV_FILE):
        with open(_BOUQUETS_TV_FILE, "r", encoding="utf-8", errors="ignore") as f:
            existing_lines = f.read().splitlines()
    else:
        existing_lines = ["#NAME User - bouquets (TV)"]

    existing_blob = "\n".join(existing_lines)
    added_refs = 0
    for item in refs:
        fn = os.path.basename(item.get("filename", ""))
        ref_line = str(item.get("ref_line", "")).strip()
        if not fn or not ref_line:
            continue
        if '"{}"'.format(fn) not in existing_blob:
            existing_lines.append(ref_line)
            added_refs += 1

    if added_refs > 0 or not os.path.isfile(_BOUQUETS_TV_FILE):
        with open(_BOUQUETS_TV_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(existing_lines) + "\n")

    try:
        from enigma import eDVBDB
        eDVBDB.getInstance().reloadBouquets()
    except Exception as e:
        print("[XStreamityPVR][Backup] reloadBouquets note:", e)

    return copied


def restore_backup_archive(archive_path, selected_keys):
    """
    Create an automatic pre-restore safety snapshot, then selectively restore chosen modules.
    Returns summary dict with flags indicating whether GUI restart is recommended.
    """
    selected = set(selected_keys or [])
    if not selected:
        return {"restored": [], "needs_restart": False, "snapshot": ""}

    # 1. Create pre-restore safety snapshot of currently present modules
    snap_info = None
    try:
        cur_avail = [m["key"] for m in discover_exportable_modules()]
        if cur_avail:
            snap_name = build_default_backup_filename(prefix="pre_restore")
            snap_info = export_backup_archive(cur_avail, dest_dir=get_default_backup_dir(), filename=snap_name)
    except Exception as e:
        print("[XStreamityPVR][Backup] Pre-restore snapshot warning:", e)

    staging = tempfile.mkdtemp(prefix="xspvr_rst_")
    restored = []
    needs_restart = False

    try:
        _safe_extract_tar(archive_path, staging)

        if MOD_XSPVR_PLAYLISTS in selected:
            src_dir = os.path.join(staging, "xstreamitypvr_playlists")
            if os.path.isdir(src_dir):
                os.makedirs(ETC_DIR, exist_ok=True)
                for fn in os.listdir(src_dir):
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(ETC_DIR, fn))
                try:
                    from ..plugin import refresh_playlist_paths
                    refresh_playlist_paths()
                except Exception:
                    pass
                restored.append(MODULE_META[MOD_XSPVR_PLAYLISTS]["title"])

        if MOD_XSPVR_CONFIG in selected:
            src_dir = os.path.join(staging, "xstreamitypvr_config")
            if os.path.isdir(src_dir):
                os.makedirs(ETC_DIR, exist_ok=True)
                for fn in ("pvr_settings.json", "ai_key.txt", "timers.json", "autotimers.json"):
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(ETC_DIR, fn))
                # Invalidate cached settings & reload timers in RAM
                save_pvr_settings(load_pvr_settings())
                try:
                    from .timer_manager import TimerManager
                    TimerManager.get_instance()._load()
                except Exception:
                    pass
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        _apply_enigma_settings_dict(json.load(f))
                    needs_restart = True
                restored.append(MODULE_META[MOD_XSPVR_CONFIG]["title"])

        if MOD_XSPVR_QUEUE in selected:
            sp = os.path.join(staging, "xstreamitypvr_queue", "queue.json")
            if os.path.isfile(sp):
                os.makedirs(ETC_DIR, exist_ok=True)
                shutil.copy2(sp, QUEUE_FILE)
                try:
                    from .download_queue import DownloadQueueManager
                    DownloadQueueManager.get_instance()._load()
                except Exception:
                    pass
                restored.append(MODULE_META[MOD_XSPVR_QUEUE]["title"])

        if MOD_BMX in selected:
            src_dir = os.path.join(staging, "bouquetmakerxtream")
            if os.path.isdir(src_dir):
                bmx_dest = "/etc/enigma2/bouquetmakerxtream"
                os.makedirs(bmx_dest, exist_ok=True)
                for fn in os.listdir(src_dir):
                    if fn == "enigma_cfg.json":
                        continue
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(bmx_dest, fn))
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        _apply_enigma_settings_dict(json.load(f))
                needs_restart = True
                restored.append(MODULE_META[MOD_BMX]["title"])

        if MOD_BOUQUETS in selected:
            src_dir = os.path.join(staging, "enigma2_bouquets")
            if os.path.isdir(src_dir):
                _smart_append_bouquets(src_dir)
                restored.append(MODULE_META[MOD_BOUQUETS]["title"])

        if MOD_EPGIMPORT in selected:
            src_dir = os.path.join(staging, "epgimport")
            if os.path.isdir(src_dir):
                epg_src = os.path.join(src_dir, "etc_epgimport")
                if os.path.isdir(epg_src):
                    os.makedirs("/etc/epgimport", exist_ok=True)
                    for fn in os.listdir(epg_src):
                        sp = os.path.join(epg_src, fn)
                        if os.path.isfile(sp):
                            shutil.copy2(sp, os.path.join("/etc/epgimport", fn))
                conf_src = os.path.join(src_dir, "epgimport.conf")
                if os.path.isfile(conf_src):
                    shutil.copy2(conf_src, "/etc/enigma2/epgimport.conf")
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        _apply_enigma_settings_dict(json.load(f))
                needs_restart = True
                restored.append(MODULE_META[MOD_EPGIMPORT]["title"])

        if MOD_SERVICEAPP in selected:
            cfg_json = os.path.join(staging, "serviceapp", "enigma_cfg.json")
            if os.path.isfile(cfg_json):
                with open(cfg_json, "r", encoding="utf-8") as f:
                    _apply_enigma_settings_dict(json.load(f))
                needs_restart = True
                restored.append(MODULE_META[MOD_SERVICEAPP]["title"])

        if MOD_XSTREAMITY_ORIG in selected:
            src_dir = os.path.join(staging, "xstreamity_orig")
            if os.path.isdir(src_dir):
                xst_dest = "/etc/enigma2/xstreamity"
                os.makedirs(xst_dest, exist_ok=True)
                for fn in os.listdir(src_dir):
                    if fn == "enigma_cfg.json":
                        continue
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(xst_dest, fn))
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        _apply_enigma_settings_dict(json.load(f))
                needs_restart = True
                restored.append(MODULE_META[MOD_XSTREAMITY_ORIG]["title"])

        return {
            "restored": restored,
            "needs_restart": needs_restart,
            "snapshot": snap_info["filepath"] if snap_info else "",
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)