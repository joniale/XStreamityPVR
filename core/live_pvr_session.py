# -*- coding: utf-8 -*-
import http.server
import os
import socketserver
import threading
import time
from urllib.parse import parse_qs, urlparse

from .pvr_config import get_setting
from .stream_recorder import StreamRecorder, TS_SYNC_BYTE

try:
    from enigma import eServiceReference, eTimer
    HAS_ENIGMA = True
except ImportError:
    eServiceReference = None
    eTimer = None
    HAS_ENIGMA = False


def _resolve_servicetype(playlist, stream_url):
    pi = (playlist or {}).get("player_info") or {}
    stype = str(pi.get("livetype") or "4097").strip()
    url_low = str(stream_url or "").split("?")[0].lower()
    if url_low.endswith(".m3u8") and stype == "1":
        stype = "4097"
    if stype not in ("1", "4097", "5001", "5002", "8193"):
        stype = "4097"
    return stype


class _ReusableThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class LocalGrowingTSServer:
    """
    Loopback HTTP server (127.0.0.1) that tails a growing .ts file without
    emitting premature EOF while StreamRecorder is still writing to disk.
    Uses 0 external IPTV connections.
    """

    def __init__(self, session_mgr):
        self.session_mgr = session_mgr
        self._server = None
        self._thread = None
        self.port = 0

    def start(self):
        if self._server is not None:
            return self.port

        mgr = self.session_mgr

        class TailHandler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                rec = mgr.get_active_recorder()
                fpath = rec.filepath if rec else mgr.last_filepath
                if not fpath or not os.path.isfile(fpath):
                    self.send_error(404, "Recording file not found")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Accept-Ranges", "none")
                self.send_header("Cache-Control", "no-cache, no-store")
                self.send_header("Connection", "close")
                self.end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                start_byte = 0
                try:
                    start_byte = max(0, int(qs.get("start_byte", ["0"])[0]))
                except Exception:
                    start_byte = 0

                rec = mgr.get_active_recorder()
                fpath = rec.filepath if rec else mgr.last_filepath
                if not fpath or not os.path.isfile(fpath):
                    self.send_error(404, "Recording file not found")
                    return

                fsize_init = os.path.getsize(fpath)
                print(
                    "[XStreamityPVR][TailServer] GET start_byte={} file_size={} path={}".format(
                        start_byte, fsize_init, os.path.basename(fpath)
                    )
                )

                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Accept-Ranges", "none")
                self.send_header("Cache-Control", "no-cache, no-store")
                self.send_header("Connection", "close")
                self.end_headers()

                sent = 0
                t0 = time.monotonic()
                effective_start = 0
                try:
                    with open(fpath, "rb") as f:
                        if start_byte > 0:
                            fsize = os.path.getsize(fpath)
                            seek_pos = min(start_byte, max(0, fsize - 188 * 20))
                            f.seek(seek_pos)
                            probe = f.read(188 * 3)
                            aligned = 0
                            for i in range(max(0, len(probe) - 376)):
                                if probe[i] == TS_SYNC_BYTE and probe[i + 188] == TS_SYNC_BYTE:
                                    aligned = i
                                    break
                            effective_start = seek_pos + aligned
                            f.seek(effective_start)
                        else:
                            f.seek(0)

                        mgr.last_served_bytes = effective_start

                        while not mgr.is_shutting_down():
                            chunk = f.read(65536)
                            if chunk:
                                self.wfile.write(chunk)
                                self.wfile.flush()
                                sent += len(chunk)
                                mgr.last_served_bytes = effective_start + sent
                            else:
                                active_rec = mgr.get_active_recorder()
                                if active_rec is not None and active_rec.is_recording:
                                    time.sleep(0.12)
                                else:
                                    tail = f.read(65536)
                                    if tail:
                                        self.wfile.write(tail)
                                        self.wfile.flush()
                                        sent += len(tail)
                                        mgr.last_served_bytes = effective_start + sent
                                    break
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    print(
                        "[XStreamityPVR][TailServer] Closed after sent={} bytes (start={}, dt={:.1f}s)".format(
                            sent, effective_start, time.monotonic() - t0
                        )
                    )

            def log_message(self, format, *args):
                pass

        self._server = _ReusableThreadingHTTPServer(("127.0.0.1", 0), TailHandler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self):
        srv = self._server
        self._server = None
        self.port = 0
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass


class LivePVRSessionManager:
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
        self._recorder = None
        self._ts_server = LocalGrowingTSServer(self)
        self._shutting_down = False
        self._rec_indicator_ctrl = None
        self._resume_timer = None
        self.last_filepath = ""
        self.last_stream_url = ""
        self.last_channel_name = ""
        self.last_servicetype = "4097"
        self.last_service_ref = ""
        self.last_served_bytes = 0
        self.channel_info = {}
        self.playlist = {}
        self._pending_max_dur_minutes = None
        self._pending_error = None
        self._external_on_error = None
        self._external_on_stopped = None

    def is_shutting_down(self):
        return self._shutting_down

    def ensure_indicator(self, session):
        from ..screens.rec_indicator import RecIndicatorController
        with self._lock:
            if self._rec_indicator_ctrl is None or self._rec_indicator_ctrl.session != session:
                self._rec_indicator_ctrl = RecIndicatorController(session, self)
            self._rec_indicator_ctrl.start()

    def is_recording(self):
        with self._lock:
            rec = self._recorder
        if rec is None:
            return False
        try:
            return bool(rec.is_active())
        except AttributeError:
            return bool(rec.is_recording)

    def get_active_recorder(self):
        with self._lock:
            return self._recorder

    def get_local_stream_url(self, start_byte=0):
        port = self._ts_server.start()
        return "http://127.0.0.1:{}/stream.ts?start_byte={}&t={}".format(
            port, int(max(0, start_byte)), int(time.time() * 1000)
        )

    def _build_recorded_sref(self):
        if not HAS_ENIGMA or eServiceReference is None:
            return None
        # Prefer exact original Enigma2/bouquet service ref (preserves EPG, picon and bouquet identity)
        if self.last_service_ref:
            try:
                low = self.last_service_ref.lower()
                if "http" in low or self.last_service_ref.startswith(("1:", "4097:", "5001:", "5002:", "8193:")):
                    sref = eServiceReference(self.last_service_ref)
                    if self.last_channel_name:
                        sref.setName(self.last_channel_name)
                    return sref
            except Exception as e:
                print("[XStreamityPVR][Session] Failed to parse last_service_ref:", e)
        if not self.last_stream_url:
            return None
        try:
            sref = eServiceReference(int(self.last_servicetype or 4097), 0, self.last_stream_url)
            if self.last_channel_name:
                sref.setName(self.last_channel_name)
            return sref
        except Exception as e:
            print("[XStreamityPVR][Session] Failed to build recorded sref:", e)
            return None

    def cancel_pending_resume(self):
        if self._resume_timer is not None:
            try:
                self._resume_timer.stop()
            except Exception:
                pass
            self._resume_timer = None

    def _schedule_play_sref(self, session, sref, delay_sec=None):
        """Must be called on the Enigma2 main thread."""
        if not HAS_ENIGMA or eTimer is None or session is None or sref is None:
            return False

        self.cancel_pending_resume()
        if delay_sec is None:
            delay_sec = float(get_setting("release_delay_sec", 1.5) or 1.5)
        delay_ms = max(150, int(float(delay_sec) * 1000))

        self._resume_timer = eTimer()

        def _fire():
            self.cancel_pending_resume()
            # Never open a live stream if a new recording or dummy mode started in the meantime
            if self.is_recording():
                return
            try:
                from .connection_manager import ConnectionManager
                if ConnectionManager.get_instance().is_dummy_mode():
                    return
            except Exception:
                pass
            try:
                print("[XStreamityPVR][Session] Resuming service ref:", sref.toString())
                session.nav.playService(sref)
                nowref = session.nav.getCurrentlyPlayingServiceReference() or sref
                ref_str = nowref.toString()
                from .. import xstreamity_globals as glob
                glob.currentPlayingServiceRef = nowref
                glob.currentPlayingServiceRefString = ref_str
                glob.newPlayingServiceRef = nowref
                glob.newPlayingServiceRefString = ref_str
            except Exception as e:
                print("[XStreamityPVR][Session] playService error:", e)

        self._resume_timer.callback.append(_fire)
        self._resume_timer.start(delay_ms, True)
        return True

    def resume_recorded_channel(self, session, delay_sec=None):
        """Return playback to the exact channel (and EPG identity) that was being recorded."""
        sref = self._build_recorded_sref()
        if sref is None:
            return False
        return self._schedule_play_sref(session, sref, delay_sec=delay_sec)

    def play_service_after_delay(self, session, ref_str, delay_sec=None):
        """Tune to a specific service reference (e.g. after zapping away from a recording)."""
        if not HAS_ENIGMA or eServiceReference is None or not ref_str:
            return False
        try:
            sref = eServiceReference(str(ref_str))
        except Exception:
            return False
        return self._schedule_play_sref(session, sref, delay_sec=delay_sec)

    def consume_max_duration_alert(self):
        with self._lock:
            val = self._pending_max_dur_minutes
            self._pending_max_dur_minutes = None
            return val

    def consume_error_alert(self):
        with self._lock:
            val = self._pending_error
            self._pending_error = None
            return val

    def start_live_recording(
        self,
        session,
        playlist,
        stream_url,
        channel_name,
        epg_title="",
        epg_description="",
        category_name="",
        channel_info=None,
        user_agent=None,
        is_timer=False,
        on_started=None,
        on_error=None,
        on_stopped=None,
        callback_busy=None,
    ):
        self.ensure_indicator(session)
        with self._lock:
            if self._recorder is not None and self._recorder.is_recording:
                if callback_busy:
                    callback_busy("ALREADY_RECORDING", {"channel": self.channel_info.get("channel_name", "")})
                return False
            if self._recorder is not None and self._recorder.is_pending_start():
                # Drop a stale start that never got the line (still waiting for the cooldown)
                try:
                    self._recorder.stop(reason="SUPERSEDED")
                except Exception:
                    pass
                self._recorder = None

            self.cancel_pending_resume()
            self._shutting_down = False
            self._pending_max_dur_minutes = None
            self._pending_error = None
            self.playlist = playlist or {}
            self.channel_info = dict(channel_info or {})
            self.channel_info.setdefault("channel_name", channel_name)
            self.channel_info.setdefault("epg_title", epg_title)
            self.channel_info.setdefault("category_name", category_name)
            self.last_stream_url = str(stream_url or "").strip()
            self.last_channel_name = str(channel_name or "").strip()
            self.last_servicetype = _resolve_servicetype(playlist, stream_url)
            self.last_service_ref = str(self.channel_info.get("service_ref", "") or "").strip()
            self.last_served_bytes = 0
            self._external_on_error = on_error
            self._external_on_stopped = on_stopped

            def _wrapped_started(fpath):
                self.last_filepath = fpath
                if on_started:
                    on_started(fpath)

            def _wrapped_error(code, msg):
                with self._lock:
                    self._pending_error = (code, msg)
                if self._external_on_error:
                    self._external_on_error(code, msg)

            def _wrapped_max_dur(mins):
                with self._lock:
                    self._pending_max_dur_minutes = int(mins)

            def _wrapped_stopped(reason, fpath, elapsed, bytes_w):
                with self._lock:
                    self._recorder = None
                if self._external_on_stopped:
                    self._external_on_stopped(reason, fpath, elapsed, bytes_w)

            self._recorder = StreamRecorder(
                playlist=playlist,
                stream_url=stream_url,
                channel_name=channel_name,
                epg_title=epg_title,
                epg_description=epg_description,
                category_name=category_name,
                is_timer=is_timer,
                user_agent=user_agent,
                max_minutes=int(get_setting("max_record_minutes", 180) or 180),
                on_started=_wrapped_started,
                on_error=_wrapped_error,
                on_stopped=_wrapped_stopped,
                on_max_duration_reached=_wrapped_max_dur,
            )

        self._ts_server.start()
        return self._recorder.start(callback_busy=callback_busy)

    def extend_recording_minutes(self, extra_minutes=60):
        with self._lock:
            if self._recorder is not None:
                self._recorder.extend_max_duration(extra_minutes)

    def stop_recording(self, reason="USER_STOP"):
        with self._lock:
            rec = self._recorder
        if rec is not None:
            rec.stop(reason=reason)

    def get_stats(self):
        with self._lock:
            rec = self._recorder
        if rec is not None:
            return rec.get_stats()
        return {
            "is_recording": False,
            "filepath": self.last_filepath,
            "channel": self.channel_info.get("channel_name", ""),
            "category": self.channel_info.get("category_name", ""),
            "title": self.channel_info.get("epg_title", ""),
            "elapsed_sec": 0,
            "bytes_written": 0,
            "mb_written": 0.0,
            "reconnects": 0,
            "stop_reason": None,
        }