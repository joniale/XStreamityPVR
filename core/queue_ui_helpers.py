# -*- coding: utf-8 -*-
import os
import re
from datetime import datetime

from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox

from .connection_manager import ConnectionManager
from .download_queue import DownloadQueueManager, make_dated_collision_path
from .pvr_config import (
    QUEUE_AUTOSTART_ASK,
    QUEUE_AUTOSTART_AUTO,
    QUEUE_AUTOSTART_MANUAL,
    get_setting,
    is_single_connection_enforced,
)
from .ratings_manager import format_genre_filter_label, strip_rating_prefix
from ..screens.batch_select import BatchSelectQueueScreen
from ..screens.download_queue_screen import DownloadQueueScreen
from ..screens.pvr_hint_bar import ScreenHintWatcher


def parse_duration_minutes(raw_duration, raw_secs=0):
    try:
        secs = int(float(raw_secs or 0))
        if secs > 0:
            return max(1, int(round(secs / 60.0)))
    except Exception:
        pass
    if raw_duration is None:
        return 0
    if isinstance(raw_duration, (int, float)):
        return int(raw_duration)
    s = str(raw_duration).strip()
    if not s:
        return 0
    if ":" in s:
        parts = s.split(":")
        try:
            if len(parts) == 3:
                return int(parts[0]) * 60 + int(parts[1]) + int(parts[2]) // 60
            if len(parts) == 2:
                return int(parts[0]) + int(parts[1]) // 60
        except Exception:
            return 0
    try:
        return int(float(s))
    except Exception:
        return 0


def extract_year(raw_date="", title_fallback=""):
    for src in (str(raw_date or "").strip(), strip_rating_prefix(str(title_fallback or "").strip())):
        if not src:
            continue
        m = re.search(r"\b(19\d{2}|20\d{2})\b", src)
        if m:
            return m.group(1)
    return ""


def extract_resolution_and_estimate(info_dict, duration_min=0):
    if not isinstance(info_dict, dict):
        return "", 0
    res = ""
    video = info_dict.get("video")
    if isinstance(video, dict):
        try:
            w = int(video.get("width", 0) or 0)
            h = int(video.get("height", 0) or 0)
            if h >= 2000 or w >= 3800:
                res = "4K"
            elif h >= 1000 or w >= 1900:
                res = "1080p"
            elif h >= 700 or w >= 1200:
                res = "720p"
            elif h > 0:
                res = "{}p".format(h)
        except Exception:
            pass

    est_bytes = 0
    try:
        dur_secs = int(float(info_dict.get("duration_secs", 0) or 0))
        if dur_secs <= 0 and duration_min > 0:
            dur_secs = int(duration_min) * 60
        bitrate = float(info_dict.get("bitrate", 0) or 0)
        if bitrate > 0 and dur_secs > 0:
            kbps = bitrate / 1000.0 if bitrate > 200000 else bitrate
            est_bytes = int((kbps * 1000.0 / 8.0) * dur_secs)
    except Exception:
        pass
    return res, est_bytes


def extract_vod_entries(main_list, category_name="", category_map=None):
    entries = []
    for row in (main_list or []):
        try:
            title = strip_rating_prefix(str(row[0]).strip())
            url = str(row[3]).strip() if len(row) > 3 else ""
            if not url or url == "None":
                continue
            sid = str(row[4]).strip() if len(row) > 4 else ""
            cat_n = (category_map.get(sid) if category_map else None) or category_name
            added = str(row[6]).strip() if len(row) > 6 else ""
            cont_ext = str(row[8]).strip() if len(row) > 8 else ""
            yr = extract_year(added if not added.isdigit() else "", title)
            entries.append({
                "dtype": "vod",
                "title": title,
                "url": url,
                "channel": "VOD",
                "category_name": str(cat_n or "").strip(),
                "year": yr,
                "container_ext": cont_ext,
                "resolution": "",
                "estimated_bytes": 0,
                "description": "",
                "date_str": "",
                "duration": 0,
            })
        except Exception:
            continue
    return entries


def extract_series_episode_entries(
    main_list, series_name="", season_name="", series_year="", series_info=None, is_dict=True, category_name=""
):
    ep_info_map = {}
    if isinstance(series_info, dict) and isinstance(series_info.get("episodes"), dict):
        episodes_dict = series_info["episodes"]
        key = str(season_name) if is_dict else int(season_name) if str(season_name).isdigit() else season_name
        ep_list = episodes_dict.get(key) or episodes_dict.get(str(season_name)) or []
        if isinstance(ep_list, list):
            for ep in ep_list:
                if isinstance(ep, dict) and ep.get("id") is not None:
                    ep_info_map[str(ep["id"])] = ep

    entries = []
    for row in (main_list or []):
        try:
            title = strip_rating_prefix(str(row[0]).strip())
            url = str(row[3]).strip() if len(row) > 3 else ""
            if not url or url == "None":
                continue
            ep_id = str(row[4]).strip() if len(row) > 4 else ""
            ep_raw = ep_info_map.get(ep_id, {})
            ep_info = ep_raw.get("info", {}) if isinstance(ep_raw.get("info"), dict) else {}

            desc = str(row[6]).strip() if len(row) > 6 else str(ep_info.get("plot", "") or "").strip()
            release_date = str(row[10]).strip() if len(row) > 10 else ""
            raw_dur = row[12] if len(row) > 12 else ep_info.get("duration", "")
            raw_secs = ep_info.get("duration_secs", 0)
            dur = parse_duration_minutes(raw_dur, raw_secs)
            cont_ext = str(row[13]).strip() if len(row) > 13 else str(ep_raw.get("container_extension", "") or "")
            yr = extract_year(release_date, series_year or title)
            res, est_bytes = extract_resolution_and_estimate(ep_info, dur)

            entries.append({
                "dtype": "series",
                "title": title,
                "category_name": str(category_name or "").strip(),
                "series_name": strip_rating_prefix(str(series_name or "").strip()),
                "season": str(season_name or "").strip(),
                "year": yr,
                "resolution": res,
                "estimated_bytes": est_bytes,
                "container_ext": cont_ext,
                "url": url,
                "channel": strip_rating_prefix(str(series_name or "Series").strip()),
                "description": desc,
                "date_str": "",
                "duration": dur,
            })
        except Exception:
            continue
    return entries


def extract_catchup_entries(main_current, epg_list, host, username, password, category_name=""):
    entries = []
    if not main_current or len(main_current) < 4:
        return entries
    channel = str(main_current[0]).strip()
    next_url = str(main_current[3]).strip()
    if not next_url or next_url == "None":
        return entries
    stream = next_url.rpartition("/")[-1]
    current_year = int(datetime.now().year)

    for epg_item in (epg_list or []):
        try:
            otitle = str(epg_item[0]).strip() if len(epg_item) > 0 else "CatchUp"
            date_all = str(epg_item[1]).strip() if len(epg_item) > 1 else ""
            time_all = str(epg_item[2]).strip() if len(epg_item) > 2 else ""
            desc = str(epg_item[3]).strip() if len(epg_item) > 3 else ""
            date_param = str(epg_item[4]).strip() if len(epg_item) > 4 else ""
            duration = str(epg_item[5]).strip() if len(epg_item) > 5 else "0"
            if not date_param:
                continue

            try:
                time_start = time_all.partition(" - ")[0].strip()
                date2 = (
                    str(datetime.strptime(str(current_year) + date_all + time_start, "%Y%a %d/%m%H:%M"))
                    .replace("-", "")
                    .replace(":", "")[:-2]
                )
            except Exception:
                date2 = date_param.replace(":", "_")

            playurl = "{}/timeshift/{}/{}/{}/{}/{}".format(
                host, username, password, duration, date_param, stream
            )
            entries.append({
                "dtype": "catchup",
                "title": otitle,
                "url": playurl,
                "channel": channel,
                "category_name": str(category_name or "").strip(),
                "year": str(current_year),
                "resolution": "",
                "estimated_bytes": 0,
                "description": desc,
                "date_str": date2,
                "duration": parse_duration_minutes(duration),
            })
        except Exception:
            continue
    return entries


def prompt_enter_selection(session, message, on_enter_callback):
    session.openWithCallback(
        lambda ans: on_enter_callback() if ans else None,
        MessageBox,
        message,
        MessageBox.TYPE_YESNO,
        default=True,
    )


def attach_vod_hint(screen):
    def _provider():
        lvl = getattr(screen, "level", 1)
        if lvl == 1:
            return "VOD | [2] Ratings (Folders) | [7] Multi-Folder Genre Filter | [9/SUB] Fullscreen TV | REC/5: Queue | 6: Batch"
        active_genres = getattr(screen, "_active_genre_filters", None) or []
        if getattr(screen, "_multi_folder_mode", False):
            lbl = format_genre_filter_label(active_genres, getattr(screen, "_active_genre_mode", "any"))
            pcat = getattr(screen, "_current_item_parent_cat", "")
            if pcat:
                return "FILTER ACTIVE: {} | Folder: {} | [2] Ratings | [7] Edit | [8/RED] Exit".format(lbl, pcat[:26])
            return "FILTER ACTIVE: {} | [2] Ratings | [7] Edit | [8/RED] Exit to Folders".format(lbl)
        if active_genres:
            lbl = format_genre_filter_label(active_genres, getattr(screen, "_active_genre_mode", "any"))
            return "FILTER ACTIVE: {} | [2] Ratings | [7] Edit | [8] Clear | [9/SUB] TV Full".format(lbl)
        return "VOD | [2] Ratings | [7] Genres | [9/SUB] Fullscreen TV | REC/5: Queue | 6: Batch"
    screen._pvr_hint_watcher = ScreenHintWatcher(screen, _provider)


def attach_series_hint(screen):
    def _provider():
        lvl = getattr(screen, "level", 1)
        if lvl == 1:
            return "Series | [2] Ratings (Folders) | [7] Multi-Folder Genre Filter | [9/SUB] Fullscreen TV | REC/5: Queue"
        if lvl == 2:
            active_genres = getattr(screen, "_active_genre_filters", None) or []
            if getattr(screen, "_multi_folder_mode", False):
                lbl = format_genre_filter_label(active_genres, getattr(screen, "_active_genre_mode", "any"))
                pcat = getattr(screen, "_current_item_parent_cat", "")
                if pcat:
                    return "FILTER ACTIVE: {} | Folder: {} | [2] Ratings | [7] Edit | [8/RED] Exit".format(lbl, pcat[:26])
                return "FILTER ACTIVE: {} | [2] Ratings | [7] Edit | [8/RED] Exit to Folders".format(lbl)
            if active_genres:
                lbl = format_genre_filter_label(active_genres, getattr(screen, "_active_genre_mode", "any"))
                return "FILTER ACTIVE: {} | [2] Ratings | [7] Edit | [8] Clear | [9/SUB] TV Full".format(lbl)
            return "Series | [2] Ratings | [7] Genres | [9/SUB] Fullscreen TV | OK: Seasons | REC/5: Queue"
        if lvl == 3:
            return "Seasons | [9/SUB] Fullscreen TV | OK: Open Season -> REC/5: Queue or 6: Batch"
        return "Episodes | [9/SUB] Fullscreen TV | REC/5: Queue | 6 / Long-Blue: Batch Select"
    screen._pvr_hint_watcher = ScreenHintWatcher(screen, _provider)


def attach_catchup_hint(screen):
    def _provider():
        lvl = getattr(screen, "level", 1)
        if lvl == 1:
            return "Catch-Up | [9/SUB] Fullscreen TV | Open Category -> Channel -> RIGHT -> REC/5 or 6"
        try:
            if getattr(screen, "selectedlist", None) == screen["epg_short_list"]:
                return "Catch-Up Programs | [9/SUB] Fullscreen TV | REC/5: Queue | 6: Batch Select"
        except Exception:
            pass
        return "Catch-Up | [9/SUB] Fullscreen TV | RIGHT: Programs List | REC/5: Queue | 6: Batch"
    screen._pvr_hint_watcher = ScreenHintWatcher(screen, _provider)


def attach_live_hint(screen):
    def _provider():
        playing_name = getattr(screen, "_last_playing_name", "")
        has_preview = False
        try:
            has_preview = bool(screen.session.nav.getCurrentlyPlayingServiceReference()) and bool(getattr(screen, "_last_playing_url", ""))
        except Exception:
            pass
        if getattr(screen, "level", 1) == 1:
            if has_preview and playing_name:
                return "[1/SUB] Fullscreen TV ({}) | [3] EPG Search | [4] Timers | OK: Category".format(playing_name[:22])
            return "Live | [1/SUB] Fullscreen TV | [3] EPG Search | [4] Timers | OK: Category"
        if has_preview and playing_name:
            return "[1/SUB] Full ({}) | [3] EPG Search | [4] Timers | [6] Extra Info | REC/5: Record".format(playing_name[:18])
        return "Live | [1/SUB] Fullscreen TV | [3] EPG Search | [4] Timers | [6] Extra Info | REC/5: Record"
    screen._pvr_hint_watcher = ScreenHintWatcher(screen, _provider)


def process_enqueued_items(session, entries, playlist, on_finished=None):
    dq = DownloadQueueManager.get_instance()
    prepared = []
    duplicates = []

    for raw in entries:
        item = dict(raw)
        fp = dq.resolve_entry_filepath(item)
        item["filepath"] = fp
        matches = dq.find_existing_on_hdd(fp)
        prepared.append((item, matches))
        if matches:
            duplicates.append((item, matches[0]))

    if duplicates:
        sample_name = os.path.basename(duplicates[0][1])
        title = "{} file(s) already exist on HDD (e.g. {}). Choose action:".format(len(duplicates), sample_name)
        choices = [
            ("Keep both (add date/time suffix to new file)", "suffix"),
            ("Overwrite existing file(s)", "overwrite"),
            ("Skip existing file(s) (queue only new)", "skip"),
            ("Cancel", "cancel"),
        ]

        def _on_dup_choice(ans):
            if not ans or ans[1] == "cancel":
                if on_finished:
                    on_finished()
                return
            mode = ans[1]
            final_entries = []
            for item, matches in prepared:
                if matches:
                    if mode == "skip":
                        continue
                    elif mode == "overwrite":
                        item["overwrite"] = True
                    elif mode == "suffix":
                        item["filepath"] = make_dated_collision_path(item["filepath"])
                final_entries.append(item)

            if not final_entries:
                session.open(MessageBox, "All selected files already exist on HDD. Nothing queued.", MessageBox.TYPE_INFO, timeout=4)
                if on_finished:
                    on_finished()
                return
            _finalize_enqueue(session, final_entries, playlist, on_finished=on_finished)

        session.openWithCallback(_on_dup_choice, ChoiceBox, title=title, list=choices)
        return

    _finalize_enqueue(session, [x[0] for x in prepared], playlist, on_finished=on_finished)


def _finalize_enqueue(session, entries, playlist, on_finished=None):
    dq = DownloadQueueManager.get_instance()
    added = dq.enqueue(entries, playlist, auto_start=False, auto_probe_sizes=True)
    if added == 0:
        session.open(
            MessageBox,
            "Item(s) already present in the PVR Download Queue.",
            MessageBox.TYPE_INFO,
            timeout=4,
        )
        if on_finished:
            on_finished()
        return

    mode = get_setting("queue_autostart_mode", QUEUE_AUTOSTART_ASK)
    cm = ConnectionManager.get_instance()
    single = is_single_connection_enforced(playlist)
    summary = cm.get_status_summary()
    busy = single and (summary.get("active_count", 0) > 0 or summary.get("external_iptv"))

    if mode == QUEUE_AUTOSTART_MANUAL:
        session.open(
            MessageBox,
            "Added {} item(s) to Download Queue (PAUSED).\n\n"
            "Download has NOT started yet.\nFolder: {}\nOpen 'Download Queue (PVR)' from Main Menu when ready.".format(
                added, dq.get_download_dir()
            ),
            MessageBox.TYPE_INFO,
            timeout=6,
        )
        if on_finished:
            on_finished()
        return

    if mode == QUEUE_AUTOSTART_AUTO:
        if busy:
            session.openWithCallback(
                lambda ans: _open_queue_cb(session, ans, stop_active=True, on_finished=on_finished),
                MessageBox,
                "Added {} item(s) to Download Queue.\n\n"
                "1-Connection Mode: An active stream is using the line.\n"
                "Stop current playback and start Download Queue now?".format(added),
                MessageBox.TYPE_YESNO,
                default=True,
            )
        else:
            dq.start_queue()
            session.open(
                MessageBox,
                "Added {} item(s) to Download Queue.\nDownload STARTED in background.\nFolder: {}".format(
                    added, dq.get_download_dir()
                ),
                MessageBox.TYPE_INFO,
                timeout=5,
            )
            if on_finished:
                on_finished()
        return

    msg = (
        "Added {} item(s) to Download Queue.\n"
        "Status: WAITING (NOT started yet).\nFolder: {}\n\n"
    ).format(added, dq.get_download_dir())

    if busy:
        msg += "1-Connection Mode: An active stream is open.\nStop current playback, open queue, and START downloading now?"
    else:
        msg += "Open Download Queue and START downloading now?"

    session.openWithCallback(
        lambda ans: _open_queue_cb(session, ans, stop_active=busy, on_finished=on_finished),
        MessageBox,
        msg,
        MessageBox.TYPE_YESNO,
        default=False,
    )


def _open_queue_cb(session, answer, stop_active=False, on_finished=None):
    if answer:
        if stop_active:
            ConnectionManager.get_instance().force_release_all(stop_external=True, apply_cooldown=True)
        DownloadQueueManager.get_instance().start_queue()
        if on_finished:
            session.openWithCallback(lambda *a: on_finished(), DownloadQueueScreen)
        else:
            session.open(DownloadQueueScreen)
    elif on_finished:
        on_finished()


def open_batch_select(session, entries, playlist, header_title="Batch Select for PVR Queue"):
    if not entries:
        session.open(MessageBox, "No downloadable items found in this list.", MessageBox.TYPE_INFO, timeout=4)
        return
    session.open(BatchSelectQueueScreen, entries, playlist, header_title=header_title)


def handle_download_action(session, single_entry, all_entries, playlist, header_title="Batch Select for PVR Queue"):
    choices = []
    if single_entry and single_entry.get("url"):
        choices.append(("Add this item to PVR Download Queue", "single"))
    if all_entries:
        choices.append(("Batch Multi-Select ({} items)...".format(len(all_entries)), "batch"))
    choices.append(("Open PVR Download Queue", "open_queue"))
    choices.append(("Cancel", "cancel"))

    title_parts = ["PVR Download Queue"]
    if single_entry:
        meta = []
        if single_entry.get("duration"):
            meta.append("{}m".format(single_entry["duration"]))
        if single_entry.get("resolution"):
            meta.append(str(single_entry["resolution"]))
        if single_entry.get("year"):
            meta.append(str(single_entry["year"]))
        if meta:
            title_parts.append("({} | {})".format(single_entry.get("title", "")[:30], " / ".join(meta)))

    def _on_choice(ans):
        if not ans:
            return
        act = ans[1]
        if act == "single" and single_entry:
            process_enqueued_items(session, [single_entry], playlist)
        elif act == "batch":
            open_batch_select(session, all_entries, playlist, header_title=header_title)
        elif act == "open_queue":
            session.open(DownloadQueueScreen)

    session.openWithCallback(_on_choice, ChoiceBox, title=" ".join(title_parts), list=choices)