# -*- coding: utf-8 -*-
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

from Screens.MessageBox import MessageBox

from .connection_manager import ConnectionManager
from .download_queue import DownloadQueueManager
from .live_pvr_session import LivePVRSessionManager
from .pvr_config import (
    AUTOTIMERS_FILE,
    EPG_GAPFILL_AUTO,
    TIMERS_FILE,
    USB_DIR,
    atomic_write_json,
    get_playlist_key,
    get_setting,
    is_single_connection_enforced,
)

try:
    from enigma import eEPGCache, eTimer
    import NavigationInstance
    import Tools.Notifications as Notifications
    HAS_ENIGMA = True
except ImportError:
    eEPGCache = None
    eTimer = None
    NavigationInstance = None
    Notifications = None
    HAS_ENIGMA = False

REPEAT_ONCE = "once"
REPEAT_DAILY = "daily"
REPEAT_WEEKLY = "weekly"
REPEAT_WEEKDAYS = "weekdays"
REPEAT_CUSTOM = "custom"

TIMER_SCHEDULED = "scheduled"
TIMER_PRECHECK = "precheck"
TIMER_RECORDING = "recording"
TIMER_COMPLETED = "completed"
TIMER_SKIPPED = "skipped"
TIMER_FAILED = "failed"
TIMER_CANCELLED = "cancelled"


def _compute_next_occurrence(start_ts, end_ts, repeat_mode, repeat_days=None):
    dur = max(60, float(end_ts) - float(start_ts))
    dt = datetime.fromtimestamp(float(start_ts))
    now_dt = datetime.now()

    if repeat_mode == REPEAT_DAILY:
        nxt = dt + timedelta(days=1)
        while nxt <= now_dt:
            nxt += timedelta(days=1)
    elif repeat_mode == REPEAT_WEEKLY:
        nxt = dt + timedelta(days=7)
        while nxt <= now_dt:
            nxt += timedelta(days=7)
    elif repeat_mode == REPEAT_WEEKDAYS:
        nxt = dt + timedelta(days=1)
        while nxt.weekday() >= 5 or nxt <= now_dt:
            nxt += timedelta(days=1)
    elif repeat_mode == REPEAT_CUSTOM:
        days = {int(d) for d in (repeat_days or []) if 0 <= int(d) <= 6}
        if not days:
            return None, None
        nxt = dt + timedelta(days=1)
        for _ in range(366):
            if nxt.weekday() in days and nxt > now_dt:
                break
            nxt += timedelta(days=1)
    else:
        return None, None

    new_start = nxt.timestamp()
    return new_start, new_start + dur


class TimerManager:
    _instance = None
    _singleton_lock = threading.RLock()

    @classmethod
    def get_instance(cls):
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self._lock = threading.RLock()
        self._timers = []
        self._autotimers = []
        self._active_timer_id = None
        self._listeners = []
        self._load()

    def add_listener(self, fn):
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn):
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _notify(self):
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn()
            except Exception as e:
                print("[XStreamityPVR][Timers] Listener error:", e)

    def _load(self):
        with self._lock:
            if os.path.isfile(TIMERS_FILE):
                try:
                    with open(TIMERS_FILE, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, list):
                        for t in data:
                            if t.get("status") in (TIMER_RECORDING, TIMER_PRECHECK):
                                t["status"] = TIMER_SCHEDULED
                        self._timers = data
                except Exception as e:
                    print("[XStreamityPVR][Timers] Load timers error:", e)
                    self._timers = []

            if os.path.isfile(AUTOTIMERS_FILE):
                try:
                    with open(AUTOTIMERS_FILE, "r", encoding="utf-8") as f:
                        adata = json.load(f)
                    if isinstance(adata, list):
                        self._autotimers = adata
                except Exception as e:
                    print("[XStreamityPVR][Timers] Load autotimers error:", e)
                    self._autotimers = []

    def _save_timers(self):
        with self._lock:
            atomic_write_json(TIMERS_FILE, self._timers)

    def _save_autotimers(self):
        with self._lock:
            atomic_write_json(AUTOTIMERS_FILE, self._autotimers)

    def get_timers(self):
        with self._lock:
            return sorted([dict(t) for t in self._timers], key=lambda x: float(x.get("start_ts", 0)))

    def get_autotimers(self):
        with self._lock:
            return [dict(a) for a in self._autotimers]

    def get_active_timer_id(self):
        with self._lock:
            return self._active_timer_id

    def add_timer(self, timer_dict):
        with self._lock:
            item = {
                "id": timer_dict.get("id") or str(uuid.uuid4())[:10],
                "enabled": bool(timer_dict.get("enabled", True)),
                "status": TIMER_SCHEDULED,
                "playlist": timer_dict.get("playlist") or {},
                "playlist_key": timer_dict.get("playlist_key") or get_playlist_key(timer_dict.get("playlist")),
                "channel_name": str(timer_dict.get("channel_name", "IPTV Channel")).strip(),
                "category_name": str(timer_dict.get("category_name", "")).strip(),
                "stream_url": str(timer_dict.get("stream_url", "")).strip(),
                "epg_channel_id": str(timer_dict.get("epg_channel_id", "")).strip(),
                "title": str(timer_dict.get("title", "Scheduled Recording")).strip(),
                "description": str(timer_dict.get("description", "")).strip(),
                "start_ts": float(timer_dict.get("start_ts", 0)),
                "end_ts": float(timer_dict.get("end_ts", 0)),
                "pre_pad_min": int(timer_dict.get("pre_pad_min", 2) or 0),
                "post_pad_min": int(timer_dict.get("post_pad_min", 5) or 0),
                "repeat_mode": timer_dict.get("repeat_mode", REPEAT_ONCE),
                "repeat_days": list(timer_dict.get("repeat_days", [])),
                "autotimer_id": timer_dict.get("autotimer_id", ""),
                "error": "",
                "created_at": time.time(),
            }
            self._timers.append(item)
            self._save_timers()
        self._notify()
        return item

    def update_timer(self, timer_id, updates):
        with self._lock:
            for t in self._timers:
                if t["id"] == timer_id:
                    t.update(updates)
                    self._save_timers()
                    self._notify()
                    return True
        return False

    def delete_timer(self, timer_id):
        with self._lock:
            if timer_id == self._active_timer_id:
                LivePVRSessionManager.get_instance().stop_recording("TIMER_DELETED")
                self._active_timer_id = None
            self._timers = [t for t in self._timers if t["id"] != timer_id]
            self._save_timers()
        self._notify()

    def toggle_timer(self, timer_id):
        with self._lock:
            for t in self._timers:
                if t["id"] == timer_id:
                    t["enabled"] = not bool(t.get("enabled", True))
                    if t["enabled"] and t.get("status") in (TIMER_SKIPPED, TIMER_CANCELLED):
                        t["status"] = TIMER_SCHEDULED
                    self._save_timers()
                    break
        self._notify()

    def clear_finished_timers(self):
        with self._lock:
            self._timers = [
                t for t in self._timers
                if t.get("status") not in (TIMER_COMPLETED, TIMER_CANCELLED, TIMER_FAILED)
                or t.get("repeat_mode", REPEAT_ONCE) != REPEAT_ONCE
            ]
            self._save_timers()
        self._notify()

    def find_overlapping_timers(self, start_ts, end_ts, pre_pad_min=2, post_pad_min=5, ignore_id=None):
        eff_s = float(start_ts) - int(pre_pad_min) * 60
        eff_e = float(end_ts) + int(post_pad_min) * 60
        overlaps = []
        with self._lock:
            for t in self._timers:
                if ignore_id and t["id"] == ignore_id:
                    continue
                if not t.get("enabled", True):
                    continue
                if t.get("status") in (TIMER_COMPLETED, TIMER_CANCELLED, TIMER_SKIPPED, TIMER_FAILED):
                    continue
                ts = float(t["start_ts"]) - int(t.get("pre_pad_min", 2)) * 60
                te = float(t["end_ts"]) + int(t.get("post_pad_min", 5)) * 60
                if eff_s < te and eff_e > ts:
                    overlaps.append(dict(t))
        return overlaps

    # ------------------------------------------------------------------
    # AutoTimer Rules & EPG Evaluation
    # ------------------------------------------------------------------
    def add_autotimer(self, rule_dict):
        with self._lock:
            rule = {
                "id": rule_dict.get("id") or str(uuid.uuid4())[:10],
                "enabled": bool(rule_dict.get("enabled", True)),
                "keyword": str(rule_dict.get("keyword", "")).strip(),
                "search_in_desc": bool(rule_dict.get("search_in_desc", True)),
                "playlist_key": str(rule_dict.get("playlist_key", "")).strip() or get_playlist_key(rule_dict.get("playlist")),
                "playlist": rule_dict.get("playlist") or {},
                "channel_filter": str(rule_dict.get("channel_filter", "")).strip(),
                "pre_pad_min": int(rule_dict.get("pre_pad_min", 2) or 0),
                "post_pad_min": int(rule_dict.get("post_pad_min", 5) or 0),
                "created_at": time.time(),
            }
            self._autotimers.append(rule)
            self._save_autotimers()
        self._notify()
        return rule

    def delete_autotimer(self, rule_id):
        with self._lock:
            self._autotimers = [r for r in self._autotimers if r["id"] != rule_id]
            self._save_autotimers()
        self._notify()

    def toggle_autotimer(self, rule_id):
        with self._lock:
            for r in self._autotimers:
                if r["id"] == rule_id:
                    r["enabled"] = not bool(r.get("enabled", True))
                    self._save_autotimers()
                    break
        self._notify()

    def evaluate_autotimers(self):
        rules = [r for r in self.get_autotimers() if r.get("enabled", True) and r.get("keyword")]
        if not rules:
            return 0

        from ..screens.epg_search import _find_epg_json, _load_visible_channels
        created = 0
        now = time.time()

        with self._lock:
            existing_keys = {
                (
                    str(t.get("epg_channel_id", "")).lower(),
                    int(float(t.get("start_ts", 0)) // 60),
                    str(t.get("title", "")).lower(),
                )
                for t in self._timers
            }

        epg_cache = {}
        ch_cache = {}

        for rule in rules:
            pl = rule.get("playlist") or {}
            pl_name = str((pl.get("playlist_info", {}) or {}).get("name", "")).strip()
            if not pl_name:
                continue

            if pl_name not in epg_cache:
                epg_path = _find_epg_json(pl_name)
                if epg_path:
                    try:
                        with open(epg_path, "rb") as f:
                            epg_cache[pl_name] = json.load(f)
                    except Exception:
                        epg_cache[pl_name] = {}
                else:
                    epg_cache[pl_name] = {}

            if pl_name not in ch_cache:
                ch_cache[pl_name] = _load_visible_channels(pl)

            epg_data = epg_cache[pl_name]
            epg_to_ch = ch_cache[pl_name]
            if not epg_data or not epg_to_ch:
                continue

            offset_sec = int((pl.get("player_info", {}) or {}).get("epgoffset", 0) or 0) * 3600
            kw = rule["keyword"].lower()
            ch_filter = rule.get("channel_filter", "").lower()
            in_desc = bool(rule.get("search_in_desc", True))

            for epg_id, events in epg_data.items():
                chs = epg_to_ch.get(str(epg_id).lower())
                if not chs or not isinstance(events, list):
                    continue
                ch_info = chs[0]
                if ch_filter and ch_filter not in ch_info["channel_name"].lower():
                    continue

                for ev in events:
                    if not isinstance(ev, list) or len(ev) < 3:
                        continue
                    start_ts = float(ev[0]) + offset_sec
                    end_ts = float(ev[1]) + offset_sec
                    if start_ts <= now + 30:
                        continue
                    title = str(ev[2] or "").strip()
                    desc = str(ev[3] or "").strip() if len(ev) > 3 else ""
                    if kw not in title.lower() and not (in_desc and kw in desc.lower()):
                        continue

                    dedup_key = (str(ch_info["epg_channel_id"]).lower(), int(start_ts // 60), title.lower())
                    if dedup_key in existing_keys:
                        continue

                    self.add_timer({
                        "playlist": pl,
                        "playlist_key": get_playlist_key(pl),
                        "channel_name": ch_info["channel_name"],
                        "category_name": ch_info.get("category_name", ""),
                        "stream_url": ch_info["stream_url"],
                        "epg_channel_id": ch_info["epg_channel_id"],
                        "title": title,
                        "description": desc,
                        "start_ts": start_ts,
                        "end_ts": end_ts,
                        "pre_pad_min": int(rule.get("pre_pad_min", 2) or 2),
                        "post_pad_min": int(rule.get("post_pad_min", 5) or 5),
                        "autotimer_id": rule["id"],
                    })
                    existing_keys.add(dedup_key)
                    created += 1

        return created

    # ------------------------------------------------------------------
    # OpenViX Native RecordTimer Read-Bridge
    # ------------------------------------------------------------------
    def get_openvix_active_or_imminent(self, within_sec=60):
        if not HAS_ENIGMA or NavigationInstance is None or NavigationInstance.instance is None:
            return []
        hits = []
        try:
            rt = getattr(NavigationInstance.instance, "RecordTimer", None)
            if rt is None:
                return []
            now = time.time()
            for entry in getattr(rt, "timer_list", []):
                try:
                    is_running = entry.isRunning() if callable(getattr(entry, "isRunning", None)) else False
                    starts_soon = (float(getattr(entry, "begin", 0)) - now) <= within_sec and float(getattr(entry, "end", 0)) > now
                    if is_running or starts_soon:
                        sref_str = str(entry.service_ref) if getattr(entry, "service_ref", None) else ""
                        lower = sref_str.lower()
                        if "http" in lower or sref_str.startswith(("4097:", "5001:", "5002:")):
                            hits.append({
                                "name": getattr(entry, "name", "OpenViX Timer"),
                                "begin": getattr(entry, "begin", 0),
                                "end": getattr(entry, "end", 0),
                                "running": is_running,
                            })
                except Exception:
                    continue
        except Exception as e:
            print("[XStreamityPVR][Timers] RecordTimer bridge error:", e)
        return hits

    def detect_conflict(self, timer):
        playlist = timer.get("playlist") or {}
        if not is_single_connection_enforced(playlist):
            return False, "", ""

        pvr_mgr = LivePVRSessionManager.get_instance()
        if pvr_mgr.is_recording():
            ch = pvr_mgr.channel_info.get("channel_name", "Active Recording")
            return True, "Active PVR Recording on '{}'".format(ch), "recording"

        dq = DownloadQueueManager.get_instance()
        if dq.is_running() and not dq.is_paused():
            return True, "Download Queue is currently downloading", "download_queue"

        cm = ConnectionManager.get_instance()
        summary = cm.get_status_summary()
        if summary.get("active_count", 0) > 0:
            tok = summary["tokens"][0]
            return True, tok.get("description", "Active IPTV Connection"), "internal"

        ext = cm.check_external_iptv_service()
        if ext:
            return True, "Live IPTV / Bouquet playback active", "external_iptv"

        ovix_timers = self.get_openvix_active_or_imminent(within_sec=60)
        if ovix_timers:
            return True, "OpenViX IPTV Timer: {}".format(ovix_timers[0]["name"]), "openvix_timer"

        return False, "", ""


class TimerDaemon:
    _instance = None

    @classmethod
    def get_instance(cls, session=None):
        if cls._instance is None:
            cls._instance = cls(session)
        elif session is not None and cls._instance.session is None:
            cls._instance.session = session
        return cls._instance

    def __init__(self, session=None):
        self.session = session
        self.mgr = TimerManager.get_instance()
        self._timer = eTimer() if (HAS_ENIGMA and eTimer is not None) else None
        self._running = False
        self._paused_queue_for_timer = False
        self._pending_conflict_timer_id = None
        self._last_autotimer_eval = 0.0
        self._last_alt_epg_check = 0.0
        self._started_at = time.monotonic()
        self._startup_gapfill_done = False
        self._last_gapfill_ts = time.monotonic()
        self._last_epg_dat_mtime = self._read_epg_dat_mtime()
        self._last_epg_dat_size = self._read_epg_dat_size()

    def _get_epg_dat_path(self):
        try:
            from Components.config import config
            p = getattr(config.misc, "epgcache_filename", None)
            if p and hasattr(p, "value") and p.value:
                return str(p.value)
        except Exception:
            pass
        return "/media/usb/epg.dat" if os.path.isdir("/media/usb") else "/etc/enigma2/epg.dat"

    def _read_epg_dat_mtime(self):
        try:
            p = self._get_epg_dat_path()
            return os.path.getmtime(p) if os.path.isfile(p) else 0.0
        except Exception:
            return 0.0

    def _read_epg_dat_size(self):
        try:
            p = self._get_epg_dat_path()
            return os.path.getsize(p) if os.path.isfile(p) else 0
        except Exception:
            return 0

    def start(self, session=None):
        if session is not None:
            self.session = session
        if self._running or self._timer is None:
            return
        self._running = True
        self._started_at = time.monotonic()
        self._last_epg_dat_mtime = self._read_epg_dat_mtime()
        self._last_epg_dat_size = self._read_epg_dat_size()
        self._timer.callback.append(self.tick)
        self._timer.start(10000, False)
        print("[XStreamityPVR][TimerDaemon] Started background scheduler.")

    def stop(self):
        self._running = False
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass

    def tick(self):
        if not self._running:
            return
        now = time.time()
        now_m = time.monotonic()

        # Multi-signal external overwrite / flush detector
        try:
            from .epg_gap_filler import EPGGapFiller
            gf = EPGGapFiller.get_instance()
            cur_mtime = self._read_epg_dat_mtime()
            cur_size = self._read_epg_dat_size()

            if not gf.is_self_injecting():
                # External plugin updated or truncated epg.dat on disk
                if (cur_mtime > self._last_epg_dat_mtime and (now_m - gf.get_last_run_monotonic()) > 20.0) or (
                    self._last_epg_dat_size > 50000 and cur_size < 10000
                ):
                    self._last_epg_dat_mtime = cur_mtime
                    self._last_epg_dat_size = cur_size
                    print("[XStreamityPVR][TimerDaemon] External epg.dat change detected -> running gap-fill recovery...")
                    if get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) == EPG_GAPFILL_AUTO:
                        gf.fill_all_bouquet_gaps_async(respect_setting=True)
            else:
                self._last_epg_dat_mtime = cur_mtime
                self._last_epg_dat_size = cur_size
        except Exception as e:
            print("[XStreamityPVR][TimerDaemon] epg.dat monitor note:", e)

        # Once Enigma2 has finished loading epg.dat (~35s after boot), run automatic EPG gap-fill
        if not self._startup_gapfill_done and (now_m - self._started_at) >= 35.0:
            self._startup_gapfill_done = True
            self._last_gapfill_ts = now_m
            try:
                if get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) == EPG_GAPFILL_AUTO:
                    from .tv_guide_providers import TVGuideRepository
                    from .epg_gap_filler import EPGGapFiller
                    triggered = TVGuideRepository.get_instance().schedule_background_refresh_if_due(force=False)
                    if not triggered:
                        EPGGapFiller.get_instance().fill_all_bouquet_gaps_async(respect_setting=True)
            except Exception as e:
                print("[XStreamityPVR][TimerDaemon] Startup gap-fill error:", e)

        # Regular periodic gap-fill every configured N hours (0 = boot & post-EPGImport only)
        gap_hours = int(get_setting("gapfill_interval_hours", 6) or 0)
        if self._startup_gapfill_done and gap_hours > 0 and (now_m - self._last_gapfill_ts) >= (gap_hours * 3600.0):
            self._last_gapfill_ts = now_m
            try:
                if get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) == EPG_GAPFILL_AUTO:
                    from .tv_guide_providers import TVGuideRepository
                    from .epg_gap_filler import EPGGapFiller
                    triggered = TVGuideRepository.get_instance().schedule_background_refresh_if_due(force=False)
                    if not triggered:
                        EPGGapFiller.get_instance().fill_all_bouquet_gaps_async(respect_setting=True)
            except Exception as e:
                print("[XStreamityPVR][TimerDaemon] Periodic gap-fill error:", e)

        # Periodically evaluate AutoTimer rules every 15 minutes
        if now - self._last_autotimer_eval >= 900.0:
            self._last_autotimer_eval = now
            try:
                self.mgr.evaluate_autotimers()
            except Exception as e:
                print("[XStreamityPVR][TimerDaemon] AutoTimer scan error:", e)

        # Periodically check Alternative TV Guide background staging refresh (0 IPTV conn)
        if now - self._last_alt_epg_check >= 1800.0:
            self._last_alt_epg_check = now
            try:
                from .tv_guide_providers import TVGuideRepository
                TVGuideRepository.get_instance().schedule_background_refresh_if_due(force=False)
            except Exception as e:
                print("[XStreamityPVR][TimerDaemon] Alt-EPG refresh error:", e)

        precheck_lead = int(get_setting("conflict_precheck_sec", 60) or 60)
        pvr_mgr = LivePVRSessionManager.get_instance()

        active_id = self.mgr.get_active_timer_id()
        if active_id:
            timers = self.mgr.get_timers()
            cur = next((t for t in timers if t["id"] == active_id), None)
            if cur:
                eff_end = float(cur["end_ts"]) + int(cur.get("post_pad_min", 5)) * 60
                if now >= eff_end or not pvr_mgr.is_recording():
                    if pvr_mgr.is_recording():
                        pvr_mgr.stop_recording("TIMER_COMPLETED")
                    self._finish_timer(cur, TIMER_COMPLETED)
            return

        for t in self.mgr.get_timers():
            if not t.get("enabled", True):
                continue
            st = t.get("status", TIMER_SCHEDULED)
            if st not in (TIMER_SCHEDULED, TIMER_PRECHECK):
                continue

            eff_start = float(t["start_ts"]) - int(t.get("pre_pad_min", 2)) * 60
            eff_end = float(t["end_ts"]) + int(t.get("post_pad_min", 5)) * 60

            if now >= eff_end:
                self._finish_timer(t, TIMER_SKIPPED, error="Missed start window")
                continue

            if st == TIMER_SCHEDULED and (eff_start - now) <= precheck_lead and now < eff_start:
                has_conflict, desc, src_type = self.mgr.detect_conflict(t)
                if has_conflict:
                    self.mgr.update_timer(t["id"], {"status": TIMER_PRECHECK})
                    self._raise_conflict_dialog(t, desc, src_type)
                    return

            if now >= eff_start:
                if self._pending_conflict_timer_id == t["id"]:
                    return
                has_conflict, desc, src_type = self.mgr.detect_conflict(t)
                if has_conflict:
                    default_act = get_setting("conflict_default_action", "prioritize_timer")
                    if st == TIMER_PRECHECK:
                        if default_act == "prioritize_current":
                            self._finish_timer(t, TIMER_SKIPPED, error="Skipped due to conflict")
                            continue
                        self._force_clear_for_timer()
                    else:
                        self.mgr.update_timer(t["id"], {"status": TIMER_PRECHECK})
                        self._raise_conflict_dialog(t, desc, src_type)
                        return

                self._start_timer_recording(t)
                return

    def _raise_conflict_dialog(self, timer, conflict_desc, src_type):
        if not HAS_ENIGMA or Notifications is None:
            return
        self._pending_conflict_timer_id = timer["id"]

        def _on_conflict_decision(use_timer=True):
            self._pending_conflict_timer_id = None
            if use_timer:
                self._force_clear_for_timer()
                self._start_timer_recording(timer)
            else:
                self._finish_timer(timer, TIMER_SKIPPED, error="User kept current task")

        from ..screens.conflict_dialog import ConflictDialog
        Notifications.AddNotificationWithCallback(
            _on_conflict_decision,
            ConflictDialog,
            timer,
            conflict_desc,
        )

    def _force_clear_for_timer(self):
        dq = DownloadQueueManager.get_instance()
        if dq.is_running() and not dq.is_paused():
            self._paused_queue_for_timer = True
            dq.pause_all(by_timer=True)

        pvr_mgr = LivePVRSessionManager.get_instance()
        if pvr_mgr.is_recording():
            pvr_mgr.stop_recording("TIMER_OVERRIDE")

        ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)

    def _start_timer_recording(self, timer):
        if not self.session:
            return
        pvr_mgr = LivePVRSessionManager.get_instance()
        self.mgr._active_timer_id = timer["id"]
        self.mgr.update_timer(timer["id"], {"status": TIMER_RECORDING, "error": ""})

        ok = pvr_mgr.start_live_recording(
            session=self.session,
            playlist=timer.get("playlist") or {},
            stream_url=timer.get("stream_url", ""),
            channel_name=timer.get("channel_name", "Timer Channel"),
            epg_title=timer.get("title", "Scheduled"),
            epg_description=timer.get("description", ""),
            category_name=timer.get("category_name", ""),
            channel_info={
                "channel_name": timer.get("channel_name"),
                "epg_title": timer.get("title"),
                "category_name": timer.get("category_name", ""),
            },
            is_timer=True,
            on_error=lambda code, msg: self.mgr.update_timer(timer["id"], {"error": "{}: {}".format(code, msg)}),
        )
        if ok and Notifications is not None:
            Notifications.AddNotification(
                MessageBox,
                "Scheduled Recording Started:\n{} - {}".format(timer.get("channel_name"), timer.get("title")),
                MessageBox.TYPE_INFO,
                timeout=5,
            )
        elif not ok:
            self._finish_timer(timer, TIMER_FAILED, error="Could not start StreamRecorder")

    def _finish_timer(self, timer, final_status, error=""):
        with self.mgr._lock:
            if self.mgr._active_timer_id == timer["id"]:
                self.mgr._active_timer_id = None

        rep = timer.get("repeat_mode", REPEAT_ONCE)
        if rep != REPEAT_ONCE and final_status in (TIMER_COMPLETED, TIMER_SKIPPED):
            ns, ne = _compute_next_occurrence(
                timer["start_ts"], timer["end_ts"], rep, timer.get("repeat_days", [])
            )
            if ns and ne:
                self.mgr.update_timer(timer["id"], {
                    "start_ts": ns,
                    "end_ts": ne,
                    "status": TIMER_SCHEDULED,
                    "error": "",
                })
            else:
                self.mgr.update_timer(timer["id"], {"status": final_status, "error": error})
        else:
            self.mgr.update_timer(timer["id"], {"status": final_status, "error": error})

        if self._paused_queue_for_timer:
            self._paused_queue_for_timer = False
            DownloadQueueManager.get_instance().resume_after_timer()