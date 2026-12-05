# -*- coding: utf-8 -*-
import os

from Components.config import config
from Screens.InfoBar import MoviePlayer
from Screens.MovieSelection import MovieSelection

from ..core.pvr_config import HDD_MOVIE_DIR, PVR_ROOT_DIR, get_setting


def open_recordings_browser(session, on_done=None):
    """
    Open OpenViX native MovieSelection starting in the configured PVR folder,
    with full subfolder navigation, metadata, bookmarks, and playback.
    Restores OpenViX last_videodir when exiting back to XStreamityPVR.
    """
    start_dir = get_setting("recordings_browser_dir", PVR_ROOT_DIR) or PVR_ROOT_DIR
    try:
        os.makedirs(start_dir, exist_ok=True)
    except Exception:
        start_dir = HDD_MOVIE_DIR if os.path.isdir(HDD_MOVIE_DIR) else "/media/"

    if not start_dir.endswith("/"):
        start_dir += "/"

    prev_dir = config.movielist.last_videodir.value
    config.movielist.last_videodir.value = start_dir

    def _restore_and_exit():
        try:
            if prev_dir:
                config.movielist.last_videodir.value = prev_dir
        except Exception:
            pass
        if on_done:
            on_done()

    def _on_movie_selected(service=None):
        if service is None:
            _restore_and_exit()
            return
        session.openWithCallback(_on_player_closed, MoviePlayer, service)

    def _on_player_closed(*args):
        session.openWithCallback(_on_movie_selected, MovieSelection)

    session.openWithCallback(_on_movie_selected, MovieSelection)