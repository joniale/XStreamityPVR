# -*- coding: utf-8 -*-
import time
from urllib.parse import unquote

from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from ServiceReference import ServiceReference
import Tools.Notifications as Notifications
from enigma import eEPGCache

from .connection_manager import ConnectionManager, STATE_LIVE_PLAYBACK
from .live_pvr_session import LivePVRSessionManager
from .pvr_config import get_setting, is_single_connection_enforced

MAX_EPG_TIMELINE_EVENTS = 150


def _extract_stream_id_token(url):
    try:
        clean = unquote(str(url or "")).split("?")[0].rstrip("/")
        tail = clean.rpartition("/")[-1]
        if "." in tail:
            tail = tail.partition(".")[0]
        return tail if tail.isdigit() else ""
    except Exception:
        return ""


def _resolve_recording_service_ref(session, playlist, stream_url, explicit_sref=""):
    """
    Preserve the full Enigma2/bouquet service reference (SID:TSID:ONID:NS) so
    returning to the channel after recording keeps EPG, picon and bouquet identity.
    """
    if explicit_sref:
        return str(explicit_sref).strip()

    target_url = unquote(str(stream_url or "")).split("?")[0].rstrip("/").lower()
    target_id = _extract_stream_id_token(stream_url)

    # 1. Reuse currently playing Enigma2 service ref if it matches this stream
    try:
        cur_sref = session.nav.getCurrentlyPlayingServiceReference()
        if cur_sref is not None:
            ref_str = cur_sref.toString()
            low = ref_str.lower()
            if "127.0.0.1" not in low:
                unq = unquote(ref_str).lower()
                if (target_url and target_url in unq) or (target_id and ("/{}.".format(target_id) in unq or "/{}".format(target_id) in unq)):
                    return ref_str
    except Exception:
        pass

    # 2. Check XStreamityPVR active channel list for a matching URL with DVB/EPG identity
    try:
        from .. import xstreamity_globals as glob
        from ..utils import build_playing_service_ref
        ch_list = getattr(glob, "currentchannellist", None) or []
        stype = str(((playlist or {}).get("player_info") or {}).get("livetype") or "4097")
        if str(stream_url or "").split("?")[0].lower().endswith(".m3u8") and stype == "1":
            stype = "4097"
        for row in ch_list:
            if len(row) > 7 and str(row[3] or "").strip() == str(stream_url or "").strip():
                built = build_playing_service_ref(row[7], stype, stream_url)
                if built:
                    return built
    except Exception:
        pass

    return ""


def start_buffer_record_play(
    session,
    playlist,
    stream_url,
    channel_name,
    epg_title="",
    epg_desc="",
    category_name="",
    user_agent=None,
    watch_after_buffer=True,
    on_before_open_player=None,
    on_done=None,
    service_ref="",
):
    pvr_mgr = LivePVRSessionManager.get_instance()
    resolved_sref = _resolve_recording_service_ref(session, playlist, stream_url, explicit_sref=service_ref)

    if pvr_mgr.is_recording():
        from ..screens.pvr_player import PVRPlayerScreen
        cur_ch = pvr_mgr.channel_info.get("channel_name", "Active channel")
        prompt_active_recording_guard(
            session,
            cur_ch,
            on_watch_existing=lambda: session.openWithCallback(
                lambda *a: on_done() if on_done else None,
                PVRPlayerScreen,
                pvr_mgr,
            ),
            on_stop_and_continue=lambda: _launch_countdown(
                session, pvr_mgr, playlist, stream_url, channel_name, epg_title, epg_desc,
                category_name, user_agent, watch_after_buffer, on_before_open_player, on_done,
                service_ref=resolved_sref,
            ),
        )
        return

    _launch_countdown(
        session, pvr_mgr, playlist, stream_url, channel_name, epg_title, epg_desc,
        category_name, user_agent, watch_after_buffer, on_before_open_player, on_done,
        service_ref=resolved_sref,
    )


def _launch_countdown(
    session, pvr_mgr, playlist, stream_url, channel_name, epg_title, epg_desc,
    category_name, user_agent, watch_after_buffer, on_close_underlying, on_done,
    service_ref="",
):
    from ..screens.countdown_buffer import CountdownBufferScreen
    from ..screens.dummy_mode import DummyModeScreen
    from ..screens.pvr_player import PVRPlayerScreen

    def _after_pvr_closed(action=None):
        if on_close_underlying:
            try:
                on_close_underlying()
            except Exception:
                pass
        if action == "open_dummy":
            Notifications.AddNotification(DummyModeScreen, keep_recording=True)
        elif action == "open_standby":
            try:
                from Screens import Standby
                Notifications.AddNotification(Standby.Standby)
            except Exception as e:
                print("[XStreamityPVR][Helpers] Standby error:", e)
        if on_done:
            try:
                on_done()
            except Exception:
                pass

    def _after_dummy_closed(*args):
        if on_close_underlying:
            try:
                on_close_underlying()
            except Exception:
                pass
        if on_done:
            try:
                on_done()
            except Exception:
                pass

    def _after_buffer(ready=False):
        if ready:
            if watch_after_buffer:
                session.openWithCallback(_after_pvr_closed, PVRPlayerScreen, pvr_mgr)
            else:
                session.openWithCallback(_after_dummy_closed, DummyModeScreen, keep_recording=True)
        elif on_done:
            on_done()

    session.openWithCallback(
        _after_buffer,
        CountdownBufferScreen,
        pvr_mgr,
        playlist,
        stream_url,
        channel_name,
        epg_title=epg_title,
        epg_desc=epg_desc,
        category_name=category_name,
        channel_info={
            "channel_name": channel_name,
            "epg_title": epg_title,
            "category_name": category_name,
            "service_ref": str(service_ref or ""),
        },
        user_agent=user_agent,
    )


def prompt_active_recording_guard(session, active_channel, on_watch_existing=None, on_stop_and_continue=None):
    choices = [
        ("1. Cancel (Keep recording '{}')".format(active_channel), "cancel"),
        ("2. Open PVR Player to watch active recording", "watch"),
        ("3. Stop active recording and switch / proceed", "stop"),
    ]

    def _cb(ans):
        if not ans or ans[1] == "cancel":
            return
        if ans[1] == "watch" and on_watch_existing:
            on_watch_existing()
        elif ans[1] == "stop":
            LivePVRSessionManager.get_instance().stop_recording("USER_SWITCH_CHANNEL")
            if on_stop_and_continue:
                on_stop_and_continue()

    session.openWithCallback(
        _cb,
        ChoiceBox,
        title="PVR Recording Active on '{}' (1-Connection Mode Protected)".format(active_channel),
        list=choices,
    )


def handle_live_record_menu(
    session,
    playlist,
    stream_url,
    channel_name,
    epg_title="",
    epg_desc="",
    category_name="",
    user_agent=None,
    on_legacy_timer=None,
    on_before_open_player=None,
    on_done=None,
    service_ref="",
):
    resolved_sref = _resolve_recording_service_ref(session, playlist, stream_url, explicit_sref=service_ref)
    pvr_mgr = LivePVRSessionManager.get_instance()
    if pvr_mgr.is_recording():
        from ..screens.pvr_player import PVRPlayerScreen
        prompt_active_recording_guard(
            session,
            pvr_mgr.channel_info.get("channel_name", channel_name),
            on_watch_existing=lambda: session.openWithCallback(
                lambda *a: on_done() if on_done else None,
                PVRPlayerScreen,
                pvr_mgr,
            ),
            on_stop_and_continue=lambda: handle_live_record_menu(
                session, playlist, stream_url, channel_name, epg_title, epg_desc,
                category_name, user_agent, on_legacy_timer, on_before_open_player, on_done,
                service_ref=resolved_sref,
            ),
        )
        return

    single = is_single_connection_enforced(playlist)
    mode_tag = "1-Connection Protected" if single else "Multi-Connection"
    choices = [
        ("Record & Watch Local (12s Buffer -> PVR Player) [{}]".format(mode_tag), "watch_rec"),
        ("Record in Background Only (Safe Mode - 0 extra conn)", "bg_rec"),
    ]
    if on_legacy_timer:
        choices.append(("Schedule Legacy Timer (Start/End Time)", "timer"))
    choices.append(("Cancel", "cancel"))

    def _cb(ans):
        if not ans or ans[1] == "cancel":
            return
        if ans[1] == "watch_rec":
            start_buffer_record_play(
                session, playlist, stream_url, channel_name, epg_title, epg_desc,
                category_name=category_name, user_agent=user_agent,
                watch_after_buffer=True, on_before_open_player=on_before_open_player, on_done=on_done,
                service_ref=resolved_sref,
            )
        elif ans[1] == "bg_rec":
            start_buffer_record_play(
                session, playlist, stream_url, channel_name, epg_title, epg_desc,
                category_name=category_name, user_agent=user_agent,
                watch_after_buffer=False, on_before_open_player=on_before_open_player, on_done=on_done,
                service_ref=resolved_sref,
            )
        elif ans[1] == "timer" and on_legacy_timer:
            on_legacy_timer()

    title = "PVR Record: {} {}".format(channel_name, ("- " + epg_title) if epg_title else "")
    session.openWithCallback(_cb, ChoiceBox, title=title[:90], list=choices)


def check_live_play_allowed(session, playlist, on_allowed):
    pvr_mgr = LivePVRSessionManager.get_instance()
    single = is_single_connection_enforced(playlist)
    if single and pvr_mgr.is_recording():
        from ..screens.pvr_player import PVRPlayerScreen
        ch = pvr_mgr.channel_info.get("channel_name", "Live Channel")
        prompt_active_recording_guard(
            session,
            ch,
            on_watch_existing=lambda: session.open(PVRPlayerScreen, pvr_mgr),
            on_stop_and_continue=on_allowed,
        )
        return False

    cm = ConnectionManager.get_instance()
    ok, reason, details = cm.check_availability(playlist, STATE_LIVE_PLAYBACK)
    if not ok and reason == "INTERNAL_BUSY":
        desc = details.get("description", "Active task")
        session.openWithCallback(
            lambda ans: _stop_busy_and_play(ans, on_allowed),
            MessageBox,
            "1-Connection Mode: Another task is currently using the line:\n{}\n\n"
            "Stop that task and start playback instead?".format(desc),
            MessageBox.TYPE_YESNO,
            default=False,
        )
        return False

    on_allowed()
    return True


def _stop_busy_and_play(answer, on_allowed):
    if answer:
        ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)
        on_allowed()


# ----------------------------------------------------------------------
# Live Extra EPG Info Helpers (XStreamityPVR + OpenViX Experimental Mode)
# ----------------------------------------------------------------------

def _read_epgcache_timeline(ref_str, ch_name, picon_url="", max_events=MAX_EPG_TIMELINE_EVENTS):
    """Read all upcoming EPG events for a service ref from Enigma2 eEPGCache (main thread)."""
    if not ref_str:
        return []
    upcoming = []
    seen = set()
    try:
        epg = eEPGCache.getInstance()
        if epg is None:
            return []
        rows = epg.lookupEvent(["IBDTEX", (ref_str, -1, -1, -1)]) or []
        now_t = time.time()
        sref_list = [ref_str]
        for ev in rows:
            if not ev or len(ev) < 4 or ev[1] is None:
                continue
            b = float(ev[1])
            d = float(ev[2] or 0)
            e = b + d
            if e <= now_t:
                continue
            t = str(ev[3] or "").strip()
            if not t:
                continue
            dedup_key = (int(round(b / 60.0)), t.lower())
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            sd = str(ev[4] or "").strip() if len(ev) > 4 and ev[4] else ""
            ed = str(ev[5] or "").strip() if len(ev) > 5 and ev[5] else ""
            if ed and sd and ed.lower().startswith(sd.lower()):
                full_d = ed
            elif sd and ed:
                full_d = sd + "\n" + ed
            else:
                full_d = ed or sd
            upcoming.append({
                "channel_name": ch_name,
                "epg_title": t,
                "epg_desc": full_d,
                "start_ts": b,
                "end_ts": e,
                "picon_url": picon_url,
                "service_refs": sref_list,
            })
        upcoming.sort(key=lambda x: x["start_ts"])
        if len(upcoming) > max_events:
            upcoming = upcoming[:max_events]
        # Attach lightweight next hints for backwards compatibility
        for i in range(len(upcoming) - 1):
            nxt = upcoming[i + 1]
            upcoming[i]["next_title"] = nxt["epg_title"]
            upcoming[i]["next_desc"] = nxt["epg_desc"]
            upcoming[i]["next_start_ts"] = nxt["start_ts"]
            upcoming[i]["next_end_ts"] = nxt["end_ts"]
    except Exception as ex:
        print("[XStreamityPVR][Helpers] _read_epgcache_timeline note:", ex)
    return upcoming


def build_xtream_short_epg_fetcher(playlist, stream_id):
    """Return a zero-video-connection callable delegating to the shared fetch_xtream_short_epg."""
    pi = (playlist or {}).get("playlist_info", {}) or {}
    pl_info = (playlist or {}).get("player_info", {}) or {}
    player_api = str(pi.get("player_api", "")).strip()
    if not player_api or not stream_id:
        return None
    shift = int(pl_info.get("serveroffset", 0) or 0)

    def _fetch():
        from .live_epg_enricher import fetch_xtream_short_epg
        return fetch_xtream_short_epg(player_api, stream_id, serveroffset=shift, timeout=(4.0, 6.0))

    return _fetch


def open_live_extra_info(
    session,
    now_context,
    next_context=None,
    playlist=None,
    stream_url="",
    category_name="",
    is_iptv=True,
    dvb_sref=None,
    events_timeline=None,
    on_done=None,
):
    from ..screens.live_extra_info import LiveExtraInfoScreen
    from ..screens.timer_editor import TimerEditorScreen

    explicit_sref = ""
    if dvb_sref is not None:
        try:
            explicit_sref = dvb_sref.toString()
        except Exception:
            explicit_sref = ""
    if not explicit_sref and isinstance(now_context, dict):
        srefs = now_context.get("service_refs") or []
        if srefs:
            explicit_sref = str(srefs[0] or "")

    # Auto-populate full EPG timeline from eEPGCache when caller didn't supply one
    resolved_timeline = list(events_timeline) if events_timeline else None
    if (
        not resolved_timeline
        and explicit_sref
        and isinstance(now_context, dict)
        and not now_context.get("hide_next_epg")
    ):
        resolved_timeline = _read_epgcache_timeline(
            explicit_sref,
            str(now_context.get("channel_name") or "Live TV").strip(),
            picon_url=str(now_context.get("picon_url") or ""),
        )

    def _on_record(info, is_next):
        ch_name = str(info.get("channel_name", now_context.get("channel_name", "Live TV"))).strip()
        epg_t = str(info.get("display_title") or info.get("epg_title") or "").strip()
        if info.get("episode_code"):
            epg_t = "{} {}".format(epg_t, info["episode_code"]).strip()
        epg_d = str(info.get("enriched_desc") or info.get("epg_desc") or "").strip()
        s_ts = float(info.get("start_ts", 0) or 0)
        e_ts = float(info.get("end_ts", 0) or 0)
        is_future = bool(is_next) or (s_ts > time.time() + 60.0)

        if is_iptv and stream_url and playlist:
            if is_future and s_ts > time.time():
                session.open(
                    TimerEditorScreen,
                    {
                        "playlist": playlist,
                        "channel_name": ch_name,
                        "category_name": category_name,
                        "stream_url": stream_url,
                        "epg_channel_id": "",
                        "title": epg_t or ch_name,
                        "description": epg_d,
                        "start_ts": s_ts,
                        "end_ts": e_ts if e_ts > s_ts else (s_ts + 3600),
                    },
                )
            else:
                handle_live_record_menu(
                    session,
                    playlist,
                    stream_url,
                    ch_name,
                    epg_title=epg_t,
                    epg_desc=epg_d,
                    category_name=category_name,
                    service_ref=explicit_sref,
                    on_legacy_timer=lambda: session.open(
                        TimerEditorScreen,
                        {
                            "playlist": playlist,
                            "channel_name": ch_name,
                            "category_name": category_name,
                            "stream_url": stream_url,
                            "epg_channel_id": "",
                            "title": epg_t or ch_name,
                            "description": epg_d,
                            "start_ts": max(time.time() + 60, s_ts) if s_ts else (time.time() + 60),
                            "end_ts": e_ts if e_ts > time.time() + 120 else (time.time() + 3660),
                        },
                    ),
                )
        elif dvb_sref is not None:
            try:
                from Screens.InfoBar import InfoBar
                ib = getattr(InfoBar, "instance", None)
                if not is_future and ib is not None and hasattr(ib, "instantRecord"):
                    ib.instantRecord(dvb_sref)
                else:
                    from RecordTimer import RecordTimerEntry
                    begin = int(s_ts) if s_ts > time.time() else int(time.time())
                    end = int(e_ts) if e_ts > begin else (begin + 3600)
                    rec = RecordTimerEntry(
                        ServiceReference(dvb_sref), begin, end,
                        epg_t or ch_name, epg_d, 0,
                    )
                    res = session.nav.RecordTimer.record(rec)
                    if res is None:
                        session.open(MessageBox, "OpenViX Recording Timer scheduled:\n{}".format(epg_t or ch_name), MessageBox.TYPE_INFO, timeout=4)
                    else:
                        session.open(MessageBox, "OpenViX Recording conflict detected.", MessageBox.TYPE_WARNING, timeout=4)
            except Exception as e:
                session.open(MessageBox, "Could not start OpenViX recording:\n{}".format(e), MessageBox.TYPE_ERROR, timeout=4)

    rec_cb = _on_record if ((is_iptv and stream_url and playlist) or dvb_sref is not None) else None

    if on_done:
        session.openWithCallback(
            lambda *a: on_done(),
            LiveExtraInfoScreen,
            now_context,
            next_context=next_context,
            on_record_callback=rec_cb,
            events_timeline=resolved_timeline,
        )
    else:
        session.open(
            LiveExtraInfoScreen,
            now_context,
            next_context=next_context,
            on_record_callback=rec_cb,
            events_timeline=resolved_timeline,
        )


def open_live_extra_info_from_sref(session, sref, on_done=None):
    """
    Universal launcher for any OpenViX eServiceReference (DVB Satellite/TDT or IPTV Bouquet).
    Reads the full upcoming EPG timeline from eEPGCache so LEFT/RIGHT can browse all days.
    """
    if sref is None:
        session.open(MessageBox, "No active channel or service found.", MessageBox.TYPE_INFO, timeout=3)
        return

    from .openvix_hook import _build_virtual_bouquet_playlist, extract_iptv_info_from_sref

    ref_str = ""
    try:
        ref_str = sref.toString()
    except Exception:
        pass

    iptv_info = extract_iptv_info_from_sref(sref)
    try:
        ch_name = ServiceReference(sref).getServiceName() or ""
    except Exception:
        ch_name = ""
    if not ch_name and iptv_info:
        ch_name = iptv_info.get("channel_name", "Live TV")
    ch_name = str(ch_name or "Live TV").strip()

    picon_path = ""
    try:
        from Components.Renderer.Picon import getPiconName
        p = getPiconName(ref_str)
        if p:
            picon_path = str(p)
    except Exception:
        pass

    timeline = _read_epgcache_timeline(ref_str, ch_name, picon_url=picon_path)
    sref_list = [ref_str] if ref_str else []

    if timeline:
        now_ctx = dict(timeline[0])
        next_ctx = dict(timeline[1]) if len(timeline) > 1 else None
    else:
        now_ctx = {
            "channel_name": ch_name,
            "epg_title": "",
            "epg_desc": "",
            "start_ts": 0.0,
            "end_ts": 0.0,
            "next_title": "",
            "next_desc": "",
            "next_start_ts": 0.0,
            "next_end_ts": 0.0,
            "picon_url": picon_path,
            "service_refs": sref_list,
        }
        next_ctx = None

    if iptv_info and get_setting("intercept_openvix_iptv_rec", False):
        pl = _build_virtual_bouquet_playlist(iptv_info["url"])
        open_live_extra_info(
            session,
            now_ctx,
            next_context=next_ctx,
            playlist=pl,
            stream_url=iptv_info["url"],
            category_name="OpenViX Bouquet",
            is_iptv=True,
            dvb_sref=sref,
            events_timeline=timeline,
            on_done=on_done,
        )
    else:
        open_live_extra_info(
            session,
            now_ctx,
            next_context=next_ctx,
            playlist=None,
            stream_url="",
            category_name="OpenViX TV",
            is_iptv=False,
            dvb_sref=sref,
            events_timeline=timeline,
            on_done=on_done,
        )