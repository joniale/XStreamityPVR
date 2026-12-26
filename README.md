# XStreamityPVR

An advanced **Enigma2 / OpenViX PVR, Buffer-Record-Play, EPG Scheduler & Sequential Download Orchestrator** forked from **X-Streamity** by **KiddaC** (GNU GPL v3.0), engineered specifically for IPTV accounts limited to **1 Single Simultaneous Connection** (and fully compatible with multi-connection subscriptions).

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Enigma2%20%2F%20OpenViX%206.9-orange.svg)]()
[![Python](https://img.shields.io/badge/Python-3.14-green.svg)]()

---

## Key Features

### 1-Connection Mutex Engine (`ConnectionManager`)
* **Strict connection arbitration:** Prevents provider bans and stream freezes by ensuring two simultaneous HTTP IPTV streams are never opened in single-connection mode.
* **Smart detection & per-playlist overrides:** Reads `user_info.max_connections` / `active_cons` from `player_api.php`, with per-playlist mode in *Playlist Settings* (`Auto` / `Always Single` / `Disabled`).
* **Courtesy socket release delay:** Enforces a configurable delay (default `1.5 s`) between closing one socket and opening the next.
* **Cancellable Pending Grants (v1.1.8):** A start that is accepted but still waiting for the courtesy delay is tracked and can be cancelled. Stopping a recording, zapping away, entering Dummy Mode or pausing the download queue during the wait drops the request, so a cancelled start can never grab the line afterwards (no phantom tokens, no orphan streams, no double connections on a 1-connection panel).

### Buffer-Record-Play for Live TV (Watch + Record on 1 Connection)
* **12s+ Countdown Buffer:** Closes active streams cleanly, starts a single resilient HTTP MPEG-TS recording to `/media/hdd/movie/pvrstreamity/`, verifies stream health and `0x47` TS sync headers, then launches local playback from the **growing `.ts` file** (`PVRPlayerScreen` via loopback tailing server — zero premature EOF at 12s).
* **Full local controls:** Pause/Resume, Seek (`-30s`/`+30s`, `-2m`/`+2m`), jump to live edge (`0`), and clear local PVR InfoBar.
* **Permanent `● REC` Pilot:** Floating indicator across all screens showing elapsed time and MB written.
* **Safety Guards:**
  * **Zap / Exit / Plugin-Close Guard:** Intercepts channel zapping, player exit, plugin exit, and accidental external OpenViX IPTV bouquet playback while recording, offering: Cancel, Stop & Exit, or Keep Recording in Background (Safe Mode / Standby).
  * **Anti-Forget Max Duration Guard:** Configurable limit (default `180 min`) with a 60s confirmation dialog (auto-stops safely if unanswered).
  * **Auto-Reconnect & Disk Guard:** Exponential-backoff HTTP reconnection with 188-byte TS alignment on network drops, plus automatic stop if HDD free space drops below threshold (default `2.0 GB`).
  * **Smart Naming & `.meta`:** Saves `YYYYMMDD_HHMM - [Category] - Channel - EPG_Title.ts` + Enigma2 `.ts.meta` (configurable `Program - Channel` or `Full Dated` display style for OpenViX MovieList).
  * **Optional Experimental Live Compression:** Original `.ts` copy (default, 0% CPU), lossless extra-track strip (`ffmpeg -c copy`), or experimental CPU transcode presets.

### Smart Sequential Download Queue (VOD / Series / Catch-Up)
* **Batch Multi-Select:** Select multiple VOD movies, Series episodes (showing instant Duration, Resolution `1080p/4K`, Year & bitrate-estimated size), or Catch-Up programs directly into the queue.
* **Live Priority Controls:** `[1]` Move to Top (Next), `[2 / CH+]` Move Up, `[8 / CH-]` Move Down, `[9]` Bottom, and `[YELLOW] -> Prioritize & Download NOW` (pauses current download preserving HTTP `Range` bytes).
* **Organized Disk Layout:** `pvrstreamity/Series/<Category>/<Series Name>/Season XX/`, `pvrstreamity/Movies/<Category>/`, `pvrstreamity/CatchUp/`.
* **Pre-Enqueue Duplicate Protection:** Scans HDD before queueing to prompt Overwrite / Keep Both (dated suffix) / Skip, plus optional **Auto-remove completed items from queue** and **Standby on finish**.

### Global EPG Search, Recurring Timers, AutoTimers & Conflict Resolution
* **EPG Global Search (`EPGSearchScreen`):** Searches local USB EPG JSON across visible categories only, with multi-selection scheduling and overlap warnings.
* **Recurring & Manual Timers (`timers.json`):** Supports *Once, Daily, Weekly, Mon-Fri, Custom Weekdays*, pre/post padding, and background `TimerDaemon` (`WHERE_SESSIONSTART` / `WHERE_AUTOSTART`).
* **AutoTimer Rules (`autotimers.json`):** Keyword + optional channel filter rules evaluated automatically after EPG updates or on demand.
* **Conflict Resolution:** Pre-checks 60s before start; shows 30s modal `ConflictDialog` and automatically pauses/resumes Download Queue around scheduled timers.

### [Experimental] OpenViX Bouquet IPTV Interceptor (`openvix_hook.py`)
* Opt-in runtime hook (disabled by default in *PVR Settings*, zero OpenViX flash files modified, 100% reversible) that intercepts native `REC` and `RecordTimer` events on OpenViX IPTV bouquets (`4097:` / `5001:` / `5002:` / `http://`) while leaving Satellite DVB-S2 and TDT untouched.

### Dummy Channel Mode & Native Recordings Browser
* **Dummy Channel Mode (0 Connections / SSH):** Stops all streams so your IPTV line is 100% free for SSH downloads or standby waiting, displaying countdown to the next scheduled timer.
* **1-Click Fullscreen Return in Live TV:** Press `[1]` / `[Long-GREEN]` / `[SUBTITLE]` from any Live category or channel list to jump back fullscreen to the channel playing in the top-left preview window.
* **Recordings (HDD):** Launches OpenViX native `MovieSelection` directly in `pvrstreamity/` with full subfolder navigation.

---

## Tested Hardware & Environment
* **Receiver:** Vu+ Solo 4K (ARMv7l)
* **Image:** OpenViX 6.9 (Kernel 3.14.28, Python 3.14.7)
* **Dependencies:** `python3-requests`, `ffmpeg` (8.1.2)

---

## Installation (`.ipk` Release or Manual)

1. Download the latest `.ipk` from GitHub Releases, copy it to `/tmp/`, and install via OpenViX Software Manager or SSH:

    opkg install /tmp/enigma2-plugin-extensions-xstreamitypvr_*.ipk
    init 4 && sleep 3 && init 3

2. Manual installation (copy plugin folder and restart Enigma2):

    scp -r XStreamityPVR root@RECEIVER_IP:/usr/lib/enigma2/python/Plugins/Extensions/
    init 4 && sleep 3 && init 3

---

## Support & Donations
If this project saves your single-connection IPTV line, feel free to support development:
* **Ko-fi:** https://ko-fi.com/joniale

---

## License & Disclaimer
Licensed under **GNU GPL v3.0** (`LICENSE`). Based on **X-Streamity** by **KiddaC**.

**Disclaimer:** This software is a generic network stream player, recorder, and download orchestrator. It includes no playlists, channels, streams, or credentials.