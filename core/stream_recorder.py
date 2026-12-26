# -*- coding: utf-8 -*-
import os
import re
import subprocess
import threading
import time
from datetime import datetime

import requests

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from .connection_manager import (
    ConnectionManager,
    STATE_PVR_RECORDING,
    STATE_TIMER_RECORDING,
)
from .pvr_config import (
    PVR_ROOT_DIR,
    get_hdd_free_gb,
    get_setting,
)

TS_PACKET_SIZE = 188
TS_SYNC_BYTE = 0x47


def sanitize_filename(name):
    if not name:
        return "Untitled"
    text = str(name).strip()
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:100] or "Untitled"


def build_recording_filepath(channel_name, epg_title="", category_name="", record_dir=None, start_dt=None):
    target_dir = record_dir or get_setting("record_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR
    os.makedirs(target_dir, exist_ok=True)
    dt = start_dt or datetime.now()
    ts_prefix = dt.strftime("%Y%m%d_%H%M")
    cat_clean = sanitize_filename(category_name) if category_name and str(category_name).strip() else ""
    ch_clean = sanitize_filename(channel_name)
    title_clean = sanitize_filename(epg_title) if epg_title and str(epg_title).strip() else ""

    parts = [ts_prefix]
    if cat_clean:
        parts.append("[{}]".format(cat_clean))
    parts.append(ch_clean)
    if title_clean:
        parts.append(title_clean)

    base = " - ".join(parts)
    candidate = os.path.join(target_dir, base + ".ts")
    idx = 2
    while os.path.exists(candidate):
        candidate = os.path.join(target_dir, "{} ({}).ts".format(base, idx))
        idx += 1
    return candidate


def format_live_meta_title(start_ts, category_name, channel_name, epg_title):
    style = get_setting("meta_title_style", "epg_first")
    ch = str(channel_name or "IPTV").strip()
    epg = str(epg_title or "").strip()
    if style == "epg_first":
        if epg:
            return "{} - {}".format(epg, ch)
        return ch

    dt_str = datetime.fromtimestamp(float(start_ts or time.time())).strftime("%Y%m%d_%H%M")
    parts = [dt_str]
    if category_name and str(category_name).strip():
        parts.append("[{}]".format(str(category_name).strip()))
    parts.append(ch)
    if epg:
        parts.append(epg)
    return " - ".join(parts)


def write_ts_meta(ts_filepath, title, channel_name, description="", start_ts=None, duration_sec=0, filesize=None):
    meta_path = ts_filepath + ".meta"
    try:
        if filesize is None and os.path.isfile(ts_filepath):
            filesize = os.path.getsize(ts_filepath)
        filesize = int(filesize or 0)
        start_int = int(start_ts or time.time())
        pts_len = int(max(0, duration_sec) * 90000)
        display_title = str(title or channel_name or os.path.basename(ts_filepath)).replace("\n", " ").strip()
        desc_line = str(description or channel_name or "").replace("\n", " ").strip()
        lines = [
            "1:0:1:0:0:0:0:0:0:0:",
            display_title,
            desc_line,
            str(start_int),
            "XStreamityPVR",
            str(pts_len),
            str(filesize),
            "",
        ]
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        return meta_path
    except Exception as e:
        print("[XStreamityPVR][Recorder] Error writing .meta:", e)
        return None


def find_ts_sync_offset(chunk):
    length = len(chunk)
    for i in range(min(length, TS_PACKET_SIZE * 3)):
        if chunk[i] == TS_SYNC_BYTE:
            if i + TS_PACKET_SIZE < length and chunk[i + TS_PACKET_SIZE] != TS_SYNC_BYTE:
                continue
            if i + TS_PACKET_SIZE * 2 < length and chunk[i + TS_PACKET_SIZE * 2] != TS_SYNC_BYTE:
                continue
            return i
    return 0


class StreamRecorder:
    def __init__(
        self,
        playlist,
        stream_url,
        channel_name,
        epg_title="",
        epg_description="",
        category_name="",
        is_timer=False,
        user_agent=None,
        max_minutes=None,
        on_started=None,
        on_progress=None,
        on_error=None,
        on_stopped=None,
        on_max_duration_reached=None,
    ):
        self.playlist = playlist
        self.stream_url = str(stream_url)
        self.channel_name = str(channel_name or "IPTV Channel")
        self.epg_title = str(epg_title or "").strip()
        self.epg_description = str(epg_description or "").strip()
        self.category_name = str(category_name or "").strip()
        self.is_timer = bool(is_timer)
        self.user_agent = user_agent or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/145.0.0.0 Safari/537.36"

        self.max_minutes = int(max_minutes if max_minutes is not None else get_setting("max_record_minutes", 180))
        self.min_free_gb = float(get_setting("min_free_gb", 2.0) or 2.0)
        self.max_reconnects = int(get_setting("max_reconnect_attempts", 8) or 8)
        self.compression_mode = str(get_setting("live_record_compression", "copy") or "copy")

        self.on_started = on_started
        self.on_progress = on_progress
        self.on_error = on_error
        self.on_stopped = on_stopped
        self.on_max_duration_reached = on_max_duration_reached

        self.conn_mgr = ConnectionManager.get_instance()
        self._token = None
        self._request = None
        self._cancelled = False
        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()

        self._active_resp = None
        self._active_proc = None

        self.filepath = None
        self.start_time = 0.0
        self.bytes_written = 0
        self.reconnect_count = 0
        self.is_recording = False
        self.stop_reason = None
        self._max_duration_notified = False
        self._first_byte_event = threading.Event()

    def start(self, callback_busy=None):
        free_gb = get_hdd_free_gb()
        if free_gb < self.min_free_gb:
            msg = "Insufficient space on /media/hdd ({:.2f} GB free < {:.2f} GB required).".format(
                free_gb, self.min_free_gb
            )
            if self.on_error:
                self.on_error("DISK_FULL", msg)
            return False

        owner_type = STATE_TIMER_RECORDING if self.is_timer else STATE_PVR_RECORDING
        desc = "REC: {} - {}".format(self.channel_name, self.epg_title or "Live")

        with self._lock:
            self._cancelled = False

        result = self.conn_mgr.acquire(
            owner_type=owner_type,
            playlist=self.playlist,
            description=desc,
            callback_ok=self._on_token_acquired,
            callback_busy=callback_busy,
            stop_hook=self.stop,
            allow_in_dummy=self.is_timer,
        )
        if result:
            with self._lock:
                self._request = result
        return result

    def is_pending_start(self):
        """True while the start is accepted but still waiting for the courtesy cooldown."""
        with self._lock:
            return (
                self._token is None
                and self._request is not None
                and not self._cancelled
                and self._request.is_pending
            )

    def is_active(self):
        with self._lock:
            return bool(self.is_recording) or (
                self._token is None
                and self._request is not None
                and not self._cancelled
                and self._request.is_pending
            )

    def _meta_fields(self):
        meta_title = format_live_meta_title(self.start_time, self.category_name, self.channel_name, self.epg_title)
        dt_str = datetime.fromtimestamp(float(self.start_time or time.time())).strftime("%Y%m%d_%H%M")
        cat_tag = "[{}] ".format(self.category_name) if self.category_name else ""
        meta_desc = "{} | {}{}".format(dt_str, cat_tag, self.channel_name)
        if self.epg_title:
            meta_desc = "{} - {}".format(meta_desc, self.epg_title)
        if self.epg_description:
            meta_desc = "{} | {}".format(meta_desc, self.epg_description)
        return meta_title, meta_desc

    def _on_token_acquired(self, token):
        with self._lock:
            self._request = None
            if self._cancelled:
                # Stop/cancel arrived while the courtesy cooldown was running: give the line back
                # instead of opening a stream nobody asked for anymore.
                self.conn_mgr.release(token, apply_cooldown=True)
                print("[XStreamityPVR][Recorder] Late grant dropped (start was cancelled)")
                return
            self._token = token
            self._stop_event.clear()
            self._first_byte_event.clear()
            self.start_time = time.time()
            self.bytes_written = 0
            self.reconnect_count = 0
            self.stop_reason = None
            self._max_duration_notified = False
            self.filepath = build_recording_filepath(
                self.channel_name,
                self.epg_title,
                category_name=self.category_name,
                start_dt=datetime.fromtimestamp(self.start_time),
            )
            meta_title, meta_desc = self._meta_fields()
            write_ts_meta(
                self.filepath,
                meta_title,
                self.channel_name,
                meta_desc,
                start_ts=self.start_time,
                duration_sec=0,
                filesize=0,
            )
            self.is_recording = True

        self._thread = threading.Thread(target=self._record_loop, daemon=True)
        self._thread.start()

        if self.on_started:
            try:
                self.on_started(self.filepath)
            except Exception as e:
                print("[XStreamityPVR][Recorder] Error in on_started:", e)

    def extend_max_duration(self, extra_minutes=60):
        with self._lock:
            self.max_minutes += int(extra_minutes)
            self._max_duration_notified = False
        print("[XStreamityPVR][Recorder] Limit extended to {} min".format(self.max_minutes))

    def get_elapsed_seconds(self):
        if not self.start_time:
            return 0
        return max(0, int(time.time() - self.start_time))

    def get_stats(self):
        with self._lock:
            elapsed = self.get_elapsed_seconds()
            mb = self.bytes_written / (1024.0 * 1024.0)
            return {
                "is_recording": self.is_recording,
                "filepath": self.filepath,
                "channel": self.channel_name,
                "category": self.category_name,
                "title": self.epg_title or self.channel_name,
                "elapsed_sec": elapsed,
                "bytes_written": self.bytes_written,
                "mb_written": mb,
                "reconnects": self.reconnect_count,
                "stop_reason": self.stop_reason,
                "free_gb": get_hdd_free_gb(),
            }

    def _is_hls(self):
        lower = self.stream_url.lower().split("?")[0]
        return lower.endswith(".m3u8") or "/m3u8" in lower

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
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop(self, reason="USER_STOP"):
        pending_req = None
        with self._lock:
            if not self.is_recording and self._token is None:
                # Start still deferred by the courtesy cooldown: cancel it so it never grabs the line
                self._cancelled = True
                self.stop_reason = reason
                pending_req = self._request
                self._request = None
                if pending_req is None:
                    return
            else:
                if self.stop_reason is None:
                    self.stop_reason = reason
                self._stop_event.set()

        if pending_req is not None:
            pending_req.cancel()
            print("[XStreamityPVR][Recorder] Cancelled pending start ({})".format(reason))
            return

        self._force_close_io()

        if self._thread and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=4.0)

        self._finalize()

    def _finalize(self):
        with self._lock:
            was_recording = self.is_recording
            self.is_recording = False
            tok = self._token
            self._token = None
            self._request = None
            fpath = self.filepath
            elapsed = self.get_elapsed_seconds()
            reason = self.stop_reason or "FINISHED"

        if fpath and os.path.isfile(fpath):
            meta_title, meta_desc = self._meta_fields()
            write_ts_meta(
                fpath,
                meta_title,
                self.channel_name,
                meta_desc,
                start_ts=self.start_time,
                duration_sec=elapsed,
                filesize=os.path.getsize(fpath),
            )

        if tok is not None:
            self.conn_mgr.release(tok, apply_cooldown=True)

        if was_recording and self.on_stopped:
            try:
                self.on_stopped(reason, fpath, elapsed, self.bytes_written)
            except Exception as e:
                print("[XStreamityPVR][Recorder] Error in on_stopped:", e)

    def _check_safety_limits(self):
        free_gb = get_hdd_free_gb()
        if free_gb < self.min_free_gb:
            self.stop_reason = "DISK_FULL"
            self._stop_event.set()
            if self.on_error:
                self.on_error("DISK_FULL", "Disk almost full ({:.2f} GB). Recording stopped.".format(free_gb))
            return False

        if self.max_minutes > 0:
            elapsed_min = self.get_elapsed_seconds() / 60.0
            if elapsed_min >= self.max_minutes and not self._max_duration_notified:
                self._max_duration_notified = True
                if self.on_max_duration_reached:
                    try:
                        self.on_max_duration_reached(self.max_minutes)
                    except Exception as e:
                        print("[XStreamityPVR][Recorder] Error in on_max_duration_reached:", e)
        return True

    def _record_loop(self):
        if self._is_hls() or self.compression_mode != "copy":
            self._record_ffmpeg()
            return

        headers = {"User-Agent": self.user_agent, "Connection": "close"}
        attempts = 0
        last_check = time.monotonic()

        try:
            with open(self.filepath, "ab", buffering=65536) as out_f:
                while not self._stop_event.is_set():
                    try:
                        sess = requests.Session()
                        resp = sess.get(
                            self.stream_url,
                            headers=headers,
                            stream=True,
                            timeout=(10, 15),
                            verify=False,
                        )
                        with self._lock:
                            self._active_resp = resp

                        if resp.status_code >= 400:
                            code = resp.status_code
                            resp.close()
                            sess.close()
                            msg = "IPTV server returned HTTP {}".format(code)
                            print("[XStreamityPVR][Recorder]", msg)
                            if self.bytes_written == 0:
                                self.stop_reason = "HTTP_{}".format(code)
                                if self.on_error:
                                    self.on_error(self.stop_reason, msg)
                                break
                            raise IOError(msg)

                        need_sync = True
                        for chunk in resp.iter_content(chunk_size=65536):
                            if self._stop_event.is_set():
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
                            with self._lock:
                                self.bytes_written += len(chunk)
                            self._first_byte_event.set()
                            attempts = 0

                            now_m = time.monotonic()
                            if now_m - last_check >= 10.0:
                                out_f.flush()
                                last_check = now_m
                                if not self._check_safety_limits():
                                    break
                                if self.on_progress:
                                    self.on_progress(self.get_stats())

                        resp.close()
                        sess.close()
                        with self._lock:
                            self._active_resp = None

                        if self._stop_event.is_set():
                            break
                        raise EOFError("HTTP stream closed unexpectedly (EOF).")

                    except Exception as e:
                        if self._stop_event.is_set():
                            break
                        attempts += 1
                        with self._lock:
                            self.reconnect_count += 1
                        print("[XStreamityPVR][Recorder] Drop/error ({}/{}): {}".format(attempts, self.max_reconnects, e))

                        if self.bytes_written == 0 and attempts >= 2:
                            self.stop_reason = "STREAM_DEAD"
                            if self.on_error:
                                self.on_error("STREAM_DEAD", str(e))
                            break

                        if attempts > self.max_reconnects:
                            self.stop_reason = "MAX_RECONNECTS"
                            if self.on_error:
                                self.on_error("MAX_RECONNECTS", "Maximum reconnect attempts exceeded.")
                            break

                        backoff = min(8.0, 1.5 * attempts)
                        self._stop_event.wait(backoff)
        finally:
            self._force_close_io()
            if not self._stop_event.is_set():
                self._finalize()

    def _record_ffmpeg(self):
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel", "warning",
            "-user_agent", self.user_agent,
            "-rw_timeout", "15000000",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-i", self.stream_url,
        ]
        if self.compression_mode == "strip_tracks":
            cmd.extend(["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"])
        elif self.compression_mode == "x264_720p25":
            cmd.extend([
                "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", "scale=-2:720", "-r", "25",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                "-c:a", "copy",
            ])
        elif self.compression_mode == "x264_480p25":
            cmd.extend([
                "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", "scale=-2:480", "-r", "25",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-c:a", "copy",
            ])
        else:
            cmd.extend(["-c", "copy"])

        cmd.extend(["-f", "mpegts", self.filepath])

        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            with self._lock:
                self._active_proc = proc

            while not self._stop_event.is_set():
                ret = proc.poll()
                if os.path.isfile(self.filepath):
                    sz = os.path.getsize(self.filepath)
                    with self._lock:
                        self.bytes_written = sz
                    if sz > 0:
                        self._first_byte_event.set()
                if not self._check_safety_limits():
                    break
                if self.on_progress:
                    self.on_progress(self.get_stats())
                if ret is not None:
                    if self.bytes_written == 0 and self.on_error:
                        err = proc.stderr.read().decode("utf-8", errors="ignore")[-300:]
                        self.stop_reason = "FFMPEG_ERROR"
                        self.on_error("FFMPEG_ERROR", err or "ffmpeg exited with no data.")
                    break
                self._stop_event.wait(2.0)
        finally:
            self._force_close_io()
            if not self._stop_event.is_set():
                self._finalize()