#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import io
import os
import tarfile
import time
from pathlib import Path

PKG_NAME = "enigma2-plugin-extensions-xstreamitypvr"
ROOT_DIR = Path(__file__).resolve().parent

# Leer versión desde version.txt si existe
version_file = ROOT_DIR / "version.txt"
PKG_VERSION = version_file.read_text().strip() if version_file.exists() else "1.0.0"

OUT_IPK = ROOT_DIR / f"{PKG_NAME}_{PKG_VERSION}_all.ipk"
DEST_PLUGIN_REL = "usr/lib/enigma2/python/Plugins/Extensions/XStreamityPVR"

# Excluir archivos del repositorio que no van en el plugin
EXCLUDE_ROOT_FILES = {
    "build_ipk.py", "README.md", "LICENSE", ".gitignore",
    "dependencies.sh", f"{PKG_NAME}_{PKG_VERSION}_all.ipk"
}
EXCLUDE_DIRS = {".git", ".vs", "__pycache__", "tmp"}
TEXT_EXTS = {".py", ".xml", ".txt", ".po", ".json", ".sh", ".cfg", ".in"}


def _make_tar_gz(entries, mtime):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as tf:
        for arcname, data, mode, is_dir in entries:
            ti = tarfile.TarInfo(name=arcname)
            ti.mtime = mtime
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            ti.mode = mode
            if is_dir:
                ti.type = tarfile.DIRTYPE
                ti.size = 0
                tf.addfile(ti)
            else:
                ti.type = tarfile.REGTYPE
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _ar_entry(name, data, mtime):
    hdr = (
        f"{name:<16}"
        f"{mtime:<12}"
        f"{'0':<6}"
        f"{'0':<6}"
        f"{'100644':<8}"
        f"{len(data):<10}"
    ).encode("ascii") + b"`\n"
    pad = b"\n" if len(data) % 2 == 1 else b""
    return hdr + data + pad


def build_ipk():
    mtime = int(time.time())

    control_txt = (
        f"Package: {PKG_NAME}\n"
        f"Version: {PKG_VERSION}\n"
        "Description: IPTV Xtream Codes PVR & Sequential Download Orchestrator\n"
        "Section: extra\n"
        "Priority: optional\n"
        "Architecture: all\n"
        "Maintainer: joniale\n"
        "Depends: python3-requests\n"
    ).encode("utf-8")

    prerm_txt = (
        "#!/bin/sh\n"
        f"rm -rf /{DEST_PLUGIN_REL}/*.pyc >/dev/null 2>&1 || true\n"
        f"rm -rf /{DEST_PLUGIN_REL}/__pycache__ >/dev/null 2>&1 || true\n"
        "exit 0\n"
    ).encode("utf-8")

    postrm_txt = (
        "#!/bin/sh\n"
        f"rm -rf /{DEST_PLUGIN_REL} >/dev/null 2>&1 || true\n"
        "exit 0\n"
    ).encode("utf-8")

    control_tar = _make_tar_gz([
        (".", b"", 0o755, True),
        ("./control", control_txt, 0o644, False),
        ("./prerm", prerm_txt, 0o755, False),
        ("./postrm", postrm_txt, 0o755, False),
    ], mtime)

    # Estructura del data.tar.gz: usr/lib/enigma2/python/Plugins/Extensions/XStreamityPVR/...
    data_entries = [
        (".", b"", 0o755, True),
        ("./usr", b"", 0o755, True),
        ("./usr/lib", b"", 0o755, True),
        ("./usr/lib/enigma2", b"", 0o755, True),
        ("./usr/lib/enigma2/python", b"", 0o755, True),
        ("./usr/lib/enigma2/python/Plugins", b"", 0o755, True),
        ("./usr/lib/enigma2/python/Plugins/Extensions", b"", 0o755, True),
        (f"./{DEST_PLUGIN_REL}", b"", 0o755, True),
    ]

    for root, dirs, files in os.walk(ROOT_DIR):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
        rel_root = Path(root).relative_to(ROOT_DIR)

        if rel_root != Path("."):
            arc_dir = f"./{DEST_PLUGIN_REL}/{rel_root.as_posix()}"
            data_entries.append((arc_dir, b"", 0o755, True))

        for fname in sorted(files):
            if fname.endswith((".pyc", ".pyo", ".ipk", ".tmp", ".sln", ".user")):
                continue
            if rel_root == Path(".") and fname in EXCLUDE_ROOT_FILES:
                continue

            fpath = Path(root) / fname
            raw = fpath.read_bytes()

            # Normalizar LF solo en archivos de texto (evita corromper PNG, TTF, MO)
            if fpath.suffix.lower() in TEXT_EXTS:
                raw = raw.replace(b"\r\n", b"\n")

            if rel_root == Path("."):
                arc_file = f"./{DEST_PLUGIN_REL}/{fname}"
            else:
                arc_file = f"./{DEST_PLUGIN_REL}/{rel_root.as_posix()}/{fname}"

            mode = 0o755 if fname.endswith(".sh") else 0o644
            data_entries.append((arc_file, raw, mode, False))

    data_tar = _make_tar_gz(data_entries, mtime)

    ar_bytes = (
        b"!<arch>\n"
        + _ar_entry("debian-binary", b"2.0\n", mtime)
        + _ar_entry("control.tar.gz", control_tar, mtime)
        + _ar_entry("data.tar.gz", data_tar, mtime)
    )
    OUT_IPK.write_bytes(ar_bytes)
    print(f"Built IPK: {OUT_IPK.name} ({len(ar_bytes)} bytes)")


if __name__ == "__main__":
    build_ipk()