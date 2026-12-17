"""
updater.py
In-app auto-updater for Atrium (3ds Max Asset Browser).
Checks GitHub Releases API (/releases/latest) and safely updates plugin runtime
files without touching user configs, Telegram sessions, databases, or caches.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

APP_VERSION = "1.0.1"
GITHUB_REPO = "ArchiYasserSwid/Atrium"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

ALLOWED_UPDATE_EXTS = {".py", ".ms", ".bat", ".txt", ".md"}
PROTECTED_DIR_NAMES = {
    "_tg_venv",
    "_ai_venv",
    "_ai_models",
    "_thumb_cache",
    "_ui_cache",
    "_tg_previews",
    "_ai_query_tmp",
    "__pycache__",
    ".git",
    ".venv",
}
PROTECTED_FILE_GLOBS = [
    "*.session*",
    "*.json",
    "*.db",
    "*.sqlite*",
    "*.npz",
    "*.csv",
    "*.env*",
    "*.backup.*",
    "*before_*.*",
]


def parse_version(ver_str: str) -> Tuple[int, ...]:
    cleaned = str(ver_str or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    l_tup = parse_version(latest)
    c_tup = parse_version(current)
    max_len = max(len(l_tup), len(c_tup))
    l_pad = l_tup + (0,) * (max_len - len(l_tup))
    c_pad = c_tup + (0,) * (max_len - len(c_tup))
    return l_pad > c_pad


def _is_protected_relpath(rel_parts: Tuple[str, ...]) -> bool:
    if not rel_parts:
        return True
    for part in rel_parts[:-1]:
        if part.lower() in PROTECTED_DIR_NAMES:
            return True
    fname = rel_parts[-1].lower()
    for pat in PROTECTED_FILE_GLOBS:
        if fnmatch.fnmatch(fname, pat):
            return True
    return Path(fname).suffix.lower() not in ALLOWED_UPDATE_EXTS


def check_for_updates(timeout: int = 10) -> Dict[str, object]:
    """Query GitHub Releases /latest and compare tag_name against APP_VERSION."""
    req = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Atrium-3dsMax/{APP_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"GitHub API error (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error: {exc.reason}") from exc
    except Exception as exc:
        raise RuntimeError(f"Failed to check updates: {exc}") from exc

    tag_name = str(data.get("tag_name") or "").strip()
    latest_ver = tag_name.lstrip("vV") or APP_VERSION
    release_notes = str(data.get("body") or "").strip()
    html_url = str(data.get("html_url") or RELEASES_PAGE_URL)

    download_url = ""
    asset_name = ""
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        if name.lower().endswith(".zip"):
            download_url = str(asset.get("browser_download_url") or "")
            asset_name = name
            break

    return {
        "has_update": is_newer_version(latest_ver, APP_VERSION),
        "current_version": APP_VERSION,
        "latest_version": latest_ver,
        "tag_name": tag_name or f"v{latest_ver}",
        "release_notes": release_notes,
        "download_url": download_url,
        "asset_name": asset_name,
        "html_url": html_url,
    }


def download_and_apply_update(download_url: str, plugin_dir: Path, timeout: int = 60) -> List[str]:
    """
    Download release ZIP into a temp folder and replace ONLY allowed plugin runtime
    files inside plugin_dir. Preserves all user configs, sessions, DBs, and caches.
    """
    if not download_url:
        raise RuntimeError("No .zip release asset URL found.")

    plugin_dir = Path(plugin_dir).resolve()
    updated_files: List[str] = []

    with tempfile.TemporaryDirectory(prefix="atrium_update_") as tmp_str:
        tmp_dir = Path(tmp_str)
        zip_path = tmp_dir / "update.zip"

        req = urllib.request.Request(
            download_url,
            headers={"User-Agent": f"Atrium-3dsMax/{APP_VERSION}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp, zip_path.open("wb") as out_f:
                shutil.copyfileobj(resp, out_f)
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Download failed: {exc.reason}") from exc

        extract_dir = tmp_dir / "extracted"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)

        # Locate _max_plugin/ inside the archive if present, otherwise use extract_dir
        src_plugin_dir = extract_dir / "_max_plugin"
        if not src_plugin_dir.is_dir():
            src_plugin_dir = extract_dir

        for root_str, _dirs, files in os.walk(src_plugin_dir):
            cur_dir = Path(root_str)
            for fn in files:
                src_file = cur_dir / fn
                rel = src_file.relative_to(src_plugin_dir)
                if _is_protected_relpath(rel.parts):
                    continue

                dest_file = plugin_dir / rel
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                tmp_dest = dest_file.with_suffix(dest_file.suffix + ".upd_tmp")
                try:
                    shutil.copy2(src_file, tmp_dest)
                    os.replace(tmp_dest, dest_file)
                    updated_files.append(str(rel).replace("\\", "/"))
                except PermissionError as exc:
                    if tmp_dest.exists():
                        try:
                            tmp_dest.unlink()
                        except OSError:
                            pass
                    raise RuntimeError(
                        f"File locked: {rel}. Please close other 3ds Max instances or update manually."
                    ) from exc

    if not updated_files:
        raise RuntimeError("Update archive contained no valid Atrium plugin files.")
    return updated_files
