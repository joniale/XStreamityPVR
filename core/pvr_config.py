# -*- coding: utf-8 -*-
import json
import os
import shutil
import threading

ETC_DIR = "/etc/enigma2/xstreamitypvr"
USB_DIR = "/media/usb/xstreamitypvr"
HDD_CACHE_DIR = "/media/hdd/xstreamitypvr"
HDD_MOVIE_DIR = "/media/hdd/movie"
PVR_ROOT_DIR = "/media/hdd/movie/pvrstreamity"

PVR_SETTINGS_FILE = os.path.join(ETC_DIR, "pvr_settings.json")
AI_KEY_FILE = os.path.join(ETC_DIR, "ai_key.txt")
OMDB_KEY_FILE = os.path.join(ETC_DIR, "omdb_key.txt")
MDBLIST_KEY_FILE = os.path.join(ETC_DIR, "mdblist_key.txt")
TIMERS_FILE = os.path.join(ETC_DIR, "timers.json")
AUTOTIMERS_FILE = os.path.join(ETC_DIR, "autotimers.json")
QUEUE_FILE = os.path.join(ETC_DIR, "queue.json")

SAFE_MODE_AUTO = "auto"
SAFE_MODE_ALWAYS = "always_single"
SAFE_MODE_DISABLED = "disabled"

QUEUE_AUTOSTART_ASK = "ask"
QUEUE_AUTOSTART_AUTO = "auto"
QUEUE_AUTOSTART_MANUAL = "manual"

CACHE_STORAGE_USB = "usb"
CACHE_STORAGE_HDD = "hdd"
CACHE_STORAGE_FLASH = "flash"
CACHE_MIN_FREE_MB_DEFAULT = 800

AI_PROVIDER_DISABLED = "disabled"
AI_PROVIDER_GROQ_AUTO = "groq_auto"
AI_PROVIDER_GROQ_QWEN = "groq_qwen"
AI_PROVIDER_GROQ_GPT120B = "groq_gpt120b"
AI_PROVIDER_GROQ_GPT20B = "groq_gpt20b"
AI_PROVIDER_GEMINI = "gemini"

EPG_GAPFILL_DISABLED = "disabled"
EPG_GAPFILL_ONDEMAND = "on_demand"
EPG_GAPFILL_AUTO = "auto"

RATING_SOURCE_TMDB = "tmdb"
RATING_SOURCE_IMDB = "imdb"
RATING_SOURCE_RT_CRITIC = "rt_critic"
RATING_SOURCE_RT_AUDIENCE = "rt_audience"
RATING_SOURCE_FA = "filmaffinity"

DESC_SOURCE_TMDB = "tmdb"
DESC_SOURCE_IMDB = "imdb"
DESC_SOURCE_RT = "rt"
DESC_SOURCE_FA = "filmaffinity"

DEFAULT_PVR_SETTINGS = {
    "release_delay_sec": 1.5,
    "buffer_countdown_sec": 12,
    "max_record_minutes": 180,
    "max_record_confirm_sec": 60,
    "min_free_gb": 2.0,
    "conflict_precheck_sec": 60,
    "conflict_dialog_sec": 30,
    "conflict_default_action": "prioritize_timer",
    "max_reconnect_attempts": 8,
    "download_concurrent_multi": 1,
    "queue_autostart_mode": QUEUE_AUTOSTART_ASK,
    "auto_remove_completed_queue": False,
    "intercept_openvix_iptv_rec": False,
    "enable_openvix_live_info": True,
    "openvix_live_info_key": "stop_live",
    "enable_openvix_live_epg_finder": True,
    "openvix_epg_gapfill_mode": EPG_GAPFILL_AUTO,
    "gapfill_interval_hours": 6,
    "gapfill_skip_adult": True,
    "gapfill_use_koala": True,
    "gapfill_use_epgshare": True,
    "gapfill_use_epgpw": True,
    "gapfill_use_rytec": True,
    "cache_storage_mode": CACHE_STORAGE_USB,
    "cache_auto_purge_enabled": False,
    "cache_min_free_mb": CACHE_MIN_FREE_MB_DEFAULT,
    "poster_cache_retention_days": 0,
    "ai_cache_retention_days": 0,
    "live_info_bg_precache": True,
    "epg_cache_retention_days": 0,
    "ai_epg_provider": AI_PROVIDER_GROQ_AUTO,
    "ai_epg_language": "auto",
    "ai_api_key": "",
    "omdb_api_key": "",
    "mdblist_api_key": "",
    "tv_guide_region": "auto",
    "alt_epg_refresh_days": 1,
    "alt_epg_auto_bg": True,
    "live_info_autoscroll_sec": 6,
    "live_record_compression": "copy",
    "meta_title_style": "epg_first",  # "epg_first" | "full_dated"
    "rating_source": RATING_SOURCE_TMDB,
    "desc_source": DESC_SOURCE_TMDB,
    "ratings_sort_dir": "desc",
    "ratings_language": "auto",  # "auto" | "es" | "de" | "en"
    "ratings_fetch_imdb": True,
    "ratings_fetch_rt": True,
    "ratings_fetch_fa": True,
    "record_dir": PVR_ROOT_DIR,
    "download_dir": PVR_ROOT_DIR,
    "recordings_browser_dir": PVR_ROOT_DIR,
    "epg_cache_dir": USB_DIR,
    "playlist_modes": {},
}

_cfg_lock = threading.RLock()
_cfg_cache = None
_cfg_cache_mtime = -1.0


def _read_secret_key(setting_name, fallback_file):
    key = str(get_setting(setting_name, "") or "").strip()
    if key:
        return key
    if os.path.isfile(fallback_file):
        try:
            with open(fallback_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    return ""


def get_ai_api_key():
    return _read_secret_key("ai_api_key", AI_KEY_FILE)


def get_omdb_api_key():
    return _read_secret_key("omdb_api_key", OMDB_KEY_FILE)


def get_mdblist_api_key():
    return _read_secret_key("mdblist_api_key", MDBLIST_KEY_FILE)


def get_effective_epg_language_code():
    """
    Resolve configured EPG/AI language in strict priority:
      1) Explicit ai_epg_language setting (if not 'auto')
      2) ratings_language setting (if not 'auto')
      3) X-Streamity TMDBLanguage2 setting
      4) Enigma2 GUI language
      5) Fallback 'en'
    """
    ai_lang = str(get_setting("ai_epg_language", "auto") or "auto").strip().lower()
    if ai_lang and ai_lang != "auto":
        return ai_lang.split("-")[0].split("_")[0]

    rat_lang = str(get_setting("ratings_language", "auto") or "auto").strip().lower()
    if rat_lang and rat_lang != "auto":
        return rat_lang.split("-")[0].split("_")[0]

    try:
        from ..plugin import cfg
        tmdb_l = str(cfg.TMDBLanguage2.value or "").strip().lower()
        if tmdb_l:
            return tmdb_l.split("-")[0].split("_")[0]
    except Exception:
        pass

    try:
        from Components.Language import language
        gui_l = str(language.getLanguage() or "").strip().lower()
        if gui_l:
            return gui_l.split("_")[0].split("-")[0]
    except Exception:
        pass

    return "en"


def _read_storage_mode_fast():
    cfg = load_pvr_settings()
    mode = str(cfg.get("cache_storage_mode", CACHE_STORAGE_USB) or CACHE_STORAGE_USB).lower()
    if mode not in (CACHE_STORAGE_USB, CACHE_STORAGE_HDD, CACHE_STORAGE_FLASH):
        return CACHE_STORAGE_USB
    return mode


def get_cache_root_dir():
    """
    Resolve where EPG / TV-Guide / Ratings / LiveInfo / Poster / Picon caches live.
    Defaults to USB (/media/usb/xstreamitypvr) with safe fallback to Flash if no USB exists,
    so /media/hdd stays asleep unless the user explicitly selects HDD.
    """
    mode = _read_storage_mode_fast()
    if mode == CACHE_STORAGE_HDD:
        target = HDD_CACHE_DIR if os.path.isdir("/media/hdd") else ETC_DIR
    elif mode == CACHE_STORAGE_FLASH:
        target = ETC_DIR
    else:
        target = USB_DIR if os.path.isdir("/media/usb") else ETC_DIR
    try:
        os.makedirs(target, exist_ok=True)
    except OSError:
        pass
    return target


def get_cache_free_mb(path=None):
    """Return available free disk space (MB) on the cache storage mountpoint."""
    try:
        target = path or get_cache_root_dir()
        if not os.path.exists(target):
            target = os.path.dirname(target) or "/"
        st = os.statvfs(target)
        return (st.f_bavail * st.f_frsize) / (1024.0 * 1024.0)
    except Exception:
        return 0.0


def get_picon_cache_dir():
    path = os.path.join(get_cache_root_dir(), "picon_cache")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


def get_picon_cache_stats():
    dirs = [os.path.join(d, "picon_cache") for d in (USB_DIR, HDD_CACHE_DIR, ETC_DIR)]
    count = 0
    total_b = 0
    seen = set()
    for d in dirs:
        if d in seen or not os.path.isdir(d):
            continue
        seen.add(d)
        try:
            for fn in os.listdir(d):
                fp = os.path.join(d, fn)
                if os.path.isfile(fp):
                    count += 1
                    total_b += os.path.getsize(fp)
        except OSError:
            pass
    return {"count": count, "size_bytes": total_b, "size_fmt": format_bytes(total_b), "path": get_picon_cache_dir()}


def clear_picon_cache():
    for d in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
        p = os.path.join(d, "picon_cache")
        if os.path.isdir(p):
            try:
                shutil.rmtree(p)
            except Exception as e:
                print("[XStreamityPVR][Config] clear_picon_cache error:", e)
    get_picon_cache_dir()


def clear_tmp_and_maps():
    tmp_dir = os.path.join(ETC_DIR, "tmp")
    if os.path.isdir(tmp_dir):
        try:
            shutil.rmtree(tmp_dir)
            os.makedirs(tmp_dir, exist_ok=True)
        except Exception:
            pass
    for d in (USB_DIR, HDD_CACHE_DIR, ETC_DIR, tmp_dir):
        if not os.path.isdir(d):
            continue
        try:
            for fn in os.listdir(d):
                if fn.startswith("live_map_") and fn.endswith(".json"):
                    os.remove(os.path.join(d, fn))
        except Exception:
            pass


def format_bytes(sz):
    sz = int(sz or 0)
    if sz >= 1024 * 1024 * 1024:
        return "{:.2f} GB".format(sz / (1024.0 * 1024.0 * 1024.0))
    if sz >= 1024 * 1024:
        return "{:.2f} MB".format(sz / (1024.0 * 1024.0))
    if sz >= 1024:
        return "{:.1f} KB".format(sz / 1024.0)
    return "{} B".format(sz)


def ensure_config_dirs():
    """Create Flash config/tmp dirs only (never touches /media/hdd unless requested)."""
    for path in (ETC_DIR, os.path.join(ETC_DIR, "tmp")):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass


def ensure_hdd_dirs():
    """Create HDD PVR directories only when recording/downloading."""
    for path in (HDD_MOVIE_DIR, PVR_ROOT_DIR):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass


def ensure_dirs():
    ensure_config_dirs()


def atomic_write_json(filepath, data):
    ensure_config_dirs()
    tmp_path = filepath + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, filepath)


def load_pvr_settings():
    global _cfg_cache, _cfg_cache_mtime
    with _cfg_lock:
        mtime = 0.0
        if os.path.isfile(PVR_SETTINGS_FILE):
            try:
                mtime = os.path.getmtime(PVR_SETTINGS_FILE)
            except OSError:
                mtime = 0.0
        if _cfg_cache is not None and _cfg_cache_mtime == mtime:
            res = dict(_cfg_cache)
            res["playlist_modes"] = dict(_cfg_cache.get("playlist_modes", {}))
            return res

        ensure_config_dirs()
        merged = dict(DEFAULT_PVR_SETTINGS)
        merged["playlist_modes"] = {}
        if os.path.isfile(PVR_SETTINGS_FILE):
            try:
                with open(PVR_SETTINGS_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if k == "playlist_modes" and isinstance(v, dict):
                            merged["playlist_modes"] = dict(v)
                        else:
                            merged[k] = v
            except Exception as e:
                print("[XStreamityPVR][Config] Error loading pvr_settings.json:", e)

        _cfg_cache = dict(merged)
        _cfg_cache["playlist_modes"] = dict(merged.get("playlist_modes", {}))
        _cfg_cache_mtime = mtime
        return merged


def save_pvr_settings(settings):
    global _cfg_cache, _cfg_cache_mtime
    with _cfg_lock:
        atomic_write_json(PVR_SETTINGS_FILE, settings)
        _cfg_cache = None
        _cfg_cache_mtime = -1.0


def get_setting(key, default=None):
    cfg = load_pvr_settings()
    return cfg.get(key, DEFAULT_PVR_SETTINGS.get(key, default))


def set_setting(key, value):
    with _cfg_lock:
        cfg = load_pvr_settings()
        cfg[key] = value
        save_pvr_settings(cfg)


def get_playlist_key(playlist):
    if not isinstance(playlist, dict):
        return "default"
    pi = playlist.get("playlist_info", {}) or {}
    host = str(pi.get("host", "")).strip().rstrip("/")
    user = str(pi.get("username", "")).strip()
    name = str(pi.get("name", "")).strip()
    if host or user:
        return "{}|{}".format(host, user)
    return name or "default"


def get_playlist_max_connections(playlist):
    if not isinstance(playlist, dict):
        return 1
    ui = playlist.get("user_info", {}) or {}
    raw = ui.get("max_connections", 1)
    try:
        val = int(str(raw).strip())
        return max(1, val)
    except Exception:
        return 1


def get_playlist_active_connections(playlist):
    if not isinstance(playlist, dict):
        return 0
    ui = playlist.get("user_info", {}) or {}
    raw = ui.get("active_cons", 0)
    try:
        return max(0, int(str(raw).strip()))
    except Exception:
        return 0


def get_playlist_safe_mode(playlist):
    cfg = load_pvr_settings()
    modes = cfg.get("playlist_modes", {})
    key = get_playlist_key(playlist)
    mode = modes.get(key, SAFE_MODE_AUTO)
    if mode not in (SAFE_MODE_AUTO, SAFE_MODE_ALWAYS, SAFE_MODE_DISABLED):
        return SAFE_MODE_AUTO
    return mode


def set_playlist_safe_mode(playlist, mode):
    if mode not in (SAFE_MODE_AUTO, SAFE_MODE_ALWAYS, SAFE_MODE_DISABLED):
        raise ValueError("Invalid safe mode: {}".format(mode))
    with _cfg_lock:
        cfg = load_pvr_settings()
        modes = cfg.setdefault("playlist_modes", {})
        modes[get_playlist_key(playlist)] = mode
        save_pvr_settings(cfg)


def is_single_connection_enforced(playlist):
    mode = get_playlist_safe_mode(playlist)
    if mode == SAFE_MODE_ALWAYS:
        return True
    if mode == SAFE_MODE_DISABLED:
        return False
    return get_playlist_max_connections(playlist) <= 1


def get_hdd_free_gb(path=PVR_ROOT_DIR):
    try:
        target = path if os.path.exists(path) else (HDD_MOVIE_DIR if os.path.exists(HDD_MOVIE_DIR) else "/media/hdd")
        st = os.statvfs(target)
        return (st.f_bavail * st.f_frsize) / (1024.0 ** 3)
    except Exception:
        return 0.0