# -*- coding: utf-8 -*-
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
import Tools.Notifications as Notifications

from .connection_manager import ConnectionManager, STATE_LIVE_PLAYBACK
from .live_pvr_session import LivePVRSessionManager
from .pvr_config import is_single_connection_enforced
from ..screens.countdown_buffer import CountdownBufferScreen
from ..screens.dummy_mode import DummyModeScreen
from ..screens.pvr_player import PVRPlayerScreen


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
):
    pvr_mgr = LivePVRSessionManager.get_instance()

    if pvr_mgr.is_recording():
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
                category_name, user_agent, watch_after_buffer, on_before_open_player, on_done
            ),
        )
        return

    _launch_countdown(
        session, pvr_mgr, playlist, stream_url, channel_name, epg_title, epg_desc,
        category_name, user_agent, watch_after_buffer, on_before_open_player, on_done
    )


def _launch_countdown(
    session, pvr_mgr, playlist, stream_url, channel_name, epg_title, epg_desc,
    category_name, user_agent, watch_after_buffer, on_close_underlying, on_done
):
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
        channel_info={"channel_name": channel_name, "epg_title": epg_title, "category_name": category_name},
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
):
    pvr_mgr = LivePVRSessionManager.get_instance()
    if pvr_mgr.is_recording():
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
                category_name, user_agent, on_legacy_timer, on_before_open_player, on_done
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
            )
        elif ans[1] == "bg_rec":
            start_buffer_record_play(
                session, playlist, stream_url, channel_name, epg_title, epg_desc,
                category_name=category_name, user_agent=user_agent,
                watch_after_buffer=False, on_before_open_player=on_before_open_player, on_done=on_done,
            )
        elif ans[1] == "timer" and on_legacy_timer:
            on_legacy_timer()

    title = "PVR Record: {} {}".format(channel_name, ("- " + epg_title) if epg_title else "")
    session.openWithCallback(_cb, ChoiceBox, title=title[:90], list=choices)


def check_live_play_allowed(session, playlist, on_allowed):
    pvr_mgr = LivePVRSessionManager.get_instance()
    single = is_single_connection_enforced(playlist)
    if single and pvr_mgr.is_recording():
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