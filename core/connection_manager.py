# -*- coding: utf-8 -*-
import threading
import time
import uuid

from .pvr_config import (
    get_playlist_active_connections,
    get_playlist_key,
    get_playlist_max_connections,
    get_setting,
    is_single_connection_enforced,
)

try:
    from enigma import eTimer
    import NavigationInstance
    HAS_ENIGMA = True
except ImportError:
    eTimer = None
    NavigationInstance = None
    HAS_ENIGMA = False


STATE_IDLE = "IDLE"
STATE_LIVE_PLAYBACK = "LIVE_PLAYBACK"
STATE_PVR_RECORDING = "PVR_RECORDING"
STATE_DOWNLOAD_QUEUE = "DOWNLOAD_QUEUE"
STATE_TIMER_RECORDING = "TIMER_RECORDING"
STATE_DUMMY_MODE = "DUMMY_MODE"


class ConnectionToken:
    def __init__(self, token_id, owner_type, playlist_key, description, stop_hook=None):
        self.token_id = token_id
        self.owner_type = owner_type
        self.playlist_key = playlist_key
        self.description = description
        self.stop_hook = stop_hook
        self.acquired_at = time.time()

    def to_dict(self):
        return {
            "token_id": self.token_id,
            "owner_type": self.owner_type,
            "playlist_key": self.playlist_key,
            "description": self.description,
            "acquired_at": self.acquired_at,
        }


class ConnectionManager:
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
        self._active_tokens = {}  # token_id -> ConnectionToken
        self._cooldown_until = 0.0
        self._dummy_mode = False
        self._pending_timers = []
        self._listeners = []

    def add_listener(self, fn):
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn):
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _notify_listeners(self):
        with self._lock:
            listeners = list(self._listeners)
            summary = self.get_status_summary()
        for fn in listeners:
            try:
                fn(summary)
            except Exception as e:
                print("[XStreamityPVR][ConnMgr] Listener error:", e)

    def is_dummy_mode(self):
        with self._lock:
            return self._dummy_mode

    def get_cooldown_remaining(self):
        with self._lock:
            rem = self._cooldown_until - time.monotonic()
            return max(0.0, rem)

    def check_external_iptv_service(self):
        """Detect if Enigma2 outside the plugin is currently playing an IPTV stream."""
        if not HAS_ENIGMA or NavigationInstance is None or NavigationInstance.instance is None:
            return None
        try:
            sref = NavigationInstance.instance.getCurrentlyPlayingServiceReference()
            if sref is None:
                return None
            ref_str = sref.toString()
            lower = ref_str.lower()
            # Exclude local loopback PVR tail stream (127.0.0.1) and local disk files
            if "127.0.0.1" in lower and "/stream.ts" in lower:
                return None
            if ":/" in ref_str and ("/media/" in ref_str or "/tmp/" in ref_str) and "http" not in lower:
                return None

            is_iptv = (
                "http%3a" in lower
                or "https%3a" in lower
                or "http://" in lower
                or "https://" in lower
                or "rtsp%3a" in lower
                or "rtmp%3a" in lower
                or ref_str.startswith("4097:")
                or ref_str.startswith("5001:")
                or ref_str.startswith("5002:")
            )
            if is_iptv:
                return ref_str
        except Exception as e:
            print("[XStreamityPVR][ConnMgr] check_external_iptv_service error:", e)
        return None

    def stop_external_enigma2_service(self):
        if not HAS_ENIGMA or NavigationInstance is None or NavigationInstance.instance is None:
            return False
        try:
            sref = NavigationInstance.instance.getCurrentlyPlayingServiceReference()
            if sref is not None:
                NavigationInstance.instance.stopService()
                return True
        except Exception as e:
            print("[XStreamityPVR][ConnMgr] stopService error:", e)
        return False

    def _schedule_delayed(self, delay_sec, fn):
        delay_ms = max(50, int(delay_sec * 1000) + 50)
        if HAS_ENIGMA and eTimer is not None:
            timer = eTimer()
            self._pending_timers.append(timer)

            def _fire():
                try:
                    if timer in self._pending_timers:
                        self._pending_timers.remove(timer)
                    timer.stop()
                except Exception:
                    pass
                fn()

            timer.callback.append(_fire)
            timer.start(delay_ms, True)
        else:
            t = threading.Timer(delay_sec + 0.05, fn)
            t.daemon = True
            t.start()

    def get_allowed_slots(self, playlist, owner_type):
        if is_single_connection_enforced(playlist):
            return 1
        max_cons = get_playlist_max_connections(playlist)
        if owner_type == STATE_DOWNLOAD_QUEUE:
            cfg_dl = int(get_setting("download_concurrent_multi", 1) or 1)
            return min(max_cons, max(1, cfg_dl))
        return max_cons

    def check_availability(self, playlist, owner_type, allow_in_dummy=False):
        with self._lock:
            if self._dummy_mode and not allow_in_dummy:
                return False, "DUMMY_MODE_ACTIVE", {
                    "message": "Dummy Channel Mode active (0 connections)."
                }

            single = is_single_connection_enforced(playlist)
            allowed = self.get_allowed_slots(playlist, owner_type)

            if single and len(self._active_tokens) >= 1:
                first = next(iter(self._active_tokens.values()))
                return False, "INTERNAL_BUSY", first.to_dict()

            if not single and len(self._active_tokens) >= allowed:
                first = next(iter(self._active_tokens.values()))
                return False, "SLOTS_FULL", first.to_dict()

            if single:
                ext = self.check_external_iptv_service()
                if ext:
                    return False, "EXTERNAL_ENIGMA2_IPTV", {"service_ref": ext}

            return True, "OK", {}

    def acquire(
        self,
        owner_type,
        playlist,
        description,
        callback_ok,
        callback_busy=None,
        stop_hook=None,
        allow_in_dummy=False,
    ):
        with self._lock:
            ok, reason, details = self.check_availability(
                playlist, owner_type, allow_in_dummy=allow_in_dummy
            )
            if not ok:
                if callback_busy:
                    callback_busy(reason, details)
                return False

            single = is_single_connection_enforced(playlist)
            cooldown = self.get_cooldown_remaining() if single else 0.0
            pkey = get_playlist_key(playlist)

            def _grant():
                with self._lock:
                    ok2, reason2, details2 = self.check_availability(
                        playlist, owner_type, allow_in_dummy=allow_in_dummy
                    )
                    if not ok2:
                        if callback_busy:
                            callback_busy(reason2, details2)
                        return
                    token = ConnectionToken(
                        token_id=str(uuid.uuid4())[:8],
                        owner_type=owner_type,
                        playlist_key=pkey,
                        description=description,
                        stop_hook=stop_hook,
                    )
                    self._active_tokens[token.token_id] = token
                    self._notify_listeners()
                callback_ok(token)

            if cooldown > 0.0:
                print(
                    "[XStreamityPVR][ConnMgr] Waiting courtesy delay: {:.2f}s for {}".format(
                        cooldown, owner_type
                    )
                )
                self._schedule_delayed(cooldown, _grant)
            else:
                _grant()
            return True

    def release(self, token_or_id, apply_cooldown=True):
        with self._lock:
            tid = token_or_id.token_id if isinstance(token_or_id, ConnectionToken) else token_or_id
            removed = self._active_tokens.pop(tid, None)
            if removed is not None and apply_cooldown:
                delay = float(get_setting("release_delay_sec", 1.5) or 1.5)
                if delay > 0:
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)
            self._notify_listeners()
            return removed is not None

    def force_release_all(self, stop_external=True, apply_cooldown=True, keep_recordings=False):
        with self._lock:
            all_tokens = list(self._active_tokens.values())
            if keep_recordings:
                tokens_to_stop = [
                    t for t in all_tokens
                    if t.owner_type not in (STATE_PVR_RECORDING, STATE_TIMER_RECORDING)
                ]
                self._active_tokens = {
                    t.token_id: t for t in all_tokens
                    if t.owner_type in (STATE_PVR_RECORDING, STATE_TIMER_RECORDING)
                }
            else:
                tokens_to_stop = all_tokens
                self._active_tokens.clear()

            if tokens_to_stop and apply_cooldown:
                delay = float(get_setting("release_delay_sec", 1.5) or 1.5)
                if delay > 0:
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)

        for tok in tokens_to_stop:
            if tok.stop_hook:
                try:
                    tok.stop_hook()
                except Exception as e:
                    print("[XStreamityPVR][ConnMgr] stop_hook error {}: {}".format(tok.owner_type, e))

        if stop_external:
            self.stop_external_enigma2_service()

        self._notify_listeners()
        return len(tokens_to_stop)

    def enter_dummy_mode(self, keep_recordings=False):
        with self._lock:
            self._dummy_mode = True
        stopped = self.force_release_all(
            stop_external=True,
            apply_cooldown=True,
            keep_recordings=keep_recordings,
        )
        self._notify_listeners()
        return stopped

    def exit_dummy_mode(self):
        with self._lock:
            self._dummy_mode = False
        self._notify_listeners()

    def get_playlist_connection_info(self, playlist):
        return {
            "max_connections": get_playlist_max_connections(playlist),
            "active_cons": get_playlist_active_connections(playlist),
            "single_enforced": is_single_connection_enforced(playlist),
        }

    def get_status_summary(self):
        with self._lock:
            tokens = [t.to_dict() for t in self._active_tokens.values()]
            if self._dummy_mode and not tokens:
                state = STATE_DUMMY_MODE
            elif tokens:
                state = tokens[0]["owner_type"]
            else:
                state = STATE_IDLE
            return {
                "state": state,
                "dummy_mode": self._dummy_mode,
                "active_count": len(tokens),
                "tokens": tokens,
                "cooldown_remaining": round(self.get_cooldown_remaining(), 2),
                "external_iptv": self.check_external_iptv_service(),
            }