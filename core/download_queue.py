# -*- coding: utf-8 -*-
import json
import os
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime

import requests

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from .connection_manager import ConnectionManager, STATE_DOWNLOAD_QUEUE
from .pvr_config import (
    ETC_DIR,
    HDD_MOVIE_DIR,
    PVR_ROOT_DIR,
    QUEUE_FILE,
    atomic_write_json,
    get_hdd_free_gb,
    get_setting,
    is_single_connection_enforced,
)
from .stream_recorder import find_ts_sync_offset, sanitize_filename, write_ts_meta

try:
    from enigma import eTimer
    HAS_ENIGMA = True
except ImportError:
    eTimer = None
    HAS_ENIGMA = False

STATUS_PENDING = "pending"
STATUS_DOWNLOADING = "downloading"
STATUS_PAUSED = "paused"
STATUS_PAUSED_TIMER = "paused_by_timer"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

LEGACY_DOWNLOADS_FILE = os.path.join(ETC_DIR, "downloads2.json")


def extract_season_label(episode_title, season_hint=""):
    """Extract normalized 'Season XX' folder name from season metadata or episode title."""
    for src in (str(season_hint or "").strip(), str(episode_title or "").strip()):
        if not src:
            continue
        if src.isdigit():
            return "Season {:02d}".format(int(src))
        m = re.search(r"(?:season|staffel|temporada|s)\s*0*(\d{1,2})\b", src, re.IGNORECASE)
        if m:
            return "Season {:02d}".format(int(m.group(1)))
        m2 = re.search(r"\b0*(\d{1,2})x\d+\b", src, re.IGNORECASE)
        if m2:
            return "Season {:02d}".format(int(m2.group(1)))
    return ""


def make_dated_collision_path(filepath):
    """Append _YYYYMMDD_HHMMSS suffix before extension to prevent overwriting existing files."""
    root, ext = os.path.splitext(filepath)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = "{}_{}{}".format(root, stamp, ext)
    idx = 2
    while os.path.exists(candidate):
        candidate = "{}_{}_{}{}".format(root, stamp, idx, ext)
        idx += 1
    return candidate


def fetch_remote_content_length(url, timeout=(10, 12)):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/145.0.0.0 Safari/537.36"}
    size_val = 0
    try:
        r = requests.head(url, headers=headers, allow_redirects=True, timeout=timeout, verify=False)
        cl = r.headers.get("content-length")
        if cl and cl.isdigit():
            size_val = int(cl)
        r.close()
    except Exception:
        pass

    if size_val <= 0:
        r = requests.get(url, headers=headers, stream=True, timeout=timeout, verify=False)
        try:
            cl = r.headers.get("content-length")
            if cl and cl.isdigit():
                size_val = int(cl)
            else:
                cr = r.headers.get("Content-Range", "")
                if "/" in cr:
                    tail = cr.split("/")[-1].strip()
                    if tail.isdigit():
                        size_val = int(tail)
        finally:
            r.close()
    return size_val


class DownloadQueueManager:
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
        self._items = []
        self._running = False
        self._paused = False
        self._probing = False
        self._standby_on_finish = False
        self._current_item_id = None
        self._current_token = None
        self._stop_current_event = threading.Event()
        self._active_resp = None
        self._active_proc = None
        self._worker_thread = None
        self._listeners = []
        self._ui_timers = []
        self._load()
        self.import_legacy_downloads()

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
                print("[XStreamityPVR][Queue] Listener error:", e)

    def _load(self):
        with self._lock:
            if not os.path.isfile(QUEUE_FILE):
                self._items = []
                return
            try:
                with open(QUEUE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for item in data:
                        if item.get("status") == STATUS_DOWNLOADING:
                            item["status"] = STATUS_PENDING
                    self._items = data
            except Exception as e:
                print("[XStreamityPVR][Queue] Error loading queue.json:", e)
                self._items = []

    def _save(self):
        with self._lock:
            atomic_write_json(QUEUE_FILE, self._items)

    def import_legacy_downloads(self):
        if not os.path.isfile(LEGACY_DOWNLOADS_FILE) or os.path.getsize(LEGACY_DOWNLOADS_FILE) == 0:
            return 0
        imported = 0
        try:
            with open(LEGACY_DOWNLOADS_FILE, "r", encoding="utf-8", errors="ignore") as f:
                legacy = json.load(f)
            if not isinstance(legacy, list):
                return 0
            with self._lock:
                existing_urls = {x.get("url") for x in self._items}
                for row in legacy:
                    if not isinstance(row, list) or len(row) < 3:
                        continue
                    url = str(row[2]).strip()
                    if not url or url in existing_urls:
                        continue
                    raw_type = str(row[0]).lower()
                    dtype = "catchup" if "catch" in raw_type else ("series" if "ser" in raw_type else "vod")
                    title = str(row[1]).strip()
                    raw_state = str(row[3]) if len(row) > 3 else ""
                    status = STATUS_COMPLETED if raw_state == "Downloaded" else STATUS_PENDING
                    total_bytes = int(float(row[5] or 0)) if len(row) > 5 else 0
                    desc = str(row[6]) if len(row) > 6 else ""
                    duration = int(float(row[7] or 0)) if len(row) > 7 and str(row[7]).replace(".", "").isdigit() else 0
                    channel = str(row[8]) if len(row) > 8 else ""
                    filepath = self.build_target_filepath(dtype, title, url, channel=channel, description=desc)
                    downloaded = os.path.getsize(filepath) if os.path.isfile(filepath) else 0
                    self._items.append({
                        "id": str(uuid.uuid4())[:10],
                        "dtype": dtype,
                        "title": title,
                        "channel": channel,
                        "category_name": "",
                        "series_name": "",
                        "season": "",
                        "year": "",
                        "resolution": "",
                        "estimated_bytes": 0,
                        "description": desc,
                        "date_str": "",
                        "duration": duration,
                        "url": url,
                        "filepath": filepath,
                        "overwrite": False,
                        "playlist": {},
                        "status": status,
                        "total_bytes": total_bytes,
                        "downloaded_bytes": downloaded,
                        "speed_bps": 0,
                        "eta_sec": 0,
                        "error": "",
                        "created_at": time.time(),
                    })
                    existing_urls.add(url)
                    imported += 1
                if imported:
                    self._save()
        except Exception as e:
            print("[XStreamityPVR][Queue] Legacy import error:", e)
        return imported

    def get_items(self):
        with self._lock:
            return [dict(x) for x in self._items]

    def is_running(self):
        with self._lock:
            return self._running

    def is_paused(self):
        with self._lock:
            return self._paused

    def is_probing(self):
        with self._lock:
            return self._probing

    def get_standby_on_finish(self):
        with self._lock:
            return self._standby_on_finish

    def set_standby_on_finish(self, enabled):
        with self._lock:
            self._standby_on_finish = bool(enabled)
        self._notify()

    def get_download_dir(self):
        return get_setting("download_dir", get_setting("record_dir", PVR_ROOT_DIR)) or PVR_ROOT_DIR

    def build_target_filepath(
        self,
        dtype,
        title,
        url,
        channel="",
        date_str="",
        category_name="",
        series_name="",
        season="",
        year="",
        description="",
        container_ext="",
        target_dir=None,
    ):
        base_dir = target_dir or self.get_download_dir()
        cat_clean = sanitize_filename(category_name) if category_name and str(category_name).strip() else ""
        yr_clean = str(year or "").strip()

        if dtype == "series":
            s_name_clean = sanitize_filename(series_name) if series_name and str(series_name).strip() else ""
            ep_clean = sanitize_filename(title)
            season_folder = extract_season_label(title, season)

            parts = [base_dir, "Series"]
            if cat_clean:
                parts.append(cat_clean)
            if s_name_clean:
                parts.append(s_name_clean)
            if season_folder:
                parts.append(season_folder)
            dest_dir = os.path.join(*parts)

            if s_name_clean and not ep_clean.lower().startswith(s_name_clean.lower()):
                base = "{} - {}".format(s_name_clean, ep_clean)
            else:
                base = ep_clean

            if re.match(r"^(?:S\d+[EeFf]\d+|E?\d+)$", ep_clean, re.IGNORECASE) and description:
                first_line = str(description).splitlines()[0].strip()
                if first_line and len(first_line) > 3:
                    extra = sanitize_filename(first_line[:45])
                    if extra and extra.lower() not in base.lower():
                        base = "{} - {}".format(base, extra)

            if yr_clean and yr_clean not in base:
                base = "{} ({})".format(base, yr_clean)

            ext = self._detect_ext(url, container_ext=container_ext, default=".mp4")

        elif dtype == "catchup":
            dest_dir = os.path.join(base_dir, "CatchUp")
            clean_title = sanitize_filename(title)
            clean_ch = sanitize_filename(channel) if channel else ""
            prefix = sanitize_filename(date_str) if date_str else ""
            name_parts = []
            if prefix:
                name_parts.append(prefix)
            if cat_clean:
                name_parts.append("[{}]".format(cat_clean))
            if clean_ch:
                name_parts.append(clean_ch)
            name_parts.append(clean_title)
            base = " - ".join(name_parts) if name_parts else clean_title
            ext = ".ts"

        else:
            dest_dir = os.path.join(base_dir, "Movies", cat_clean) if cat_clean else os.path.join(base_dir, "Movies")
            base = sanitize_filename(title)
            if yr_clean and yr_clean not in base:
                base = "{} ({})".format(base, yr_clean)
            ext = self._detect_ext(url, container_ext=container_ext, default=".mp4")

        return os.path.join(dest_dir, base + ext)

    def _detect_ext(self, url, container_ext="", default=".mp4"):
        if container_ext:
            ce = str(container_ext).strip().lower().lstrip(".")
            if ce in ("mkv", "mp4", "avi", "ts", "m4v"):
                return "." + ce
        lower_url = str(url).split("?")[0].lower()
        for candidate_ext in (".mkv", ".mp4", ".avi", ".ts", ".m4v"):
            if lower_url.endswith(candidate_ext):
                return candidate_ext
        return default

    def find_existing_on_hdd(self, filepath):
        matches = []
        candidates = [filepath]
        root_alt = os.path.join(HDD_MOVIE_DIR, os.path.basename(filepath))
        if root_alt not in candidates:
            candidates.append(root_alt)
        for p in candidates:
            if os.path.isfile(p) and os.path.getsize(p) > 0:
                matches.append(p)
        return matches

    def resolve_entry_filepath(self, entry):
        if entry.get("filepath"):
            return entry["filepath"]
        return self.build_target_filepath(
            entry.get("dtype", "vod"),
            entry.get("title", "Untitled"),
            entry.get("url", ""),
            channel=entry.get("channel", ""),
            date_str=entry.get("date_str", ""),
            category_name=entry.get("category_name", ""),
            series_name=entry.get("series_name", ""),
            season=entry.get("season", ""),
            year=entry.get("year", ""),
            description=entry.get("description", ""),
            container_ext=entry.get("container_ext", ""),
        )

    def enqueue(self, entries, playlist, auto_start=False, auto_probe_sizes=True):
        added = 0
        with self._lock:
            existing_urls = {
                x.get("url")
                for x in self._items
                if x.get("status") in (STATUS_PENDING, STATUS_DOWNLOADING, STATUS_PAUSED, STATUS_PAUSED_TIMER)
            }
            for e in entries:
                url = str(e.get("url", "")).strip()
                if not url or url in existing_urls:
                    continue
                dtype = e.get("dtype", "vod")
                title = str(e.get("title", "Untitled")).strip()
                channel = str(e.get("channel", "")).strip()
                date_str = str(e.get("date_str", "")).strip()
                filepath = self.resolve_entry_filepath(e)
                overwrite = bool(e.get("overwrite", False))
                downloaded = 0 if overwrite else (os.path.getsize(filepath) if os.path.isfile(filepath) else 0)
                item = {
                    "id": str(uuid.uuid4())[:10],
                    "dtype": dtype,
                    "title": title,
                    "channel": channel,
                    "category_name": str(e.get("category_name", "")).strip(),
                    "series_name": str(e.get("series_name", "")).strip(),
                    "season": str(e.get("season", "")).strip(),
                    "year": str(e.get("year", "")).strip(),
                    "resolution": str(e.get("resolution", "")).strip(),
                    "estimated_bytes": int(e.get("estimated_bytes", 0) or 0),
                    "description": str(e.get("description", "")).strip(),
                    "date_str": date_str,
                    "duration": int(e.get("duration", 0) or 0),
                    "url": url,
                    "filepath": filepath,
                    "overwrite": overwrite,
                    "playlist": playlist or {},
                    "status": STATUS_PENDING,
                    "total_bytes": int(e.get("total_bytes", 0) or 0),
                    "downloaded_bytes": downloaded,
                    "speed_bps": 0,
                    "eta_sec": 0,
                    "error": "",
                    "created_at": time.time(),
                }
                self._items.append(item)
                existing_urls.add(url)
                added += 1
            if added:
                self._save()

        self._notify()
        if auto_start and added:
            self.start_queue()
        elif auto_probe_sizes and added:
            cm = ConnectionManager.get_instance()
            summary = cm.get_status_summary()
            if summary.get("active_count", 0) == 0 and not summary.get("external_iptv") and not cm.is_dummy_mode():
                self.probe_missing_sizes_async()
        return added

    def start_queue(self):
        with self._lock:
            if self._running and not self._paused:
                return True
            self._paused = False
            for it in self._items:
                if it["status"] in (STATUS_PAUSED, STATUS_PAUSED_TIMER, STATUS_FAILED):
                    it["status"] = STATUS_PENDING
                    it["error"] = ""
            self._save()
            if not self._running:
                self._running = True
                self._worker_thread = threading.Thread(target=self._queue_loop, daemon=True)
                self._worker_thread.start()
        self._notify()
        return True

    def pause_all(self, by_timer=False):
        with self._lock:
            self._paused = True
            self._stop_current_event.set()
            target_status = STATUS_PAUSED_TIMER if by_timer else STATUS_PAUSED
            for it in self._items:
                if it["status"] == STATUS_DOWNLOADING:
                    it["status"] = target_status
            self._save()
        self._force_close_io()
        self._notify()

    def resume_after_timer(self):
        with self._lock:
            has_paused_timer = any(it["status"] == STATUS_PAUSED_TIMER for it in self._items)
        if has_paused_timer:
            self.start_queue()

    def cancel_current(self):
        with self._lock:
            if self._current_item_id:
                for it in self._items:
                    if it["id"] == self._current_item_id:
                        it["status"] = STATUS_CANCELLED
                        it["error"] = "Cancelled by user"
                        break
                self._save()
            self._stop_current_event.set()
        self._force_close_io()
        self._notify()

    def remove_item(self, item_id, delete_file=False):
        filepath_to_delete = None
        with self._lock:
            if item_id == self._current_item_id:
                return False
            for it in self._items:
                if it["id"] == item_id:
                    filepath_to_delete = it.get("filepath")
                    break
            self._items = [it for it in self._items if it["id"] != item_id]
            self._save()

        if delete_file and filepath_to_delete:
            for ext in ("", ".meta", ".ap", ".sc", ".cuts", ".eit"):
                p = filepath_to_delete + ext
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except Exception as e:
                        print("[XStreamityPVR][Queue] File delete error {}: {}".format(p, e))

        self._notify()
        return True

    def move_item(self, item_id, direction):
        with self._lock:
            idx = next((i for i, x in enumerate(self._items) if x["id"] == item_id), None)
            if idx is None:
                return None
            new_idx = idx + direction
            if new_idx < 0 or new_idx >= len(self._items):
                return None
            if self._items[idx]["status"] == STATUS_DOWNLOADING or self._items[new_idx]["status"] == STATUS_DOWNLOADING:
                return None
            self._items[idx], self._items[new_idx] = self._items[new_idx], self._items[idx]
            self._save()
        self._notify()
        return new_idx

    def move_to_top(self, item_id):
        with self._lock:
            idx = next((i for i, x in enumerate(self._items) if x["id"] == item_id), None)
            if idx is None or self._items[idx]["status"] == STATUS_DOWNLOADING:
                return None
            target_idx = 0
            while target_idx < len(self._items) and self._items[target_idx]["status"] == STATUS_DOWNLOADING:
                target_idx += 1
            if idx == target_idx:
                return target_idx
            item = self._items.pop(idx)
            if idx < target_idx:
                target_idx -= 1
            self._items.insert(target_idx, item)
            self._save()
        self._notify()
        return target_idx

    def move_to_bottom(self, item_id):
        with self._lock:
            idx = next((i for i, x in enumerate(self._items) if x["id"] == item_id), None)
            if idx is None or self._items[idx]["status"] == STATUS_DOWNLOADING:
                return None
            if idx == len(self._items) - 1:
                return idx
            item = self._items.pop(idx)
            self._items.append(item)
            self._save()
            new_idx = len(self._items) - 1
        self._notify()
        return new_idx

    def prioritize_now(self, item_id):
        def _worker():
            with self._lock:
                idx = next((i for i, x in enumerate(self._items) if x["id"] == item_id), None)
                if idx is None:
                    return
                cur_id = self._current_item_id
                if cur_id == item_id:
                    return
                item = self._items.pop(idx)
                item["status"] = STATUS_PENDING
                item["error"] = ""
                self._items.insert(0, item)
                if cur_id:
                    for it in self._items:
                        if it["id"] == cur_id:
                            it["status"] = STATUS_PENDING
                            it["error"] = "Paused by priority switch"
                            break
                self._paused = False
                self._stop_current_event.set()
                self._save()

            self._force_close_io()
            for _ in range(30):
                with self._lock:
                    if not self._running:
                        break
                time.sleep(0.15)
            self.start_queue()

        threading.Thread(target=_worker, daemon=True).start()

    def sort_items(self):
        order = {
            STATUS_DOWNLOADING: 0,
            STATUS_PENDING: 1,
            STATUS_PAUSED_TIMER: 2,
            STATUS_PAUSED: 3,
            STATUS_FAILED: 4,
            STATUS_CANCELLED: 5,
            STATUS_COMPLETED: 6,
        }
        with self._lock:
            self._items.sort(key=lambda x: order.get(x.get("status"), 99))
            self._save()
        self._notify()

    def clear_finished(self):
        with self._lock:
            self._items = [
                it for it in self._items
                if it["status"] not in (STATUS_COMPLETED, STATUS_CANCELLED, STATUS_FAILED)
            ]
            self._save()
        self._notify()

    def probe_missing_sizes_async(self, on_done=None):
        with self._lock:
            if self._probing or self._running:
                return
            self._probing = True

        def _worker():
            cm = ConnectionManager.get_instance()
            try:
                with self._lock:
                    targets = [
                        (it["id"], it["url"], it.get("playlist", {}))
                        for it in self._items
                        if int(it.get("total_bytes", 0) or 0) <= 0
                        and int(it.get("estimated_bytes", 0) or 0) <= 0
                        and it["status"] in (STATUS_PENDING, STATUS_PAUSED, STATUS_PAUSED_TIMER)
                    ]
                for item_id, url, playlist in targets:
                    with self._lock:
                        if self._running:
                            break
                    ok, _, _ = cm.check_availability(playlist, STATE_DOWNLOAD_QUEUE)
                    if not ok:
                        break
                    tok, _ = self._acquire_sync(playlist, "Probe size")
                    if tok is None:
                        break
                    try:
                        size_val = fetch_remote_content_length(url)
                        if size_val > 0:
                            with self._lock:
                                for it in self._items:
                                    if it["id"] == item_id:
                                        it["total_bytes"] = size_val
                                        break
                                self._save()
                    except Exception as e:
                        print("[XStreamityPVR][Queue] Size probe error:", e)
                    finally:
                        cm.release(tok, apply_cooldown=True)
                    if is_single_connection_enforced(playlist):
                        delay = float(get_setting("release_delay_sec", 1.5) or 1.5)
                        time.sleep(delay + 0.1)
            finally:
                with self._lock:
                    self._probing = False
                self._notify()
                if on_done:
                    on_done()

        threading.Thread(target=_worker, daemon=True).start()

    def _force_close_io(self):
        with self._lock:
            resp = self._active_resp
            proc = self._active_proc
            self._active_resp = None
            self._active_proc = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _acquire_sync(self, playlist, desc):
        cm = ConnectionManager.get_instance()
        ev = threading.Event()
        result = {"token": None, "reason": None}
        state = {"cancelled": False}

        def _ok(tok):
            if state["cancelled"]:
                # Request was abandoned while waiting for the courtesy cooldown: give the slot back
                cm.release(tok, apply_cooldown=True)
                return
            result["token"] = tok
            ev.set()

        def _busy(reason, details):
            result["reason"] = reason
            ev.set()

        started = cm.acquire(
            STATE_DOWNLOAD_QUEUE,
            playlist,
            desc,
            callback_ok=_ok,
            callback_busy=_busy,
            stop_hook=lambda: self.pause_all(by_timer=False),
        )
        if not started and not ev.is_set():
            return None, "BUSY"
        ev.wait(10.0)
        if not ev.is_set():
            state["cancelled"] = True
            try:
                started.cancel()
            except Exception:
                pass
            return None, "TIMEOUT"
        tok = result["token"]
        if tok is not None and self._paused:
            cm.release(tok, apply_cooldown=True)
            return None, "PAUSED"
        return tok, result["reason"]

    def _queue_loop(self):
        cm = ConnectionManager.get_instance()
        try:
            while True:
                with self._lock:
                    if self._paused:
                        self._running = False
                        break
                    nxt = next((it for it in self._items if it["status"] == STATUS_PENDING), None)
                    if nxt is None:
                        self._running = False
                        break
                    item_id = nxt["id"]
                    playlist = nxt.get("playlist", {})
                    title = nxt["title"]
                    self._current_item_id = item_id
                    self._stop_current_event.clear()

                min_free = float(get_setting("min_free_gb", 2.0) or 2.0)
                if get_hdd_free_gb(self.get_download_dir()) < min_free:
                    with self._lock:
                        for it in self._items:
                            if it["id"] == item_id:
                                it["status"] = STATUS_FAILED
                                it["error"] = "Low disk space (< {} GB)".format(min_free)
                        self._paused = True
                        self._running = False
                        self._current_item_id = None
                        self._save()
                    self._notify()
                    break

                tok, busy_reason = self._acquire_sync(playlist, "Queue: " + title)
                if tok is None:
                    with self._lock:
                        for it in self._items:
                            if it["id"] == item_id:
                                it["status"] = STATUS_PAUSED
                                it["error"] = "Line busy ({})".format(busy_reason)
                        self._paused = True
                        self._running = False
                        self._current_item_id = None
                        self._save()
                    self._notify()
                    break

                with self._lock:
                    self._current_token = tok
                    for it in self._items:
                        if it["id"] == item_id:
                            it["status"] = STATUS_DOWNLOADING
                            it["error"] = ""
                            break
                    self._save()
                self._notify()

                try:
                    self._download_item(item_id)
                finally:
                    cm.release(tok, apply_cooldown=True)
                    with self._lock:
                        self._current_token = None
                        self._current_item_id = None
                    self._notify()

            with self._lock:
                do_standby = self._standby_on_finish and not self._paused and not any(
                    it["status"] in (STATUS_PENDING, STATUS_PAUSED, STATUS_PAUSED_TIMER) for it in self._items
                )
            if do_standby:
                self._trigger_standby()
        finally:
            with self._lock:
                self._running = False
                self._current_item_id = None
            self._notify()

    def _download_item(self, item_id):
        with self._lock:
            item = next((x for x in self._items if x["id"] == item_id), None)
            if not item:
                return
            url = item["url"]
            filepath = item["filepath"]
            dtype = item["dtype"]
            title = item["title"]
            channel = item.get("channel", "")
            cat_name = item.get("category_name", "")
            series_name = item.get("series_name", "")
            year = item.get("year", "")
            date_str = item.get("date_str", "")
            desc = item.get("description", "")
            duration = item.get("duration", 0)
            overwrite = bool(item.get("overwrite", False))
            prev_downloaded = int(item.get("downloaded_bytes", 0) or 0)

            if os.path.isfile(filepath) and os.path.getsize(filepath) > 0:
                if overwrite and prev_downloaded == 0:
                    try:
                        os.remove(filepath)
                    except Exception:
                        pass
                elif prev_downloaded == 0 and not item.get("resuming", False):
                    filepath = make_dated_collision_path(filepath)
                    item["filepath"] = filepath
                    self._save()

            item["resuming"] = True

        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        cat_prefix = "[{}] ".format(cat_name) if cat_name else ""
        if dtype == "catchup":
            date_part = "{} - ".format(date_str) if date_str else ""
            meta_title = "{}{}{}{} - {}".format(date_part, cat_prefix, channel, (" - " if channel else ""), title)
        else:
            base_name = "{} - {}".format(series_name, title) if (series_name and not title.lower().startswith(series_name.lower())) else title
            yr_part = " ({})".format(year) if (year and year not in base_name) else ""
            meta_title = "{}{}{}".format(cat_prefix, base_name, yr_part)

        meta_desc = "{}{} | {}".format(cat_prefix, channel or dtype.upper(), desc).strip(" |")
        write_ts_meta(filepath, meta_title, channel, meta_desc, duration_sec=int(duration or 0) * 60, filesize=0)

        lower = url.split("?")[0].lower()
        if dtype == "catchup" and (lower.endswith(".m3u8") or "/m3u8" in lower):
            self._download_hls_ffmpeg(item_id, url, filepath, meta_title, channel, meta_desc, duration)
            return

        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/145.0.0.0 Safari/537.36"}
        max_retries = 4
        attempt = 0

        while not self._stop_current_event.is_set():
            attempt += 1
            existing_size = os.path.getsize(filepath) if os.path.isfile(filepath) else 0
            req_headers = dict(headers)
            if existing_size > 0 and dtype != "catchup":
                req_headers["Range"] = "bytes={}-".format(existing_size)

            try:
                sess = requests.Session()
                resp = sess.get(url, headers=req_headers, stream=True, timeout=(12, 20), verify=False)
                with self._lock:
                    self._active_resp = resp

                if resp.status_code >= 400:
                    code = resp.status_code
                    resp.close()
                    sess.close()
                    if code == 416 and existing_size > 0:
                        self._mark_completed(item_id, filepath, dtype, meta_title, channel, meta_desc, duration, existing_size)
                        return
                    raise IOError("HTTP {}".format(code))

                append_mode = resp.status_code == 206 and existing_size > 0
                if not append_mode:
                    existing_size = 0

                content_len = resp.headers.get("Content-Length")
                total_bytes = existing_size + int(content_len) if content_len and content_len.isdigit() else 0

                mode = "ab" if append_mode else "wb"
                downloaded = existing_size
                t_window = time.monotonic()
                b_window = 0
                last_ui = time.monotonic()
                need_sync = dtype == "catchup"

                with open(filepath, mode, buffering=131072) as out_f:
                    for chunk in resp.iter_content(chunk_size=131072):
                        if self._stop_current_event.is_set():
                            break
                        if not chunk:
                            continue
                        if need_sync:
                            offset = find_ts_sync_offset(chunk)
                            chunk = chunk[offset:]
                            need_sync = False
                            if not chunk:
                                continue
                        out_f.write(chunk)
                        n = len(chunk)
                        downloaded += n
                        b_window += n

                        now_m = time.monotonic()
                        if now_m - last_ui >= 1.0:
                            out_f.flush()
                            dt = max(0.1, now_m - t_window)
                            speed = b_window / dt
                            eta = int((total_bytes - downloaded) / speed) if (total_bytes > downloaded and speed > 0) else 0
                            t_window = now_m
                            b_window = 0
                            last_ui = now_m
                            self._update_progress(item_id, downloaded, total_bytes, speed, eta)

                            if get_hdd_free_gb(self.get_download_dir()) < float(get_setting("min_free_gb", 2.0) or 2.0):
                                raise IOError("Low disk space (< min_free_gb)")

                resp.close()
                sess.close()
                with self._lock:
                    self._active_resp = None

                if self._stop_current_event.is_set():
                    self._update_progress(item_id, downloaded, total_bytes, 0, 0)
                    return

                if total_bytes > 0 and downloaded < total_bytes and dtype != "catchup":
                    raise EOFError("Incomplete download ({}/{})".format(downloaded, total_bytes))

                self._mark_completed(item_id, filepath, dtype, meta_title, channel, meta_desc, duration, downloaded)
                return

            except Exception as e:
                with self._lock:
                    self._active_resp = None
                if self._stop_current_event.is_set():
                    return
                if attempt >= max_retries:
                    with self._lock:
                        for it in self._items:
                            if it["id"] == item_id:
                                it["status"] = STATUS_FAILED
                                it["error"] = str(e)
                        self._save()
                    return
                self._stop_current_event.wait(min(6.0, 1.5 * attempt))

    def _download_hls_ffmpeg(self, item_id, url, filepath, title, channel, desc, duration):
        cmd = [
            "ffmpeg", "-y", "-loglevel", "warning",
            "-rw_timeout", "15000000",
            "-i", url, "-c", "copy", "-f", "mpegts", filepath,
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with self._lock:
            self._active_proc = proc
        t0 = time.monotonic()
        while not self._stop_current_event.is_set():
            ret = proc.poll()
            sz = os.path.getsize(filepath) if os.path.isfile(filepath) else 0
            dt = max(1.0, time.monotonic() - t0)
            self._update_progress(item_id, sz, 0, sz / dt, 0)
            if ret is not None:
                if ret == 0 and sz > 0:
                    self._mark_completed(item_id, filepath, "catchup", title, channel, desc, duration, sz)
                else:
                    with self._lock:
                        for it in self._items:
                            if it["id"] == item_id:
                                it["status"] = STATUS_FAILED
                                it["error"] = "ffmpeg exit {}".format(ret)
                        self._save()
                return
            self._stop_current_event.wait(1.5)
        self._force_close_io()

    def _update_progress(self, item_id, downloaded, total, speed, eta):
        with self._lock:
            for it in self._items:
                if it["id"] == item_id:
                    it["downloaded_bytes"] = int(downloaded)
                    it["total_bytes"] = int(total)
                    it["speed_bps"] = float(speed)
                    it["eta_sec"] = int(eta)
                    break
        self._notify()

    def _mark_completed(self, item_id, filepath, dtype, title, channel, desc, duration, size_bytes):
        dur_sec = int(duration or 0) * 60
        write_ts_meta(filepath, title, channel, desc, duration_sec=dur_sec, filesize=size_bytes)
        auto_remove = bool(get_setting("auto_remove_completed_queue", False))
        with self._lock:
            if auto_remove:
                self._items = [it for it in self._items if it["id"] != item_id]
            else:
                for it in self._items:
                    if it["id"] == item_id:
                        it["status"] = STATUS_COMPLETED
                        it["downloaded_bytes"] = int(size_bytes)
                        if it["total_bytes"] <= 0:
                            it["total_bytes"] = int(size_bytes)
                        it["speed_bps"] = 0
                        it["eta_sec"] = 0
                        break
            self._save()

    def _trigger_standby(self):
        if not HAS_ENIGMA or eTimer is None:
            return
        timer = eTimer()
        self._ui_timers.append(timer)

        def _go():
            try:
                if timer in self._ui_timers:
                    self._ui_timers.remove(timer)
                timer.stop()
                from Screens import Standby
                import Tools.Notifications as Notifications
                Notifications.AddNotification(Standby.Standby)
            except Exception as e:
                print("[XStreamityPVR][Queue] Auto-standby error:", e)

        timer.callback.append(_go)
        timer.start(200, True)