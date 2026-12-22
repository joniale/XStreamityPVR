# -*- coding: utf-8 -*-
import re
import time
import types
from urllib.parse import unquote

from Components.ActionMap import ActionMap
from Components.config import config
from enigma import eEPGCache, eServiceCenter, eServiceReference, eTimer
from Screens.MessageBox import MessageBox
from ServiceReference import ServiceReference
import Tools.Notifications as Notifications

from .connection_manager import ConnectionManager
from .live_pvr_helpers import (
    handle_live_record_menu,
    open_live_extra_info_from_sref,
    prompt_active_recording_guard,
    start_buffer_record_play,
)
from .live_pvr_session import LivePVRSessionManager
from .pvr_config import EPG_GAPFILL_AUTO, SAFE_MODE_ALWAYS, get_setting, is_single_connection_enforced

_INSTALLED = False
_EPGIMPORT_HOOKED = False
_POST_EPGI_TIMERS = []
_LAST_TIMESHIFT_STOP_TS = 0.0
_ROOT_SESSION = None

_LIVE_INFO_KEY_TO_ACTION = {
    "stop_live": "stop",
    "info_long": "info_long",
    "epg_long": "epg_long",
    "subtitle_long": "subtitle_long",
    "help_long": "displayHelp_long",
    "text_btn": "text",
    "yellow_long": "yellow_long",
    "yellow_infobar": "yellow",
}

_CSEL_ALLOWED_KEY_MODES = (
    "stop_live",
    "info_long",
    "epg_long",
    "subtitle_long",
    "help_long",
    "text_btn",
)

_DECORATIVE_NAME_RE = re.compile(r"^[\s\-_=*#<>[\]|~─▬━═•·░▓█■▪▫□◆◇●○┃│►◄▶◀❖✦✧★☆:/\\.]+$")
_SINGLE_CHAR_DIVIDER_PREFIXES = (
    "▬", "─", "━", "═", "▌", "▐", "■", "▪", "▫", "□", "◆", "◇", "●", "○",
    "░", "▓", "█", "┃", "│", "►", "◄", "▶", "◀", "❖", "✦", "✧",
)
_MULTI_CHAR_DIVIDER_PREFIXES = (
    "--", "**", "==", "##", "<<", ">>", "••", "··", "||", "::", "~~",
)
_WRAP_DIVIDER_CHARS = frozenset("-_=*#~•·|▬─━═■▪◆●○┃│░▓█")
_INVISIBLE_STRIP_CHARS = "\ufeff\u200b\u200c\u200d\xa0 \t\r\n"
_DUMMY_URL_SUBSTRINGS = (
    "example.com",
    "example.m3u8",
    "://0.0.0.0",
    "://127.0.0.1:0",
    "://localhost:0",
    "/dummy",
    "/placeholder",
)


def _is_decorative_label(text):
    """Return True if a service name is a visual divider/label (e.g. '▬ Germany [DE] ▬')."""
    s = str(text or "").strip(_INVISIBLE_STRIP_CHARS)
    if not s:
        return True
    if _DECORATIVE_NAME_RE.match(s):
        return True
    if s.startswith(_SINGLE_CHAR_DIVIDER_PREFIXES) or s.startswith(_MULTI_CHAR_DIVIDER_PREFIXES):
        return True
    if len(s) >= 3 and s[0] in _WRAP_DIVIDER_CHARS and s[-1] in _WRAP_DIVIDER_CHARS:
        return True
    return False


def extract_iptv_info_from_sref(sref):
    """
    Detect if an Enigma2 eServiceReference is an IPTV bouquet stream
    (excluding local PVR tailer 127.0.0.1:.../stream.ts and local HDD files).
    """
    if sref is None:
        return None
    try:
        ref_str = sref.toString()
    except Exception:
        return None
    if not ref_str:
        return None

    lower = ref_str.lower()
    if "127.0.0.1" in lower and "/stream.ts" in lower:
        return None
    if ":/" in ref_str and ("/media/" in lower or "/tmp/" in lower) and "http" not in lower:
        return None

    is_iptv = (
        "http%3a" in lower
        or "https%3a" in lower
        or "http://" in lower
        or "https://" in lower
        or "rtsp%3a" in lower
        or "rtmp%3a" in lower
    )
    if not is_iptv:
        return None

    parts = ref_str.split(":")
    url_raw = ""
    name_tail = ""
    if len(parts) >= 11:
        for idx in range(10, len(parts)):
            seg_low = parts[idx].lower()
            if seg_low.startswith(("http%3a", "https%3a", "http", "https", "rtsp", "rtmp")):
                url_raw = parts[idx]
                if idx + 1 < len(parts):
                    name_tail = ":".join(parts[idx + 1:])
                break
        if not url_raw:
            url_raw = parts[10]

    url = unquote(url_raw).strip()
    if not url.lower().startswith(("http://", "https://", "rtsp://", "rtmp://")):
        return None

    try:
        ch_name = ServiceReference(sref).getServiceName() or name_tail or "OpenViX IPTV"
    except Exception:
        ch_name = name_tail or "OpenViX IPTV"

    return {
        "url": url,
        "channel_name": str(ch_name).strip(),
        "service_ref_str": ref_str,
    }


def _lookup_epg_event(sref):
    title = ""
    desc = ""
    try:
        epg = eEPGCache.getInstance()
        evt = epg.lookupEventTime(sref, -1, 0)
        if evt is not None:
            title = str(evt.getEventName() or "").strip()
            desc = str(evt.getShortDescription() or evt.getExtendedDescription() or "").strip()
    except Exception:
        pass
    return title, desc


def _build_virtual_bouquet_playlist(url):
    return {
        "playlist_info": {"host": url, "username": "openvix", "name": "OpenViX Bouquet"},
        "user_info": {"max_connections": "1"},
        "pvr_forced_mode": SAFE_MODE_ALWAYS,
    }


def _is_in_standby():
    try:
        from Screens import Standby
        return Standby.inStandby is not None
    except Exception:
        return False


def _rebind_actionmap_key(target_screen, map_keys, action_name, wrapper_fn):
    if target_screen is None:
        return
    for key in map_keys:
        try:
            am = target_screen.get(key) if hasattr(target_screen, "get") else (target_screen[key] if key in target_screen else None)
            if am is not None and hasattr(am, "actions") and action_name in am.actions:
                val = am.actions[action_name]
                bound = lambda *a, _ts=target_screen, **kw: wrapper_fn(_ts, *a, **kw)
                if isinstance(val, tuple):
                    am.actions[action_name] = (bound, val[1])
                else:
                    am.actions[action_name] = bound
                print("[XStreamityPVR][OpenViXHook] Rebound {}[{}][{}].".format(
                    target_screen.__class__.__name__, key, action_name
                ))
        except Exception as e:
            print("[XStreamityPVR][OpenViXHook] Rebind note ({}/{}): {}".format(key, action_name, e))


def _bind_method_on_instance(target_screen, attr_name, wrapper_fn):
    if target_screen is None:
        return
    try:
        setattr(target_screen, attr_name, types.MethodType(wrapper_fn, target_screen))
        print("[XStreamityPVR][OpenViXHook] Bound {}.{} on instance.".format(
            target_screen.__class__.__name__, attr_name
        ))
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] Bind instance note ({}): {}".format(attr_name, e))


def _patch_live_instances(rec_wrapper, epgsearch_wrapper, imdb_wrapper, providers_wrapper, num_wrapper=None, recall_wrapper=None):
    seen_csels = set()
    try:
        from Screens.InfoBar import InfoBar
        ib = getattr(InfoBar, "instance", None)
        if ib is not None:
            _rebind_actionmap_key(ib, ("InstantRecordActions", "instantRecordActions"), "instantRecord", rec_wrapper)
            _rebind_actionmap_key(ib, ("InstantExtensionsActions", "InfobarExtensions"), "openEPGSearch", epgsearch_wrapper)
            _rebind_actionmap_key(ib, ("InstantExtensionsActions", "InfobarExtensions"), "openIMDB", imdb_wrapper)
            if num_wrapper is not None:
                _rebind_actionmap_key(ib, ("NumberActions",), "0", num_wrapper)
            if recall_wrapper is not None:
                _bind_method_on_instance(ib, "recallPrevService", recall_wrapper)
            _attach_infobar_hotkey_map(ib)

            csel = getattr(ib, "servicelist", None)
            if csel is not None:
                _rebind_actionmap_key(csel, ("ChannelSelectBaseActions",), "showProviders", providers_wrapper)
                _attach_csel_hotkey_map(csel)
                seen_csels.add(id(csel))
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] Patch InfoBar note:", e)

    try:
        from Screens.ChannelSelection import ChannelSelection
        csel_inst = getattr(ChannelSelection, "instance", None)
        if csel_inst is not None and id(csel_inst) not in seen_csels:
            _rebind_actionmap_key(csel_inst, ("ChannelSelectBaseActions",), "showProviders", providers_wrapper)
            _attach_csel_hotkey_map(csel_inst)
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] Patch ChannelSelection note:", e)


def _on_infobar_live_info_hotkey(ib, act_name):
    if not get_setting("enable_openvix_live_info", True):
        return 0
    if act_name == "stop":
        try:
            if hasattr(ib, "timeshiftEnabled") and ib.timeshiftEnabled():
                return 0
        except Exception:
            pass
        if (time.monotonic() - _LAST_TIMESHIFT_STOP_TS) < 2.0:
            return 0

    sess = getattr(ib, "session", None) or _ROOT_SESSION
    if sess is not None and getattr(sess, "current_dialog", None) is not ib:
        return 0
    try:
        sref = sess.nav.getCurrentlyPlayingServiceReference() if sess else None
        if sref is not None:
            open_live_extra_info_from_sref(sess, sref)
            return 1
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] InfoBar hotkey error ({}): {}".format(act_name, e))
    return 0


def _get_highlighted_sref_from_csel(csel):
    sref = None
    try:
        if hasattr(csel, "getCurrentSelection"):
            sref = csel.getCurrentSelection()
        if sref is None and hasattr(csel, "servicelist") and hasattr(csel.servicelist, "getCurrent"):
            sref = csel.servicelist.getCurrent()
    except Exception:
        sref = None
    return sref


def _on_csel_live_info_hotkey(csel, act_name):
    if not get_setting("enable_openvix_live_info", True):
        return 0

    sess = getattr(csel, "session", None) or _ROOT_SESSION
    if sess is None or getattr(sess, "current_dialog", None) is not csel:
        return 0

    try:
        sref = _get_highlighted_sref_from_csel(csel)
        if sref is None:
            return 0
        flags = getattr(sref, "flags", 0)
        skip_mask = getattr(eServiceReference, "flagDirectory", 7) | 7 | getattr(eServiceReference, "isMarker", 64)
        if flags & skip_mask:
            return 0
        open_live_extra_info_from_sref(sess, sref)
        return 1
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] ChannelSelection hotkey error ({}): {}".format(act_name, e))
    return 0


def _sync_action_map(screen, map_name, action_id, handler_fn, label):
    if screen is None or map_name not in screen:
        return
    am = screen[map_name]
    was_bound = bool(getattr(am, "bound", False))
    if was_bound:
        try:
            am.execEnd()
        except Exception:
            pass

    if action_id:
        am.actions = {action_id: handler_fn}
        am.setEnabled(True)
        if getattr(screen, "execing", False):
            try:
                am.execBegin()
            except Exception:
                pass
        print("[XStreamityPVR][OpenViXHook] Active Live Info shortcut on {}: '{}'.".format(label, action_id))
    else:
        am.actions = {}
        am.setEnabled(False)


def _sync_infobar_hotkey_map(ib):
    enabled = bool(get_setting("enable_openvix_live_info", True))
    key_mode = str(get_setting("openvix_live_info_key", "stop_live") or "stop_live")
    action_id = _LIVE_INFO_KEY_TO_ACTION.get(key_mode) if enabled else None
    handler = (lambda _ib=ib, _act=action_id: _on_infobar_live_info_hotkey(_ib, _act)) if action_id else None
    _sync_action_map(ib, "XStreamityPVRHotkeyActions", action_id, handler, "InfoBar")


def _sync_csel_hotkey_map(csel):
    enabled = bool(get_setting("enable_openvix_live_info", True))
    key_mode = str(get_setting("openvix_live_info_key", "stop_live") or "stop_live")
    action_id = _LIVE_INFO_KEY_TO_ACTION.get(key_mode) if (enabled and key_mode in _CSEL_ALLOWED_KEY_MODES) else None
    handler = (lambda _cs=csel, _act=action_id: _on_csel_live_info_hotkey(_cs, _act)) if action_id else None
    _sync_action_map(csel, "XStreamityPVRCSelHotkeyActions", action_id, handler, "ChannelSelection")


def _attach_infobar_hotkey_map(ib):
    if ib is None:
        return
    try:
        if "XStreamityPVRHotkeyActions" not in ib:
            ib["XStreamityPVRHotkeyActions"] = ActionMap(["ButtonSetupActions"], {}, prio=-15)
        _sync_infobar_hotkey_map(ib)
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] _attach_infobar_hotkey_map note:", e)


def _attach_csel_hotkey_map(csel):
    if csel is None:
        return
    try:
        if "XStreamityPVRCSelHotkeyActions" not in csel:
            csel["XStreamityPVRCSelHotkeyActions"] = ActionMap(["ButtonSetupActions"], {}, prio=-15)
        _sync_csel_hotkey_map(csel)
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] _attach_csel_hotkey_map note:", e)


def refresh_openvix_infobar_hotkeys():
    """Update live InfoBar and ChannelSelection Extra EPG Info shortcuts immediately after saving Settings."""
    seen_csels = set()
    try:
        from Screens.InfoBar import InfoBar
        ib = getattr(InfoBar, "instance", None)
        if ib is not None:
            _attach_infobar_hotkey_map(ib)
            csel = getattr(ib, "servicelist", None)
            if csel is not None:
                _attach_csel_hotkey_map(csel)
                seen_csels.add(id(csel))
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] refresh_openvix_infobar_hotkeys InfoBar note:", e)

    try:
        from Screens.ChannelSelection import ChannelSelection
        csel_inst = getattr(ChannelSelection, "instance", None)
        if csel_inst is not None and id(csel_inst) not in seen_csels:
            _attach_csel_hotkey_map(csel_inst)
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] refresh_openvix_infobar_hotkeys ChannelSelection note:", e)


# ----------------------------------------------------------------------
# Smart First-Playable Channel Finder for OpenViX Panic Button (Key 0)
# ----------------------------------------------------------------------

def is_real_playable_channel(service):
    """
    Determine if an eServiceReference is a real playable TV channel
    (skipping markers, numbered markers, directories, invisible entries,
    decorative section dividers such as '▬ Germany [DE] ▬', and dummy rows).
    Uses exact OpenViX eServiceReference attributes confirmed via bytecode.
    """
    if not service or not service.valid():
        return False

    flags = getattr(service, "flags", 0)
    is_dir = getattr(eServiceReference, "isDirectory", 1)
    flag_dir = getattr(eServiceReference, "flagDirectory", 7)
    is_marker = getattr(eServiceReference, "isMarker", 64)
    is_num_marker = getattr(eServiceReference, "isNumberedMarker", 0)
    is_invis = getattr(eServiceReference, "isInvisible", 0)

    if flags & (is_dir | flag_dir | is_marker | is_num_marker | is_invis):
        return False

    if getattr(service, "type", 0) in (64, 320, 832):
        return False

    ref_str = service.toString()
    if not ref_str:
        return False

    low = ref_str.lower()
    if low.startswith(("1:64:", "1:320:", "1:832:")):
        return False

    parts = ref_str.split(":")
    if len(parts) >= 2 and parts[1] in ("64", "320", "832"):
        return False

    names_to_check = []
    try:
        sn = str(ServiceReference(service).getServiceName() or "").strip(_INVISIBLE_STRIP_CHARS)
        if sn:
            names_to_check.append(sn)
    except Exception:
        pass
    if len(parts) > 11:
        tn = ":".join(parts[11:]).strip(_INVISIBLE_STRIP_CHARS)
        if tn and tn not in names_to_check:
            names_to_check.append(tn)

    if not names_to_check:
        return False
    if any(_is_decorative_label(n) for n in names_to_check):
        return False

    is_stream = any(proto in low for proto in ("http%3a", "https%3a", "http://", "https://", "rtsp%3a", "rtsp://", "rtmp%3a", "rtmp://"))
    if is_stream:
        url_raw = ""
        if len(parts) >= 11:
            for idx in range(10, len(parts)):
                seg_low = parts[idx].lower()
                if seg_low.startswith(("http%3a", "https%3a", "http://", "https://", "rtsp", "rtmp")):
                    url_raw = parts[idx]
                    break
            if not url_raw:
                url_raw = parts[10]
        url_dec = unquote(url_raw).strip().lower()
        if not url_dec or not url_dec.startswith(("http://", "https://", "rtsp://", "rtmp://")):
            return False
        if "127.0.0.1" in url_dec and "/stream.ts" in url_dec:
            return False
        if any(bad in url_dec for bad in _DUMMY_URL_SUBSTRINGS):
            return False
        # Require a non-empty host after scheme (allow IPTVLineShare 127.0.0.1:8888)
        after_scheme = url_dec.split("://", 1)[1].strip("/")
        if not after_scheme:
            return False
        return True

    # DVB / satellite / cable / terrestrial channels must have non-zero transport identity
    if len(parts) >= 7:
        sid, tsid, onid, ns = parts[3], parts[4], parts[5], parts[6]
        if sid == "0" and tsid == "0" and onid == "0" and ns == "0":
            return False
    return True


def _find_first_playable_in_bouquet(serviceHandler, bouquet_ref, skipped_counter):
    servicelist = serviceHandler.list(bouquet_ref)
    if not servicelist:
        return None
    svc = servicelist.getNext()
    while svc.valid():
        if is_real_playable_channel(svc):
            res = eServiceReference(svc.toString())
            try:
                ch_name = str(ServiceReference(svc).getServiceName() or "").strip()
                if ch_name:
                    res.setName(ch_name)
            except Exception:
                pass
            return res
        skipped_counter[0] += 1
        if skipped_counter[0] <= 10:
            try:
                s_name = str(ServiceReference(svc).getServiceName() or "").strip()
            except Exception:
                s_name = ""
            print("[XStreamityPVR][OpenViXHook] Key 0 Panic skipped entry '{}' ({})".format(
                s_name, svc.toString()[:120]
            ))
        svc = servicelist.getNext()
    return None


def find_first_real_playable_service(infobar):
    """
    Search bouquets sequentially starting from the top (skipping empty bouquets,
    markers, numbered markers, invisible entries, and decorative label entries)
    until a real playable channel is found.
    """
    serviceHandler = eServiceCenter.getInstance()
    if serviceHandler is None:
        return None, None, None

    skipped = [0]
    if config.usage.multibouquet.value:
        bqrootstr = '1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "bouquets.tv" ORDER BY bouquet'
        rootbouquet = eServiceReference(bqrootstr)
        bouquetlist = serviceHandler.list(rootbouquet)
        if not bouquetlist:
            return None, None, None

        is_dir = getattr(eServiceReference, "isDirectory", 1)
        is_invis = getattr(eServiceReference, "isInvisible", 0)

        bouquet = bouquetlist.getNext()
        while bouquet.valid():
            if (bouquet.flags & is_dir) and not (bouquet.flags & is_invis):
                found = _find_first_playable_in_bouquet(serviceHandler, bouquet, skipped)
                if found is not None:
                    return found, eServiceReference(bouquet.toString()), rootbouquet
            bouquet = bouquetlist.getNext()
        return None, None, None

    try:
        from Screens.ChannelSelection import service_types_tv
        bqrootstr = '%s FROM BOUQUET "userbouquet.favourites.tv" ORDER BY bouquet' % service_types_tv
    except Exception:
        bqrootstr = '1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.favourites.tv" ORDER BY bouquet'
    rootbouquet = eServiceReference(bqrootstr)
    found = _find_first_playable_in_bouquet(serviceHandler, rootbouquet, skipped)
    if found is not None:
        return found, rootbouquet, rootbouquet
    return None, None, None


def _execute_panic_to_service(infobar, service, bouquet, rootbouquet):
    """
    Cleanly execute the panic zap to the chosen real channel:
    closes PiP, clears zap history (matching OpenViX servicelist2 aliasing),
    updates bouquet paths, and starts playback.
    """
    session = getattr(infobar, "session", None) or _ROOT_SESSION

    # 1. Close PiP if running
    if session and getattr(session, "pipshown", False):
        try:
            del session.pip
            session.pipshown = False
        except Exception:
            pass

    # 2. Clear history (match OpenViX InfoBarNumberZap.recallPrevService)
    csel = getattr(infobar, "servicelist", None)
    if csel is not None:
        try:
            csel.history_tv = []
            csel.history_radio = []
            csel.history = csel.history_tv
            csel.history_pos = 0
        except Exception:
            pass

    csel2 = getattr(infobar, "servicelist2", None)
    if csel2 is not None:
        try:
            csel2.history_tv = []
            csel2.history_radio = []
            csel2.history = csel.history_tv if csel is not None else csel2.history_tv
            csel2.history_pos = 0
        except Exception:
            pass

    # 3. Enter bouquet path so bouquet position & navigation match the channel
    if csel is not None:
        try:
            csel.clearPath()
            if rootbouquet and rootbouquet != bouquet:
                csel.enterPath(rootbouquet)
            if bouquet:
                csel.enterPath(bouquet)
            csel.saveRoot()
        except Exception:
            pass

    if csel2 is not None:
        try:
            csel2.clearPath()
            if rootbouquet and rootbouquet != bouquet:
                csel2.enterPath(rootbouquet)
            if bouquet:
                csel2.enterPath(bouquet)
            csel2.saveRoot()
        except Exception:
            pass

    # 4. Start service cleanly through OpenViX
    if hasattr(infobar, "selectAndStartService"):
        infobar.selectAndStartService(service, bouquet)
    elif csel is not None:
        csel.setCurrentSelection(service)
        if session:
            session.nav.playService(service)
        csel.saveChannel(service)


def _install_epgimport_post_hook():
    """
    Hook OpenViX EPGImport's doneImport() completion callback in RAM so that
    whenever EPGImport finishes (scheduled, boot, or manual), XStreamityPVR
    automatically fills only empty EPG slots across all days (0 IPTV connections).
    """
    global _EPGIMPORT_HOOKED
    if _EPGIMPORT_HOOKED:
        return
    try:
        from Plugins.Extensions.EPGImport import plugin as epgi_plugin
        orig_done = getattr(epgi_plugin, "doneImport", None)
        if orig_done is None:
            return

        def _schedule_post_epgimport_gapfill():
            if get_setting("openvix_epg_gapfill_mode", EPG_GAPFILL_AUTO) != EPG_GAPFILL_AUTO:
                return
            t = eTimer()
            _POST_EPGI_TIMERS.append(t)

            def _fire():
                try:
                    if t in _POST_EPGI_TIMERS:
                        _POST_EPGI_TIMERS.remove(t)
                    t.stop()
                except Exception:
                    pass
                try:
                    from .epg_gap_filler import EPGGapFiller
                    from .tv_guide_providers import TVGuideRepository
                    repo = TVGuideRepository.get_instance()
                    triggered = repo.schedule_background_refresh_if_due(force=False)
                    if not triggered:
                        EPGGapFiller.get_instance().fill_all_bouquet_gaps_async(respect_setting=True)
                    print("[XStreamityPVR][EPGImportHook] Auto post-EPGImport multi-day gap-fill triggered (bg_refresh={}).".format(triggered))
                except Exception as e:
                    print("[XStreamityPVR][EPGImportHook] Post-gapfill error:", e)

            t.callback.append(_fire)
            t.start(3000, True)

        def _hooked_doneImport(*args, **kwargs):
            res = orig_done(*args, **kwargs)
            reboot = args[0] if args else kwargs.get("reboot", False)
            if not reboot:
                _schedule_post_epgimport_gapfill()
            return res

        epgi_plugin.doneImport = _hooked_doneImport
        epgi_inst = getattr(epgi_plugin, "epgimport", None)
        if epgi_inst is not None and getattr(epgi_inst, "onDone", None) is orig_done:
            epgi_inst.onDone = _hooked_doneImport

        _EPGIMPORT_HOOKED = True
        print("[XStreamityPVR][OpenViXHook] EPGImport post-import auto gap-fill hook installed.")
    except ImportError:
        pass
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] EPGImport hook note:", e)


def install_openvix_hooks(session):
    global _INSTALLED, _ROOT_SESSION, _LAST_TIMESHIFT_STOP_TS
    _ROOT_SESSION = session
    _install_epgimport_post_hook()
    if _INSTALLED:
        refresh_openvix_infobar_hotkeys()
        return

    try:
        from Screens.InfoBar import InfoBar
        from Screens.InfoBarGenerics import InfoBarExtensions, InfoBarInstantRecord, InfoBarNumberZap
        from Screens.ChannelSelection import ChannelSelection, ChannelSelectionBase
        from Components.Timeshift import InfoBarTimeshift
        import RecordTimer as RTModule

        orig_infobar_init = InfoBar.__init__
        orig_csel_init = ChannelSelection.__init__
        orig_stop_timeshift = InfoBarTimeshift.stopTimeshift
        orig_instant_record = InfoBarInstantRecord.instantRecord
        orig_do_activate = RTModule.RecordTimer.doActivate
        orig_entry_activate = RTModule.RecordTimerEntry.activate
        orig_show_epg_search = InfoBarExtensions.showEPGSearch
        orig_show_imdb = InfoBarExtensions.showIMDB
        orig_show_providers = ChannelSelectionBase.showProviders
        orig_recall_prev_service = InfoBarNumberZap.recallPrevService
        orig_key_number_global = InfoBarNumberZap.keyNumberGlobal

        def _hooked_recall_prev_service(self, reply):
            panic_on = bool(getattr(config.usage, "panicbutton", None) and config.usage.panicbutton.value)
            print("[XStreamityPVR][OpenViXHook] _hooked_recall_prev_service reply={} panicbutton={}".format(
                reply, panic_on
            ))
            if reply and panic_on:
                # 1-Connection recording safety guard
                pvr_mgr = LivePVRSessionManager.get_instance()
                if pvr_mgr.is_recording() and is_single_connection_enforced(pvr_mgr.playlist):
                    sess = getattr(self, "session", None) or _ROOT_SESSION
                    ch = pvr_mgr.channel_info.get("channel_name", "Live Channel")
                    if sess is not None:
                        prompt_active_recording_guard(
                            sess,
                            ch,
                            on_watch_existing=None,
                            on_stop_and_continue=lambda _s=self: _hooked_recall_prev_service(_s, True),
                        )
                        return

                try:
                    real_svc, real_bq, root_bq = find_first_real_playable_service(self)
                    if real_svc and real_bq:
                        print(
                            "[XStreamityPVR][OpenViXHook] Key 0 Panic: zapping to first real channel '{}' ({}) in '{}'".format(
                                real_svc.getName(), real_svc.toString(), real_bq.toString()
                            )
                        )
                        _execute_panic_to_service(self, real_svc, real_bq, root_bq)
                        return
                    print("[XStreamityPVR][OpenViXHook] Key 0 Panic: no real channel found in bouquets, using OpenViX default.")
                except Exception as e:
                    print("[XStreamityPVR][OpenViXHook] Smart Panic error:", e)

            return orig_recall_prev_service(self, reply)

        def _hooked_key_number_global(self, number=0):
            if number == 0:
                panic_on = bool(getattr(config.usage, "panicbutton", None) and config.usage.panicbutton.value)
                print("[XStreamityPVR][OpenViXHook] _hooked_key_number_global(0) panicbutton={}".format(panic_on))
                # 1. Respect Permanent Timeshift pointer seek if active
                pvr_dlg = getattr(self, "pvrStateDialog", None)
                if pvr_dlg is not None and "PTSSeekPointer" in pvr_dlg and hasattr(self, "timeshiftEnabled") and self.timeshiftEnabled() and hasattr(self, "isSeekable") and self.isSeekable():
                    return orig_key_number_global(self, number)
                # 2. Respect OpenViX zap-block timer
                pts_timer = getattr(self, "pts_blockZap_timer", None)
                if pts_timer is not None and pts_timer.isActive():
                    return None
                # 3. Respect Picture in Picture if active
                if hasattr(self, "pipHandles0Action") and self.pipHandles0Action():
                    return orig_key_number_global(self, number)
                # 4. Smart Panic Button: invoke our hook directly, bypassing any pre-bound self.recallPrevService
                if panic_on:
                    cb = lambda reply, _s=self: _hooked_recall_prev_service(_s, reply)
                    if hasattr(self, "checkTimeshiftRunning"):
                        self.checkTimeshiftRunning(cb)
                    else:
                        _hooked_recall_prev_service(self, True)
                    return None
            return orig_key_number_global(self, number)

        def _hooked_infobar_init(self, *args, **kwargs):
            orig_infobar_init(self, *args, **kwargs)
            _rebind_actionmap_key(self, ("NumberActions",), "0", _hooked_key_number_global)
            _bind_method_on_instance(self, "recallPrevService", _hooked_recall_prev_service)
            _attach_infobar_hotkey_map(self)
            csel = getattr(self, "servicelist", None)
            if csel is not None:
                _attach_csel_hotkey_map(csel)

        def _hooked_csel_init(self, *args, **kwargs):
            orig_csel_init(self, *args, **kwargs)
            _attach_csel_hotkey_map(self)

        def _hooked_stop_timeshift(self, *args, **kwargs):
            global _LAST_TIMESHIFT_STOP_TS
            try:
                ts = self.getTimeshift()
                if ts and ts.isTimeshiftEnabled():
                    _LAST_TIMESHIFT_STOP_TS = time.monotonic()
            except Exception:
                pass
            return orig_stop_timeshift(self, *args, **kwargs)

        def _hooked_instant_record(self, serviceRef=None):
            if not get_setting("intercept_openvix_iptv_rec", False):
                return orig_instant_record(self, serviceRef)

            try:
                target_ref = serviceRef
                if target_ref is None and hasattr(self, "session") and self.session is not None:
                    target_ref = self.session.nav.getCurrentlyPlayingServiceReference()
                iptv_info = extract_iptv_info_from_sref(target_ref)
            except Exception as e:
                print("[XStreamityPVR][OpenViXHook] instantRecord inspect error:", e)
                iptv_info = None

            if iptv_info is None:
                return orig_instant_record(self, serviceRef)

            epg_title, epg_desc = _lookup_epg_event(target_ref)
            pl = _build_virtual_bouquet_playlist(iptv_info["url"])
            sess = getattr(self, "session", None) or session

            def _show_menu():
                handle_live_record_menu(
                    sess,
                    pl,
                    iptv_info["url"],
                    iptv_info["channel_name"],
                    epg_title=epg_title,
                    epg_desc=epg_desc,
                    category_name="OpenViX Bouquet",
                    service_ref=iptv_info["service_ref_str"],
                )

            pvr_mgr = LivePVRSessionManager.get_instance()
            if pvr_mgr.is_recording():
                _show_menu()
                return

            msg = (
                "[XStreamityPVR Interceptor]\n"
                "(Disable anytime in XStreamityPVR -> PVR Settings)\n\n"
                "IPTV Bouquet detected: {}\n"
                "To protect your single IPTV connection, OpenViX native recording is replaced by "
                "XStreamityPVR (12s buffer -> local PVR playback).\n\n"
                "Continue with XStreamityPVR recording menu?"
            ).format(iptv_info["channel_name"])

            sess.openWithCallback(
                lambda ans: _show_menu() if ans else None,
                MessageBox,
                msg,
                MessageBox.TYPE_YESNO,
                default=True,
            )

        def _hooked_show_epg_search(self, *args, **kwargs):
            if get_setting("enable_openvix_live_info", True) and get_setting("openvix_live_info_key", "stop_live") == "yellow_infobar":
                sess = getattr(self, "session", None) or session
                try:
                    sref = sess.nav.getCurrentlyPlayingServiceReference()
                    if sref is not None:
                        open_live_extra_info_from_sref(sess, sref)
                        return
                except Exception as e:
                    print("[XStreamityPVR][OpenViXHook] InfoBar Yellow Extra Info error:", e)
            return orig_show_epg_search(self, *args, **kwargs)

        def _hooked_show_imdb(self, *args, **kwargs):
            if get_setting("enable_openvix_live_info", True) and get_setting("openvix_live_info_key", "stop_live") == "yellow_long":
                sess = getattr(self, "session", None) or session
                try:
                    sref = sess.nav.getCurrentlyPlayingServiceReference()
                    if sref is not None:
                        open_live_extra_info_from_sref(sess, sref)
                        return
                except Exception as e:
                    print("[XStreamityPVR][OpenViXHook] InfoBar Long-Yellow Extra Info error:", e)
            return orig_show_imdb(self, *args, **kwargs)

        def _hooked_show_providers(self, *args, **kwargs):
            if get_setting("enable_openvix_live_info", True) and get_setting("openvix_live_info_key", "stop_live") == "channel_providers":
                sess = getattr(self, "session", None) or session
                try:
                    sref = _get_highlighted_sref_from_csel(self)
                    if sref is None:
                        sref = sess.nav.getCurrentlyPlayingServiceReference()

                    if sref is not None:
                        flags = getattr(sref, "flags", 0)
                        skip_mask = getattr(eServiceReference, "flagDirectory", 7) | 7 | getattr(eServiceReference, "isMarker", 64)
                        if not (flags & skip_mask):
                            open_live_extra_info_from_sref(sess, sref)
                            return
                except Exception as e:
                    print("[XStreamityPVR][OpenViXHook] ChannelSelection Extra Info error:", e)
            return orig_show_providers(self, *args, **kwargs)

        def _handle_iptv_timer_entry(rt_self, w, dosave=True):
            try:
                sref = getattr(w, "service_ref", None)
                sref_obj = getattr(sref, "ref", sref)
                iptv_info = extract_iptv_info_from_sref(sref_obj)
            except Exception:
                iptv_info = None

            if iptv_info is None or getattr(w, "justplay", False):
                return None

            now = time.time()
            StateWaiting = getattr(RTModule.RecordTimerEntry, "StateWaiting", 0)
            StatePrepared = getattr(RTModule.RecordTimerEntry, "StatePrepared", 1)
            StateRunning = getattr(RTModule.RecordTimerEntry, "StateRunning", 2)
            StateEnded = getattr(RTModule.RecordTimerEntry, "StateEnded", 3)

            if getattr(w, "_xspvr_running", False):
                if now >= float(getattr(w, "end", 0)) or w.state == StateEnded:
                    w._xspvr_running = False
                    LivePVRSessionManager.get_instance().stop_recording("OPENVIX_TIMER_END")
                    w.state = StateEnded
                    try:
                        if getattr(w, "repeated", 0):
                            w.processRepeated()
                        if rt_self and w in rt_self.timer_list:
                            rt_self.timer_list.remove(w)
                        if rt_self:
                            rt_self.processed_timers.append(w)
                            rt_self.stateChanged(w)
                            if dosave:
                                rt_self.saveTimer()
                    except Exception as e:
                        print("[XStreamityPVR][OpenViXHook] finish timer cleanup error:", e)
                    return True
                w.next_activation = int(getattr(w, "end", now + 60))
                return False

            if w.state in (StateWaiting, StatePrepared) and not getattr(w, "_xspvr_prompted", False):
                w._xspvr_prompted = True
                pl = _build_virtual_bouquet_playlist(iptv_info["url"])
                ch_name = iptv_info["channel_name"]
                evt_title = str(getattr(w, "name", "") or "").strip()
                evt_desc = str(getattr(w, "description", "") or "").strip()
                pvr_mgr = LivePVRSessionManager.get_instance()
                cm = ConnectionManager.get_instance()

                def _cancel_ovix_timer(reason_txt):
                    w.state = StateEnded
                    try:
                        w.log(0, "[XStreamityPVR] " + reason_txt)
                        if rt_self and w in rt_self.timer_list:
                            rt_self.timer_list.remove(w)
                        if rt_self:
                            rt_self.processed_timers.append(w)
                            rt_self.stateChanged(w)
                            if dosave:
                                rt_self.saveTimer()
                    except Exception:
                        pass

                def _start_ovix_bg():
                    cm.force_release_all(stop_external=True, apply_cooldown=True)
                    ok = pvr_mgr.start_live_recording(
                        session=session,
                        playlist=pl,
                        stream_url=iptv_info["url"],
                        channel_name=ch_name,
                        epg_title=evt_title,
                        epg_description=evt_desc,
                        category_name="OpenViX Timer",
                        channel_info={
                            "channel_name": ch_name,
                            "epg_title": evt_title,
                            "category_name": "OpenViX Timer",
                            "service_ref": iptv_info["service_ref_str"],
                        },
                        is_timer=True,
                    )
                    if ok:
                        w._xspvr_running = True
                        w.state = StateRunning
                        w.next_activation = int(getattr(w, "end", now + 60))
                        try:
                            if rt_self:
                                rt_self.stateChanged(w)
                                if dosave:
                                    rt_self.saveTimer()
                        except Exception:
                            pass
                    else:
                        _cancel_ovix_timer("Failed to start StreamRecorder")

                def _start_ovix_watch_12s():
                    w._xspvr_running = True
                    w.state = StateRunning
                    w.next_activation = int(getattr(w, "end", now + 60))
                    try:
                        if rt_self:
                            rt_self.stateChanged(w)
                            if dosave:
                                rt_self.saveTimer()
                    except Exception:
                        pass
                    start_buffer_record_play(
                        session,
                        pl,
                        iptv_info["url"],
                        ch_name,
                        epg_title=evt_title,
                        epg_desc=evt_desc,
                        category_name="OpenViX Timer",
                        watch_after_buffer=True,
                        service_ref=iptv_info["service_ref_str"],
                    )

                ext_playing = cm.check_external_iptv_service()
                if _is_in_standby() or (not ext_playing and not pvr_mgr.is_recording()):
                    _start_ovix_bg()
                    return True

                timeout_sec = int(get_setting("conflict_dialog_sec", 30) or 30)
                default_timer = get_setting("conflict_default_action", "prioritize_timer") == "prioritize_timer"
                msg = (
                    "[XStreamityPVR OpenViX Timer Interceptor]\n"
                    "(Disable in XStreamityPVR -> PVR Settings)\n\n"
                    "Scheduled IPTV Timer: {} - {}\n\n"
                    "To record with 1 connection, TV must switch to this recording "
                    "(12s buffer -> local PVR playback).\n"
                    "Switch channel and start recording now? (No = Cancel this timer)"
                ).format(ch_name, evt_title)

                def _on_user_choice(ans=None):
                    if ans is True:
                        _start_ovix_watch_12s()
                    else:
                        _cancel_ovix_timer("Cancelled by user")

                Notifications.AddNotificationWithCallback(
                    _on_user_choice,
                    MessageBox,
                    msg,
                    MessageBox.TYPE_YESNO,
                    timeout=timeout_sec,
                    default=default_timer,
                )
                return True

            return False

        def _hooked_do_activate(rt_self, w, dosave=True):
            if get_setting("intercept_openvix_iptv_rec", False):
                handled = _handle_iptv_timer_entry(rt_self, w, dosave=dosave)
                if handled is not None:
                    return handled
            return orig_do_activate(rt_self, w, dosave)

        def _hooked_entry_activate(entry_self):
            if get_setting("intercept_openvix_iptv_rec", False):
                rt_inst = getattr(session.nav, "RecordTimer", None) if session and getattr(session, "nav", None) else None
                handled = _handle_iptv_timer_entry(rt_inst, entry_self, dosave=True)
                if handled is not None:
                    return handled
            return orig_entry_activate(entry_self)

        InfoBar.__init__ = _hooked_infobar_init
        ChannelSelection.__init__ = _hooked_csel_init
        InfoBarTimeshift.stopTimeshift = _hooked_stop_timeshift
        InfoBarInstantRecord.instantRecord = _hooked_instant_record
        InfoBarExtensions.showEPGSearch = _hooked_show_epg_search
        InfoBarExtensions.showIMDB = _hooked_show_imdb
        ChannelSelectionBase.showProviders = _hooked_show_providers
        InfoBarNumberZap.recallPrevService = _hooked_recall_prev_service
        InfoBarNumberZap.keyNumberGlobal = _hooked_key_number_global

        _patch_live_instances(
            _hooked_instant_record,
            _hooked_show_epg_search,
            _hooked_show_imdb,
            _hooked_show_providers,
            num_wrapper=_hooked_key_number_global,
            recall_wrapper=_hooked_recall_prev_service,
        )

        RTModule.RecordTimer.doActivate = _hooked_do_activate
        RTModule.RecordTimerEntry.activate = _hooked_entry_activate
        _INSTALLED = True
        print("[XStreamityPVR][OpenViXHook] OpenViX 6.9 hooks installed cleanly (including Smart Panic Button 0).")
    except Exception as e:
        print("[XStreamityPVR][OpenViXHook] Failed to install hooks:", e)