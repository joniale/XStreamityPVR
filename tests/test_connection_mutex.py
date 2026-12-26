# -*- coding: utf-8 -*-
"""Verify the 1-connection mutex fixes (no Enigma2 needed)."""
import sys, time, threading, types
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Minimal `requests` stub so stream_recorder imports outside Enigma2/venv
try:
    import requests  # noqa
except ImportError:
    _r = types.ModuleType("requests")
    class _Exc(Exception):
        pass
    for _n in ("RequestException", "exceptions", "ConnectionError", "Timeout", "ReadTimeout", "HTTPError"):
        setattr(_r, _n, _Exc)
    _r.Session = object
    _r.get = _r.post = lambda *a, **k: None
    sys.modules["requests"] = _r

from core.connection_manager import (
    ConnectionManager, STATE_LIVE_PLAYBACK, STATE_PVR_RECORDING, STATE_TIMER_RECORDING,
)
from core.stream_recorder import StreamRecorder

PLAYLIST = {
    "playlist_info": {"host": "http://example.tv", "username": "u", "name": "test"},
    "user_info": {"max_connections": "1", "active_cons": "0"},
}

def fresh():
    cm = ConnectionManager.get_instance()
    cm._active_tokens.clear()
    cm._pending_requests.clear()
    cm._cooldown_until = 0.0
    cm._dummy_mode = False
    return cm

results = []
def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name)

# --- 1) cancelled pending request must never be granted
cm = fresh()
g0 = {}
cm.acquire(STATE_LIVE_PLAYBACK, PLAYLIST, "live", callback_ok=lambda t: g0.__setitem__("t", t))
cm.release(g0["t"], apply_cooldown=True)
g1 = {}
req = cm.acquire(STATE_PVR_RECORDING, PLAYLIST, "REC", callback_ok=lambda t: g1.__setitem__("t", t))
check("acquire returns a cancellable handle", hasattr(req, "cancel"))
req.cancel()
time.sleep(2.0)
check("cancelled request never gets a token", "t" not in g1)
s = cm.get_status_summary()
check("no phantom tokens after cancel", s["active_count"] == 0 and s["pending_count"] == 0)

# --- 2) after cancel, the line is usable again immediately
g2 = {}
cm.acquire(STATE_LIVE_PLAYBACK, PLAYLIST, "live", callback_ok=lambda t: g2.__setitem__("t", t))
check("line reusable after cancelled request", "t" in g2)
cm.release(g2["t"], apply_cooldown=True)

# --- 3) uncancelled request still gets granted (normal path)
g3 = {}
cm.acquire(STATE_PVR_RECORDING, PLAYLIST, "REC", callback_ok=lambda t: g3.__setitem__("t", t))
time.sleep(1.9)
check("normal deferred request still granted", "t" in g3)
check("token active after grant", cm.get_status_summary()["active_count"] == 1)
cm.release(g3["t"], apply_cooldown=True)

# --- 4) entering Dummy Mode cancels deferred grants
g4 = {}
cm.acquire(STATE_PVR_RECORDING, PLAYLIST, "REC", callback_ok=lambda t: g4.__setitem__("t", t))
cm.enter_dummy_mode(keep_recordings=False)
time.sleep(1.9)
check("dummy mode cancelled deferred grant", "t" not in g4)
check("dummy mode left no active token", cm.get_status_summary()["active_count"] == 0)
cm.exit_dummy_mode()
cm._cooldown_until = 0.0

# --- 5) recorder: stop() during the cooldown cancels the whole start
import core.stream_recorder as _sr
_sr.get_hdd_free_gb = lambda *a, **k: 500.0   # Windows test host has no statvfs
cm = fresh()
rec_granted = []
rec = StreamRecorder(playlist=PLAYLIST, stream_url="http://x/live.ts", channel_name="Test",
                     on_started=lambda p: rec_granted.append(p))
g5 = {}
cm.acquire(STATE_LIVE_PLAYBACK, PLAYLIST, "live", callback_ok=lambda t: g5.__setitem__("t", t))
cm.release(g5["t"], apply_cooldown=True)  # 1.5s cooldown active
rec.start()
check("recorder reports pending start", rec.is_pending_start())
rec.stop(reason="USER_STOP")
time.sleep(2.0)
check("stopped recorder never started recording", not rec.is_recording)
check("stopped recorder started no thread", rec._thread is None)
check("no token leaked by stopped recorder", cm.get_status_summary()["active_count"] == 0)

# --- 6) late grant race: grant fires while stop() runs
cm = fresh()
rec2 = StreamRecorder(playlist=PLAYLIST, stream_url="http://x/live.ts", channel_name="Test2")
g6 = {}
cm.acquire(STATE_LIVE_PLAYBACK, PLAYLIST, "live", callback_ok=lambda t: g6.__setitem__("t", t))
cm.release(g6["t"], apply_cooldown=True)
rec2.start()
time.sleep(1.45)          # grant is about to fire
rec2.stop(reason="RACE")  # cancel right around the grant
time.sleep(1.2)
check("late-grant race leaves no token", cm.get_status_summary()["active_count"] == 0)
check("late-grant race leaves no recording", not rec2.is_recording)

# --- 7) normal path: an uncancelled pending recorder still starts, then releases cleanly
cm = fresh()
rec3 = StreamRecorder(playlist=PLAYLIST, stream_url="http://x/live.ts", channel_name="Test3")
g7 = {}
cm.acquire(STATE_LIVE_PLAYBACK, PLAYLIST, "live", callback_ok=lambda t: g7.__setitem__("t", t))
cm.release(g7["t"], apply_cooldown=True)
rec3.start()
time.sleep(2.2)
check("uncancelled recorder did start", rec3.is_recording or rec3._token is not None or not rec3.is_pending_start())
rec3.stop(reason="TEST_DONE")
time.sleep(1.0)
check("recorder stop released the line", cm.get_status_summary()["active_count"] == 0)

failed = [n for n, ok in results if not ok]
print("\n%d/%d passed" % (len(results) - len(failed), len(results)))
if failed:
    print("FAILED:", failed)
    sys.exit(1)
