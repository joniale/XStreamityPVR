# XStreamityPVR

An advanced Enigma2 PVR and Sequential Download Orchestrator based on **X-Streamity** by **KiddaC**, specifically engineered for IPTV subscriptions with **1 Single Simultaneous Connection** (as well as multi-connection setups).

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Enigma2%20%2F%20OpenViX-orange.svg)]()
[![Python](https://img.shields.io/badge/Python-3.x-green.svg)]()

---

## 🌟 Key Features

### 🛡️ 1-Connection Mutex Engine (`ConnectionManager`)
* **Strict socket arbitration:** Prevents provider bans and stream freezes caused by accidental concurrent connections.
* **Automatic courtesies:** Enforces a configurable release delay (default `1.5 s`) between closing one socket and opening another to ensure the remote server cleanly terminates the session.
* **OpenViX service bridge:** Monitors and pauses background Enigma2 IPTV services when PVR or download actions require the line.

### 📥 Smart Sequential Download Queue (VOD / Series / Catch-Up)
* **One-by-one safe execution:** Downloads items in series so your connection limit is never exceeded.
* **Dynamic Priority Sorting:** Reorder queue entries on the fly using remote control keys:
  * `[1]`: Move to Top (Download Next)
  * `[2] / [CH+]`: Move Up 1 position
  * `[8] / [CH-]`: Move Down 1 position
  * `[9]`: Move to Bottom
  * `[YELLOW] -> Prioritize & Download NOW`: Pauses the current download cleanly with HTTP `Range` preservation and starts the chosen item immediately.
* **Organized Disk Architecture:**
  * Auto-sorts downloads into clean folder structures:
    * `pvrstreamity/Series/<Series Name>/Season XX/<Series Name> - <Episode Title>.<ext>`
    * `pvrstreamity/Movies/<Movie Title>.<ext>`
    * `pvrstreamity/CatchUp/<Date - Channel - Program>.ts`
* **HDD Duplicate Protection:** Scans local disks before queueing to ask whether to overwrite, skip, or append an automatic `_YYYYMMDD_HHMMSS` date suffix.
* **Auto-clean Option:** Configurable in *PVR Settings* to automatically purge completed items from the queue.

### 📴 Dummy Channel Mode (0 IPTV Connections)
* Cleanses the line entirely for PC SSH downloads or waiting periods before scheduled recordings.
* Displays a dedicated dark dashboard with the time remaining until the next scheduled recording.
* Intercepts accidental zapping with exit confirmation dialogs.

### 🎬 Native OpenViX Recordings Browser
* Integrates directly with native **OpenViX MovieSelection** in `pvrstreamity/`, supporting multi-folder navigation, resume points, `.meta` reading, and native playback.

---

## 🛠️ Testing Environment
* **Box:** Vu+ Solo 4K (ARMv7l)
* **Image:** OpenViX (Kernel 3.14.x)
* **Python:** Python 3.x
* **Dependencies:** FFmpeg, exteplayer3, ServiceApp, python3-requests

---

## 📦 Installation

### Quick Terminal Installation (Single Command)
Connect to your receiver via SSH/Telnet and run:

```bash
wget -q "--no-check-certificate" https://github.com/joniale/XStreamityPVR/releases/download/v1.0.0/enigma2-plugin-extensions-xstreamitypvr_1.0.0_all.ipk -O /tmp/xstreamitypvr.ipk && opkg install --force-overwrite /tmp/xstreamitypvr.ipk && rm -f /tmp/xstreamitypvr.ipk && init 4 && sleep 2 && init 3
```
⚖️ License & Disclaimer
This project is licensed under the GNU General Public License v3.0 (GPL-3.0) - see the LICENSE file for details.
Original work, skins, and base architecture copyright (C) KiddaC.
Disclaimer: This software is provided exclusively for personal recording and playback of streams that the user is legitimately authorized to access. It contains no playlists, streams, channels, or credentials. The developers accept no responsibility for misuse of this utility.