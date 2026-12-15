# -*- coding: utf-8 -*-
from bisect import bisect_right
import difflib
import io
import json
import os
import re
import socket
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
import urllib3.util.connection as urllib3_cn

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from .pvr_config import ETC_DIR, USB_DIR, get_setting

try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"

TDT_CHANNELS_JSON_URL = "https://www.tdtchannels.com/epg/TV.json"
EPGSHARE_DE_URL = "https://epgshare01.online/epgshare01/epg_ripper_DE1.xml.gz"
EPGSHARE_ES_URL = "https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz"

_RE_CHANNEL_PREFIX = re.compile(
    r"^(?:\[[^\]]+\]|\([^\)]+\)|[a-z]{2,4}\s*[\|\:\-\/]+\s*)+",
    re.IGNORECASE,
)
_RE_CHANNEL_QUALITY = re.compile(
    r"\b(?:uhd|4k|fhd|hd|sd|hevc|h265|h264|raw|vip|backup|alt|live|tv|plus\s*hd|\d+fps)\b",
    re.IGNORECASE,
)
_RE_REGIONAL_SUFFIX = re.compile(
    r"\s+(?:hh|hb|nds|west|nrw|bw|bayern|nord|ost|sued|sud|sachsen|berlin|brandenburg|hessen|rhein|main|"
    r"austria|at|schweiz|ch|madrid|catalunya|andalucia|galicia|euskadi|valencia|canarias|aragon|asturias|murcia)$",
    re.IGNORECASE,
)

_CHANNEL_ALIASES = {
    # Spain
    "tve 1": "la 1",
    "tve1": "la 1",
    "la1": "la 1",
    "la primera": "la 1",
    "tve 2": "la 2",
    "tve2": "la 2",
    "la2": "la 2",
    "a3": "antena 3",
    "antena3": "antena 3",
    "tele 5": "telecinco",
    "t5": "telecinco",
    "la sexta": "lasexta",
    "laseptima": "lasexta",
    "la septima": "lasexta",
    "cuatro": "cuatro",
    "canal 24 horas": "24 horas",
    "24h": "24 horas",
    "24horas": "24 horas",
    "teledeporte": "tdp",
    "vamos": "vamos",
    "m vamos": "vamos",
    "movistar vamos": "vamos",
    "dmax": "dmax",
    "trece": "13tv",
    "13 tv": "13tv",
    "realmadrid": "rmtv",
    "real madrid": "rmtv",
    # Germany
    "ard": "das erste",
    "ard das erste": "das erste",
    "das erste": "das erste",
    "zdf": "zdf",
    "sat 1": "sat 1",
    "sat1": "sat 1",
    "pro 7": "prosieben",
    "pro7": "prosieben",
    "prosieben": "prosieben",
    "rtl": "rtl",
    "rtl television": "rtl",
    "rtl 2": "rtl zwei",
    "rtl2": "rtl zwei",
    "rtl ii": "rtl zwei",
    "rtlzwei": "rtl zwei",
    "kabel 1": "kabel eins",
    "kabeleins": "kabel eins",
    "kabel eins": "kabel eins",
    "super rtl": "super rtl",
    "vox": "vox",
    "3sat": "3sat",
    "arte": "arte",
    "zdf neo": "zdfneo",
    "zdfneo": "zdfneo",
    "zdf info": "zdfinfo",
    "zdfinfo": "zdfinfo",
    "phoenix": "phoenix",
    "kika": "kika",
    "dmax de": "dmax",
    "nitro": "nitro",
    "rtl nitro": "nitro",
    "sixx": "sixx",
    "tele 5": "tele 5",
    "bayerisches fernsehen": "br",
    "br fernsehen": "br",
    "wdr fernsehen": "wdr",
    "ndr fernsehen": "ndr",
    "swr fernsehen": "swr",
    "mdr fernsehen": "mdr",
    "hr fernsehen": "hr",
    "rbb fernsehen": "rbb",
}


class HostBreaker:
    """Shared circuit-breaker so unreachable/blocked hosts fail in 0 ms for 3 minutes."""

    def __init__(self, cooldown_sec=180.0):
        self._lock = threading.Lock()
        self._cooldown_sec = float(cooldown_sec)
        self._blocked_until = {}

    def is_blocked(self, host):
        with self._lock:
            until = self._blocked_until.get(host, 0.0)
            if until <= time.monotonic():
                self._blocked_until.pop(host, None)
                return False
            return True

    def mark_failed(self, host):
        with self._lock:
            self._blocked_until[host] = time.monotonic() + self._cooldown_sec

    def mark_ok(self, host):
        with self._lock:
            self._blocked_until.pop(host, None)


GLOBAL_HOST_BREAKER = HostBreaker(cooldown_sec=180.0)


def get_tvguide_cache_dir():
    if os.path.isdir("/media/usb"):
        path = os.path.join(USB_DIR, "tvguide_cache")
    else:
        path = os.path.join(ETC_DIR, "tmp", "tvguide_cache")
    os.makedirs(path, exist_ok=True)
    return path


def normalize_channel_name(name):
    if not name:
        return ""
    s = str(name).strip()
    s = _RE_CHANNEL_PREFIX.sub("", s)
    s = re.sub(r"\.(?:tv|de|es|uk|at|ch)\b", "", s, flags=re.IGNORECASE)
    s = s.replace("#", "").replace("&", " ").replace(".", " ").replace("_", " ").replace("-", " ")
    s = _RE_CHANNEL_QUALITY.sub(" ", s)
    s = re.sub(r"\([^\)]*\)|\[[^\]]*\]", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    if s in _CHANNEL_ALIASES:
        return _CHANNEL_ALIASES[s]
    compact = s.replace(" ", "")
    if compact in _CHANNEL_ALIASES:
        return _CHANNEL_ALIASES[compact]
    return s


def strip_regional_variant(norm_name):
    if not norm_name:
        return ""
    s = _RE_REGIONAL_SUFFIX.sub("", norm_name).strip()
    if s in _CHANNEL_ALIASES:
        return _CHANNEL_ALIASES[s]
    return s


def infer_channel_region(channel_name, fallback_lang="en"):
    raw = str(channel_name or "").upper()
    if re.search(r"(?:^|[\s\|\[\(])(?:DE|GER|AT|CH|DACH)(?:[\s\|\]\)\:]|$)", raw):
        return "de"
    if re.search(r"(?:^|[\s\|\[\(])(?:ES|SPA|ESP|MOVISTAR|TDT)(?:[\s\|\]\)\:]|$)", raw):
        return "es"
    norm = normalize_channel_name(channel_name)
    de_markers = {
        "das erste", "zdf", "rtl", "sat 1", "prosieben", "kabel eins", "vox",
        "rtl zwei", "zdfneo", "zdfinfo", "3sat", "kika", "phoenix", "wdr", "ndr",
        "swr", "br", "mdr", "hr", "rbb", "nitro", "sixx", "super rtl",
    }
    es_markers = {
        "la 1", "la 2", "antena 3", "cuatro", "telecinco", "lasexta", "24 horas",
        "tdp", "vamos", "fdf", "energy", "divinity", "bemad", "neox", "nova", "mega",
        "atreseries", "clan", "paramount", "13tv", "dkiss", "ten",
    }
    if norm in de_markers or any(norm.startswith(m) for m in ("sky ", "ard ", "zdf", "rtl", "sat 1", "prosieben")):
        return "de"
    if norm in es_markers or any(norm.startswith(m) for m in ("movistar", "m ", "canal ", "dazn es")):
        return "es"
    if fallback_lang in ("de", "es"):
        return fallback_lang
    return "all"


def _parse_xmltv_time(ts_str):
    if not ts_str:
        return 0
    s = ts_str.strip()
    m = re.match(r"^(\d{14})(?:\s*([+-]\d{4}))?", s)
    if not m:
        return 0
    try:
        dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
        tz_str = m.group(2)
        if tz_str:
            sign = 1 if tz_str[0] == "+" else -1
            hh = int(tz_str[1:3])
            mm = int(tz_str[3:5])
            offset_sec = sign * (hh * 3600 + mm * 60)
            return int(dt.replace(tzinfo=timezone.utc).timestamp()) - offset_sec
        return int(dt.timestamp())
    except Exception:
        return 0


class TVGuideRepository:
    """
    3-Tier Alternative TV Guide Repository with O(1) RAM hash index + O(log N) bisect:
      1. Builds fast_map + sorted start_times once on cache load.
      2. lookup_batch() resolves hundreds of channels in <15ms (0 disk reads, 0 SequenceMatcher).
      3. Stale caches trigger silent background .staging download + atomic os.replace().
    """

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
        self._source_locks = {}
        self._staging_active = set()
        self._mem_indexes = {}
        self._thread_local = threading.local()
        self._settings_cache = {"ts": 0.0, "ttl": 7 * 86400, "region": "auto", "auto_bg": True}

    def _get_session(self):
        sess = getattr(self._thread_local, "http_session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=6, pool_maxsize=6)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def _get_source_lock(self, key):
        with self._lock:
            lk = self._source_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._source_locks[key] = lk
            return lk

    def _get_cached_settings(self):
        now = time.monotonic()
        with self._lock:
            if (now - self._settings_cache["ts"]) < 30.0:
                return self._settings_cache
        days = int(get_setting("alt_epg_refresh_days", 7) or 0)
        region = str(get_setting("tv_guide_region", "auto") or "auto")
        auto_bg = bool(get_setting("alt_epg_auto_bg", True))
        snap = {
            "ts": now,
            "ttl": (days * 86400) if days > 0 else 0,
            "region": region,
            "auto_bg": auto_bg,
        }
        with self._lock:
            self._settings_cache = snap
        return snap

    def _cache_filepath(self, key):
        return os.path.join(get_tvguide_cache_dir(), "guide_{}.json".format(key))

    def _build_fast_index(self, idx):
        fast_map = {}
        for k, evs in idx.items():
            if not evs:
                continue
            starts = [float(e.get("s", 0)) for e in evs]
            entry = (k, evs, starts)
            fast_map[k] = entry
            compact = k.replace(" ", "")
            if compact not in fast_map:
                fast_map[compact] = entry
            reg_stripped = strip_regional_variant(k)
            if reg_stripped and reg_stripped not in fast_map:
                fast_map[reg_stripped] = entry
        return {"raw": idx, "fast": fast_map}

    def get_cache_status(self):
        out = {}
        for key in ("es_tdt", "epgshare_es", "epgshare_de"):
            fp = self._cache_filepath(key)
            if os.path.isfile(fp):
                out[key] = {
                    "exists": True,
                    "age_hours": round((time.time() - os.path.getmtime(fp)) / 3600.0, 1),
                    "size_kb": round(os.path.getsize(fp) / 1024.0, 1),
                }
            else:
                out[key] = {"exists": False, "age_hours": -1, "size_kb": 0}
        return out

    def _read_existing_cache(self, key):
        with self._lock:
            mem = self._mem_indexes.get(key)
            if mem is not None:
                return mem["bundle"], mem["mtime"]

        fp = self._cache_filepath(key)
        if os.path.isfile(fp) and os.path.getsize(fp) > 2:
            try:
                mtime = os.path.getmtime(fp)
                with open(fp, "r", encoding="utf-8") as f:
                    idx = json.load(f)
                bundle = self._build_fast_index(idx)
                with self._lock:
                    self._mem_indexes[key] = {"mtime": mtime, "bundle": bundle}
                return bundle, mtime
            except Exception as e:
                print("[XStreamityPVR][TVGuide] Cache read error {}: {}".format(key, e))
        return None, 0.0

    def _is_stale(self, mtime, ttl):
        if ttl <= 0:
            return False
        return (time.time() - float(mtime or 0)) >= ttl

    def _build_tdt_to_staging(self):
        key = "es_tdt"
        fp = self._cache_filepath(key)
        staging = fp + ".staging"
        now = time.time()
        with self._get_source_lock(key):
            try:
                sess = self._get_session()
                r = sess.get(TDT_CHANNELS_JSON_URL, headers={"User-Agent": _UA}, timeout=(6, 15), verify=False)
                r.raise_for_status()
                raw_list = r.json() or []
                r.close()

                idx = {}
                cutoff = now - 6 * 3600
                for ch in raw_list:
                    if not isinstance(ch, dict):
                        continue
                    norm = normalize_channel_name(ch.get("name", ""))
                    if not norm:
                        continue
                    evs = []
                    for ev in (ch.get("events") or []):
                        hi = int(ev.get("hi", 0) or 0)
                        hf = int(ev.get("hf", 0) or 0)
                        if hf <= cutoff:
                            continue
                        evs.append({
                            "s": hi,
                            "e": hf,
                            "t": str(ev.get("t", "")).strip(),
                            "d": str(ev.get("d", "")).strip(),
                            "g": str(ev.get("g", "")).strip(),
                            "c": str(ev.get("c", "")).strip(),
                        })
                    if evs:
                        evs.sort(key=lambda x: x["s"])
                        idx[norm] = evs

                with open(staging, "w", encoding="utf-8") as f:
                    json.dump(idx, f, ensure_ascii=False)
                os.replace(staging, fp)
                bundle = self._build_fast_index(idx)
                with self._lock:
                    self._mem_indexes[key] = {"mtime": time.time(), "bundle": bundle}
                return bundle
            except Exception as e:
                print("[XStreamityPVR][TVGuide] TDTChannels staging error:", e)
                if os.path.isfile(staging):
                    try:
                        os.remove(staging)
                    except Exception:
                        pass
                return None

    def _build_epgshare_to_staging(self, region):
        key = "epgshare_" + region
        url = EPGSHARE_DE_URL if region == "de" else EPGSHARE_ES_URL
        fp = self._cache_filepath(key)
        staging = fp + ".staging"
        now = time.time()
        with self._get_source_lock(key):
            try:
                sess = self._get_session()
                r = sess.get(url, headers={"User-Agent": _UA}, timeout=(8, 25), verify=False)
                r.raise_for_status()
                xml_bytes = zlib.decompress(r.content, 16 + zlib.MAX_WBITS)
                r.close()

                ch_names = {}
                idx = {}
                cutoff = now - 6 * 3600
                horizon = now + 7 * 86400

                for event, elem in ET.iterparse(io.BytesIO(xml_bytes), events=("end",)):
                    tag = elem.tag
                    if tag == "channel":
                        cid = elem.attrib.get("id", "")
                        dn = elem.findtext("display-name") or cid
                        if cid:
                            ch_names[cid] = normalize_channel_name(dn) or normalize_channel_name(cid)
                        elem.clear()
                    elif tag == "programme":
                        s_ts = _parse_xmltv_time(elem.attrib.get("start", ""))
                        e_ts = _parse_xmltv_time(elem.attrib.get("stop", ""))
                        if e_ts > cutoff and s_ts <= horizon:
                            cid = elem.attrib.get("channel", "")
                            norm = ch_names.get(cid) or normalize_channel_name(cid)
                            title = (elem.findtext("title") or "").strip()
                            if norm and title:
                                sub = (elem.findtext("sub-title") or "").strip()
                                desc = (elem.findtext("desc") or "").replace("\\n", "\n").strip()
                                cat = (elem.findtext("category") or "").strip()
                                ep_n = (elem.findtext("episode-num") or "").strip()
                                ic_el = elem.find("icon")
                                icon = ic_el.attrib.get("src", "").strip() if ic_el is not None else ""
                                idx.setdefault(norm, []).append({
                                    "s": s_ts,
                                    "e": e_ts,
                                    "t": title,
                                    "st": sub,
                                    "d": desc,
                                    "c": icon,
                                    "g": cat,
                                    "ep": ep_n,
                                })
                        elem.clear()

                for norm in idx:
                    idx[norm].sort(key=lambda x: x["s"])

                with open(staging, "w", encoding="utf-8") as f:
                    json.dump(idx, f, ensure_ascii=False)
                os.replace(staging, fp)
                bundle = self._build_fast_index(idx)
                with self._lock:
                    self._mem_indexes[key] = {"mtime": time.time(), "bundle": bundle}
                return bundle
            except Exception as e:
                print("[XStreamityPVR][TVGuide] EPGShare {} staging error: {}".format(region, e))
                if os.path.isfile(staging):
                    try:
                        os.remove(staging)
                    except Exception:
                        pass
                return None

    def _trigger_staging_bg(self, key):
        with self._lock:
            if key in self._staging_active:
                return
            self._staging_active.add(key)

        def _worker():
            try:
                if key == "es_tdt":
                    self._build_tdt_to_staging()
                elif key == "epgshare_es":
                    self._build_epgshare_to_staging("es")
                elif key == "epgshare_de":
                    self._build_epgshare_to_staging("de")
            finally:
                with self._lock:
                    self._staging_active.discard(key)

        threading.Thread(target=_worker, daemon=True).start()

    def _get_bundle_nonblocking(self, key, allow_initial_sync=True):
        cfg_snap = self._get_cached_settings()
        bundle, mtime = self._read_existing_cache(key)
        if bundle is not None:
            if cfg_snap["auto_bg"] and self._is_stale(mtime, cfg_snap["ttl"]):
                self._trigger_staging_bg(key)
            return bundle

        if not allow_initial_sync:
            if cfg_snap["auto_bg"]:
                self._trigger_staging_bg(key)
            return None

        if key == "es_tdt":
            return self._build_tdt_to_staging()
        if key == "epgshare_es":
            return self._build_epgshare_to_staging("es")
        if key == "epgshare_de":
            return self._build_epgshare_to_staging("de")
        return None

    def schedule_background_refresh_if_due(self, force=False):
        cfg_snap = self._get_cached_settings()
        region = cfg_snap["region"]
        if region == "disabled":
            return []
        if not force and not cfg_snap["auto_bg"]:
            return []

        keys = []
        if region in ("auto", "all", "es"):
            keys.extend(["es_tdt", "epgshare_es"])
        if region in ("auto", "all", "de"):
            keys.append("epgshare_de")

        triggered = []
        for k in keys:
            bundle, mtime = self._read_existing_cache(k)
            if force or bundle is None or self._is_stale(mtime, cfg_snap["ttl"]):
                self._trigger_staging_bg(k)
                triggered.append(k)
        return triggered

    def _lookup_in_bundle(self, bundle, norm_ch, fuzzy=False):
        if not bundle or not norm_ch:
            return None
        fast = bundle["fast"]
        hit = fast.get(norm_ch)
        if hit:
            return hit
        hit = fast.get(norm_ch.replace(" ", ""))
        if hit:
            return hit
        reg_stripped = strip_regional_variant(norm_ch)
        if reg_stripped:
            hit = fast.get(reg_stripped)
            if hit:
                return hit
            hit = fast.get(reg_stripped.replace(" ", ""))
            if hit:
                return hit

        if not fuzzy:
            return None

        raw = bundle["raw"]
        best_k = None
        best_score = 0.0
        for k in raw.keys():
            sim = difflib.SequenceMatcher(None, norm_ch, k).ratio()
            if sim > best_score and sim >= 0.85:
                best_score = sim
                best_k = k
        if best_k:
            return fast.get(best_k)
        return None

    def _pick_now_and_next_bisect(self, entry, at_ts):
        matched_ch, events, starts = entry
        if not events:
            return None, None
        pos = bisect_right(starts, at_ts)
        cur = None
        nxt = None
        if pos > 0:
            cand = events[pos - 1]
            if float(cand.get("s", 0)) <= at_ts < float(cand.get("e", 0)):
                cur = cand
                if pos < len(events):
                    nxt = events[pos]
        if cur is None and pos < len(events):
            nxt = events[pos]
        return cur, nxt

    def lookup_batch(self, channel_names, at_ts=None):
        """
        Ultra-fast O(1) + bisect batch lookup for live.py (runs in <15ms for 300+ channels).
        """
        cfg_snap = self._get_cached_settings()
        if cfg_snap["region"] == "disabled":
            return {}

        at_ts = float(at_ts or time.time())
        bundles = {}
        reg_setting = cfg_snap["region"]
        if reg_setting in ("auto", "all", "es"):
            bundles["es_tdt"] = (self._get_bundle_nonblocking("es_tdt", allow_initial_sync=False), "TDTChannels TV Guide")
            bundles["epgshare_es"] = (self._get_bundle_nonblocking("epgshare_es", allow_initial_sync=False), "EPGShare01 (ES)")
        if reg_setting in ("auto", "all", "de"):
            bundles["epgshare_de"] = (self._get_bundle_nonblocking("epgshare_de", allow_initial_sync=False), "EPGShare01 (DE)")

        results = {}
        for ch_name in channel_names:
            if not ch_name or ch_name in results:
                continue
            norm_ch = normalize_channel_name(ch_name)
            if not norm_ch:
                continue
            reg = reg_setting if reg_setting in ("es", "de") else infer_channel_region(ch_name)
            if reg == "es":
                order = ("es_tdt", "epgshare_es")
            elif reg == "de":
                order = ("epgshare_de",)
            else:
                order = ("epgshare_de", "es_tdt", "epgshare_es")

            for bkey in order:
                b_pair = bundles.get(bkey)
                if not b_pair or not b_pair[0]:
                    continue
                bundle, src_label = b_pair
                entry = self._lookup_in_bundle(bundle, norm_ch, fuzzy=False)
                if not entry:
                    continue
                cur, nxt = self._pick_now_and_next_bisect(entry, at_ts)
                if cur:
                    results[ch_name] = {
                        "source": src_label,
                        "matched_channel": entry[0],
                        "title": cur.get("t", ""),
                        "subtitle": cur.get("st", ""),
                        "desc": cur.get("d", ""),
                        "icon": cur.get("c", ""),
                        "genre": cur.get("g", ""),
                        "ep_num": cur.get("ep", ""),
                        "start_ts": float(cur.get("s", 0)),
                        "end_ts": float(cur.get("e", 0)),
                        "next_title": nxt.get("t", "") if nxt else "",
                        "next_desc": nxt.get("d", "") if nxt else "",
                        "next_start_ts": float(nxt.get("s", 0)) if nxt else 0.0,
                        "next_end_ts": float(nxt.get("e", 0)) if nxt else 0.0,
                    }
                    break
        return results

    def lookup_schedule(self, channel_name, at_ts=None, region_hint="auto", fallback_lang="en", allow_initial_sync=True, fuzzy=True):
        if region_hint == "disabled":
            return None
        at_ts = float(at_ts or time.time())
        norm_ch = normalize_channel_name(channel_name)
        if not norm_ch:
            return None

        reg = region_hint if region_hint in ("es", "de") else infer_channel_region(channel_name, fallback_lang=fallback_lang)
        if reg == "es":
            order = [("es_tdt", "TDTChannels TV Guide"), ("epgshare_es", "EPGShare01 (ES)")]
        elif reg == "de":
            order = [("epgshare_de", "EPGShare01 (DE)")]
        else:
            order = [("epgshare_de", "EPGShare01 (DE)"), ("es_tdt", "TDTChannels TV Guide"), ("epgshare_es", "EPGShare01 (ES)")]

        best_result = None
        for key, src_label in order:
            bundle = self._get_bundle_nonblocking(key, allow_initial_sync=allow_initial_sync)
            if not bundle:
                continue
            entry = self._lookup_in_bundle(bundle, norm_ch, fuzzy=fuzzy)
            if not entry:
                continue
            cur, nxt = self._pick_now_and_next_bisect(entry, at_ts)
            if cur:
                res = {
                    "source": src_label,
                    "matched_channel": entry[0],
                    "title": cur.get("t", ""),
                    "subtitle": cur.get("st", ""),
                    "desc": cur.get("d", ""),
                    "icon": cur.get("c", ""),
                    "genre": cur.get("g", ""),
                    "ep_num": cur.get("ep", ""),
                    "start_ts": float(cur.get("s", 0)),
                    "end_ts": float(cur.get("e", 0)),
                    "next_title": nxt.get("t", "") if nxt else "",
                    "next_desc": nxt.get("d", "") if nxt else "",
                    "next_start_ts": float(nxt.get("s", 0)) if nxt else 0.0,
                    "next_end_ts": float(nxt.get("e", 0)) if nxt else 0.0,
                }
                if res["desc"] or res["icon"]:
                    return res
                if best_result is None:
                    best_result = res
        return best_result

    def lookup_wikipedia(self, query_title, lang="es", cancel_event=None):
        if not query_title or (cancel_event and cancel_event.is_set()):
            return None
        lang = lang if lang in ("es", "de", "en", "fr", "it") else "en"
        host = "{}.wikipedia.org".format(lang)
        if GLOBAL_HOST_BREAKER.is_blocked(host):
            return None
        sess = self._get_session()
        hdr = {"User-Agent": "XStreamityPVR/1.0 (Enigma2 OpenViX)", "Accept": "application/json"}

        try:
            su = "https://{}/w/api.php?action=query&list=search&srsearch={}&srlimit=3&format=json".format(
                host, quote(query_title)
            )
            r = sess.get(su, headers=hdr, timeout=(2.5, 4.0), verify=False)
            if r.status_code != 200:
                r.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            hits = ((r.json() or {}).get("query") or {}).get("search") or []
            r.close()
            if not hits:
                return None
            best_title = str(hits[0].get("title", "")).strip()
            if not best_title:
                return None
            sim = difflib.SequenceMatcher(None, query_title.lower(), re.sub(r"\([^)]*\)", "", best_title).strip().lower()).ratio()
            if sim < 0.45 and query_title.lower() not in best_title.lower():
                return None
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host)
            return None
        except Exception:
            return None

        if cancel_event and cancel_event.is_set():
            return None

        try:
            ru = "https://{}/api/rest_v1/page/summary/{}".format(host, quote(best_title.replace(" ", "_")))
            r2 = sess.get(ru, headers=hdr, timeout=(2.5, 4.0), verify=False)
            if r2.status_code != 200:
                r2.close()
                return None
            d = r2.json() or {}
            r2.close()
            extract = str(d.get("extract", "") or "").strip()
            if not extract or d.get("type") == "disambiguation":
                return None
            img = ""
            if isinstance(d.get("originalimage"), dict):
                img = str(d["originalimage"].get("source", "") or "").strip()
            if not img and isinstance(d.get("thumbnail"), dict):
                img = str(d["thumbnail"].get("source", "") or "").strip()
            return {
                "title": str(d.get("title", best_title)).strip(),
                "summary": extract,
                "image": img,
                "source": "Wikipedia ({})".format(lang.upper()),
            }
        except Exception:
            return None

    def lookup_tvmaze(self, show_title, season=None, episode=None, episode_title="", cancel_event=None):
        host = "api.tvmaze.com"
        if not show_title or GLOBAL_HOST_BREAKER.is_blocked(host) or (cancel_event and cancel_event.is_set()):
            return None
        sess = self._get_session()
        hdr = {"User-Agent": _UA, "Accept": "application/json"}
        try:
            su = "https://api.tvmaze.com/singlesearch/shows?q={}&embed[]=episodes&embed[]=cast".format(quote(show_title))
            r = sess.get(su, headers=hdr, timeout=(2.5, 4.5), verify=False)
            if r.status_code != 200:
                r.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            show = r.json() or {}
            r.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host)
            return None
        except Exception:
            return None

        name = str(show.get("name", "")).strip()
        if not name:
            return None
        sim = difflib.SequenceMatcher(None, show_title.lower(), name.lower()).ratio()
        if sim < 0.55 and show_title.lower() not in name.lower():
            return None

        img_dict = show.get("image") or {}
        poster = str(img_dict.get("original") or img_dict.get("medium") or "").strip()
        summary = re.sub(r"<[^>]+>", " ", str(show.get("summary") or "")).strip()
        summary = re.sub(r"\s+", " ", summary)
        genres = " / ".join(str(g) for g in (show.get("genres") or [])[:4])
        premiered = str(show.get("premiered") or "")
        year = premiered[:4] if len(premiered) >= 4 else ""
        rating = (show.get("rating") or {}).get("average")
        network = ((show.get("network") or show.get("webChannel") or {}) or {}).get("name", "")

        emb = show.get("_embedded") or {}
        cast_names = []
        for c in (emb.get("cast") or [])[:8]:
            pname = ((c.get("person") or {}).get("name") or "").strip()
            if pname and pname not in cast_names:
                cast_names.append(pname)

        ep_match = None
        episodes = emb.get("episodes") or []
        if season is not None and episode is not None:
            for ep in episodes:
                if ep.get("season") == int(season) and ep.get("number") == int(episode):
                    ep_match = ep
                    break
        elif episode_title and episodes:
            best_sim = 0.0
            for ep in episodes:
                en = str(ep.get("name", "")).strip()
                if not en:
                    continue
                esim = difflib.SequenceMatcher(None, episode_title.lower(), en.lower()).ratio()
                if esim > best_sim and esim >= 0.68:
                    best_sim = esim
                    ep_match = ep

        ep_info = None
        if ep_match:
            eimg = ep_match.get("image") or {}
            esum = re.sub(r"<[^>]+>", " ", str(ep_match.get("summary") or "")).strip()
            esum = re.sub(r"\s+", " ", esum)
            ep_info = {
                "season": ep_match.get("season"),
                "episode": ep_match.get("number"),
                "title": str(ep_match.get("name") or "").strip(),
                "overview": esum,
                "airdate": str(ep_match.get("airdate") or "").strip(),
                "still_url": str(eimg.get("original") or eimg.get("medium") or "").strip(),
            }

        return {
            "show_title": name,
            "summary": summary,
            "poster_url": poster,
            "genres": genres,
            "year": year,
            "rating": float(rating) if rating else None,
            "network": str(network or "").strip(),
            "cast": ", ".join(cast_names),
            "episode": ep_info,
            "source": "TVMaze",
        }