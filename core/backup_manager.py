# -*- coding: utf-8 -*-
import base64
from datetime import datetime
import io
import json
import os
import re
import shutil
import socket
import tarfile
import tempfile
import time

from . import pvr_config
from .pvr_config import (
    AI_KEY_FILE,
    MDBLIST_KEY_FILE,
    OMDB_KEY_FILE,
    AUTOTIMERS_FILE,
    CACHE_STORAGE_FLASH,
    CACHE_STORAGE_HDD,
    CACHE_STORAGE_USB,
    ETC_DIR,
    HDD_CACHE_DIR,
    PVR_SETTINGS_FILE,
    QUEUE_FILE,
    TIMERS_FILE,
    USB_DIR,
    format_bytes,
    get_cache_root_dir,
    load_pvr_settings,
)

BACKUP_FORMAT_VERSION = 2

PRESET_REFLASH = "reflash"
PRESET_COMPLETE = "complete"

MOD_XSPVR_PLAYLISTS = "xstreamitypvr_playlists"
MOD_XSPVR_CONFIG = "xstreamitypvr_config"
MOD_XSPVR_DATABASES = "xstreamitypvr_databases"
MOD_XSPVR_QUEUE = "xstreamitypvr_queue"
MOD_BMX = "bouquetmakerxtream"
MOD_BOUQUETS = "enigma2_bouquets"
MOD_IPTVLINESHARE = "iptvlineshare"
MOD_JEDIEPGXTREAM = "jediepgxtream"
MOD_EPGIMPORT = "epgimport"
MOD_SERVICEAPP = "serviceapp"
MOD_XSTREAMITY_ORIG = "xstreamity_orig"

MODULE_ORDER = [
    MOD_XSPVR_PLAYLISTS,
    MOD_XSPVR_CONFIG,
    MOD_XSPVR_DATABASES,
    MOD_XSPVR_QUEUE,
    MOD_BMX,
    MOD_BOUQUETS,
    MOD_IPTVLINESHARE,
    MOD_JEDIEPGXTREAM,
    MOD_EPGIMPORT,
    MOD_SERVICEAPP,
    MOD_XSTREAMITY_ORIG,
]

MODULE_META = {
    MOD_XSPVR_PLAYLISTS: {
        "title": "XStreamityPVR Playlists, Line & Favourites",
        "desc": "IPTV servers, usernames, passwords, favourites, recents & hidden items (Flash /etc)",
        "plugin_path": None,
        "scope": "flash",
    },
    MOD_XSPVR_CONFIG: {
        "title": "XStreamityPVR Settings, AI Key, Timers & Resume",
        "desc": "pvr_settings.json, ai_key.txt (Groq/Gemini), timers, autotimers, resumepoints & Enigma2 settings",
        "plugin_path": None,
        "scope": "flash",
    },
    MOD_XSPVR_DATABASES: {
        "title": "XStreamityPVR Ratings, Extra EPG & AI Databases (USB/HDD)",
        "desc": "ratings_cache.json, live_info_cache.json, smart_finder_ai_cache.json & live_map_*.json",
        "plugin_path": None,
        "scope": "storage",
    },
    MOD_XSPVR_QUEUE: {
        "title": "XStreamityPVR Download Queue",
        "desc": "Pending/paused download items (queue.json)",
        "plugin_path": None,
        "scope": "flash",
    },
    MOD_BMX: {
        "title": "BouquetMakerXtream Config & Playlists",
        "desc": "/etc/enigma2/bouquetmakerxtream/ + BouquetMakerXtream settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/BouquetMakerXtream",
        "scope": "flash",
    },
    MOD_BOUQUETS: {
        "title": "Enigma2 IPTV Bouquets (Smart Append)",
        "desc": "IPTV userbouquet.*.tv files merged safely without overwriting Satellite/TDT bouquets",
        "plugin_path": None,
        "scope": "flash",
    },
    MOD_IPTVLINESHARE: {
        "title": "IPTVLineShare Proxy Config & Sync Map",
        "desc": "/etc/enigma2/iptvlineshare/, iptv_sync_map.json & IPTVLineShare settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/IPTVLineShare",
        "scope": "flash",
    },
    MOD_JEDIEPGXTREAM: {
        "title": "JediEPGXtream Mappings & Sources",
        "desc": "/etc/enigma2/jediepgxtream/, jex.* EPGImport sources & JediEPGXtream settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/JediEPGXtream",
        "scope": "flash",
    },
    MOD_EPGIMPORT: {
        "title": "EPGImport Config, Custom & Rytec Directo Sources",
        "desc": "All custom/xstreamity/bmx/rytec_directo/koala sources + epgimport.conf & settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/EPGImport",
        "scope": "flash",
    },
    MOD_SERVICEAPP: {
        "title": "ServiceApp Player Settings (exteplayer3)",
        "desc": "config.plugins.serviceapp.* from Enigma2 settings",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/SystemPlugins/ServiceApp",
        "scope": "flash",
    },
    MOD_XSTREAMITY_ORIG: {
        "title": "Original X-Streamity Playlists & Settings",
        "desc": "/etc/enigma2/xstreamity/ + config.plugins.XStreamity.*",
        "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/XStreamity",
        "scope": "flash",
    },
}

_ENIGMA_SETTINGS_FILE = "/etc/enigma2/settings"
_ENIGMA_DIR = "/etc/enigma2"
_BOUQUETS_TV_FILE = "/etc/enigma2/bouquets.tv"
_RESUMEPOINTS_FILE = os.path.join(ETC_DIR, "resumepoints.pkl")
_IPTV_SYNC_MAP_FILE = os.path.join(_ENIGMA_DIR, "iptv_sync_map.json")
_EPGIMPORT_STOCK_FILES = {
    "readme.txt",
    "rytec.sources.xml",
    "polandazman.sources.xml",
    "russian.sources.xml",
    "turkish.sources.xml",
}

_PKG_NAME = "enigma2-plugin-extensions-xstreamitypvr"
_DEST_PLUGIN_REL = "usr/lib/enigma2/python/Plugins/Extensions/XStreamityPVR"
_IPK_EXCLUDE_ROOT_FILES = {
    "build_ipk.py",
    "deploy.ps1",
    "README.md",
    "LICENSE",
    ".gitignore",
    "dependencies.sh",
    "AiContextBuilderConfig.json",
    "ProjectContext.txt",
}
_IPK_EXCLUDE_DIRS = {".git", ".vs", "__pycache__", "tmp"}
_IPK_EXCLUDE_SUFFIXES = (".ipk", ".pyc", ".pyo", ".tmp", ".tar.gz", ".sln", ".suo", ".user")
_IPK_TEXT_EXTS = {".py", ".xml", ".txt", ".po", ".json", ".sh", ".cfg", ".in"}


def get_storage_locations():
    """Return available backup root directories on USB, HDD, and Flash."""
    locs = []
    if os.path.isdir("/media/usb"):
        d = os.path.join(USB_DIR, "backups")
        locs.append(("usb", "USB ({})".format(d), d))
    if os.path.isdir("/media/hdd"):
        d = os.path.join(HDD_CACHE_DIR, "backups")
        locs.append(("hdd", "HDD ({})".format(d), d))
    d_fl = os.path.join(ETC_DIR, "backups")
    locs.append(("flash", "Flash ({})".format(d_fl), d_fl))
    return locs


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


def get_preset_defaults(preset_name, available_keys):
    """
    Return the recommended module set for the chosen export preset:
      - PRESET_REFLASH  : Flash/Linux OpenViX files only (leaves existing USB stick intact)
      - PRESET_COMPLETE : Flash configs + USB/HDD databases (for new box or new USB/HDD)
    """
    avail = set(available_keys or [])
    if preset_name == PRESET_COMPLETE:
        return {
            k for k in avail
            if k not in (MOD_XSTREAMITY_ORIG,)
        }
    return {
        k for k in avail
        if k not in (MOD_XSPVR_DATABASES, MOD_XSPVR_QUEUE, MOD_XSTREAMITY_ORIG)
    }


def resolve_target_cache_dir(preferred_mode=CACHE_STORAGE_USB):
    """
    Smart placement for restored databases/caches:
      - Prefer the original storage mode (USB -> /media/usb/xstreamitypvr).
      - If USB is unavailable on the target box, fall back cleanly to HDD
        (/media/hdd/xstreamitypvr) or Flash, returning a user-facing notice.
    Returns (target_dir, actual_mode, fallback_notice_or_empty).
    """
    pref = str(preferred_mode or CACHE_STORAGE_USB).lower()
    if pref not in (CACHE_STORAGE_USB, CACHE_STORAGE_HDD, CACHE_STORAGE_FLASH):
        pref = CACHE_STORAGE_USB

    usb_ok = os.path.isdir("/media/usb")
    hdd_ok = os.path.isdir("/media/hdd")

    if pref == CACHE_STORAGE_USB:
        if usb_ok:
            os.makedirs(USB_DIR, exist_ok=True)
            return USB_DIR, CACHE_STORAGE_USB, ""
        if hdd_ok:
            os.makedirs(HDD_CACHE_DIR, exist_ok=True)
            return (
                HDD_CACHE_DIR,
                CACHE_STORAGE_HDD,
                "USB (/media/usb) not found on this receiver -> databases & cache storage switched to HDD ({}).".format(
                    HDD_CACHE_DIR
                ),
            )
        os.makedirs(ETC_DIR, exist_ok=True)
        return (
            ETC_DIR,
            CACHE_STORAGE_FLASH,
            "Neither USB nor HDD found -> databases & cache storage switched to Flash ({}).".format(ETC_DIR),
        )

    if pref == CACHE_STORAGE_HDD:
        if hdd_ok:
            os.makedirs(HDD_CACHE_DIR, exist_ok=True)
            return HDD_CACHE_DIR, CACHE_STORAGE_HDD, ""
        if usb_ok:
            os.makedirs(USB_DIR, exist_ok=True)
            return (
                USB_DIR,
                CACHE_STORAGE_USB,
                "HDD (/media/hdd) not found -> databases & cache storage switched to USB ({}).".format(USB_DIR),
            )
        os.makedirs(ETC_DIR, exist_ok=True)
        return (
            ETC_DIR,
            CACHE_STORAGE_FLASH,
            "Neither HDD nor USB found -> databases & cache storage switched to Flash ({}).".format(ETC_DIR),
        )

    os.makedirs(ETC_DIR, exist_ok=True)
    return ETC_DIR, CACHE_STORAGE_FLASH, ""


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


def _get_active_playlist_location():
    try:
        from ..plugin import cfg
        loc = str(cfg.location.value or ETC_DIR).rstrip("/") or ETC_DIR
        pname = os.path.basename(str(cfg.playlist_name.value or "playlists.txt"))
        return loc, pname
    except Exception:
        return ETC_DIR, "playlists.txt"


def _collect_playlist_files():
    etc_files = []
    custom_txt_files = []
    seen = set()

    if os.path.isdir(ETC_DIR):
        for fn in sorted(os.listdir(ETC_DIR)):
            fp = os.path.join(ETC_DIR, fn)
            if not os.path.isfile(fp):
                continue
            if (fn.endswith(".txt") and fn not in ("ai_key.txt", "omdb_key.txt", "mdblist_key.txt")) or fn == "x-playlists.json" or fn.endswith("-data.json"):
                etc_files.append(fp)
                seen.add(os.path.realpath(fp))

    loc, _pname = _get_active_playlist_location()
    if os.path.isdir(loc) and os.path.realpath(loc) != os.path.realpath(ETC_DIR):
        for fn in sorted(os.listdir(loc)):
            fp = os.path.join(loc, fn)
            if os.path.isfile(fp) and fn.lower().endswith(".txt"):
                rp = os.path.realpath(fp)
                if rp not in seen:
                    custom_txt_files.append(fp)
                    seen.add(rp)

    return etc_files, custom_txt_files


def _collect_database_files():
    out = []
    seen = set()
    search_dirs = [get_cache_root_dir(), USB_DIR, HDD_CACHE_DIR, ETC_DIR]
    for d in search_dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            for fn in sorted(os.listdir(d)):
                if fn in ("ratings_cache.json", "live_info_cache.json", "smart_finder_ai_cache.json") or (
                    fn.startswith("live_map_") and fn.endswith(".json")
                ):
                    if fn in seen:
                        continue
                    fp = os.path.join(d, fn)
                    if os.path.isfile(fp) and os.path.getsize(fp) > 2:
                        seen.add(fn)
                        out.append((fn, fp))
        except OSError:
            continue
    return out


def _find_iptv_userbouquets():
    found = []
    seen = set()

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
            head = f.read(32768).lower()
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
            if low in _EPGIMPORT_STOCK_FILES or low.startswith("jex."):
                continue
            if low.endswith(".xml") or low.startswith(("xstreamity", "bouquetmakerxtream", "custom", "rytec_directo", "spainkoala")):
                fp = os.path.join(epg_dir, fn)
                if os.path.isfile(fp):
                    out.append((fn, fp))
    return out


def _copy_dir_files(src_dir, dst_dir, skip_names=None):
    cnt = 0
    if not os.path.isdir(src_dir):
        return 0
    os.makedirs(dst_dir, exist_ok=True)
    skip = set(skip_names or ())
    for fn in sorted(os.listdir(src_dir)):
        if fn in skip:
            continue
        sp = os.path.join(src_dir, fn)
        if os.path.isfile(sp):
            shutil.copy2(sp, os.path.join(dst_dir, fn))
            cnt += 1
    return cnt


def _collect_environment_metadata():
    pvr_s = load_pvr_settings()
    epgloc = ""
    try:
        from ..plugin import cfg
        epgloc = str(cfg.epglocation.value or "")
    except Exception:
        pass
    return {
        "cache_storage_mode": str(pvr_s.get("cache_storage_mode", CACHE_STORAGE_USB) or CACHE_STORAGE_USB),
        "cache_root": get_cache_root_dir(),
        "epglocation": epgloc,
        "download_dir": str(pvr_s.get("download_dir", "") or ""),
        "record_dir": str(pvr_s.get("record_dir", "") or ""),
    }


def discover_exportable_modules():
    """Scan local receiver and return available backup modules with counts and sizes."""
    _flush_enigma_config()
    available = []

    etc_pl, custom_pl = _collect_playlist_files()
    pl_files = etc_pl + custom_pl
    pl_sz = sum(os.path.getsize(p) for p in pl_files if os.path.isfile(p))
    if pl_files:
        available.append({
            "key": MOD_XSPVR_PLAYLISTS,
            "title": MODULE_META[MOD_XSPVR_PLAYLISTS]["title"],
            "desc": MODULE_META[MOD_XSPVR_PLAYLISTS]["desc"],
            "summary": "{} file(s), {}".format(len(pl_files), format_bytes(pl_sz)),
            "scope": "flash",
        })

    cfg_files = [p for p in (PVR_SETTINGS_FILE, AI_KEY_FILE, OMDB_KEY_FILE, MDBLIST_KEY_FILE, TIMERS_FILE, AUTOTIMERS_FILE, _RESUMEPOINTS_FILE) if os.path.isfile(p)]
    enigma_xspvr = _read_enigma_settings_by_prefixes(("config.plugins.XStreamityPVR.",))
    cfg_sz = sum(os.path.getsize(p) for p in cfg_files) + sum(len(k) + len(v) + 2 for k, v in enigma_xspvr.items())
    available.append({
        "key": MOD_XSPVR_CONFIG,
        "title": MODULE_META[MOD_XSPVR_CONFIG]["title"],
        "desc": MODULE_META[MOD_XSPVR_CONFIG]["desc"],
        "summary": "{} file(s) + {} settings, {}".format(len(cfg_files), len(enigma_xspvr), format_bytes(cfg_sz)),
        "scope": "flash",
    })

    db_files = _collect_database_files()
    if db_files:
        db_sz = sum(os.path.getsize(fp) for _fn, fp in db_files if os.path.isfile(fp))
        available.append({
            "key": MOD_XSPVR_DATABASES,
            "title": MODULE_META[MOD_XSPVR_DATABASES]["title"],
            "desc": MODULE_META[MOD_XSPVR_DATABASES]["desc"],
            "summary": "{} DB file(s), {} raw".format(len(db_files), format_bytes(db_sz)),
            "scope": "storage",
        })

    if os.path.isfile(QUEUE_FILE) and os.path.getsize(QUEUE_FILE) > 2:
        available.append({
            "key": MOD_XSPVR_QUEUE,
            "title": MODULE_META[MOD_XSPVR_QUEUE]["title"],
            "desc": MODULE_META[MOD_XSPVR_QUEUE]["desc"],
            "summary": format_bytes(os.path.getsize(QUEUE_FILE)),
            "scope": "flash",
        })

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
            "scope": "flash",
        })

    bqs = _find_iptv_userbouquets()
    if bqs:
        bq_sz = sum(os.path.getsize(fp) for _, fp, _ in bqs if os.path.isfile(fp))
        available.append({
            "key": MOD_BOUQUETS,
            "title": MODULE_META[MOD_BOUQUETS]["title"],
            "desc": MODULE_META[MOD_BOUQUETS]["desc"],
            "summary": "{} IPTV bouquet(s), {}".format(len(bqs), format_bytes(bq_sz)),
            "scope": "flash",
        })

    ils_dir = "/etc/enigma2/iptvlineshare"
    ils_files = [os.path.join(ils_dir, f) for f in os.listdir(ils_dir) if os.path.isfile(os.path.join(ils_dir, f))] if os.path.isdir(ils_dir) else []
    if os.path.isfile(_IPTV_SYNC_MAP_FILE):
        ils_files.append(_IPTV_SYNC_MAP_FILE)
    ils_cfg = _read_enigma_settings_by_prefixes(("config.plugins.iptvlineshare.",))
    if ils_files or ils_cfg:
        ils_sz = sum(os.path.getsize(p) for p in ils_files)
        available.append({
            "key": MOD_IPTVLINESHARE,
            "title": MODULE_META[MOD_IPTVLINESHARE]["title"],
            "desc": MODULE_META[MOD_IPTVLINESHARE]["desc"],
            "summary": "{} file(s) + {} settings, {}".format(len(ils_files), len(ils_cfg), format_bytes(ils_sz)),
            "scope": "flash",
        })

    jex_dir = "/etc/enigma2/jediepgxtream"
    jex_files = [os.path.join(jex_dir, f) for f in os.listdir(jex_dir) if os.path.isfile(os.path.join(jex_dir, f))] if os.path.isdir(jex_dir) else []
    if os.path.isdir("/etc/epgimport"):
        for fn in os.listdir("/etc/epgimport"):
            if fn.lower().startswith("jex.") and os.path.isfile(os.path.join("/etc/epgimport", fn)):
                jex_files.append(os.path.join("/etc/epgimport", fn))
    jex_cfg = _read_enigma_settings_by_prefixes(("config.plugins.jediepgxtream.",))
    if jex_files or jex_cfg:
        jex_sz = sum(os.path.getsize(p) for p in jex_files)
        available.append({
            "key": MOD_JEDIEPGXTREAM,
            "title": MODULE_META[MOD_JEDIEPGXTREAM]["title"],
            "desc": MODULE_META[MOD_JEDIEPGXTREAM]["desc"],
            "summary": "{} file(s) + {} settings, {}".format(len(jex_files), len(jex_cfg), format_bytes(jex_sz)),
            "scope": "flash",
        })

    epgi_files = _find_epgimport_custom_files()
    for cfn in ("epgimport.conf", "epgimport.conf.bak", "epgimport.conf.bak2"):
        cfp = os.path.join(_ENIGMA_DIR, cfn)
        if os.path.isfile(cfp):
            epgi_files.append((cfn, cfp))
    epgi_cfg = _read_enigma_settings_by_prefixes(("config.plugins.epgimport.", "config.plugins.extra_epgimport."))
    if epgi_files or epgi_cfg:
        epgi_sz = sum(os.path.getsize(fp) for _, fp in epgi_files if os.path.isfile(fp))
        available.append({
            "key": MOD_EPGIMPORT,
            "title": MODULE_META[MOD_EPGIMPORT]["title"],
            "desc": MODULE_META[MOD_EPGIMPORT]["desc"],
            "summary": "{} file(s) + {} settings, {}".format(len(epgi_files), len(epgi_cfg), format_bytes(epgi_sz)),
            "scope": "flash",
        })

    sa_cfg = _read_enigma_settings_by_prefixes(("config.plugins.serviceapp.",))
    if sa_cfg:
        available.append({
            "key": MOD_SERVICEAPP,
            "title": MODULE_META[MOD_SERVICEAPP]["title"],
            "desc": MODULE_META[MOD_SERVICEAPP]["desc"],
            "summary": "{} setting(s)".format(len(sa_cfg)),
            "scope": "flash",
        })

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
            "scope": "flash",
        })

    return available


# ----------------------------------------------------------------------
# Live Self-Packaging .ipk + Offline Auto-Restore Script Generator
# ----------------------------------------------------------------------

def _make_tar_gz_bytes(entries, mtime):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=5, format=tarfile.USTAR_FORMAT) as tf:
        for arcname, data, mode, is_dir in entries:
            ti = tarfile.TarInfo(name=arcname)
            ti.mtime = mtime
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            ti.mode = mode
            if is_dir:
                ti.type = tarfile.DIRTYPE
                ti.size = 0
                tf.addfile(ti)
            else:
                ti.type = tarfile.REGTYPE
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _ar_entry(name, data, mtime):
    hdr = (
        f"{name:<16}"
        f"{mtime:<12}"
        f"{'0':<6}"
        f"{'0':<6}"
        f"{'100644':<8}"
        f"{len(data):<10}"
    ).encode("ascii") + b"`\n"
    pad = b"\n" if len(data) % 2 == 1 else b""
    return hdr + data + pad


def build_live_plugin_ipk(out_dir):
    """
    Build a clean offline .ipk package from the currently installed XStreamityPVR
    plugin directory using only Python stdlib (no external tools required).
    """
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ver_file = os.path.join(plugin_root, "version.txt")
    pkg_ver = "1.1.4"
    if os.path.isfile(ver_file):
        try:
            with open(ver_file, "r", encoding="utf-8") as vf:
                pkg_ver = vf.read().strip() or pkg_ver
        except Exception:
            pass

    mtime = int(time.time())
    out_ipk = os.path.join(out_dir, "{}_{}_all.ipk".format(_PKG_NAME, pkg_ver))

    control_txt = (
        f"Package: {_PKG_NAME}\n"
        f"Version: {pkg_ver}\n"
        "Description: IPTV Xtream Codes PVR & Sequential Download Orchestrator\n"
        "Section: extra\n"
        "Priority: optional\n"
        "Architecture: all\n"
        "Maintainer: joniale\n"
        "Depends: python3-requests\n"
    ).encode("utf-8")

    postinst_txt = (
        "#!/bin/sh\n"
        f"python3 -m compileall -q /{_DEST_PLUGIN_REL} >/dev/null 2>&1 || true\n"
        "echo 'XStreamityPVR installed.'\n"
        "exit 0\n"
    ).encode("utf-8")

    prerm_txt = (
        "#!/bin/sh\n"
        f"find /{_DEST_PLUGIN_REL} -name '*.pyc' -delete >/dev/null 2>&1 || true\n"
        f"find /{_DEST_PLUGIN_REL} -name '__pycache__' -type d -exec rm -rf {{}} + >/dev/null 2>&1 || true\n"
        "exit 0\n"
    ).encode("utf-8")

    control_tar = _make_tar_gz_bytes([
        (".", b"", 0o755, True),
        ("./control", control_txt, 0o644, False),
        ("./postinst", postinst_txt, 0o755, False),
        ("./prerm", prerm_txt, 0o755, False),
    ], mtime)

    data_entries = [
        (".", b"", 0o755, True),
        ("./usr", b"", 0o755, True),
        ("./usr/lib", b"", 0o755, True),
        ("./usr/lib/enigma2", b"", 0o755, True),
        ("./usr/lib/enigma2/python", b"", 0o755, True),
        ("./usr/lib/enigma2/python/Plugins", b"", 0o755, True),
        ("./usr/lib/enigma2/python/Plugins/Extensions", b"", 0o755, True),
        (f"./{_DEST_PLUGIN_REL}", b"", 0o755, True),
    ]

    for root, dirs, files in os.walk(plugin_root):
        dirs[:] = sorted(d for d in dirs if d not in _IPK_EXCLUDE_DIRS)
        rel_root = os.path.relpath(root, plugin_root).replace("\\", "/")
        is_top = rel_root == "."

        if not is_top:
            data_entries.append((f"./{_DEST_PLUGIN_REL}/{rel_root}", b"", 0o755, True))

        for fname in sorted(files):
            if is_top and fname in _IPK_EXCLUDE_ROOT_FILES:
                continue
            if fname.endswith(_IPK_EXCLUDE_SUFFIXES) or ".bak" in fname:
                continue
            fpath = os.path.join(root, fname)
            with open(fpath, "rb") as rf:
                raw = rf.read()
            ext = os.path.splitext(fname)[1].lower()
            if ext in _IPK_TEXT_EXTS:
                raw = raw.replace(b"\r\n", b"\n")
            arc_file = f"./{_DEST_PLUGIN_REL}/{fname}" if is_top else f"./{_DEST_PLUGIN_REL}/{rel_root}/{fname}"
            mode = 0o755 if fname.endswith(".sh") else 0o644
            data_entries.append((arc_file, raw, mode, False))

    data_tar = _make_tar_gz_bytes(data_entries, mtime)
    ar_bytes = (
        b"!<arch>\n"
        + _ar_entry("debian-binary", b"2.0\n", mtime)
        + _ar_entry("control.tar.gz", control_tar, mtime)
        + _ar_entry("data.tar.gz", data_tar, mtime)
    )
    with open(out_ipk, "wb") as wf:
        wf.write(ar_bytes)
    return out_ipk, pkg_ver


_STANDALONE_RESTORE_PY = r'''# -*- coding: utf-8 -*-
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile

ETC_DIR = "/etc/enigma2/xstreamitypvr"
USB_DIR = "/media/usb/xstreamitypvr"
HDD_DIR = "/media/hdd/xstreamitypvr"
ENIGMA_DIR = "/etc/enigma2"
SETTINGS_FILE = "/etc/enigma2/settings"
BOUQUETS_TV = "/etc/enigma2/bouquets.tv"


def resolve_target_cache(preferred):
    pref = (preferred or "usb").lower()
    usb_ok = os.path.isdir("/media/usb")
    hdd_ok = os.path.isdir("/media/hdd")
    if pref == "usb":
        if usb_ok:
            os.makedirs(USB_DIR, exist_ok=True)
            return USB_DIR, "usb", ""
        if hdd_ok:
            os.makedirs(HDD_DIR, exist_ok=True)
            return HDD_DIR, "hdd", "USB (/media/usb) missing -> databases placed on HDD (" + HDD_DIR + ")"
        os.makedirs(ETC_DIR, exist_ok=True)
        return ETC_DIR, "flash", "USB & HDD missing -> databases placed on Flash (" + ETC_DIR + ")"
    if pref == "hdd":
        if hdd_ok:
            os.makedirs(HDD_DIR, exist_ok=True)
            return HDD_DIR, "hdd", ""
        if usb_ok:
            os.makedirs(USB_DIR, exist_ok=True)
            return USB_DIR, "usb", "HDD missing -> databases placed on USB (" + USB_DIR + ")"
        os.makedirs(ETC_DIR, exist_ok=True)
        return ETC_DIR, "flash", "HDD & USB missing -> databases placed on Flash (" + ETC_DIR + ")"
    os.makedirs(ETC_DIR, exist_ok=True)
    return ETC_DIR, "flash", ""


def copy_dir(src, dst, skip=()):
    if not os.path.isdir(src):
        return 0
    os.makedirs(dst, exist_ok=True)
    cnt = 0
    for fn in sorted(os.listdir(src)):
        if fn in skip:
            continue
        sp = os.path.join(src, fn)
        if os.path.isfile(sp):
            shutil.copy2(sp, os.path.join(dst, fn))
            cnt += 1
    return cnt


def merge_settings(kv_map):
    if not kv_map:
        return
    lines = []
    if os.path.isfile(SETTINGS_FILE):
        with open(SETTINGS_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
    out_map = {}
    order = []
    for ln in lines:
        if "=" in ln:
            k, v = ln.split("=", 1)
            if k not in out_map:
                order.append(k)
            out_map[k] = v
    for k, v in kv_map.items():
        if k not in out_map:
            order.append(k)
        out_map[k] = str(v)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        for k in order:
            f.write("{}={}\n".format(k, out_map[k]))


def smart_append_bouquets(bdir):
    rfile = os.path.join(bdir, "bouquet_refs.json")
    if not os.path.isfile(rfile):
        return 0
    refs = json.load(open(rfile, "r", encoding="utf-8")) or []
    cnt = 0
    for it in refs:
        fn = os.path.basename(it.get("filename", ""))
        sp = os.path.join(bdir, fn)
        if fn and os.path.isfile(sp):
            shutil.copy2(sp, os.path.join(ENIGMA_DIR, fn))
            cnt += 1
    existing = open(BOUQUETS_TV, "r", encoding="utf-8", errors="ignore").read().splitlines() if os.path.isfile(BOUQUETS_TV) else ["#NAME User - bouquets (TV)"]
    blob = "\n".join(existing)
    added = 0
    for it in refs:
        fn = os.path.basename(it.get("filename", ""))
        rl = str(it.get("ref_line", "")).strip()
        if fn and rl and ('"{}"'.format(fn) not in blob):
            existing.append(rl)
            added += 1
    if added or not os.path.isfile(BOUQUETS_TV):
        with open(BOUQUETS_TV, "w", encoding="utf-8") as f:
            f.write("\n".join(existing) + "\n")
    return cnt


def main(archive_path):
    staging = tempfile.mkdtemp(prefix="xspvr_st_")
    notices = []
    merged_cfg = {}
    try:
        with tarfile.open(archive_path, "r:gz") as tf:
            for m in tf.getmembers():
                if m.islnk() or m.issym():
                    continue
                rel = os.path.normpath(m.name)
                if rel.startswith("..") or os.path.isabs(rel):
                    continue
                tf.extract(m, staging)

        manifest = json.load(open(os.path.join(staging, "manifest.json"), "r", encoding="utf-8"))
        mods = set((manifest.get("modules") or {}).keys())
        env = manifest.get("environment") or {}
        orig_mode = env.get("cache_storage_mode", "usb")
        target_cache_dir, actual_mode, cache_notice = resolve_target_cache(orig_mode)

        if "xstreamitypvr_playlists" in mods:
            sd = os.path.join(staging, "xstreamitypvr_playlists")
            copy_dir(sd, ETC_DIR, skip={"playlist_meta.json", "custom_location"})
            cd = os.path.join(sd, "custom_location")
            if os.path.isdir(cd):
                copy_dir(cd, ETC_DIR)
            print("[OK] Restored XStreamityPVR Playlists & IPTV Line.")

        if "xstreamitypvr_config" in mods:
            sd = os.path.join(staging, "xstreamitypvr_config")
            os.makedirs(ETC_DIR, exist_ok=True)
            for fn in ("pvr_settings.json", "ai_key.txt", "omdb_key.txt", "mdblist_key.txt", "timers.json", "autotimers.json", "resumepoints.pkl"):
                sp = os.path.join(sd, fn)
                if os.path.isfile(sp):
                    shutil.copy2(sp, os.path.join(ETC_DIR, fn))
            pvr_f = os.path.join(ETC_DIR, "pvr_settings.json")
            if os.path.isfile(pvr_f):
                try:
                    ps = json.load(open(pvr_f, "r", encoding="utf-8"))
                    if ps.get("cache_storage_mode", "usb") != actual_mode:
                        ps["cache_storage_mode"] = actual_mode
                        ps["epg_cache_dir"] = target_cache_dir
                        json.dump(ps, open(pvr_f, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                        if cache_notice:
                            notices.append(cache_notice)
                except Exception:
                    pass
            cfg_f = os.path.join(sd, "enigma_cfg.json")
            if os.path.isfile(cfg_f):
                kv = json.load(open(cfg_f, "r", encoding="utf-8"))
                epg_k = "config.plugins.XStreamityPVR.epglocation"
                if epg_k in kv and str(kv[epg_k]).startswith("/media/usb") and not os.path.isdir("/media/usb"):
                    kv[epg_k] = target_cache_dir.rstrip("/") + "/"
                    notices.append("Updated epglocation -> " + kv[epg_k])
                merged_cfg.update(kv)
            print("[OK] Restored XStreamityPVR Settings, AI Key & Timers.")

        if "xstreamitypvr_databases" in mods:
            sd = os.path.join(staging, "xstreamitypvr_databases")
            cnt = copy_dir(sd, target_cache_dir)
            if cache_notice and cache_notice not in notices:
                notices.append(cache_notice)
            print("[OK] Restored {} database file(s) to {}.".format(cnt, target_cache_dir))

        if "xstreamitypvr_queue" in mods:
            sp = os.path.join(staging, "xstreamitypvr_queue", "queue.json")
            if os.path.isfile(sp):
                os.makedirs(ETC_DIR, exist_ok=True)
                shutil.copy2(sp, os.path.join(ETC_DIR, "queue.json"))
                print("[OK] Restored Download Queue.")

        if "bouquetmakerxtream" in mods:
            sd = os.path.join(staging, "bouquetmakerxtream")
            copy_dir(sd, "/etc/enigma2/bouquetmakerxtream", skip={"enigma_cfg.json"})
            cf = os.path.join(sd, "enigma_cfg.json")
            if os.path.isfile(cf):
                merged_cfg.update(json.load(open(cf, "r", encoding="utf-8")))
            print("[OK] Restored BouquetMakerXtream config.")

        if "enigma2_bouquets" in mods:
            cnt = smart_append_bouquets(os.path.join(staging, "enigma2_bouquets"))
            print("[OK] Smart-appended {} IPTV bouquet(s) (Satellite/TDT preserved).".format(cnt))

        if "iptvlineshare" in mods:
            sd = os.path.join(staging, "iptvlineshare")
            copy_dir(os.path.join(sd, "dir"), "/etc/enigma2/iptvlineshare")
            sm = os.path.join(sd, "iptv_sync_map.json")
            if os.path.isfile(sm):
                shutil.copy2(sm, os.path.join(ENIGMA_DIR, "iptv_sync_map.json"))
            cf = os.path.join(sd, "enigma_cfg.json")
            if os.path.isfile(cf):
                merged_cfg.update(json.load(open(cf, "r", encoding="utf-8")))
            print("[OK] Restored IPTVLineShare config.")

        if "jediepgxtream" in mods:
            sd = os.path.join(staging, "jediepgxtream")
            copy_dir(os.path.join(sd, "dir"), "/etc/enigma2/jediepgxtream")
            copy_dir(os.path.join(sd, "etc_epgimport"), "/etc/epgimport")
            cf = os.path.join(sd, "enigma_cfg.json")
            if os.path.isfile(cf):
                merged_cfg.update(json.load(open(cf, "r", encoding="utf-8")))
            print("[OK] Restored JediEPGXtream config.")

        if "epgimport" in mods:
            sd = os.path.join(staging, "epgimport")
            copy_dir(os.path.join(sd, "etc_epgimport"), "/etc/epgimport")
            for cfn in ("epgimport.conf", "epgimport.conf.bak", "epgimport.conf.bak2"):
                sp = os.path.join(sd, cfn)
                if os.path.isfile(sp):
                    shutil.copy2(sp, os.path.join(ENIGMA_DIR, cfn))
            cf = os.path.join(sd, "enigma_cfg.json")
            if os.path.isfile(cf):
                merged_cfg.update(json.load(open(cf, "r", encoding="utf-8")))
            print("[OK] Restored EPGImport sources & settings.")

        if "serviceapp" in mods:
            cf = os.path.join(staging, "serviceapp", "enigma_cfg.json")
            if os.path.isfile(cf):
                merged_cfg.update(json.load(open(cf, "r", encoding="utf-8")))
                print("[OK] Restored ServiceApp settings.")

        if "xstreamity_orig" in mods:
            sd = os.path.join(staging, "xstreamity_orig")
            copy_dir(sd, "/etc/enigma2/xstreamity", skip={"enigma_cfg.json"})
            cf = os.path.join(sd, "enigma_cfg.json")
            if os.path.isfile(cf):
                merged_cfg.update(json.load(open(cf, "r", encoding="utf-8")))
            print("[OK] Restored original X-Streamity config.")

        merge_settings(merged_cfg)
        print("[OK] Merged {} Enigma2 settings into /etc/enigma2/settings.".format(len(merged_cfg)))

        for n in notices:
            print("[NOTICE]", n)

        feed_hints = []
        checks = [
            ("epgimport", "/usr/lib/enigma2/python/Plugins/Extensions/EPGImport", "enigma2-plugin-extensions-epgimport"),
            ("serviceapp", "/usr/lib/enigma2/python/Plugins/SystemPlugins/ServiceApp", "enigma2-plugin-systemplugins-serviceapp"),
            ("bouquetmakerxtream", "/usr/lib/enigma2/python/Plugins/Extensions/BouquetMakerXtream", "BouquetMakerXtream (.ipk)"),
            ("iptvlineshare", "/usr/lib/enigma2/python/Plugins/Extensions/IPTVLineShare", "IPTVLineShare (.ipk)"),
            ("jediepgxtream", "/usr/lib/enigma2/python/Plugins/Extensions/JediEPGXtream", "JediEPGXtream (.ipk)"),
        ]
        for mk, pp, pkg_hint in checks:
            if mk in mods and not os.path.isdir(pp):
                feed_hints.append(pkg_hint)
        if feed_hints:
            print("[INFO] Companion plugin configs were pre-seeded, install these if needed:")
            for h in feed_hints:
                print("   -", h)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    main(sys.argv[1])
'''


def export_self_installing_bundle(backup_tar_path, dest_dir, stamp_str):
    """
    Create a single standalone shell script (XStreamityPVR_AutoRestore_<stamp>.sh)
    containing:
      - Offline .ipk of XStreamityPVR (built live from the installed plugin)
      - The proprietary XStreamityPVR_Backup_<stamp>.tar.gz
      - Pure-Python auto-restore runner (with init 4 -> install -> restore -> init 3)
    """
    staging = tempfile.mkdtemp(prefix="xspvr_bundle_")
    sh_name = "XStreamityPVR_AutoRestore_{}.sh".format(stamp_str)
    out_sh = os.path.join(dest_dir, sh_name)
    tmp_sh = out_sh + ".tmp"
    try:
        ipk_path, pkg_ver = build_live_plugin_ipk(staging)
        ipk_fname = os.path.basename(ipk_path)

        payload_buf = io.BytesIO()
        with tarfile.open(fileobj=payload_buf, mode="w:gz", compresslevel=5) as tf:
            tf.add(ipk_path, arcname=ipk_fname)
            tf.add(backup_tar_path, arcname="backup_archive.tar.gz")
            py_bytes = _STANDALONE_RESTORE_PY.encode("utf-8")
            ti = tarfile.TarInfo(name="restore_runner.py")
            ti.size = len(py_bytes)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(py_bytes))

        b64_payload = base64.encodebytes(payload_buf.getvalue()).decode("ascii")

        script_head = f"""#!/bin/sh
set -e
if [ "$(id -u)" != "0" ]; then
    echo "ERROR: Please run as root over SSH."
    exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 is required (OpenViX 6.x)."
    exit 1
fi

WITH_FEEDS=0
if [ "${{1:-}}" = "--with-feeds" ]; then
    WITH_FEEDS=1
fi

WORKDIR="/tmp/xspvr_autorestore_$$"
mkdir -p "$WORKDIR"
cleanup() {{
    rm -rf "$WORKDIR"
}}
trap cleanup EXIT

echo "======================================================"
echo " XStreamityPVR v{pkg_ver} Offline Installer & Restorer"
echo "======================================================"
echo "[1/5] Extracting embedded .ipk and configuration backup..."
python3 - "$0" "$WORKDIR" <<'PYEOF'
import base64, io, sys, tarfile
raw = open(sys.argv[1], "rb").read()
marker = b"\\n__XSPVR_PAYLOAD_B64__\\n"
idx = raw.find(marker)
if idx < 0:
    raise RuntimeError("Embedded payload marker not found!")
b64_data = raw[idx + len(marker):]
tar_bytes = base64.b64decode(b64_data)
with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
    tf.extractall(sys.argv[2])
PYEOF

WAS_RUNNING=0
if pidof enigma2 >/dev/null 2>&1; then
    WAS_RUNNING=1
    echo "[2/5] Stopping Enigma2 GUI cleanly (init 4) so /etc/enigma2/settings won't be overwritten..."
    init 4
    n=0
    while pidof enigma2 >/dev/null 2>&1 && [ $n -lt 15 ]; do
        sleep 1
        n=$((n + 1))
    done
    if pidof enigma2 >/dev/null 2>&1; then
        killall -9 enigma2 >/dev/null 2>&1 || true
        sleep 1
    fi
else
    echo "[2/5] Enigma2 GUI is already stopped."
fi

echo "[3/5] Checking dependencies & installing {ipk_fname}..."
if ! python3 -c "import requests" >/dev/null 2>&1; then
    echo "Installing python3-requests from feeds..."
    opkg update >/dev/null 2>&1 || true
    opkg install python3-requests || true
fi
if [ "$WITH_FEEDS" = "1" ]; then
    opkg update >/dev/null 2>&1 || true
    opkg install enigma2-plugin-extensions-epgimport enigma2-plugin-systemplugins-serviceapp enigma2-plugin-extensions-epgsearch || true
fi

opkg install --force-reinstall "$WORKDIR/{ipk_fname}" || opkg install --force-reinstall --force-depends "$WORKDIR/{ipk_fname}"

echo "[4/5] Restoring XStreamityPVR configs, AI key, IPTV line, timers & bouquets..."
python3 "$WORKDIR/restore_runner.py" "$WORKDIR/backup_archive.tar.gz"

sync
echo "[5/5] Restarting Enigma2 GUI (init 3)..."
if [ "$WAS_RUNNING" = "1" ] || true; then
    init 3
fi
echo "Done! XStreamityPVR and your backup have been installed & restored."
exit 0
__XSPVR_PAYLOAD_B64__
"""
        with open(tmp_sh, "wb") as wf:
            wf.write(script_head.replace("\r\n", "\n").encode("utf-8"))
            wf.write(b64_payload.encode("ascii"))
        os.chmod(tmp_sh, 0o755)
        os.replace(tmp_sh, out_sh)
        return out_sh, pkg_ver
    finally:
        if os.path.isfile(tmp_sh):
            try:
                os.remove(tmp_sh)
            except Exception:
                pass
        shutil.rmtree(staging, ignore_errors=True)


def export_backup_archive(selected_keys, dest_dir=None, filename=None, include_installer=False, preset_name=PRESET_REFLASH):
    """Create a self-contained dated .tar.gz backup archive (and optional offline .ipk+.sh bundle)."""
    _flush_enigma_config()
    dest_dir = (dest_dir or get_default_backup_dir()).rstrip("/") or get_default_backup_dir()
    os.makedirs(dest_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = filename or "XStreamityPVR_Backup_{}.tar.gz".format(stamp)
    if not fname.endswith(".tar.gz"):
        fname += ".tar.gz"
    out_path = os.path.join(dest_dir, fname)
    tmp_archive = out_path + ".tmp"

    selected = set(selected_keys or [])
    staging = tempfile.mkdtemp(prefix="xspvr_bkp_")
    manifest_mods = {}

    try:
        if MOD_XSPVR_PLAYLISTS in selected:
            etc_pl, custom_pl = _collect_playlist_files()
            if etc_pl or custom_pl:
                mod_dir = os.path.join(staging, "xstreamitypvr_playlists")
                os.makedirs(mod_dir, exist_ok=True)
                cnt = 0
                for fp in etc_pl:
                    shutil.copy2(fp, os.path.join(mod_dir, os.path.basename(fp)))
                    cnt += 1
                if custom_pl:
                    cust_dir = os.path.join(mod_dir, "custom_location")
                    os.makedirs(cust_dir, exist_ok=True)
                    for fp in custom_pl:
                        shutil.copy2(fp, os.path.join(cust_dir, os.path.basename(fp)))
                        cnt += 1
                loc, pname = _get_active_playlist_location()
                with open(os.path.join(mod_dir, "playlist_meta.json"), "w", encoding="utf-8") as mf:
                    json.dump({"location": loc, "playlist_name": pname}, mf, ensure_ascii=False, indent=2)
                manifest_mods[MOD_XSPVR_PLAYLISTS] = {"file_count": cnt}

        if MOD_XSPVR_CONFIG in selected:
            mod_dir = os.path.join(staging, "xstreamitypvr_config")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = 0
            for src in (PVR_SETTINGS_FILE, AI_KEY_FILE, OMDB_KEY_FILE, MDBLIST_KEY_FILE, TIMERS_FILE, AUTOTIMERS_FILE, _RESUMEPOINTS_FILE):
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(mod_dir, os.path.basename(src)))
                    cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.XStreamityPVR.",))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            manifest_mods[MOD_XSPVR_CONFIG] = {"file_count": cnt, "settings_count": len(kv)}

        if MOD_XSPVR_DATABASES in selected:
            db_files = _collect_database_files()
            if db_files:
                mod_dir = os.path.join(staging, "xstreamitypvr_databases")
                os.makedirs(mod_dir, exist_ok=True)
                for fn, fp in db_files:
                    shutil.copy2(fp, os.path.join(mod_dir, fn))
                manifest_mods[MOD_XSPVR_DATABASES] = {"file_count": len(db_files)}

        if MOD_XSPVR_QUEUE in selected and os.path.isfile(QUEUE_FILE):
            mod_dir = os.path.join(staging, "xstreamitypvr_queue")
            os.makedirs(mod_dir, exist_ok=True)
            shutil.copy2(QUEUE_FILE, os.path.join(mod_dir, "queue.json"))
            manifest_mods[MOD_XSPVR_QUEUE] = {"file_count": 1}

        if MOD_BMX in selected:
            mod_dir = os.path.join(staging, "bouquetmakerxtream")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = _copy_dir_files("/etc/enigma2/bouquetmakerxtream", mod_dir)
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

        if MOD_IPTVLINESHARE in selected:
            mod_dir = os.path.join(staging, "iptvlineshare")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = _copy_dir_files("/etc/enigma2/iptvlineshare", os.path.join(mod_dir, "dir"))
            if os.path.isfile(_IPTV_SYNC_MAP_FILE):
                shutil.copy2(_IPTV_SYNC_MAP_FILE, os.path.join(mod_dir, "iptv_sync_map.json"))
                cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.iptvlineshare.",))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            if cnt or kv:
                manifest_mods[MOD_IPTVLINESHARE] = {"file_count": cnt, "settings_count": len(kv)}

        if MOD_JEDIEPGXTREAM in selected:
            mod_dir = os.path.join(staging, "jediepgxtream")
            os.makedirs(mod_dir, exist_ok=True)
            cnt = _copy_dir_files("/etc/enigma2/jediepgxtream", os.path.join(mod_dir, "dir"))
            if os.path.isdir("/etc/epgimport"):
                jex_epg_dst = os.path.join(mod_dir, "etc_epgimport")
                for fn in sorted(os.listdir("/etc/epgimport")):
                    if fn.lower().startswith("jex."):
                        fp = os.path.join("/etc/epgimport", fn)
                        if os.path.isfile(fp):
                            os.makedirs(jex_epg_dst, exist_ok=True)
                            shutil.copy2(fp, os.path.join(jex_epg_dst, fn))
                            cnt += 1
            kv = _read_enigma_settings_by_prefixes(("config.plugins.jediepgxtream.",))
            with open(os.path.join(mod_dir, "enigma_cfg.json"), "w", encoding="utf-8") as f:
                json.dump(kv, f, ensure_ascii=False, indent=2)
            if cnt or kv:
                manifest_mods[MOD_JEDIEPGXTREAM] = {"file_count": cnt, "settings_count": len(kv)}

        if MOD_EPGIMPORT in selected:
            mod_dir = os.path.join(staging, "epgimport")
            os.makedirs(mod_dir, exist_ok=True)
            epg_files_dir = os.path.join(mod_dir, "etc_epgimport")
            os.makedirs(epg_files_dir, exist_ok=True)
            cnt = 0
            for fn, fp in _find_epgimport_custom_files():
                shutil.copy2(fp, os.path.join(epg_files_dir, fn))
                cnt += 1
            for cfn in ("epgimport.conf", "epgimport.conf.bak", "epgimport.conf.bak2"):
                cfp = os.path.join(_ENIGMA_DIR, cfn)
                if os.path.isfile(cfp):
                    shutil.copy2(cfp, os.path.join(mod_dir, cfn))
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
            "preset": preset_name,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "hostname": socket.gethostname(),
            "environment": _collect_environment_metadata(),
            "modules": manifest_mods,
        }
        with open(os.path.join(staging, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        with tarfile.open(tmp_archive, "w:gz", compresslevel=5) as tf:
            for item in sorted(os.listdir(staging)):
                tf.add(os.path.join(staging, item), arcname=item)
        os.replace(tmp_archive, out_path)

        bundle_sh_path = ""
        bundle_sh_fmt = ""
        if include_installer:
            bundle_sh_path, _ver = export_self_installing_bundle(out_path, dest_dir, stamp)
            bundle_sh_fmt = format_bytes(os.path.getsize(bundle_sh_path))

        return {
            "filepath": out_path,
            "size_bytes": os.path.getsize(out_path),
            "size_fmt": format_bytes(os.path.getsize(out_path)),
            "bundle_sh_path": bundle_sh_path,
            "bundle_sh_fmt": bundle_sh_fmt,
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
    Create an automatic pre-restore safety snapshot, then selectively restore chosen modules
    using smart USB -> HDD fallback placement when original USB mount is missing.
    """
    selected = set(selected_keys or [])
    if not selected:
        return {"restored": [], "needs_restart": False, "snapshot": "", "notices": []}

    snap_info = None
    try:
        cur_avail = [m["key"] for m in discover_exportable_modules()]
        snap_keys = [k for k in cur_avail if k != MOD_XSPVR_DATABASES or MOD_XSPVR_DATABASES in selected]
        if snap_keys:
            snap_name = build_default_backup_filename(prefix="pre_restore")
            snap_info = export_backup_archive(snap_keys, dest_dir=get_default_backup_dir(), filename=snap_name, include_installer=False)
    except Exception as e:
        print("[XStreamityPVR][Backup] Pre-restore snapshot warning:", e)

    staging = tempfile.mkdtemp(prefix="xspvr_rst_")
    restored = []
    notices = []
    needs_restart = False

    try:
        _safe_extract_tar(archive_path, staging)

        manifest = {}
        man_path = os.path.join(staging, "manifest.json")
        if os.path.isfile(man_path):
            try:
                manifest = json.load(open(man_path, "r", encoding="utf-8"))
            except Exception:
                manifest = {}
        env = manifest.get("environment") or {}
        orig_storage = env.get("cache_storage_mode", CACHE_STORAGE_USB)
        target_cache_dir, actual_mode, cache_notice = resolve_target_cache_dir(orig_storage)

        if MOD_XSPVR_PLAYLISTS in selected:
            src_dir = os.path.join(staging, "xstreamitypvr_playlists")
            if os.path.isdir(src_dir):
                os.makedirs(ETC_DIR, exist_ok=True)
                for fn in os.listdir(src_dir):
                    if fn in ("playlist_meta.json", "custom_location"):
                        continue
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(ETC_DIR, fn))

                cust_dir = os.path.join(src_dir, "custom_location")
                meta_file = os.path.join(src_dir, "playlist_meta.json")
                if os.path.isdir(cust_dir):
                    target_loc = ETC_DIR
                    if os.path.isfile(meta_file):
                        try:
                            meta = json.load(open(meta_file, "r", encoding="utf-8"))
                            cand_loc = str(meta.get("location") or "").rstrip("/")
                            if cand_loc and os.path.isdir(cand_loc):
                                target_loc = cand_loc
                            elif cand_loc:
                                notices.append("Custom playlist folder '{}' missing -> placed playlists in {}.".format(cand_loc, ETC_DIR))
                        except Exception:
                            pass
                    for fn in os.listdir(cust_dir):
                        sp = os.path.join(cust_dir, fn)
                        if os.path.isfile(sp):
                            shutil.copy2(sp, os.path.join(target_loc, fn))
                            if target_loc != ETC_DIR:
                                shutil.copy2(sp, os.path.join(ETC_DIR, fn))

                restored.append(MODULE_META[MOD_XSPVR_PLAYLISTS]["title"])

        if MOD_XSPVR_CONFIG in selected:
            src_dir = os.path.join(staging, "xstreamitypvr_config")
            if os.path.isdir(src_dir):
                os.makedirs(ETC_DIR, exist_ok=True)
                for fn in ("pvr_settings.json", "ai_key.txt", "omdb_key.txt", "mdblist_key.txt", "timers.json", "autotimers.json", "resumepoints.pkl"):
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(ETC_DIR, fn))

                if os.path.isfile(PVR_SETTINGS_FILE):
                    try:
                        ps = json.load(open(PVR_SETTINGS_FILE, "r", encoding="utf-8"))
                        if ps.get("cache_storage_mode", CACHE_STORAGE_USB) != actual_mode:
                            ps["cache_storage_mode"] = actual_mode
                            ps["epg_cache_dir"] = target_cache_dir
                            pvr_config.atomic_write_json(PVR_SETTINGS_FILE, ps)
                            if cache_notice and cache_notice not in notices:
                                notices.append(cache_notice)
                    except Exception:
                        pass

                with pvr_config._cfg_lock:
                    pvr_config._cfg_cache = None
                    pvr_config._cfg_cache_mtime = -1.0
                load_pvr_settings()
                try:
                    from .timer_manager import TimerManager
                    TimerManager.get_instance()._load()
                except Exception:
                    pass
                try:
                    from .openvix_hook import refresh_openvix_infobar_hotkeys
                    refresh_openvix_infobar_hotkeys()
                except Exception:
                    pass
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        kv = json.load(f)
                    epg_k = "config.plugins.XStreamityPVR.epglocation"
                    if epg_k in kv and str(kv[epg_k]).startswith("/media/usb") and not os.path.isdir("/media/usb"):
                        kv[epg_k] = target_cache_dir.rstrip("/") + "/"
                        notices.append("Adjusted XStreamityPVR EPG folder -> {}.".format(kv[epg_k]))
                    _apply_enigma_settings_dict(kv)
                    needs_restart = True
                restored.append(MODULE_META[MOD_XSPVR_CONFIG]["title"])

        if MOD_XSPVR_PLAYLISTS in selected or MOD_XSPVR_CONFIG in selected:
            try:
                from ..plugin import refresh_playlist_paths
                refresh_playlist_paths()
            except Exception:
                pass

        if MOD_XSPVR_DATABASES in selected:
            src_dir = os.path.join(staging, "xstreamitypvr_databases")
            if os.path.isdir(src_dir):
                os.makedirs(target_cache_dir, exist_ok=True)
                for fn in os.listdir(src_dir):
                    sp = os.path.join(src_dir, fn)
                    if os.path.isfile(sp):
                        shutil.copy2(sp, os.path.join(target_cache_dir, fn))
                if cache_notice and cache_notice not in notices:
                    notices.append(cache_notice)
                else:
                    notices.append("Databases restored to {} ({}).".format(actual_mode.upper(), target_cache_dir))
                try:
                    from .ratings_manager import RatingsManager
                    RatingsManager.get_instance()._load_cache()
                except Exception:
                    pass
                try:
                    from .live_epg_enricher import LiveEPGEnricher
                    LiveEPGEnricher.get_instance()._load_cache()
                except Exception:
                    pass
                try:
                    from .smart_finder_engine import SmartFinderEngine
                    sfe = SmartFinderEngine.get_instance()
                    sfe._load_ai_cache()
                    sfe.clear_search_cache()
                except Exception:
                    pass
                restored.append(MODULE_META[MOD_XSPVR_DATABASES]["title"])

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
                _copy_dir_files(src_dir, "/etc/enigma2/bouquetmakerxtream", skip_names={"enigma_cfg.json"})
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

        if MOD_IPTVLINESHARE in selected:
            src_dir = os.path.join(staging, "iptvlineshare")
            if os.path.isdir(src_dir):
                _copy_dir_files(os.path.join(src_dir, "dir"), "/etc/enigma2/iptvlineshare")
                smap = os.path.join(src_dir, "iptv_sync_map.json")
                if os.path.isfile(smap):
                    shutil.copy2(smap, _IPTV_SYNC_MAP_FILE)
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        _apply_enigma_settings_dict(json.load(f))
                needs_restart = True
                restored.append(MODULE_META[MOD_IPTVLINESHARE]["title"])

        if MOD_JEDIEPGXTREAM in selected:
            src_dir = os.path.join(staging, "jediepgxtream")
            if os.path.isdir(src_dir):
                _copy_dir_files(os.path.join(src_dir, "dir"), "/etc/enigma2/jediepgxtream")
                _copy_dir_files(os.path.join(src_dir, "etc_epgimport"), "/etc/epgimport")
                cfg_json = os.path.join(src_dir, "enigma_cfg.json")
                if os.path.isfile(cfg_json):
                    with open(cfg_json, "r", encoding="utf-8") as f:
                        _apply_enigma_settings_dict(json.load(f))
                needs_restart = True
                restored.append(MODULE_META[MOD_JEDIEPGXTREAM]["title"])

        if MOD_EPGIMPORT in selected:
            src_dir = os.path.join(staging, "epgimport")
            if os.path.isdir(src_dir):
                _copy_dir_files(os.path.join(src_dir, "etc_epgimport"), "/etc/epgimport")
                for cfn in ("epgimport.conf", "epgimport.conf.bak", "epgimport.conf.bak2"):
                    conf_src = os.path.join(src_dir, cfn)
                    if os.path.isfile(conf_src):
                        shutil.copy2(conf_src, os.path.join(_ENIGMA_DIR, cfn))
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
                _copy_dir_files(src_dir, "/etc/enigma2/xstreamity", skip_names={"enigma_cfg.json"})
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
            "notices": notices,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)