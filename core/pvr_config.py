# -*- coding: utf-8 -*-
import json
import os
import threading

ETC_DIR = "/etc/enigma2/xstreamitypvr"
USB_DIR = "/media/usb/xstreamitypvr"
HDD_MOVIE_DIR = "/media/hdd/movie"
PVR_ROOT_DIR = "/media/hdd/movie/pvrstreamity"

PVR_SETTINGS_FILE = os.path.join(ETC_DIR, "pvr_settings.json")
TIMERS_FILE = os.path.join(ETC_DIR, "timers.json")
AUTOTIMERS_FILE = os.path.join(ETC_DIR, "autotimers.json")
QUEUE_FILE = os.path.join(ETC_DIR, "queue.json")

SAFE_MODE_AUTO = "auto"
SAFE_MODE_ALWAYS = "always_single"
SAFE_MODE_DISABLED = "disabled"

QUEUE_AUTOSTART_ASK = "ask"
QUEUE_AUTOSTART_AUTO = "auto"
QUEUE_AUTOSTART_MANUAL = "manual"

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
    "enable_openvix_live_info": False,
    "openvix_live_info_key": "yellow_infobar",
    "tv_guide_region": "auto",
    "alt_epg_refresh_days": 7,
    "alt_epg_auto_bg": True,
    "live_info_autoscroll_sec": 6,
    "live_record_compression": "copy",
    "meta_title_style": "epg_first",  # "epg_first" | "full_dated"
    "rating_source": RATING_SOURCE_TMDB,
    "desc_source": DESC_SOURCE_TMDB,
    "ratings_sort_dir": "desc",
    "ratings_language": "auto",  # "auto" | "es" | "en"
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


def ensure_dirs():
    for path in (ETC_DIR, os.path.join(ETC_DIR, "tmp"), USB_DIR, HDD_MOVIE_DIR, PVR_ROOT_DIR):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass


def atomic_write_json(filepath, data):
    ensure_dirs()
    tmp_path = filepath + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, filepath)


def load_pvr_settings():
    with _cfg_lock:
        ensure_dirs()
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
        return merged


def save_pvr_settings(settings):
    with _cfg_lock:
        atomic_write_json(PVR_SETTINGS_FILE, settings)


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