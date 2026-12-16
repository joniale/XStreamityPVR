# -*- coding: utf-8 -*-
import json
import os
import re
import threading
import time

from .pvr_config import (
    EPG_GAPFILL_AUTO,
    EPG_GAPFILL_DISABLED,
    get_cache_root_dir,
    get_effective_epg_language_code,
    get_setting,
)
from .tv_guide_providers import (
    TVGuideRepository,
    infer_channel_region,
    normalize_channel_name,
    strip_regional_variant,
)

try:
    from enigma import eEPGCache, eServiceReference, eTimer
    from twisted.internet import reactor
    HAS_ENIGMA = True
except ImportError:
    eEPGCache = None
    eServiceReference = None
    eTimer = None
    reactor = None
    HAS_ENIGMA = False

_RE_CHANNEL_XML = re.compile(
    r'<channel\s+id="[^"]*"[^>]*>([^<]+)</channel>(?:\s*<!--\s*(.*?)\s*-->)?',
    re.IGNORECASE,
)


def _is_iptv_sref(ref_str):
    if not ref_str:
        return False
    lower = str(ref_str).lower()
    if "127.0.0.1" in lower and "/stream.ts" in lower:
        return False
    if ":/" in ref_str and ("/media/" in lower or "/tmp/" in lower) and "http" not in lower:
        return False
    return (
        "http%3a" in lower
        or "https%3a" in lower
        or "http://" in lower
        or "https://" in lower
        or "rtsp%3a" in lower
        or "rtmp%3a" in lower
        or "example.m3u8" in lower
    )


def _canonicalize_iptv_sref(raw_ref):
    """
    Convert a bouquet line (#SERVICE 5002:0:1:0:5928:261d:0:0:0:0:http...)
    into the DVB-mapped eEPGCache key used by OpenViX / BouquetMakerXtream / XStreamity
    when SID/TSID/ONID are non-zero, otherwise return the clean service ref without name tail.
    """
    s = str(raw_ref or "").strip()
    if not s:
        return ""
    parts = s.split(":")
    if len(parts) >= 11:
        clean_parts = parts[:11]
        clean_ref = ":".join(clean_parts)
    else:
        clean_ref = s

    if len(parts) >= 7:
        f3, f4, f5, f6 = parts[3].strip(), parts[4].strip(), parts[5].strip(), parts[6].strip()
        if any(x not in ("", "0") for x in (f3, f4, f5)):
            return "1:0:1:{}:{}:{}:{}:0:0:0:http%3a//example.m3u8".format(f3, f4, f5, f6 or "0")
    return clean_ref


def _map_genre_nibble(genre_text):
    g = str(genre_text or "").lower()
    if not g:
        return 0
    if any(w in g for w in ("cine", "pelíc", "pelic", "movie", "film", "spielfilm", "drama", "thriller", "comedia", "comedy", "acción", "action", "terror", "horror", "sci-fi")):
        return 0x10
    if any(w in g for w in ("noticia", "informativo", "news", "nachricht", "telediario", "actualidad")):
        return 0x20
    if any(w in g for w in ("concurso", "entretenimiento", "show", "talk", "magazine", "variedades")):
        return 0x30
    if any(w in g for w in ("deporte", "fútbol", "futbol", "sport", "fußball", "tenis", "motor", "baloncesto")):
        return 0x40
    if any(w in g for w in ("infantil", "kids", "niños", "dibujos", "kinder", "animación", "animation")):
        return 0x50
    if any(w in g for w in ("música", "musica", "music", "musik", "concierto")):
        return 0x60
    if any(w in g for w in ("documental", "doku", "documentary", "ciencia", "historia", "naturaleza")):
        return 0x80
    return 0


def _overlaps_any(s_ts, e_ts, intervals):
    dur = e_ts - s_ts
    tol = 120 if dur > 600 else 0
    for ex_s, ex_e in intervals:
        ex_dur = ex_e - ex_s
        eff_tol = min(tol, 120 if ex_dur > 600 else 0)
        if s_ts < (ex_e - eff_tol) and e_ts > (ex_s + eff_tol):
            return True
    return False


class EPGGapFiller:
    """
    Safely injects Alternative TV Guide / LiveExtraInfo EPG events into OpenViX's
    central eEPGCache ONLY for empty channels or empty time slots.
    Read-before-write guarantee: never overwrites or flushes official server/DVB EPG.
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
        self._ref_index = {}  # norm_name -> set(srefs)
        self._ref_index_ts = 0.0
        self._pending_jobs = []  # list of (sref_str, list_of_event_dicts)
        self._drain_timer = None
        self._draining = False
        self._batch_running = False
        self._batch_stats = {"channels": 0, "injected": 0, "preserved": 0}
        self._batch_on_done = None

    def _add_ref(self, index, ch_name, raw_sref):
        if not ch_name or not _is_iptv_sref(raw_sref):
            return
        canon = _canonicalize_iptv_sref(raw_sref)
        if not canon:
            return
        norm = normalize_channel_name(ch_name)
        if not norm:
            return
        stripped = strip_regional_variant(norm)
        for key in (norm, norm.replace(" ", ""), stripped, stripped.replace(" ", "")):
            if key:
                s = index.setdefault(key, set())
                s.add(canon)
                if canon != raw_sref:
                    s.add(raw_sref)

    def build_iptv_ref_index(self, force=False):
        now = time.monotonic()
        with self._lock:
            if not force and self._ref_index and (now - self._ref_index_ts) < 300.0:
                return self._ref_index

        index = {}

        # 1. Scan OpenViX IPTV userbouquets (/etc/enigma2/userbouquet.*.tv)
        e2_dir = "/etc/enigma2"
        if os.path.isdir(e2_dir):
            try:
                for fn in sorted(os.listdir(e2_dir)):
                    if not (fn.startswith("userbouquet.") and fn.endswith(".tv")):
                        continue
                    fp = os.path.join(e2_dir, fn)
                    if not os.path.isfile(fp):
                        continue
                    try:
                        with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                            for line in f:
                                if not line.startswith("#SERVICE "):
                                    continue
                                payload = line[9:].strip()
                                if payload.startswith("1:64:"):
                                    continue
                                if not _is_iptv_sref(payload):
                                    continue
                                parts = payload.split(":")
                                ch_name = ":".join(parts[11:]).strip() if len(parts) > 11 else ""
                                if ch_name:
                                    self._add_ref(index, ch_name, payload)
                    except Exception:
                        continue
            except Exception:
                pass

        # 2. Scan /etc/epgimport/*.channels.xml (IPTV lines only)
        epgi_dir = "/etc/epgimport"
        if os.path.isdir(epgi_dir):
            try:
                for fn in sorted(os.listdir(epgi_dir)):
                    if not fn.endswith(".channels.xml"):
                        continue
                    fp = os.path.join(epgi_dir, fn)
                    if not os.path.isfile(fp):
                        continue
                    try:
                        with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                            for line in f:
                                m = _RE_CHANNEL_XML.search(line)
                                if not m:
                                    continue
                                raw_ref = m.group(1).strip()
                                ch_name = (m.group(2) or "").strip()
                                if ch_name and _is_iptv_sref(raw_ref):
                                    self._add_ref(index, ch_name, raw_ref)
                    except Exception:
                        continue
            except Exception:
                pass

        # 3. Scan XStreamityPVR active playlist + live_map_*.json (never wakes HDD)
        try:
            from .. import xstreamity_globals as glob
            pl = getattr(glob, "active_playlist", None) or {}
            full_url = str((pl.get("playlist_info") or {}).get("full_url", "") or "")
            pl_name = str((pl.get("playlist_info") or {}).get("name", "") or "")
            if full_url and pl_name:
                unique_ref = sum(ord(c) for c in full_url)
                safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in pl_name)
                map_file = os.path.join(get_cache_root_dir(), "live_map_{}.json".format(safe_name))
                if os.path.isfile(map_file):
                    with open(map_file, "r", encoding="utf-8") as f:
                        mdata = json.load(f) or {}
                    for st in (mdata.get("streams") or []):
                        sid_s = str(st.get("id", ""))
                        cname = str(st.get("name", "")).strip()
                        if sid_s.isdigit() and cname:
                            sid = int(sid_s)
                            b1 = sid // 65535
                            b2 = sid - (b1 * 65535)
                            x_ref = "1:0:1:{:x}:{:x}:{:x}:0:0:0:0:http%3a//example.m3u8".format(b1, b2, unique_ref)
                            self._add_ref(index, cname, x_ref)
        except Exception:
            pass

        with self._lock:
            self._ref_index = index
            self._ref_index_ts = now
        return index

    def find_refs_for_channel(self, channel_name, extra_refs=None):
        index = self.build_iptv_ref_index()
        refs = set()
        norm = normalize_channel_name(channel_name)
        if norm:
            stripped = strip_regional_variant(norm)
            for key in (norm, norm.replace(" ", ""), stripped, stripped.replace(" ", "")):
                if key and key in index:
                    refs.update(index[key])
        for er in (extra_refs or []):
            if er and _is_iptv_sref(er):
                refs.add(_canonicalize_iptv_sref(er))
        return list(refs)

    def _inject_sref_on_main_thread(self, sref_str, candidate_events):
        """
        MUST run on Enigma2 main thread.
        Reads existing events from eEPGCache first and ONLY inserts events that do NOT
        overlap any existing official event on that service_ref.
        Uses eServiceReference instance to guarantee SWIG C++ compatibility.
        Returns (injected_count, preserved_count).
        """
        if not HAS_ENIGMA or eEPGCache is None or eServiceReference is None or not sref_str or not candidate_events:
            return 0, 0
        epgcache = eEPGCache.getInstance()
        if epgcache is None:
            return 0, 0

        try:
            sref_obj = eServiceReference(str(sref_str).strip())
        except Exception:
            return 0, 0

        existing_intervals = []
        try:
            # Query standard Enigma2 4-tuple criteria
            raw_rows = epgcache.lookupEvent(["IBD", (sref_str, -1, -1, -1)]) or []
            if not raw_rows:
                raw_rows = epgcache.lookupEvent(["IBD", (sref_obj, -1, -1, -1)]) or []
            for row in raw_rows:
                if row and len(row) >= 3 and row[1] is not None and row[2]:
                    b = int(row[1])
                    d = int(row[2])
                    if b > 0 and d > 0:
                        existing_intervals.append((b, b + d))
        except Exception as e:
            print("[XStreamityPVR][GapFiller] lookupEvent note:", e)

        now = int(time.time())
        to_insert = []
        preserved = 0
        accepted_intervals = list(existing_intervals)

        sorted_cands = sorted(candidate_events, key=lambda x: int(x.get("s", 0)))
        for ev in sorted_cands:
            try:
                s_ts = int(ev.get("s", 0))
                e_ts = int(ev.get("e", 0))
                dur = e_ts - s_ts
                title = str(ev.get("t", "") or "").strip()
                if s_ts <= 0 or dur <= 0 or dur > 86400 or not title:
                    continue
                if e_ts <= (now - 1800):
                    continue

                if _overlaps_any(s_ts, e_ts, accepted_intervals):
                    if _overlaps_any(s_ts, e_ts, existing_intervals):
                        preserved += 1
                    continue

                sub = str(ev.get("st", "") or "").strip()
                if sub.lower() == title.lower():
                    sub = ""
                desc = str(ev.get("d", "") or "").strip()
                cat_nr = int(_map_genre_nibble(ev.get("g", "")))

                # Strict 6-element tuple: (start, duration, title, subtitle, description, category_id)
                to_insert.append((int(s_ts), int(dur), str(title), str(sub), str(desc), int(cat_nr)))
                accepted_intervals.append((s_ts, e_ts))
            except Exception:
                continue

        if not to_insert:
            return 0, preserved

        injected = 0
        try:
            # Pass eServiceReference instance directly as EPGImport OudeisImporter does
            for i in range(0, len(to_insert), 40):
                chunk = tuple(to_insert[i : i + 40])
                try:
                    epgcache.importEvent(sref_obj, chunk)
                except TypeError:
                    epgcache.importEvent(sref_str, chunk)
                injected += len(chunk)
        except Exception as e:
            print("[XStreamityPVR][GapFiller] importEvent error on {}: {}".format(sref_str, e))

        return injected, preserved

    def _enqueue_main_thread_jobs(self, jobs, is_batch=False, on_done=None):
        if not HAS_ENIGMA or reactor is None or eTimer is None:
            if on_done:
                on_done({"channels": 0, "injected": 0, "preserved": 0})
            return

        with self._lock:
            self._pending_jobs.extend(jobs)
            if is_batch:
                self._batch_on_done = on_done

        def _kick():
            if self._drain_timer is None:
                self._drain_timer = eTimer()
                self._drain_timer.callback.append(self._drain_step)
            if not self._draining:
                self._draining = True
                self._drain_timer.start(40, False)

        try:
            reactor.callFromThread(_kick)
        except Exception:
            pass

    def _drain_step(self):
        batch = []
        done_cb = None
        stats_snap = None
        with self._lock:
            for _ in range(10):
                if self._pending_jobs:
                    batch.append(self._pending_jobs.pop(0))
                else:
                    break
            finished_all = (len(self._pending_jobs) == 0)

        for sref_str, events in batch:
            inj, pres = self._inject_sref_on_main_thread(sref_str, events)
            with self._lock:
                self._batch_stats["channels"] += 1
                self._batch_stats["injected"] += inj
                self._batch_stats["preserved"] += pres

        if finished_all:
            with self._lock:
                if self._drain_timer is not None:
                    try:
                        self._drain_timer.stop()
                    except Exception:
                        pass
                self._draining = False
                if self._batch_running:
                    self._batch_running = False
                    stats_snap = dict(self._batch_stats)
                    done_cb = self._batch_on_done
                    self._batch_on_done = None
            if stats_snap is not None and stats_snap.get("injected", 0) > 0:
                print(
                    "[XStreamityPVR][GapFiller] Complete: {} gap events injected across {} refs ({} official events preserved untouched).".format(
                        stats_snap["injected"], stats_snap["channels"], stats_snap["preserved"]
                    )
                )
            if done_cb:
                try:
                    done_cb(stats_snap or {"channels": 0, "injected": 0, "preserved": 0})
                except Exception as e:
                    print("[XStreamityPVR][GapFiller] on_done callback error:", e)

    def fill_from_live_enricher(self, enriched_result, extra_srefs=None, respect_setting=True):
        """
        Called when LiveExtraInfoScreen or background pre-cache finds EPG for a broadcast
        that had NO native official EPG. Only injects into empty eEPGCache slots.
        """
        if respect_setting and get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) == EPG_GAPFILL_DISABLED:
            return
        if not isinstance(enriched_result, dict):
            return

        ch_name = str(enriched_result.get("channel_name", "") or "").strip()
        if not ch_name:
            return
        refs = self.find_refs_for_channel(ch_name, extra_refs=extra_srefs)
        if not refs:
            return

        events = []
        orig_title = str(enriched_result.get("orig_epg_title", "") or "").strip()
        s_ts = int(float(enriched_result.get("start_ts", 0) or 0))
        e_ts = int(float(enriched_result.get("end_ts", 0) or 0))
        title = str(enriched_result.get("display_title") or enriched_result.get("epg_title") or "").strip()
        if enriched_result.get("episode_code") and enriched_result["episode_code"] not in title:
            title = "{} ({})".format(title, enriched_result["episode_code"])
        desc = str(enriched_result.get("enriched_desc") or enriched_result.get("epg_desc") or "").strip()
        sub = str(enriched_result.get("episode_title") or "").strip()
        genres = str(enriched_result.get("genres") or "").strip()

        if not orig_title and s_ts > 0 and e_ts > s_ts and title:
            events.append({"s": s_ts, "e": e_ts, "t": title, "st": sub, "d": desc, "g": genres})

        ns = int(float(enriched_result.get("next_start_ts", 0) or 0))
        ne = int(float(enriched_result.get("next_end_ts", 0) or 0))
        nt = str(enriched_result.get("next_title") or "").strip()
        nd = str(enriched_result.get("next_desc") or "").strip()
        if ns > 0 and ne > ns and nt:
            events.append({"s": ns, "e": ne, "t": nt, "st": "", "d": nd, "g": genres})

        # Also grab full multi-day guide schedule for this channel if cached in TVGuideRepository
        try:
            lang = get_effective_epg_language_code()
            full_evs = TVGuideRepository.get_instance().get_channel_events(ch_name, fallback_lang=lang)
            if full_evs:
                events.extend(full_evs)
        except Exception:
            pass

        if not events:
            return

        jobs = [(r, events) for r in refs]
        self._enqueue_main_thread_jobs(jobs, is_batch=False)

    def fill_all_bouquet_gaps_async(self, on_done=None, respect_setting=True):
        """
        Scan all IPTV bouquet & XStreamity channels in background, match against
        cached Alternative TV Guide bundles (TDTChannels / EPGShare01), and gap-fill
        empty OpenViX eEPGCache slots safely.
        """
        if respect_setting and get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) != EPG_GAPFILL_AUTO:
            if on_done:
                on_done({"channels": 0, "injected": 0, "preserved": 0})
            return

        with self._lock:
            if self._batch_running:
                if on_done:
                    on_done({"channels": 0, "injected": 0, "preserved": 0, "busy": True})
                return
            self._batch_running = True
            self._batch_stats = {"channels": 0, "injected": 0, "preserved": 0}

        def _worker():
            try:
                index = self.build_iptv_ref_index(force=True)
                repo = TVGuideRepository.get_instance()
                lang = get_effective_epg_language_code()
                reg_setting = str(get_setting("tv_guide_region", "auto") or "auto")
                if reg_setting == "disabled":
                    with self._lock:
                        self._batch_running = False
                    if on_done:
                        self._enqueue_main_thread_jobs([], is_batch=True, on_done=on_done)
                    return

                # Deduplicate refs -> pick best matching schedule per unique sref
                sref_to_names = {}
                for norm_name, ref_set in index.items():
                    for r in ref_set:
                        sref_to_names.setdefault(r, []).append(norm_name)

                jobs = []
                for sref, names in sref_to_names.items():
                    best_evs = None
                    names_sorted = sorted(names, key=len, reverse=True)
                    for nm in names_sorted:
                        reg = reg_setting if reg_setting in ("es", "de") else infer_channel_region(nm, fallback_lang=lang)
                        evs = repo.get_channel_events(nm, region_hint=reg, fallback_lang=lang)
                        if evs:
                            best_evs = evs
                            break
                    if best_evs:
                        jobs.append((sref, best_evs))

                self._enqueue_main_thread_jobs(jobs, is_batch=True, on_done=on_done)
            except Exception as e:
                print("[XStreamityPVR][GapFiller] Batch scan error:", e)
                with self._lock:
                    self._batch_running = False
                if on_done:
                    self._enqueue_main_thread_jobs([], is_batch=True, on_done=on_done)

        threading.Thread(target=_worker, daemon=True).start()