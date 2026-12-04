"""Discover installed font families and resolve their scalable faces."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import ImageFont

if TYPE_CHECKING:
    from true_render import FontFace


def system_font_families() -> tuple[str, ...]:
    if sys.platform == "win32":
        names = windows_families()
    else:
        names = [name for line in fontconfig_list("%{family}\n") for name in line.split(",")]
    return ordered_families(names or (family for family, _, _ in file_faces()))


def fontconfig_list(format_string: str) -> list[str]:
    try:
        return subprocess.run(["fc-list", "--format", format_string], capture_output=True,
                              encoding="utf-8", errors="replace", check=True, timeout=2).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def ordered_families(names: Iterable[str]) -> tuple[str, ...]:
    unique: dict[str, str] = {}
    for name in names:
        name = name.strip()
        if name and not name.startswith("@") and name.isprintable():
            unique.setdefault(name.casefold(), name)
    return tuple(sorted(unique.values(), key=str.casefold))


def windows_families() -> list[str]:
    assert sys.platform == "win32"
    from ctypes import POINTER, WINFUNCTYPE, Structure, byref, windll
    from ctypes import wintypes as win

    class LogFont(Structure):
        _fields_ = [
            ("height", win.LONG), ("width", win.LONG), ("escapement", win.LONG),
            ("orientation", win.LONG), ("weight", win.LONG), ("italic", win.BYTE),
            ("underline", win.BYTE), ("strikeout", win.BYTE), ("charset", win.BYTE),
            ("output_precision", win.BYTE), ("clip_precision", win.BYTE),
            ("quality", win.BYTE), ("pitch_and_family", win.BYTE), ("face", win.WCHAR * 32),
        ]

    callback_type = WINFUNCTYPE(win.INT, POINTER(LogFont), win.LPVOID, win.DWORD, win.LPARAM)
    get_dc, release_dc = windll.user32.GetDC, windll.user32.ReleaseDC
    get_dc.argtypes, get_dc.restype = [win.HWND], win.HDC
    release_dc.argtypes, release_dc.restype = [win.HWND, win.HDC], win.INT
    enumerate_families = windll.gdi32.EnumFontFamiliesExW
    enumerate_families.argtypes = [win.HDC, POINTER(LogFont), callback_type, win.LPARAM, win.DWORD]
    enumerate_families.restype = win.INT

    names: list[str] = []

    @callback_type
    def collect(font, _metrics, _kind, _data):
        names.append(font.contents.face)
        return 1

    dc = get_dc(None)
    if dc:
        query = LogFont()
        query.charset = 1  # DEFAULT_CHARSET asks GDI to enumerate every family.
        try:
            enumerate_families(dc, byref(query), collect, 0, 0)
        finally:
            release_dc(None, dc)
    return names


def font_paths() -> Iterator[Path]:
    home = Path.home()
    if sys.platform == "win32":
        roots = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
                 home / "AppData/Local/Microsoft/Windows/Fonts"]
    elif sys.platform == "darwin":
        roots = [Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library/Fonts"]
    else:
        roots = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), home / ".fonts",
                 Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")) / "fonts"]
    for root in roots:
        for directory, _, files in os.walk(root):
            for name in files:
                yield Path(directory) / name
    if sys.platform != "win32":
        yield from map(Path, fontconfig_list("%{file}\n"))


def file_faces() -> Iterator[tuple[str, str, FontFace]]:
    for path in sorted(set(font_paths())):
        extension = path.suffix.lower()
        if extension not in (".ttf", ".otf", ".ttc", ".otc", ".dfont"):
            continue
        index = 0
        while True:
            try:
                loaded = ImageFont.truetype(str(path), 12, index=index)
                family, style = loaded.getname()
            except OSError:
                break
            if family:
                yield family, style or "", (path, index)
                try:
                    variations = loaded.get_variation_names()
                except OSError:
                    variations = []
                # FreeType stores the one-based named instance in the upper bits of the face index.
                for instance, name in enumerate(variations, 1):
                    yield family, name.decode("utf-8", "replace"), (path, index | instance << 16)
            if extension in (".ttf", ".otf"):
                break
            index += 1


@lru_cache(maxsize=1)
def faces_by_family() -> dict[str, list[tuple[str, FontFace]]]:
    families = defaultdict(list)
    for family, style, face in file_faces():
        key, style = family.casefold(), style.casefold()
        families[key].append((style, face))
        # Desktop font lists can show named variants as separate families.
        variant = re.sub(r"\b(?:regular|italic|oblique|bold(?:italic|oblique)?)\b", "", style).strip()
        for suffix in {style, variant} - {""}:
            alias = f"{key} {suffix}"
            families[alias].append((style, face))
            if sys.platform == "win32" and len(alias) > 31:
                families[alias[:31]].append((style, face))
    return families


@lru_cache(maxsize=256)
def system_font_face(family: str, bold: bool, italic: bool) -> FontFace | None:
    if not family:
        return None

    def match(candidate: tuple[str, FontFace]):
        style, _ = candidate
        is_bold = any(weight in style for weight in ("bold", "black", "heavy", "demi"))
        is_italic = "italic" in style or "oblique" in style
        standard = style.replace(" ", "") in (
            "regular", "book", "roman", "normal", "bold", "italic", "oblique", "bolditalic", "boldoblique")
        return (int(is_bold != bold)+int(is_italic != italic), is_italic != italic, not standard)

    candidates = faces_by_family().get(family.strip().casefold())
    return min(candidates, key=match)[1] if candidates else None
