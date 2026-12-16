# -*- coding: utf-8 -*-
from bisect import bisect_right
import difflib
import io
import json
import os
import re
import shutil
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

from .pvr_config import (
    EPG_GAPFILL_AUTO,
    ETC_DIR,
    HDD_CACHE_DIR,
    USB_DIR,
    format_bytes,
    get_cache_root_dir,
    get_setting,
)

try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
except Exception:
    pass

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
_WIKI_UA = "XStreamityPVR/1.0 (https://github.com/joniale/XStreamityPVR; Enigma2 OpenViX)"

TDT_CHANNELS_JSON_URL = "https://www.tdtchannels.com/epg/TV.json"
EPGSHARE_DE_URL = "https://epgshare01.online/epgshare01/epg_ripper_DE1.xml.gz"
EPGSHARE_ES_URL = "https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz"

_RE_CHANNEL_PREFIX = re.compile(
    r"^(?:\[[^\]]+\]|\([^\)]+\)|[a-z]{2,4}\s*[\|\:\-\/]+\s*)+",
    re.IGNORECASE,
)
_RE_CHANNEL_QUALITY = re.compile(
    r"\b(?:uhd|4k|8k|fhd|hd|sd|hevc|h265|h\.?265|h264|h\.?264|raw|vip|backup|alt|live|tv|plus\s*hd|\d+fps)\b",
    re.IGNORECASE,
)
_RE_REGIONAL_SUFFIX = re.compile(
    r"\s+(?:hh|hb|nds|west|nrw|bw|bayern|nord|ost|sued|sud|sachsen|berlin|brandenburg|hessen|rhein|main|"
    r"austria|at|schweiz|ch|madrid|catalunya|andalucia|galicia|euskadi|valencia|canarias|aragon|asturias|murcia)$",
    re.IGNORECASE,
)
_RE_TRAILING_COUNTRY = re.compile(
    r"\s+(?:de|es|at|ch|uk|us|fr|it|pt|nl|pl|tr|ru)$",
    re.IGNORECASE,
)

_CHANNEL_ALIASES = {
    # Spain
    "tve 1": "la 1",
    "tve1": "la 1",
    "tve la 1": "la 1",
    "tve la1": "la 1",
    "la1": "la 1",
    "la primera": "la 1",
    "tve 2": "la 2",
    "tve2": "la 2",
    "tve la 2": "la 2",
    "tve la2": "la 2",
    "la2": "la 2",
    "tv3 catalunya": "tv3",
    "tv3": "tv3",
    "tve internacional europa": "tve internacional",
    "tve internacional": "tve internacional",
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
    "sky cinema blockbuster": "sky cinema highlights",
    "sky cinema feelgood": "sky cinema family",
    "sky cinema premieren": "sky cinema premiere",
}


class HostBreaker:
    """Shared circuit-breaker so blocked/VPN-dropped hosts fail in 0 ms."""

    def __init__(self, cooldown_sec=600.0, failure_threshold=2):
        self._lock = threading.Lock()
        self._cooldown_sec = float(cooldown_sec)
        self._threshold = max(1, int(failure_threshold))
        self._blocked_until = {}
        self._fail_counts = {}

    def is_blocked(self, host):
        with self._lock:
            until = self._blocked_until.get(host, 0.0)
            if until <= time.monotonic():
                self._blocked_until.pop(host, None)
                return False
            return True

    def mark_failed(self, host, immediate=False):
        with self._lock:
            if immediate:
                self._blocked_until[host] = time.monotonic() + self._cooldown_sec
                self._fail_counts[host] = 0
                return
            cnt = self._fail_counts.get(host, 0) + 1
            self._fail_counts[host] = cnt
            if cnt >= self._threshold:
                self._blocked_until[host] = time.monotonic() + self._cooldown_sec
                self._fail_counts[host] = 0

    def mark_ok(self, host):
        with self._lock:
            self._fail_counts.pop(host, None)
            self._blocked_until.pop(host, None)

    def clear_all(self):
        with self._lock:
            self._fail_counts.clear()
            self._blocked_until.clear()


GLOBAL_HOST_BREAKER = HostBreaker(cooldown_sec=600.0, failure_threshold=2)


def get_tvguide_cache_dir():
    path = os.path.join(get_cache_root_dir(), "tvguide_cache")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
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
    s = str(norm_name).strip()
    for _ in range(2):
        prev = s
        s = _RE_TRAILING_COUNTRY.sub("", s).strip()
        s = _RE_REGIONAL_SUFFIX.sub("", s).strip()
        if s == prev:
            break
    if s in _CHANNEL_ALIASES:
        return _CHANNEL_ALIASES[s]
    compact = s.replace(" ", "")
    if compact in _CHANNEL_ALIASES:
        return _CHANNEL_ALIASES[compact]
    return s


def infer_channel_region(channel_name, fallback_lang="en"):
    raw = str(channel_name or "").upper()
    if re.search(r"(?:^|[\s\|\[\(])(?:DE|GER|AT|CH|DACH)(?:[\s\|\]\)\:]|$)", raw):
        return "de"
    if re.search(r"(?:^|[\s\|\[\(])(?:ES|SPA|ESP|MOVISTAR|TDT)(?:[\s\|\]\)\:]|$)", raw):
        return "es"
    norm = strip_regional_variant(normalize_channel_name(channel_name))
    de_markers = {
        "das erste", "zdf", "rtl", "sat 1", "prosieben", "kabel eins", "vox",
        "rtl zwei", "zdfneo", "zdfinfo", "3sat", "kika", "phoenix", "wdr", "ndr",
        "swr", "br", "mdr", "hr", "rbb", "nitro", "sixx", "super rtl",
    }
    es_markers = {
        "la 1", "la 2", "antena 3", "cuatro", "telecinco", "lasexta", "24 horas",
        "tdp", "vamos", "fdf", "energy", "divinity", "bemad", "neox", "nova", "mega",
        "atreseries", "clan", "paramount", "13tv", "dkiss", "ten", "tv3",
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
    3-Tier Alternative TV Guide Repository with O(1) RAM hash index + O(log N) bisect.
    Preserves XMLTV episode-num 'system' attribute (xmltv_ns vs onscreen) to avoid off-by-1 errors.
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
        self._settings_cache = {"ts": 0.0, "ttl": 7 * 86400, "region": "auto", "auto_bg": True, "root": ""}

    def is_staging_active(self):
        with self._lock:
            return len(self._staging_active) > 0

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
            if (now - self._settings_cache["ts"]) < 15.0:
                return self._settings_cache
        days = int(get_setting("alt_epg_refresh_days", 7) or 0)
        region = str(get_setting("tv_guide_region", "auto") or "auto")
        auto_bg = bool(get_setting("alt_epg_auto_bg", True))
        root = get_tvguide_cache_dir()
        with self._lock:
            if self._settings_cache.get("root") and self._settings_cache["root"] != root:
                self._mem_indexes.clear()
            snap = {
                "ts": now,
                "ttl": (days * 86400) if days > 0 else 0,
                "region": region,
                "auto_bg": auto_bg,
                "root": root,
            }
            self._settings_cache = snap
        return snap

    def _cache_filepath(self, key):
        return os.path.join(get_tvguide_cache_dir(), "guide_{}.json".format(key))

    def get_total_cache_stats(self):
        dirs = [
            os.path.join(USB_DIR, "tvguide_cache"),
            os.path.join(HDD_CACHE_DIR, "tvguide_cache"),
            os.path.join(ETC_DIR, "tmp", "tvguide_cache"),
            os.path.join(ETC_DIR, "tvguide_cache"),
        ]
        count = 0
        total_b = 0
        seen = set()
        for d in dirs:
            if d in seen or not os.path.isdir(d):
                continue
            seen.add(d)
            try:
                for fn in os.listdir(d):
                    fp = os.path.join(d, fn)
                    if os.path.isfile(fp):
                        count += 1
                        total_b += os.path.getsize(fp)
            except OSError:
                pass
        return {"count": count, "size_bytes": total_b, "size_fmt": format_bytes(total_b), "path": get_tvguide_cache_dir()}

    def clear_cache(self):
        with self._lock:
            self._mem_indexes.clear()
        dirs = [
            os.path.join(USB_DIR, "tvguide_cache"),
            os.path.join(HDD_CACHE_DIR, "tvguide_cache"),
            os.path.join(ETC_DIR, "tmp", "tvguide_cache"),
            os.path.join(ETC_DIR, "tvguide_cache"),
        ]
        for d in dirs:
            if os.path.isdir(d):
                try:
                    shutil.rmtree(d)
                except Exception as e:
                    print("[XStreamityPVR][TVGuide] Clear cache error:", e)
        get_tvguide_cache_dir()

    def _index_key_variants(self, target_map, key_str, val):
        for cand in (
            key_str,
            key_str.replace(" ", ""),
            strip_regional_variant(key_str),
            strip_regional_variant(key_str).replace(" ", ""),
        ):
            if cand and cand not in target_map:
                target_map[cand] = val

    def _build_fast_index(self, idx):
        aliases = idx.pop("_aliases", {}) if isinstance(idx, dict) else {}
        ch_icons = idx.pop("_channel_icons", {}) if isinstance(idx, dict) else {}
        fast_map = {}
        icon_map = {}

        for k, evs in idx.items():
            if not isinstance(evs, list) or not evs:
                continue
            starts = [float(e.get("s", 0)) for e in evs]
            entry = (k, evs, starts)
            self._index_key_variants(fast_map, k, entry)
            if isinstance(ch_icons, dict) and ch_icons.get(k):
                self._index_key_variants(icon_map, k, ch_icons[k])

        if isinstance(aliases, dict):
            for ak, target_k in aliases.items():
                entry = fast_map.get(target_k)
                if entry:
                    self._index_key_variants(fast_map, ak, entry)
                if isinstance(ch_icons, dict) and ch_icons.get(target_k):
                    self._index_key_variants(icon_map, ak, ch_icons[target_k])

        return {"raw": idx, "fast": fast_map, "icons": icon_map}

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
                ch_icons = {}
                cutoff = now - 6 * 3600
                for ch in raw_list:
                    if not isinstance(ch, dict):
                        continue
                    norm = normalize_channel_name(ch.get("name", ""))
                    if not norm:
                        continue
                    ch_logo = str(ch.get("logo") or ch.get("icon") or "").strip()
                    if ch_logo and norm not in ch_icons:
                        ch_icons[norm] = ch_logo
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

                if ch_icons:
                    idx["_channel_icons"] = ch_icons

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
                alias_map = {}
                ch_icons = {}
                idx = {}
                cutoff = now - 6 * 3600
                horizon = now + 7 * 86400

                for event, elem in ET.iterparse(io.BytesIO(xml_bytes), events=("end",)):
                    tag = elem.tag
                    if tag == "channel":
                        cid = elem.attrib.get("id", "")
                        dns = [
                            (dn.text or "").strip()
                            for dn in elem.findall("display-name")
                            if dn is not None and (dn.text or "").strip()
                        ]
                        norms = []
                        for dn in dns:
                            nn = normalize_channel_name(dn)
                            if nn and nn not in norms:
                                norms.append(nn)
                        cid_norm = normalize_channel_name(cid)
                        if cid_norm and cid_norm not in norms:
                            norms.append(cid_norm)
                        ic_el = elem.find("icon")
                        ch_icon = ic_el.attrib.get("src", "").strip() if ic_el is not None else ""
                        if cid and norms:
                            primary = norms[0]
                            ch_names[cid] = primary
                            if ch_icon and primary not in ch_icons:
                                ch_icons[primary] = ch_icon
                            for extra in norms[1:]:
                                if extra != primary and extra not in alias_map:
                                    alias_map[extra] = primary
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
                                ep_el = elem.find("episode-num")
                                ep_n = (ep_el.text or "").strip() if ep_el is not None else ""
                                ep_sys = (ep_el.attrib.get("system", "") or "").strip().lower() if ep_el is not None else ""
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
                                    "eps": ep_sys,
                                })
                        elem.clear()

                for norm in idx:
                    idx[norm].sort(key=lambda x: x["s"])
                if alias_map:
                    idx["_aliases"] = alias_map
                if ch_icons:
                    idx["_channel_icons"] = ch_icons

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
            bundle = None
            try:
                if key == "es_tdt":
                    bundle = self._build_tdt_to_staging()
                elif key == "epgshare_es":
                    bundle = self._build_epgshare_to_staging("es")
                elif key == "epgshare_de":
                    bundle = self._build_epgshare_to_staging("de")
            finally:
                with self._lock:
                    self._staging_active.discard(key)
                    still_active = len(self._staging_active) > 0
            if bundle is not None and not still_active:
                try:
                    if get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) == EPG_GAPFILL_AUTO:
                        from .epg_gap_filler import EPGGapFiller
                        EPGGapFiller.get_instance().fill_all_bouquet_gaps_async(respect_setting=True)
                except Exception as e:
                    print("[XStreamityPVR][TVGuide] post-staging gap-fill note:", e)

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

    def get_channel_icon(self, channel_name):
        """Non-blocking O(1) lookup of cached channel logo URL from USB/Flash TV Guide caches."""
        cfg_snap = self._get_cached_settings()
        if cfg_snap["region"] == "disabled" or not channel_name:
            return ""
        norm_ch = normalize_channel_name(channel_name)
        if not norm_ch:
            return ""
        reg_stripped = strip_regional_variant(norm_ch)
        reg = cfg_snap["region"]
        if reg not in ("es", "de"):
            reg = infer_channel_region(channel_name)
        if reg == "es":
            order = ("es_tdt", "epgshare_es")
        elif reg == "de":
            order = ("epgshare_de",)
        else:
            order = ("epgshare_de", "es_tdt", "epgshare_es")

        for bkey in order:
            bundle = self._get_bundle_nonblocking(bkey, allow_initial_sync=False)
            if not bundle:
                continue
            icons = bundle.get("icons") or {}
            for cand in (norm_ch, norm_ch.replace(" ", ""), reg_stripped, reg_stripped.replace(" ", "")):
                if cand and icons.get(cand):
                    return icons[cand]
        return ""

    def get_channel_events(self, channel_name, region_hint="auto", fallback_lang="en"):
        """Non-blocking lookup returning the full cached event list for a channel."""
        cfg_snap = self._get_cached_settings()
        if cfg_snap["region"] == "disabled" or not channel_name:
            return []
        norm_ch = normalize_channel_name(channel_name)
        if not norm_ch:
            return []

        reg = region_hint if region_hint in ("es", "de") else (
            cfg_snap["region"] if cfg_snap["region"] in ("es", "de") else infer_channel_region(channel_name, fallback_lang=fallback_lang)
        )
        if reg == "es":
            order = ("es_tdt", "epgshare_es")
        elif reg == "de":
            order = ("epgshare_de",)
        else:
            order = ("epgshare_de", "es_tdt", "epgshare_es")

        for bkey in order:
            bundle = self._get_bundle_nonblocking(bkey, allow_initial_sync=False)
            if not bundle:
                continue
            entry = self._lookup_in_bundle(bundle, norm_ch, fuzzy=False)
            if entry and entry[1]:
                return entry[1]
        return []

    def _lookup_in_bundle(self, bundle, norm_ch, fuzzy=False):
        if not bundle or not norm_ch:
            return None
        fast = bundle["fast"]
        reg_stripped = strip_regional_variant(norm_ch)
        for cand in (
            norm_ch,
            norm_ch.replace(" ", ""),
            reg_stripped,
            reg_stripped.replace(" ", ""),
        ):
            if cand:
                hit = fast.get(cand)
                if hit:
                    return hit

        if not fuzzy:
            return None

        raw = bundle["raw"]
        probe = reg_stripped or norm_ch
        best_k = None
        best_score = 0.0
        for k in raw.keys():
            if k in ("_aliases", "_channel_icons"):
                continue
            sim = difflib.SequenceMatcher(None, probe, k).ratio()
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
                        "ep_sys": cur.get("eps", ""),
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
                    "ep_sys": cur.get("eps", ""),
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
        hdr = {"User-Agent": _WIKI_UA, "Accept": "application/json"}

        try:
            su = "https://{}/w/api.php?action=query&list=search&srsearch={}&srlimit=3&format=json".format(
                host, quote(query_title)
            )
            r = sess.get(su, headers=hdr, timeout=(2.2, 4.0), verify=False)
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
            clean_best = re.sub(r"\([^)]*\)", "", best_title).strip().lower()
            sim = difflib.SequenceMatcher(None, query_title.lower(), clean_best).ratio()
            if sim < 0.45 and query_title.lower() not in best_title.lower():
                return None
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except Exception:
            return None

        if cancel_event and cancel_event.is_set():
            return None

        try:
            ru = "https://{}/api/rest_v1/page/summary/{}".format(host, quote(best_title.replace(" ", "_")))
            r2 = sess.get(ru, headers=hdr, timeout=(2.2, 4.0), verify=False)
            if r2.status_code != 200:
                r2.close()
                return None
            d = r2.json() or {}
            r2.close()
            extract = str(d.get("extract", "") or "").strip()
            if not extract or d.get("type") == "disambiguation":
                return None

            orig_img = str((d.get("originalimage") or {}).get("source", "") or "").strip()
            thumb_img = str((d.get("thumbnail") or {}).get("source", "") or "").strip()
            raster_exts = (".jpg", ".jpeg", ".png", ".webp")
            orig_ok = bool(orig_img and orig_img.lower().split("?")[0].endswith(raster_exts))
            thumb_ok = bool(thumb_img and thumb_img.lower().split("?")[0].endswith(raster_exts))

            cover_img = thumb_img if thumb_ok else (orig_img if orig_ok else "")
            large_img = orig_img if orig_ok else cover_img

            return {
                "title": str(d.get("title", best_title)).strip(),
                "summary": extract,
                "image": cover_img,
                "image_large": large_img,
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
            su = "https://api.tvmaze.com/singlesearch/shows?q={}&embed[]=cast".format(quote(show_title))
            r = sess.get(su, headers=hdr, timeout=(2.2, 4.5), verify=False)
            if r.status_code != 200:
                r.close()
                return None
            GLOBAL_HOST_BREAKER.mark_ok(host)
            show = r.json() or {}
            r.close()
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
            return None
        except Exception:
            return None

        show_id = show.get("id")
        name = str(show.get("name", "")).strip()
        if not name or not show_id:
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
        if season is not None and episode is not None and not (cancel_event and cancel_event.is_set()):
            try:
                eu = "https://api.tvmaze.com/shows/{}/episodebynumber?season={}&number={}".format(
                    show_id, int(season), int(episode)
                )
                r_ep = sess.get(eu, headers=hdr, timeout=(2.5, 4.5), verify=False)
                if r_ep.status_code == 200:
                    ep_match = r_ep.json() or None
                r_ep.close()
            except Exception:
                ep_match = None
        elif episode_title and not (cancel_event and cancel_event.is_set()):
            try:
                eu = "https://api.tvmaze.com/shows/{}/episodes".format(show_id)
                r_eps = sess.get(eu, headers=hdr, timeout=(2.5, 5.0), verify=False)
                episodes = r_eps.json() if r_eps.status_code == 200 else []
                r_eps.close()
                best_sim = 0.0
                for ep in (episodes or []):
                    en = str(ep.get("name", "")).strip()
                    if not en:
                        continue
                    esim = difflib.SequenceMatcher(None, episode_title.lower(), en.lower()).ratio()
                    if esim > best_sim and esim >= 0.68:
                        best_sim = esim
                        ep_match = ep
            except Exception:
                ep_match = None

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