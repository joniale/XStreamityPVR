# -*- coding: utf-8 -*-
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import unicodedata
from urllib.parse import quote, urlparse

import requests
from PIL import Image, ImageEnhance, ImageFilter
from requests.adapters import HTTPAdapter

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

from .pvr_config import (
    CACHE_MIN_FREE_MB_DEFAULT,
    ETC_DIR,
    HDD_CACHE_DIR,
    USB_DIR,
    format_bytes,
    get_cache_free_mb,
    get_cache_root_dir,
    get_setting,
)
from .tv_guide_providers import GLOBAL_HOST_BREAKER

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
_WIKI_UA = "XStreamityPVR/1.0 (https://github.com/joniale/XStreamityPVR; Enigma2 OpenViX)"

INDEX_VERSION = 2
FLUSH_DIRTY_THRESHOLD = 15

# Target dimensions & compression profiles
POSTER_MAX_SIZE = (340, 510)
POSTER_JPEG_QUALITY = 78

# Thumbs are saved as PNG so Enigma2 LoadPixmap / MultiContentEntryPixmapAlphaBlend always renders them natively
THUMB_SIZE = (66, 92)

# Backdrops heavily compressed to save USB space while keeping smooth blurred aesthetics
BACKDROP_MAX_SIZE = (640, 360)
BACKDROP_JPEG_QUALITY = 55

LOGO_MAX_SIZE = (420, 110)

_RE_CLEAN_PREFIX = re.compile(r"^\[\d+(?:\.\d+)?%?\]\s+")
_RE_BRACKETS = re.compile(r"\[.*?\]|\(.*?\)")
_RE_NON_ALNUM = re.compile(r"[^a-z0-9\s]+")

try:
    _RESAMP_LANCZOS = Image.Resampling.LANCZOS
    _RESAMP_BILINEAR = Image.Resampling.BILINEAR
except Exception:
    _RESAMP_LANCZOS = Image.ANTIALIAS
    _RESAMP_BILINEAR = Image.BILINEAR


def _norm_title_simple(title):
    s = _RE_CLEAN_PREFIX.sub("", str(title or "").strip())
    s = _RE_BRACKETS.sub(" ", s)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = _RE_NON_ALNUM.sub(" ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _safe_file_stem(key):
    digest = hashlib.sha1(str(key).encode("utf-8", errors="ignore")).hexdigest()[:16]
    prefix = re.sub(r"[^a-z0-9_]", "_", str(key).lower())[:22].strip("_")
    return "{}_{}".format(prefix, digest) if prefix else digest


def _to_rgb_on_bg(im, bg_color=(13, 17, 23)):
    # Always return a fresh image copy so callers can safely close it without closing `im`.
    if im.mode == "RGB":
        return im.copy()
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, bg_color)
        bg.paste(rgba, mask=rgba.split()[-1])
        rgba.close()
        return bg
    return im.convert("RGB")


def _build_wsrv_proxy_url(url, out_fmt="jpg", width=0):
    no_scheme = url.split("://", 1)[1] if "://" in url else url
    extra_w = "&w={}".format(int(width)) if width else ""
    return "https://wsrv.nl/?url={}{}&output={}".format(quote(no_scheme, safe="/:"), extra_w, out_fmt)


class MediaCacheManager:
    """
    Unified persistent artwork database on USB (shared across VOD, Series, Ratings,
    Smart Content Finder, and Live Extra EPG Info).

    - Zero automatic deletion while auto-purge is disabled (default OFF).
    - Enforces configurable minimum free space guard (default 800 MB).
    - Deduplicates assets across modules via canonical keys (tmdb/imdb/title+year) + aliases.
    - Stores heavily compressed JPEG backdrops (~15-35 KB), compact w340 JPEG posters (~25-45 KB),
      and Enigma2-native 66x92 PNG thumbnails for instant Listbox rendering.
    - Supports manual granular purging by item, section, playlist folder/category, age, or full reset.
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
        self._io_lock = threading.Lock()
        self._thread_local = threading.local()
        self._root = ""
        self._posters_root = ""
        self._index_path = ""
        self._assets = {}       # asset_id -> metadata dict
        self._aliases = {}      # alias_str -> asset_id
        self._dirty_count = 0
        self._dead_urls = {}    # url -> monotonic_ts (failed URL cooldown in RAM)
        self._low_space_warned = False
        self._sync_paths()
        self._load_index()

    def _get_session(self):
        sess = getattr(self._thread_local, "http_session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._thread_local.http_session = sess
        return sess

    def _sync_paths(self):
        root = get_cache_root_dir()
        if root == self._root and self._index_path:
            return False
        with self._lock:
            self._root = root
            self._posters_root = os.path.join(root, "posters")
            self._index_path = os.path.join(root, "media_index.json")
            for sub in ("movies", "series", "live", "backdrops", "logos", "thumbs"):
                try:
                    os.makedirs(os.path.join(self._posters_root, sub), exist_ok=True)
                except OSError:
                    pass
        return True

    def _ensure_synced(self):
        if self._sync_paths():
            self._load_index()

    def _subdir_for(self, kind, media_type):
        if kind == "backdrop":
            return "backdrops"
        if kind == "logo":
            return "logos"
        if kind == "thumb":
            return "thumbs"
        mt = str(media_type or "movie").lower()
        if mt in ("tv", "series", "episode"):
            return "series"
        if mt in ("live", "show", "news", "sports", "documentary"):
            return "live"
        return "movies"

    def _full_path(self, rel_path):
        if not rel_path:
            return ""
        if os.path.isabs(rel_path):
            return rel_path
        return os.path.join(self._posters_root, rel_path)

    def _load_index(self):
        with self._lock:
            self._assets = {}
            self._aliases = {}
            self._dirty_count = 0
            if not self._index_path or not os.path.isfile(self._index_path):
                return
            try:
                with open(self._index_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    assets = raw.get("assets", {})
                    aliases = raw.get("aliases", {})
                    if isinstance(assets, dict):
                        self._assets = assets
                    if isinstance(aliases, dict):
                        self._aliases = aliases
            except Exception as e:
                print("[XStreamityPVR][MediaCache] Index load error:", e)
                self._assets = {}
                self._aliases = {}

    def flush(self, force=False):
        self._ensure_synced()
        with self._lock:
            if not force and self._dirty_count <= 0:
                return
            if self._dirty_count <= 0 and os.path.isfile(self._index_path):
                return
            snap = {
                "_v": INDEX_VERSION,
                "assets": dict(self._assets),
                "aliases": dict(self._aliases),
            }
            self._dirty_count = 0
            idx_path = self._index_path

        with self._io_lock:
            try:
                os.makedirs(os.path.dirname(idx_path), exist_ok=True)
                tmp = idx_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(snap, f, ensure_ascii=False)
                os.replace(tmp, idx_path)
            except Exception as e:
                print("[XStreamityPVR][MediaCache] Index save error:", e)

    def _mark_dirty(self, immediate=False):
        should_flush = immediate
        with self._lock:
            self._dirty_count += 1
            if self._dirty_count >= FLUSH_DIRTY_THRESHOLD:
                should_flush = True
        if should_flush:
            self.flush(force=True)

    def get_min_free_mb(self):
        val = get_setting("cache_min_free_mb", CACHE_MIN_FREE_MB_DEFAULT)
        try:
            return max(50.0, float(val if val is not None else CACHE_MIN_FREE_MB_DEFAULT))
        except Exception:
            return float(CACHE_MIN_FREE_MB_DEFAULT)

    def can_write_cache(self):
        self._ensure_synced()
        free_mb = get_cache_free_mb(self._root)
        min_mb = self.get_min_free_mb()
        ok = free_mb >= min_mb
        if not ok and not self._low_space_warned:
            self._low_space_warned = True
            print(
                "[XStreamityPVR][MediaCache] Free space guard triggered: {:.0f} MB free < {:.0f} MB min. Caching paused (nothing deleted).".format(
                    free_mb, min_mb
                )
            )
        elif ok and self._low_space_warned:
            self._low_space_warned = False
        return ok

    def is_low_space(self):
        self._ensure_synced()
        return get_cache_free_mb(self._root) < self.get_min_free_mb()

    def build_canonical_key(self, media_type="movie", kind="poster", tmdb_id="", imdb_id="", title="", year="", url=""):
        mt = "tv" if str(media_type).lower() in ("tv", "series", "episode") else (
            "live" if str(media_type).lower() in ("live", "show", "news", "sports", "documentary") else "movie"
        )
        k_prefix = "" if kind == "poster" else (str(kind).lower() + ":")
        tid = str(tmdb_id or "").strip()
        iid = str(imdb_id or "").strip()
        if tid and tid.isdigit() and tid != "0":
            return "{}{}:tmdb:{}".format(k_prefix, mt, tid)
        if iid and iid.startswith("tt"):
            return "{}{}:imdb:{}".format(k_prefix, mt, iid)
        nt = _norm_title_simple(title)
        yr = str(year or "").strip()[:4]
        if nt:
            if yr and yr.isdigit():
                return "{}{}:norm:{}:{}".format(k_prefix, mt, nt, yr)
            return "{}{}:norm:{}".format(k_prefix, mt, nt)
        if url:
            h = hashlib.sha1(str(url).strip().encode("utf-8", errors="ignore")).hexdigest()[:16]
            return "{}url:{}".format(k_prefix, h)
        return ""

    def _build_lookup_candidates(self, kind="poster", media_type="movie", key="", aliases=None, tmdb_id="", imdb_id="", title="", year="", url=""):
        cands = []
        k_prefix = "" if kind == "poster" else (str(kind).lower() + ":")
        mt = "tv" if str(media_type).lower() in ("tv", "series", "episode") else (
            "live" if str(media_type).lower() in ("live", "show", "news", "sports", "documentary") else "movie"
        )

        def _add(c):
            if c and c not in cands:
                cands.append(c)

        if key:
            _add(key)
        for al in (aliases or []):
            if al:
                _add(str(al))
                if k_prefix and not str(al).startswith(k_prefix):
                    _add(k_prefix + str(al))

        tid = str(tmdb_id or "").strip()
        iid = str(imdb_id or "").strip()
        if tid and tid.isdigit() and tid != "0":
            _add("{}{}:tmdb:{}".format(k_prefix, mt, tid))
        if iid and iid.startswith("tt"):
            _add("{}{}:imdb:{}".format(k_prefix, mt, iid))

        nt = _norm_title_simple(title)
        yr = str(year or "").strip()[:4]
        if nt:
            if yr and yr.isdigit():
                _add("{}{}:norm:{}:{}".format(k_prefix, mt, nt, yr))
            _add("{}{}:norm:{}".format(k_prefix, mt, nt))
            if mt == "live":
                if yr and yr.isdigit():
                    _add("{}movie:norm:{}:{}".format(k_prefix, nt, yr))
                    _add("{}tv:norm:{}:{}".format(k_prefix, nt, yr))
                _add("{}movie:norm:{}".format(k_prefix, nt))
                _add("{}tv:norm:{}".format(k_prefix, nt))
        if url:
            h = hashlib.sha1(str(url).strip().encode("utf-8", errors="ignore")).hexdigest()[:16]
            _add("{}url:{}".format(k_prefix, h))
        return cands

    def _find_legacy_thumb(self, aliases):
        if not aliases:
            return ""
        legacy_dir = os.path.join(self._root, "poster_cache")
        if not os.path.isdir(legacy_dir):
            return ""
        for al in aliases:
            safe_fn = "".join(c if c.isalnum() else "_" for c in str(al)) + ".png"
            lp = os.path.join(legacy_dir, safe_fn)
            if os.path.isfile(lp) and os.path.getsize(lp) > 200:
                return lp
        return ""

    def get_asset(self, kind="poster", media_type="movie", key="", aliases=None, tmdb_id="", imdb_id="", title="", year="", url="", section="", folder=""):
        """
        Look up a cached local artwork file (0 network).
        For kind="thumb", always guarantees a PNG file compatible with Enigma2 LoadPixmap.
        Returns absolute local file path or "".
        """
        self._ensure_synced()
        cands = self._build_lookup_candidates(
            kind="poster" if kind == "thumb" else kind,
            media_type=media_type, key=key, aliases=aliases,
            tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year, url=url,
        )
        matched_id = None
        rel_path = ""
        poster_rel = ""
        with self._lock:
            for c in cands:
                aid = c if c in self._assets else self._aliases.get(c)
                if aid and aid in self._assets:
                    rec = self._assets[aid]
                    if kind == "thumb":
                        t_rel = rec.get("thumb_file") or ""
                        if t_rel and t_rel.lower().endswith(".png") and os.path.isfile(self._full_path(t_rel)):
                            matched_id = aid
                            rel_path = t_rel
                        elif rec.get("file") and os.path.isfile(self._full_path(rec["file"])):
                            matched_id = aid
                            poster_rel = rec["file"]
                    else:
                        fp_rel = rec.get("file") or ""
                        if fp_rel and os.path.isfile(self._full_path(fp_rel)):
                            matched_id = aid
                            rel_path = fp_rel
                    if matched_id:
                        rec["last_accessed"] = time.time()
                        if section and section not in rec.setdefault("sections", []):
                            rec["sections"].append(section)
                        if folder and folder not in rec.setdefault("folders", []):
                            rec["folders"].append(folder)
                        break

        if matched_id and rel_path:
            with self._lock:
                for al in (aliases or []):
                    if al and al not in self._aliases:
                        self._aliases[str(al)] = matched_id
            self._mark_dirty(immediate=False)
            return self._full_path(rel_path)

        # Lazily create (or convert old .jpg -> .png) compact 66x92 PNG thumb from canonical poster on disk (0 network!)
        if kind == "thumb" and matched_id and poster_rel:
            t_path = self._ensure_thumb_from_poster(matched_id, self._full_path(poster_rel))
            if t_path:
                return t_path

        # Read-only legacy fallback for old poster_cache/*.png thumbs
        if kind in ("thumb", "poster"):
            legacy = self._find_legacy_thumb(aliases)
            if legacy:
                return legacy
        return ""

    def get_poster_path(self, media_type="movie", key="", aliases=None, tmdb_id="", imdb_id="", title="", year="", url="", section="", folder=""):
        return self.get_asset(
            kind="poster", media_type=media_type, key=key, aliases=aliases,
            tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year, url=url,
            section=section, folder=folder,
        )

    def get_thumb_path(self, media_type="movie", key="", aliases=None, tmdb_id="", imdb_id="", title="", year="", url="", section="", folder=""):
        return self.get_asset(
            kind="thumb", media_type=media_type, key=key, aliases=aliases,
            tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year, url=url,
            section=section, folder=folder,
        )

    def _ensure_thumb_from_poster(self, asset_id, poster_path):
        if not poster_path or not os.path.isfile(poster_path):
            return ""
        if not self.can_write_cache():
            return ""
        stem = _safe_file_stem(asset_id)
        t_rel = os.path.join("thumbs", stem + ".png")
        t_abs = self._full_path(t_rel)
        try:
            os.makedirs(os.path.dirname(t_abs), exist_ok=True)
            im = Image.open(poster_path)
            im.load()
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            im.thumbnail(THUMB_SIZE, _RESAMP_LANCZOS)
            canvas = Image.new("RGBA", THUMB_SIZE, (16, 22, 34, 0))
            canvas.paste(im, ((THUMB_SIZE[0] - im.size[0]) // 2, (THUMB_SIZE[1] - im.size[1]) // 2), mask=im)
            im.close()
            tmp = t_abs + ".tmp"
            canvas.save(tmp, "PNG", compress_level=1)
            canvas.close()
            os.replace(tmp, t_abs)
            with self._lock:
                rec = self._assets.get(asset_id)
                if rec:
                    old_rel = rec.get("thumb_file") or ""
                    if old_rel and old_rel != t_rel:
                        old_abs = self._full_path(old_rel)
                        if os.path.isfile(old_abs):
                            try:
                                os.remove(old_abs)
                            except Exception:
                                pass
                    rec["thumb_file"] = t_rel
                    rec["thumb_bytes"] = os.path.getsize(t_abs)
            self._mark_dirty(immediate=False)
            return t_abs
        except Exception as e:
            print("[XStreamityPVR][MediaCache] Thumb PNG error:", e)
            return ""

    def register_alias(self, alias, target_key, section="", folder=""):
        if not alias or not target_key:
            return
        self._ensure_synced()
        with self._lock:
            if target_key in self._assets:
                self._aliases[str(alias)] = target_key
                rec = self._assets[target_key]
                if section and section not in rec.setdefault("sections", []):
                    rec["sections"].append(section)
                if folder and folder not in rec.setdefault("folders", []):
                    rec["folders"].append(folder)
        self._mark_dirty(immediate=False)

    def _encode_image(self, raw_bytes, kind, blur_backdrop=False):
        im = Image.open(io.BytesIO(raw_bytes))
        im.load()
        try:
            if im.size[0] < 8 or im.size[1] < 8:
                return None, None, ""

            if kind == "backdrop":
                bd = _to_rgb_on_bg(im, (13, 17, 23))
                bw, bh = BACKDROP_MAX_SIZE
                ratio = max(bw / float(max(1, bd.size[0])), bh / float(max(1, bd.size[1])))
                nw = max(bw, int(round(bd.size[0] * ratio)))
                nh = max(bh, int(round(bd.size[1] * ratio)))
                bd = bd.resize((nw, nh), _RESAMP_BILINEAR)
                left = (nw - bw) // 2
                top = (nh - bh) // 2
                bd = bd.crop((left, top, left + bw, top + bh))
                if blur_backdrop:
                    bd = bd.filter(ImageFilter.GaussianBlur(radius=3))
                    bd = ImageEnhance.Brightness(bd).enhance(0.45)
                buf = io.BytesIO()
                bd.save(buf, "JPEG", quality=BACKDROP_JPEG_QUALITY, optimize=True)
                bd.close()
                return buf.getvalue(), None, ".jpg"

            if kind == "logo":
                lg = im.convert("RGBA") if im.mode != "RGBA" else im.copy()
                lg.thumbnail(LOGO_MAX_SIZE, _RESAMP_LANCZOS)
                buf = io.BytesIO()
                lg.save(buf, "PNG", optimize=True, compress_level=9)
                lg.close()
                return buf.getvalue(), None, ".png"

            # Poster: compact JPEG w340x510 + Enigma2-native 66x92 PNG thumb
            p_im = _to_rgb_on_bg(im, (16, 22, 34))
            p_im.thumbnail(POSTER_MAX_SIZE, _RESAMP_LANCZOS)
            p_buf = io.BytesIO()
            p_im.save(p_buf, "JPEG", quality=POSTER_JPEG_QUALITY, optimize=True)
            p_im.close()

            t_im = im.convert("RGBA") if im.mode != "RGBA" else im.copy()
            t_im.thumbnail(THUMB_SIZE, _RESAMP_LANCZOS)
            canvas = Image.new("RGBA", THUMB_SIZE, (16, 22, 34, 0))
            canvas.paste(t_im, ((THUMB_SIZE[0] - t_im.size[0]) // 2, (THUMB_SIZE[1] - t_im.size[1]) // 2), mask=t_im)
            t_im.close()
            t_buf = io.BytesIO()
            canvas.save(t_buf, "PNG", compress_level=1)
            canvas.close()
            return p_buf.getvalue(), t_buf.getvalue(), ".jpg"
        finally:
            try:
                im.close()
            except Exception:
                pass

    def store_bytes(
        self,
        raw_bytes,
        kind="poster",
        media_type="movie",
        key="",
        aliases=None,
        tmdb_id="",
        imdb_id="",
        title="",
        year="",
        url="",
        section="",
        folder="",
        blur_backdrop=False,
    ):
        """
        Compress and persist raw image bytes into the unified USB media cache.
        Respects cache_min_free_mb (default 800 MB). Returns (main_path, thumb_path).
        """
        self._ensure_synced()
        if not raw_bytes or len(raw_bytes) < 200:
            return "", ""
        if not self.can_write_cache():
            return "", ""

        asset_id = key or self.build_canonical_key(
            media_type=media_type, kind=kind, tmdb_id=tmdb_id, imdb_id=imdb_id,
            title=title, year=year, url=url,
        )
        if not asset_id:
            return "", ""

        try:
            main_bytes, thumb_bytes, ext = self._encode_image(raw_bytes, kind=kind, blur_backdrop=blur_backdrop)
        except Exception as e:
            print("[XStreamityPVR][MediaCache] Encode error ({}): {}".format(kind, e))
            return "", ""

        if not main_bytes:
            return "", ""

        sub = self._subdir_for(kind, media_type)
        stem = _safe_file_stem(asset_id)
        rel_main = os.path.join(sub, stem + ext)
        abs_main = self._full_path(rel_main)
        rel_thumb = ""
        abs_thumb = ""

        try:
            os.makedirs(os.path.dirname(abs_main), exist_ok=True)
            tmp_m = abs_main + ".tmp"
            with open(tmp_m, "wb") as f:
                f.write(main_bytes)
            os.replace(tmp_m, abs_main)

            thumb_sz = 0
            if thumb_bytes:
                rel_thumb = os.path.join("thumbs", stem + ".png")
                abs_thumb = self._full_path(rel_thumb)
                os.makedirs(os.path.dirname(abs_thumb), exist_ok=True)
                tmp_t = abs_thumb + ".tmp"
                with open(tmp_t, "wb") as tf:
                    tf.write(thumb_bytes)
                os.replace(tmp_t, abs_thumb)
                thumb_sz = len(thumb_bytes)
        except Exception as e:
            print("[XStreamityPVR][MediaCache] Write error {}: {}".format(abs_main, e))
            return "", ""

        now = time.time()
        all_aliases = []
        for al in (aliases or []):
            if al:
                all_aliases.append(str(al))
        k_prefix = "" if kind == "poster" else (str(kind).lower() + ":")
        mt = "tv" if str(media_type).lower() in ("tv", "series", "episode") else (
            "live" if str(media_type).lower() in ("live", "show", "news", "sports", "documentary") else "movie"
        )
        nt = _norm_title_simple(title)
        yr = str(year or "").strip()[:4]
        if nt:
            if yr and yr.isdigit():
                all_aliases.append("{}{}:norm:{}:{}".format(k_prefix, mt, nt, yr))
            all_aliases.append("{}{}:norm:{}".format(k_prefix, mt, nt))
        if tmdb_id and str(tmdb_id).isdigit() and str(tmdb_id) != "0":
            all_aliases.append("{}{}:tmdb:{}".format(k_prefix, mt, tmdb_id))
        if imdb_id and str(imdb_id).startswith("tt"):
            all_aliases.append("{}{}:imdb:{}".format(k_prefix, mt, imdb_id))

        with self._lock:
            existing = self._assets.get(asset_id) or {}
            sections = list(existing.get("sections") or [])
            if section and section not in sections:
                sections.append(section)
            folders = list(existing.get("folders") or [])
            if folder and folder not in folders:
                folders.append(folder)

            self._assets[asset_id] = {
                "key": asset_id,
                "kind": kind,
                "media_type": mt,
                "file": rel_main,
                "thumb_file": rel_thumb or existing.get("thumb_file", ""),
                "size_bytes": len(main_bytes),
                "thumb_bytes": thumb_sz or int(existing.get("thumb_bytes", 0) or 0),
                "title": str(title or existing.get("title", "")).strip(),
                "year": yr or str(existing.get("year", "")),
                "source_url": str(url or existing.get("source_url", "")),
                "sections": sections,
                "folders": folders,
                "created_at": float(existing.get("created_at", now) or now),
                "last_accessed": now,
            }
            for al in all_aliases:
                if al and al != asset_id:
                    self._aliases[al] = asset_id

        self._mark_dirty(immediate=False)
        return abs_main, abs_thumb

    def _is_dead_url(self, url):
        with self._lock:
            ts = self._dead_urls.get(url)
            if ts is None:
                return False
            if (time.monotonic() - ts) > 600.0:
                self._dead_urls.pop(url, None)
                return False
            return True

    def _mark_dead_url(self, url):
        with self._lock:
            if len(self._dead_urls) > 2000:
                self._dead_urls.clear()
            self._dead_urls[url] = time.monotonic()

    def download_and_store(
        self,
        urls,
        kind="poster",
        media_type="movie",
        key="",
        aliases=None,
        tmdb_id="",
        imdb_id="",
        title="",
        year="",
        section="",
        folder="",
        blur_backdrop=False,
        cancel_event=None,
        use_proxy=True,
    ):
        """
        Check local USB MediaCache first; if missing, download once from candidate URLs
        (skipping HostBreaker-blocked hosts and dead URLs in RAM), compress, save to USB,
        and return (main_path, thumb_path, source_used).
        """
        if kind == "poster":
            local_poster = self.get_asset(
                kind="poster", media_type=media_type, key=key, aliases=aliases,
                tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year,
                section=section, folder=folder,
            )
            if local_poster:
                thumb = self.get_thumb_path(
                    media_type=media_type, key=key, aliases=aliases,
                    tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year,
                )
                return local_poster, thumb, "usb_cache"
        else:
            local = self.get_asset(
                kind=kind, media_type=media_type, key=key, aliases=aliases,
                tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year,
                section=section, folder=folder,
            )
            if local:
                return local, "", "usb_cache"

        if not urls:
            return "", "", ""

        sess = self._get_session()
        seen = set()
        out_fmt = "png" if kind == "logo" else "jpg"
        proxy_w = 400 if kind == "poster" else (640 if kind == "backdrop" else 0)

        for raw_u in urls:
            if cancel_event and cancel_event.is_set():
                return "", "", ""
            u = str(raw_u or "").strip()
            if not u or u.lower() == "n/a" or u in seen:
                continue
            seen.add(u)

            if os.path.isfile(u):
                try:
                    with open(u, "rb") as f:
                        data = f.read()
                    if data:
                        mp, tp = self.store_bytes(
                            data, kind=kind, media_type=media_type, key=key, aliases=aliases,
                            tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year, url=u,
                            section=section, folder=folder, blur_backdrop=blur_backdrop,
                        )
                        if mp:
                            return mp, tp, u
                        return u, "", u
                except Exception:
                    continue

            if not u.startswith(("http://", "https://")):
                continue
            if self._is_dead_url(u):
                continue

            host = (urlparse(u).hostname or "").lower()
            ua = _WIKI_UA if ("wikimedia.org" in host or "wikipedia.org" in host) else _UA
            content = None

            if host and not GLOBAL_HOST_BREAKER.is_blocked(host):
                try:
                    r = sess.get(u, headers={"User-Agent": ua}, timeout=(2.0, 4.5), verify=False)
                    if r.status_code == 200 and len(r.content) > 256:
                        content = r.content
                        GLOBAL_HOST_BREAKER.mark_ok(host)
                    r.close()
                except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                    GLOBAL_HOST_BREAKER.mark_failed(host, immediate=True)
                    content = None
                except Exception:
                    content = None

            if not content and use_proxy and host != "wsrv.nl" and not (cancel_event and cancel_event.is_set()):
                if not GLOBAL_HOST_BREAKER.is_blocked("wsrv.nl"):
                    try:
                        proxy_u = _build_wsrv_proxy_url(u, out_fmt=out_fmt, width=proxy_w)
                        rp = sess.get(proxy_u, headers={"User-Agent": _UA}, timeout=(3.0, 5.5), verify=False)
                        if rp.status_code == 200 and len(rp.content) > 256:
                            content = rp.content
                            GLOBAL_HOST_BREAKER.mark_ok("wsrv.nl")
                        rp.close()
                    except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
                        GLOBAL_HOST_BREAKER.mark_failed("wsrv.nl", immediate=True)
                        content = None
                    except Exception:
                        content = None

            if content:
                mp, tp = self.store_bytes(
                    content, kind=kind, media_type=media_type, key=key, aliases=aliases,
                    tmdb_id=tmdb_id, imdb_id=imdb_id, title=title, year=year, url=u,
                    section=section, folder=folder, blur_backdrop=blur_backdrop,
                )
                if mp:
                    return mp, tp, u
            else:
                self._mark_dead_url(u)

        return "", "", ""

    # ------------------------------------------------------------------
    # Stats & Granular Manual Purge API
    # ------------------------------------------------------------------
    def _delete_asset_files(self, rec):
        freed = 0
        for fk in ("file", "thumb_file"):
            rel = rec.get(fk)
            if rel:
                fp = self._full_path(rel)
                if os.path.isfile(fp):
                    try:
                        freed += os.path.getsize(fp)
                        os.remove(fp)
                    except Exception:
                        pass
        return freed

    def _remove_asset_keys_locked(self, target_ids):
        target_set = set(target_ids)
        freed = 0
        removed = 0
        for aid in list(target_set):
            rec = self._assets.pop(aid, None)
            if rec:
                freed += self._delete_asset_files(rec)
                removed += 1
        if removed:
            self._aliases = {ak: av for ak, av in self._aliases.items() if av not in target_set}
        return removed, freed

    def get_legacy_poster_stats(self):
        cnt = 0
        sz = 0
        for d in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
            ld = os.path.join(d, "poster_cache")
            if not os.path.isdir(ld):
                continue
            try:
                for fn in os.listdir(ld):
                    fp = os.path.join(ld, fn)
                    if os.path.isfile(fp):
                        cnt += 1
                        sz += os.path.getsize(fp)
            except OSError:
                pass
        return cnt, sz

    def get_stats(self):
        self._ensure_synced()
        counts = {"movies": 0, "series": 0, "live": 0, "backdrops": 0, "logos": 0, "thumbs": 0}
        sizes = {"movies": 0, "series": 0, "live": 0, "backdrops": 0, "logos": 0, "thumbs": 0}
        with self._lock:
            for rec in self._assets.values():
                kind = rec.get("kind", "poster")
                sub = self._subdir_for(kind, rec.get("media_type", "movie"))
                if sub in counts:
                    counts[sub] += 1
                    sizes[sub] += int(rec.get("size_bytes", 0) or 0)
                if rec.get("thumb_file"):
                    counts["thumbs"] += 1
                    sizes["thumbs"] += int(rec.get("thumb_bytes", 0) or 0)
        leg_cnt, leg_sz = self.get_legacy_poster_stats()
        total_bytes = sum(sizes.values()) + leg_sz
        total_count = sum(v for k, v in counts.items() if k != "thumbs") + leg_cnt
        free_mb = get_cache_free_mb(self._root)
        return {
            "root": self._posters_root,
            "counts": counts,
            "sizes": sizes,
            "legacy_count": leg_cnt,
            "legacy_bytes": leg_sz,
            "total_count": total_count,
            "total_bytes": total_bytes,
            "total_fmt": format_bytes(total_bytes),
            "free_mb": round(free_mb, 0),
            "min_free_mb": int(self.get_min_free_mb()),
            "auto_purge": bool(get_setting("cache_auto_purge_enabled", False)),
        }

    def get_folders_summary(self):
        self._ensure_synced()
        fmap = {}
        with self._lock:
            for rec in self._assets.values():
                sz = int(rec.get("size_bytes", 0) or 0) + int(rec.get("thumb_bytes", 0) or 0)
                folders = rec.get("folders") or []
                if not folders:
                    entry = fmap.setdefault("(No folder / Uncategorized)", [0, 0])
                    entry[0] += 1
                    entry[1] += sz
                else:
                    for fn in folders:
                        entry = fmap.setdefault(str(fn), [0, 0])
                        entry[0] += 1
                        entry[1] += sz
        out = [(fn, vals[0], vals[1]) for fn, vals in fmap.items()]
        out.sort(key=lambda x: x[2], reverse=True)
        return out

    def get_items_for_browser(self, section=None, folder=None, older_than_days=0, limit=300):
        self._ensure_synced()
        now = time.time()
        cutoff = (now - float(older_than_days) * 86400.0) if older_than_days > 0 else 0.0
        rows = []
        with self._lock:
            for aid, rec in self._assets.items():
                kind = rec.get("kind", "poster")
                sub = self._subdir_for(kind, rec.get("media_type", "movie"))
                if section and section != "all" and sub != section:
                    continue
                if folder:
                    r_folders = rec.get("folders") or []
                    if folder == "(No folder / Uncategorized)":
                        if r_folders:
                            continue
                    elif folder not in r_folders:
                        continue
                la = float(rec.get("last_accessed", rec.get("created_at", 0)) or 0)
                if cutoff > 0 and la >= cutoff:
                    continue
                rows.append({
                    "key": aid,
                    "title": rec.get("title") or aid,
                    "year": rec.get("year", ""),
                    "section": sub,
                    "size_bytes": int(rec.get("size_bytes", 0) or 0) + int(rec.get("thumb_bytes", 0) or 0),
                    "last_accessed": la,
                    "folders": list(rec.get("folders") or []),
                })
        rows.sort(key=lambda x: x["last_accessed"], reverse=False)
        return rows[:limit]

    def purge_by_id(self, asset_id):
        self._ensure_synced()
        with self._lock:
            rem, freed = self._remove_asset_keys_locked([asset_id])
        if rem:
            self.flush(force=True)
        return rem, freed

    def purge_by_title(self, title, year=""):
        """Remove all cached posters/backdrops/logos matching a single title (used by LiveExtraInfo purge)."""
        self._ensure_synced()
        nt = _norm_title_simple(title)
        if not nt:
            return 0, 0
        targets = []
        with self._lock:
            for aid, rec in self._assets.items():
                if _norm_title_simple(rec.get("title", "")) == nt:
                    if not year or not rec.get("year") or str(rec.get("year")) == str(year):
                        targets.append(aid)
            rem, freed = self._remove_asset_keys_locked(targets)
        if rem:
            self.flush(force=True)
        return rem, freed

    def purge_by_section(self, section):
        self._ensure_synced()
        if section == "legacy":
            freed = 0
            rem = 0
            for d in (USB_DIR, HDD_CACHE_DIR, ETC_DIR):
                ld = os.path.join(d, "poster_cache")
                if os.path.isdir(ld):
                    for fn in os.listdir(ld):
                        fp = os.path.join(ld, fn)
                        if os.path.isfile(fp):
                            try:
                                freed += os.path.getsize(fp)
                                os.remove(fp)
                                rem += 1
                            except Exception:
                                pass
                    try:
                        shutil.rmtree(ld, ignore_errors=True)
                    except Exception:
                        pass
            return rem, freed

        if section == "thumbs":
            freed = 0
            rem = 0
            with self._lock:
                for rec in self._assets.values():
                    t_rel = rec.get("thumb_file")
                    if t_rel:
                        fp = self._full_path(t_rel)
                        if os.path.isfile(fp):
                            try:
                                freed += os.path.getsize(fp)
                                os.remove(fp)
                                rem += 1
                            except Exception:
                                pass
                        rec["thumb_file"] = ""
                        rec["thumb_bytes"] = 0
            self.flush(force=True)
            return rem, freed

        if section == "all":
            with self._lock:
                rem, freed = self._remove_asset_keys_locked(list(self._assets.keys()))
                self._aliases.clear()
                self._dead_urls.clear()
            l_rem, l_freed = self.purge_by_section("legacy")
            self.flush(force=True)
            return rem + l_rem, freed + l_freed

        targets = []
        with self._lock:
            for aid, rec in self._assets.items():
                if self._subdir_for(rec.get("kind", "poster"), rec.get("media_type", "movie")) == section:
                    targets.append(aid)
            rem, freed = self._remove_asset_keys_locked(targets)
        if rem:
            self.flush(force=True)
        return rem, freed

    def purge_by_folder(self, folder_name):
        """
        Remove a folder association from assets. If an asset is ONLY used by that folder,
        delete its file from disk as well (shared assets used by other folders are preserved).
        """
        self._ensure_synced()
        to_delete = []
        updated = 0
        with self._lock:
            for aid, rec in list(self._assets.items()):
                folders = list(rec.get("folders") or [])
                if folder_name == "(No folder / Uncategorized)":
                    if not folders:
                        to_delete.append(aid)
                elif folder_name in folders:
                    if len(folders) <= 1:
                        to_delete.append(aid)
                    else:
                        folders.remove(folder_name)
                        rec["folders"] = folders
                        updated += 1
            rem, freed = self._remove_asset_keys_locked(to_delete)
        if rem or updated:
            self.flush(force=True)
        return rem, freed

    def purge_older_than(self, days):
        self._ensure_synced()
        if int(days or 0) <= 0:
            return 0, 0
        cutoff = time.time() - (float(days) * 86400.0)
        targets = []
        with self._lock:
            for aid, rec in self._assets.items():
                la = float(rec.get("last_accessed", rec.get("created_at", 0)) or 0)
                if la < cutoff:
                    targets.append(aid)
            rem, freed = self._remove_asset_keys_locked(targets)
        if rem:
            self.flush(force=True)
        return rem, freed

    def auto_purge_if_enabled(self):
        """
        Strictly NO-OP unless the user explicitly enabled cache_auto_purge_enabled
        AND set poster_cache_retention_days > 0.
        """
        if not bool(get_setting("cache_auto_purge_enabled", False)):
            return 0, 0
        ret_days = int(get_setting("poster_cache_retention_days", 0) or 0)
        if ret_days <= 0:
            return 0, 0
        return self.purge_older_than(ret_days)