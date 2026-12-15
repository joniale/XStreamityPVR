# -*- coding: utf-8 -*-
import json
import os
import time
from datetime import datetime

import requests
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.VirtualKeyBoard import VirtualKeyBoard

from .. import xstreamity_globals as glob
from ..plugin import cfg, hdr
from ..core.pvr_config import get_cache_root_dir, get_playlist_key
from ..core.timer_manager import TimerManager
from .timer_editor import AutoTimerEditorScreen


def _find_epg_json(playlist_name):
    candidates = [
        os.path.join(str(cfg.epglocation.value).rstrip("/"), "iptv-epg", str(playlist_name), "epg.json"),
        os.path.join(get_cache_root_dir(), "iptv-epg", str(playlist_name), "epg.json"),
        os.path.join("/media/usb/xstreamitypvr/iptv-epg", str(playlist_name), "epg.json"),
        os.path.join("/media/usb/xstreamity/iptv-epg", str(playlist_name), "epg.json"),
    ]
    for p in candidates:
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    return None


def _load_visible_channels(playlist):
    """
    Build map epg_channel_id -> list of visible channel dicts using Xtream API
    (cached per playlist in configured cache storage so searching avoids waking HDD).
    """
    pi = playlist.get("playlist_info", {}) or {}
    pl_info = playlist.get("player_info", {}) or {}
    pl_name = str(pi.get("name", "playlist")).strip()
    player_api = str(pi.get("player_api", "")).strip()
    host = str(pi.get("host", "")).strip().rstrip("/")
    username = str(pi.get("username", "")).strip()
    password = str(pi.get("password", "")).strip()
    output = str(pi.get("output", "ts") or "ts").strip()
    output = "m3u8" if output == "m3u8" else "ts"

    hidden_cats = set(str(x) for x in (pl_info.get("livehidden", []) or []))
    hidden_chs = set(str(x) for x in (pl_info.get("channelshidden", []) or []))

    cache_dir = get_cache_root_dir()
    os.makedirs(cache_dir, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in pl_name)
    cache_file = os.path.join(cache_dir, "live_map_{}.json".format(safe_name))

    cat_map = {}
    streams = []

    use_cache = os.path.isfile(cache_file) and (time.time() - os.path.getmtime(cache_file) < 21600)
    if use_cache:
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                cached = json.load(f)
            cat_map = cached.get("cats", {})
            streams = cached.get("streams", [])
        except Exception:
            use_cache = False

    if not use_cache and player_api:
        try:
            r_cats = requests.get(player_api + "&action=get_live_categories", headers=hdr, timeout=15, verify=False)
            for c in (r_cats.json() or []):
                cid = str(c.get("category_id", ""))
                cat_map[cid] = str(c.get("category_name", "")).strip()
            r_cats.close()

            r_st = requests.get(player_api + "&action=get_live_streams", headers=hdr, timeout=20, verify=False)
            raw_streams = r_st.json() or []
            r_st.close()

            streams = [
                {
                    "id": str(s.get("stream_id", "")),
                    "name": str(s.get("name", "")).strip(),
                    "cat_id": str(s.get("category_id", "")),
                    "epg_id": str(s.get("epg_channel_id", "") or "").strip(),
                }
                for s in raw_streams if s.get("stream_id")
            ]
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({"cats": cat_map, "streams": streams}, f)
        except Exception as e:
            print("[XStreamityPVR][EPGSearch] Failed loading live streams:", e)

    epg_to_channels = {}
    for s in streams:
        cat_id = s.get("cat_id", "")
        sid = s.get("id", "")
        epg_id = s.get("epg_id", "")
        if not epg_id or cat_id in hidden_cats or sid in hidden_chs:
            continue
        url = "{}/live/{}/{}/{}.{}".format(host, username, password, sid, output)
        epg_to_channels.setdefault(epg_id.lower(), []).append({
            "channel_name": s.get("name", "Channel"),
            "category_name": cat_map.get(cat_id, ""),
            "stream_url": url,
            "epg_channel_id": epg_id,
        })
    return epg_to_channels


class EPGSearchScreen(Screen):
    skin = """
    <screen name="XStreamityPVR_EPGSearch" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#58a6ff" zPosition="1" />

        <widget name="title" position="110,75" size="1150,60" font="Regular;42" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="counter" position="1270,75" size="540,60" font="Regular;30" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;26" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="results_list" position="110,220" size="1700,665" font="Regular;26" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="320,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="450,930" size="460,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="930,930" size="420,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1370,930" size="440,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session, playlist=None):
        Screen.__init__(self, session)
        self.session = session
        self.playlist = playlist or glob.active_playlist or {}
        self.results = []
        self.selected = set()
        self.keyword = ""
        self.timer_mgr = TimerManager.get_instance()

        pl_name = (self.playlist.get("playlist_info", {}) or {}).get("name", "Playlist")
        self["title"] = Label("EPG Global Search ({})".format(pl_name))
        self["counter"] = Label("0 selected")
        self["subtitle"] = Label("Press BLUE to search EPG keyword  |  OK: Mark/Unmark  |  [0]: Create AutoTimer Rule")
        self["results_list"] = MenuList([])

        self["key_red"] = Label("Back")
        self["key_green"] = Label("Schedule Selected")
        self["key_yellow"] = Label("Select / Clear All")
        self["key_blue"] = Label("Search Keyword")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "blue": self.openSearchKeyboard,
                "text": self.openSearchKeyboard,
                "ok": self.toggleCurrent,
                "yellow": self.toggleAll,
                "green": self.scheduleSelected,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "left": lambda: self._move("pageUp"),
                "right": lambda: self._move("pageDown"),
                "0": self.createAutoTimerFromSearch,
            },
            -2,
        )

        self.onFirstExecBegin.append(self.openSearchKeyboard)

    def _move(self, direction):
        ml = self["results_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def openSearchKeyboard(self):
        self.session.openWithCallback(
            self._onKeywordEntered,
            VirtualKeyBoard,
            title="Search EPG Title / Description (Visible Categories)",
            text=self.keyword,
        )

    def _onKeywordEntered(self, kw=None):
        if kw is None:
            return
        kw = str(kw).strip()
        if len(kw) < 2:
            self.session.open(MessageBox, "Enter at least 2 characters to search.", MessageBox.TYPE_INFO, timeout=4)
            return
        self.keyword = kw
        self._runSearch()

    def _runSearch(self):
        pl_name = (self.playlist.get("playlist_info", {}) or {}).get("name", "")
        epg_file = _find_epg_json(pl_name)
        if not epg_file:
            self.session.open(
                MessageBox,
                "No local epg.json found for '{}'.\nOpen Live TV once to let EPG download first.".format(pl_name),
                MessageBox.TYPE_WARNING,
                timeout=6,
            )
            return

        epg_offset_hrs = int((self.playlist.get("player_info", {}) or {}).get("epgoffset", 0) or 0)
        offset_sec = epg_offset_hrs * 3600
        epg_to_ch = _load_visible_channels(self.playlist)

        try:
            with open(epg_file, "rb") as f:
                epg_data = json.load(f)
        except Exception as e:
            self.session.open(MessageBox, "Error reading epg.json:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=5)
            return

        now = time.time()
        kw_low = self.keyword.lower()
        found = []

        for epg_id, events in epg_data.items():
            ch_list = epg_to_ch.get(str(epg_id).lower())
            if not ch_list or not isinstance(events, list):
                continue
            ch_info = ch_list[0]
            for ev in events:
                if not isinstance(ev, list) or len(ev) < 3:
                    continue
                start_ts = float(ev[0]) + offset_sec
                end_ts = float(ev[1]) + offset_sec
                if end_ts <= now:
                    continue
                title = str(ev[2] or "").strip()
                desc = str(ev[3] or "").strip() if len(ev) > 3 else ""
                if kw_low in title.lower() or kw_low in desc.lower():
                    found.append({
                        "start_ts": start_ts,
                        "end_ts": end_ts,
                        "title": title,
                        "description": desc,
                        "channel_name": ch_info["channel_name"],
                        "category_name": ch_info["category_name"],
                        "stream_url": ch_info["stream_url"],
                        "epg_channel_id": ch_info["epg_channel_id"],
                    })

        found.sort(key=lambda x: x["start_ts"])
        self.results = found[:400]
        self.selected.clear()
        self["subtitle"].setText(
            "Results for '{}': {} upcoming match(es) in visible categories  |  [0]: New AutoTimer".format(
                self.keyword, len(self.results)
            )
        )
        self.refreshList()

    def refreshList(self):
        cur = self["results_list"].getSelectedIndex()
        rows = []
        for idx, r in enumerate(self.results):
            mark = "[X]" if idx in self.selected else "[ ]"
            dt_s = datetime.fromtimestamp(r["start_ts"]).strftime("%d/%m %H:%M")
            dt_e = datetime.fromtimestamp(r["end_ts"]).strftime("%H:%M")
            cat = "[{}] ".format(r["category_name"]) if r["category_name"] else ""
            label = "{} {} -> {} | {}{} - {}".format(
                mark, dt_s, dt_e, cat, r["channel_name"], r["title"]
            )
            rows.append((label, idx))

        self["results_list"].setList(rows)
        if rows and 0 <= cur < len(rows):
            self["results_list"].moveToIndex(cur)
        self["counter"].setText("{} / {} selected".format(len(self.selected), len(self.results)))

    def toggleCurrent(self):
        sel = self["results_list"].getCurrent()
        if not sel:
            return
        idx = sel[1]
        if idx in self.selected:
            self.selected.remove(idx)
        else:
            self.selected.add(idx)
        self.refreshList()
        if idx + 1 < len(self.results):
            self["results_list"].moveToIndex(idx + 1)

    def toggleAll(self):
        if len(self.selected) == len(self.results):
            self.selected.clear()
        else:
            self.selected = set(range(len(self.results)))
        self.refreshList()

    def scheduleSelected(self):
        if not self.selected:
            self.session.open(MessageBox, "No EPG items marked [X].", MessageBox.TYPE_INFO, timeout=4)
            return

        chosen = [self.results[i] for i in sorted(self.selected)]
        overlaps_notes = []
        for i in range(len(chosen)):
            a = chosen[i]
            ext_ov = self.timer_mgr.find_overlapping_timers(a["start_ts"], a["end_ts"])
            if ext_ov:
                overlaps_notes.append("'{}' overlaps existing timer '{}'".format(a["title"][:28], ext_ov[0].get("title", "")[:28]))
            for j in range(i + 1, len(chosen)):
                b = chosen[j]
                if a["start_ts"] < b["end_ts"] and a["end_ts"] > b["start_ts"]:
                    overlaps_notes.append("'{}' overlaps '{}'".format(a["title"][:24], b["title"][:24]))

        if overlaps_notes:
            msg = (
                "Overlap Warning (1-Connection Mode):\n{}\n\n"
                "Create all {} timer(s) anyway?"
            ).format("\n".join(overlaps_notes[:4]), len(chosen))
            self.session.openWithCallback(
                lambda ans: self._commitBatch(chosen) if ans else None,
                MessageBox,
                msg,
                MessageBox.TYPE_YESNO,
                default=False,
            )
            return

        self._commitBatch(chosen)

    def _commitBatch(self, chosen):
        for r in chosen:
            self.timer_mgr.add_timer({
                "playlist": self.playlist,
                "playlist_key": get_playlist_key(self.playlist),
                "channel_name": r["channel_name"],
                "category_name": r.get("category_name", ""),
                "stream_url": r["stream_url"],
                "epg_channel_id": r["epg_channel_id"],
                "title": r["title"],
                "description": r["description"],
                "start_ts": r["start_ts"],
                "end_ts": r["end_ts"],
            })
        self.session.openWithCallback(
            lambda *a: self.close(),
            MessageBox,
            "Scheduled {} recording timer(s) successfully!".format(len(chosen)),
            MessageBox.TYPE_INFO,
            timeout=5,
        )

    def createAutoTimerFromSearch(self):
        self.session.open(AutoTimerEditorScreen, self.playlist)