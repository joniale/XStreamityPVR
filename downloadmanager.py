#!/usr/bin/python
# -*- coding: utf-8 -*-

from .screens.download_queue_screen import DownloadQueueScreen

ui = False


def convert_size(size_bytes):
    if size_bytes == 0:
        return "0B"
    size_name = ("B", "KB", "MB", "GB", "TB")
    i = 0
    val = float(size_bytes)
    while val >= 1024.0 and i < len(size_name) - 1:
        val /= 1024.0
        i += 1
    return "{:.2f} {}".format(val, size_name[i])


class XStreamity_DownloadManager(DownloadQueueScreen):
    """Unified PVR Download Queue replacing legacy wget download manager."""
    pass