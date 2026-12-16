#!/usr/bin/env python3
"""
tg_worker.py
Isolated Telegram MTProto CLI engine running inside _tg_venv.
Communicates with 3ds Max (library_browser.py) strictly via JSON Lines on stdout.

Commands:
  --check-status              Check config & Telegram session authorization (JSONL)
  --login                     Interactive Terminal login (phone + code + optional 2FA)
  --sync-cloud                Incremental sync of newer cloud channel posts
  --fetch-older               Backfill older cloud channel posts (--limit N, --channel)
  --sync-inbox                Incremental sync of inbox_channel -> local library + library_index.json
  --download-block <cloud_id> Download cloud block & previews to local library + update indexes
  --dedup-existing            Deduplicate existing telegram_cloud_index.json across channels & local
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from telethon import TelegramClient
from telethon.errors import FloodWaitError, SessionPasswordNeededError
from telethon.tl.types import DocumentAttributeFilename

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from extractor_merger import (  # noqa: E402
    _extract_with_cli,
    _extract_with_zipfile,
    detect_archive_tools,
)
from categories_config import (  # noqa: E402
    BLOCK_CATEGORIES,
    MATERIAL_CATEGORIES,
    classify_block_category,
    classify_material_category,
)
from dedup_engine import (  # noqa: E402
    DedupIndex,
    build_signature,
    compute_dhash_pair,
    extract_model_uid,
    extract_telegram_file_unique_ids,
    merge_into_canonical_cloud_record,
    resolve_preview_abs,
)

LIBRARY_ROOT_DEFAULT = PLUGIN_DIR.parent
CONFIG_PATH = PLUGIN_DIR / "tg_config.json"
STATE_PATH = PLUGIN_DIR / "tg_state.json"
SESSION_BASE = PLUGIN_DIR / "telegram"
CLOUD_INDEX_PATH = PLUGIN_DIR / "telegram_cloud_index.json"
ASSETS_INDEX_PATH = PLUGIN_DIR / "assets_index.json"
COLLECTIONS_PATH = PLUGIN_DIR / "collections.json"
SETTINGS_FILE = PLUGIN_DIR / "settings.json"
PREVIEWS_DIR = PLUGIN_DIR / "_tg_previews"

ARCHIVE_EXTS: Set[str] = {".rar", ".zip", ".7z"}
DIRECT_ASSET_EXTS: Set[str] = {".ies", ".hdr", ".exr", ".mat", ".sbsar"}
PREVIEW_IMAGE_EXTS: Set[str] = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

ASSET_TYPE_FOLDERS: Dict[str, str] = {
    "ies": "11_IES",
    "hdri": "12_HDRI",
    "material": "13_Materials",
}

DEFAULT_SEARCH_TERMS: Dict[str, List[str]] = {
    "hdri": ["hdri", "skydome", "hdr", "exr"],
    "ies": ["#ies", "ies light", "ies pack", "photometric"],
    "material": ["#texture", "#material", "#materials", "#pbr", "seamless", "matlib"],
}

IES_PAT = re.compile(
    r"(?:#ies\b|\bies\s*(?:lights?|packs?|profiles?|sets?|collections?|files?|web)\b|\bphotometric\b|\bies\b)",
    re.IGNORECASE,
)
HDRI_PAT = re.compile(
    r"(?:#hdri?\b|\bhdri\b|\bskydomes?\b|\b360\s*sky\b|\bhdr\s*(?:packs?|skies|sky|maps?|environments?)\b|\benvironment\s*maps?\b)",
    re.IGNORECASE,
)
MAT_POSITIVE_PAT = re.compile(
    r"(?:#(?:materials?|textures?|pbr|shaders?|matlib|sbsar)\b|"
    r"\b(?:material\s*(?:packs?|sets?|librar(?:y|ies)|collections?)|fabric\s*materials?|"
    r"pbr\s*(?:textures?|materials?|packs?|sets?)|seamless(?:\s*textures?)?|"
    r"corona\s*materials?|v[\-_]?ray\s*materials?|substance(?:\s*materials?|\s*sbsar)?|sbsar|matlib)\b)",
    re.IGNORECASE,
)
FURNITURE_OBJECT_PAT = re.compile(
    r"\b(?:sofas?|armchairs?|chairs?|tables?|desks?|lamps?|chandeliers?|sconces?|pendants?|"
    r"beds?|wardrobes?|closets?|cabinets?|nightstands?|dressers?|sideboards?|vases?|figurines?|"
    r"statues?|sculptures?|baskets?|plants?|trees?|flowers?|bouquets?|buildings?|houses?|cars?|"
    r"vehicles?|scenes?|faucets?|sinks?|bathtubs?|toilets?|showers?|mirrors?|clocks?|pillows?|"
    r"cushions?|poufs?|ottomans?|stools?|benches?|shelves|shelf|bookcases?|curtains?|sunshades?|"
    r"canop(?:y|ies)|pergolas?|umbrellas?)\b",
    re.IGNORECASE,
)
STRONG_MAT_PACK_PAT = re.compile(
    r"(?:#matlib\b|\b(?:material\s*(?:packs?|sets?|librar(?:y|ies))|"
    r"pbr\s*(?:textures?|materials?|packs?)|seamless(?:\s*textures?)?|matlib|sbsar)\b)",
    re.IGNORECASE,
)

PBR_CHANNEL_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("normal", re.compile(r"(?:^|[_\-\s\.])(norm|normal|nrm|nrml)(?:$|[_\-\s\.\d])", re.I)),
    ("bump", re.compile(r"(?:^|[_\-\s\.])(bump|bmp)(?:$|[_\-\s\.\d])", re.I)),
    ("roughness", re.compile(r"(?:^|[_\-\s\.])(rough|roughness|rgh)(?:$|[_\-\s\.\d])", re.I)),
    ("glossiness", re.compile(r"(?:^|[_\-\s\.])(gloss|glossiness|gls)(?:$|[_\-\s\.\d])", re.I)),
    ("displacement", re.compile(r"(?:^|[_\-\s\.])(disp|displace|displacement|height|hgt)(?:$|[_\-\s\.\d])", re.I)),
    ("metallic", re.compile(r"(?:^|[_\-\s\.])(metal|metallic|metalness|mtl)(?:$|[_\-\s\.\d])", re.I)),
    ("ao", re.compile(r"(?:^|[_\-\s\.])(ao|ambient[_\s]?occlusion|occlusion)(?:$|[_\-\s\.\d])", re.I)),
    ("opacity", re.compile(r"(?:^|[_\-\s\.])(opac|opacity|alpha|cutout|mask)(?:$|[_\-\s\.\d])", re.I)),
    ("diffuse", re.compile(r"(?:^|[_\-\s\.])(diff|diffuse|albedo|basecolor|base[_\s]?color|col|color)(?:$|[_\-\s\.\d])", re.I)),
]
PBR_PREVIEW_HINT_PAT = re.compile(r"(?:preview|render|sphere|ball|thumb|cover|sample)", re.I)
TAG_STOPWORDS: Set[str] = {
    "3d", "model", "models", "free", "download", "by", "file", "files", "3dsmax", "max",
    "new", "folder", "part", "vol", "set", "pack", "the", "and", "for", "with", "of",
    "in", "to", "a", "an", "block", "blocks", "3d66", "com", "3dsky", "3dbrute", "3dzip",
    "vray", "corona", "fbx", "obj", "rar", "zip", "7z", "scene", "scenes",
}


def emit(payload: Dict[str, Any]) -> None:
    """Print one JSON Line safely to stdout without buffering."""
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def load_config() -> dict:
    defaults = {
        "api_id": "",
        "api_hash": "",
        "inbox_channel": "",
        "cloud_channels": [],
        "initial_fetch_limit": 200,
        "backfill_fetch_limit": 500,
        "auto_save_cloud_to_local": True,
        "auto_dedup": True,
        "library_root": str(LIBRARY_ROOT_DEFAULT),
    }
    if CONFIG_PATH.is_file():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            defaults.update(data)
        except Exception:
            pass
    return defaults


def get_library_root(cfg: dict) -> Path:
    raw = str(cfg.get("library_root") or "").strip()
    return Path(raw) if raw else LIBRARY_ROOT_DEFAULT


def load_state() -> dict:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"cloud": {}, "inbox": {}}


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_cloud_index() -> dict:
    if CLOUD_INDEX_PATH.is_file():
        try:
            return json.loads(CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"schema_version": 1, "generated_at": "", "blocks": []}


def save_cloud_index(data: dict) -> None:
    data["generated_at"] = datetime.now(timezone.utc).isoformat()
    data["total_blocks"] = len(data.get("blocks", []))
    tmp = CLOUD_INDEX_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CLOUD_INDEX_PATH)


def _collect_all_known_cloud_ids(blocks: Sequence[dict]) -> Set[str]:
    """Collect primary cloud_id plus all merged alt_source cloud_ids so duplicates aren't re-fetched."""
    known: Set[str] = set()
    for b in blocks or ():
        cid = b.get("cloud_id")
        if cid:
            known.add(str(cid))
        for alt in b.get("alt_sources") or ():
            acid = alt.get("cloud_id")
            if acid:
                known.add(str(acid))
            else:
                ch = alt.get("channel_id")
                mids = alt.get("archive_message_ids") or []
                if ch and mids:
                    known.add(f"tg_{ch}_{mids[0]}")
    return known


def _remap_collections_cloud_ids(id_remap: Dict[str, str]) -> None:
    """If merged duplicate cloud_ids exist in collections.json, remap them to canonical cloud_id."""
    if not id_remap or not COLLECTIONS_PATH.is_file():
        return
    try:
        cdata = json.loads(COLLECTIONS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return

    changed = False

    def _remap_list(lst: List[str]) -> List[str]:
        nonlocal changed
        out: List[str] = []
        seen: Set[str] = set()
        for raw_id in lst or []:
            mapped = id_remap.get(raw_id, raw_id)
            if mapped != raw_id:
                changed = True
            if mapped not in seen:
                seen.add(mapped)
                out.append(mapped)
            else:
                changed = True
        return out

    if isinstance(cdata.get("favorites"), list):
        cdata["favorites"] = _remap_list(cdata["favorites"])
    if isinstance(cdata.get("collections"), dict):
        for col_name, col_ids in list(cdata["collections"].items()):
            if isinstance(col_ids, list):
                cdata["collections"][col_name] = _remap_list(col_ids)

    if changed:
        tmp = COLLECTIONS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cdata, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, COLLECTIONS_PATH)


def _unlink_preview_files(root: Path, preview_rels: Sequence[str], keep_paths: Optional[Set[Path]] = None) -> None:
    keep_resolved = keep_paths or set()
    for rel in preview_rels or ():
        try:
            abs_p = resolve_preview_abs(root, PLUGIN_DIR, rel)
            if abs_p.is_file() and abs_p.resolve() not in keep_resolved:
                abs_p.unlink()
        except OSError:
            pass


def split_archive_filename(filename: str) -> Optional[Tuple[str, str, int]]:
    m_rar = re.match(r"^(?P<base>.+?)(?P<suffix>\.part(?P<num>\d+)\.rar)$", filename, re.IGNORECASE)
    if m_rar:
        return m_rar.group("base"), m_rar.group("suffix"), int(m_rar.group("num"))
    m_multi = re.match(r"^(?P<base>.+?)(?P<suffix>\.(?:7z|zip)\.(?P<num>\d{3}))$", filename, re.IGNORECASE)
    if m_multi:
        return m_multi.group("base"), m_multi.group("suffix"), int(m_multi.group("num"))
    ext = Path(filename).suffix
    if ext.lower() in ARCHIVE_EXTS:
        return Path(filename).stem, ext, 0
    return None


def split_supported_filename(filename: str) -> Optional[Tuple[str, str, int]]:
    parsed = split_archive_filename(filename)
    if parsed is not None:
        return parsed
    ext = Path(filename).suffix
    if ext.lower() in DIRECT_ASSET_EXTS:
        return Path(filename).stem, ext, 0
    return None


def get_message_filename(msg: Any) -> str:
    doc = getattr(msg, "document", None)
    if not doc:
        return ""
    for attr in getattr(doc, "attributes", []) or []:
        if isinstance(attr, DocumentAttributeFilename) and attr.file_name:
            return attr.file_name
    return ""


def is_archive_message(msg: Any) -> Optional[Tuple[str, str, int, str]]:
    """If msg carries a supported archive or direct asset (.ies/.hdr/.exr/.mat/.sbsar), return (base_stem, suffix, part_num, filename)."""
    fname = get_message_filename(msg)
    if not fname:
        return None
    parsed = split_supported_filename(fname)
    if not parsed:
        return None
    return parsed[0], parsed[1], parsed[2], fname


def classify_asset_type(name: str, caption: str, suffixes: Sequence[str] = ()) -> str:
    """
    Classify a Telegram post into 'ies' | 'hdri' | 'material' | 'block'.
    Checks file extensions first, then IES -> HDRI -> Material vs Furniture Block.
    """
    exts = {str(s).lower() for s in (suffixes or []) if s}
    if ".ies" in exts:
        return "ies"
    if ".hdr" in exts or ".exr" in exts:
        return "hdri"
    if ".mat" in exts or ".sbsar" in exts:
        return "material"

    text = f"{name or ''} {caption or ''}"
    if IES_PAT.search(text):
        return "ies"
    if HDRI_PAT.search(text):
        return "hdri"
    if MAT_POSITIVE_PAT.search(text):
        if FURNITURE_OBJECT_PAT.search(text) and not STRONG_MAT_PACK_PAT.search(text):
            return "block"
        return "material"
    return "block"


def classify_text(name: str, caption: str, tags: Sequence[str] = ()) -> str:
    return classify_block_category(name, caption, tags)


def extract_tags(name: str, caption: str, category: str) -> List[str]:
    seen: Set[str] = set()
    tags: List[str] = []

    # Prioritize hashtags in caption
    for ht in re.findall(r"#([\w\u0600-\u06FF]+)", caption or ""):
        t = ht.strip().lower()
        if len(t) >= 2 and t not in TAG_STOPWORDS and t not in seen:
            seen.add(t)
            tags.append(t)

    # Extract clean tokens from archive name + caption
    for raw in (name, caption, category):
        norm = re.sub(r"https?://\S+", " ", raw or "")
        norm = re.sub(r"[\s_\.\-+/#]+", " ", norm)
        for tok in re.split(r"[\s,;|()\[\]{}:]+", norm):
            t = tok.strip().lower()
            if len(t) < 2 or t in TAG_STOPWORDS or re.fullmatch(r"[0-9a-f]{10,}", t):
                continue
            if t not in seen:
                seen.add(t)
                tags.append(t)
    return tags[:25]


def detect_engine_from_text(name: str, caption: str) -> str:
    joined = f"{name} {caption}".lower()
    has_c = bool(re.search(r"(?:corona|[_\-\s]cr[_\-\s\.]|\bcr\b)", joined))
    has_v = bool(re.search(r"(?:v[\-_]?ray|[_\-\s]vr[_\-\s\.]|\bvr\b)", joined))
    if has_c and has_v:
        return "Corona / VRay"
    if has_c:
        return "Corona"
    if has_v:
        return "VRay"
    return "Unknown"


def pair_channel_messages(messages_asc: List[Any]) -> List[dict]:
    """
    Pair photo messages (or albums sharing grouped_id) with direct archive messages
    (.rar/.zip/.7z, grouping multipart parts) within a 2-message window and <=180s gap.
    Posts without direct archive files are ignored.
    """
    # Build ordered logical groups for photo albums and archive multipart sequences
    photo_units: List[dict] = []
    archive_units: List[dict] = []

    i = 0
    n = len(messages_asc)
    while i < n:
        msg = messages_asc[i]
        arch_info = is_archive_message(msg)
        if arch_info is not None:
            base_stem, part_suf, part_num, fname = arch_info
            parts = [(part_num, msg, part_suf, fname)]
            # Merge consecutive multipart parts with same base_stem
            j = i + 1
            while j < n:
                nxt = messages_asc[j]
                nxt_info = is_archive_message(nxt)
                if nxt_info is not None and nxt_info[0].lower() == base_stem.lower() and nxt_info[2] > 0:
                    parts.append((nxt_info[2], nxt, nxt_info[1], nxt_info[3]))
                    j += 1
                else:
                    break
            parts.sort(key=lambda x: x[0])
            total_bytes = sum(int(getattr(p[1].document, "size", 0) or 0) for p in parts)
            caption = next((getattr(p[1], "message", "") or "" for p in parts if getattr(p[1], "message", "")), "")
            archive_units.append(
                {
                    "pos_start": i,
                    "pos_end": j - 1,
                    "base_stem": base_stem,
                    "parts": parts,
                    "total_bytes": total_bytes,
                    "caption": caption,
                    "date": msg.date,
                    "grouped_id": getattr(msg, "grouped_id", None),
                }
            )
            i = j
            continue

        if getattr(msg, "photo", None) is not None:
            gid = getattr(msg, "grouped_id", None)
            photos = [msg]
            j = i + 1
            if gid is not None:
                while j < n and getattr(messages_asc[j], "grouped_id", None) == gid and getattr(messages_asc[j], "photo", None) is not None:
                    photos.append(messages_asc[j])
                    j += 1
            caption = next((getattr(p, "message", "") or "" for p in photos if getattr(p, "message", "")), "")
            photo_units.append(
                {
                    "pos_start": i,
                    "pos_end": j - 1,
                    "photos": photos,
                    "caption": caption,
                    "date": msg.date,
                    "grouped_id": gid,
                    "used": False,
                }
            )
            i = j
            continue

        i += 1

    # Pair each archive unit with closest unpaired photo unit within 2-message window & close timestamp
    paired_blocks: List[dict] = []
    for arc in archive_units:
        best_photo: Optional[dict] = None
        best_score = 999999.0

        for ph in photo_units:
            if ph["used"]:
                continue
            # Check grouped_id match first
            if arc["grouped_id"] and ph["grouped_id"] == arc["grouped_id"]:
                best_photo = ph
                break

            # Message gap between photo unit and archive unit (within 2 messages before/after)
            if ph["pos_end"] < arc["pos_start"]:
                gap = arc["pos_start"] - ph["pos_end"]
                dir_bias = 0.0  # slight preference for photo immediately preceding archive
            elif ph["pos_start"] > arc["pos_end"]:
                gap = ph["pos_start"] - arc["pos_end"]
                dir_bias = 0.25
            else:
                gap = 0
                dir_bias = 0.0

            if gap > 2:
                continue

            arc_id = int(arc["parts"][0][1].id)
            ph_id = int(ph["photos"][0].id)
            if abs(arc_id - ph_id) > 8:
                continue

            time_diff = abs((arc["date"] - ph["date"]).total_seconds())
            if time_diff > 180:
                continue

            score = gap + dir_bias + (time_diff / 300.0)
            if score < best_score:
                best_score = score
                best_photo = ph

        if best_photo is not None:
            best_photo["used"] = True

        combined_caption = best_photo["caption"] if (best_photo and best_photo["caption"]) else arc["caption"]
        if best_photo and best_photo["caption"] and arc["caption"] and arc["caption"] not in best_photo["caption"]:
            combined_caption = f"{best_photo['caption']}\n{arc['caption']}"

        paired_blocks.append(
            {
                "base_stem": arc["base_stem"],
                "archive_parts": arc["parts"],  # [(part_num, msg, suffix, filename)]
                "photo_msgs": best_photo["photos"] if best_photo else [],
                "total_bytes": arc["total_bytes"],
                "caption": combined_caption.strip(),
            }
        )

    return paired_blocks


async def fetch_messages_incremental(client: TelegramClient, entity: Any, newest_id: int, initial_limit: int) -> List[Any]:
    """Fetch newer messages (min_id=newest_id, or initial_limit on first run) in ascending ID order."""
    while True:
        try:
            if newest_id <= 0:
                msgs = await client.get_messages(entity, limit=max(1, initial_limit))
                msgs = list(reversed(msgs))
            else:
                msgs = []
                async for m in client.iter_messages(entity, min_id=newest_id, reverse=True):
                    msgs.append(m)
            return msgs
        except FloodWaitError as fw:
            wait_s = int(fw.seconds) + 1
            emit({"type": "progress", "percent": 0, "message": f"Telegram FloodWait: waiting {wait_s}s..."})
            await asyncio.sleep(wait_s)


async def fetch_messages_older(client: TelegramClient, entity: Any, oldest_id: int, limit: int) -> List[Any]:
    """Fetch up to `limit` older messages (id < oldest_id) in ascending ID order with FloodWait handling."""
    while True:
        try:
            kwargs: Dict[str, Any] = {"limit": max(1, limit)}
            if oldest_id > 0:
                kwargs["max_id"] = oldest_id
            msgs = await client.get_messages(entity, **kwargs)
            return list(reversed(msgs))
        except FloodWaitError as fw:
            wait_s = int(fw.seconds) + 1
            emit({"type": "progress", "percent": 0, "message": f"Telegram FloodWait: waiting {wait_s}s..."})
            await asyncio.sleep(wait_s)


def get_channel_cursor(section_state: Dict[str, Any], ch_id: str) -> Dict[str, int]:
    """Read {newest_message_id, oldest_message_id} with backward compatibility for legacy integer entries."""
    raw = section_state.get(ch_id)
    if isinstance(raw, dict):
        newest = int(raw.get("newest_message_id") or raw.get("last_message_id") or 0)
        oldest = int(raw.get("oldest_message_id") or 0)
        return {"newest_message_id": newest, "oldest_message_id": oldest}
    if isinstance(raw, int):
        return {"newest_message_id": raw, "oldest_message_id": 0}
    return {"newest_message_id": 0, "oldest_message_id": 0}


def infer_oldest_from_cloud_index(existing_blocks: List[dict], ch_id: str) -> int:
    """Infer oldest indexed message ID for ch_id if oldest_message_id was not yet stored in tg_state.json."""
    ids: List[int] = []
    for b in existing_blocks:
        if str(b.get("channel_id", "")) != ch_id:
            continue
        for mid in (b.get("archive_message_ids") or []) + (b.get("photo_message_ids") or []):
            try:
                ids.append(int(mid))
            except (TypeError, ValueError):
                pass
    return min(ids) if ids else 0


async def download_with_floodwait(client: TelegramClient, msg: Any, dest_path: Path, progress_cb=None) -> Path:
    while True:
        try:
            out = await client.download_media(msg, file=str(dest_path), progress_callback=progress_cb)
            return Path(out) if out else dest_path
        except FloodWaitError as fw:
            wait_s = int(fw.seconds) + 1
            emit({"type": "progress", "percent": 0, "message": f"Telegram FloodWait: waiting {wait_s}s..."})
            await asyncio.sleep(wait_s)


def build_client(cfg: dict) -> TelegramClient:
    api_id_raw = str(cfg.get("api_id") or "").strip()
    api_hash = str(cfg.get("api_hash") or "").strip()
    if not api_id_raw or not api_hash:
        raise ValueError("Missing api_id or api_hash in tg_config.json.")
    return TelegramClient(str(SESSION_BASE), int(api_id_raw), api_hash)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", name).strip()
    return cleaned or "telegram_block"


def resolve_unique_archive_dest(dest_dir: Path, base_stem: str, archive_suffixes: Sequence[str], preview_exts: Sequence[str]) -> Tuple[str, List[str], List[str]]:
    """Assign collision-free stem in dest_dir (never overwrites existing files)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    used = {p.name.lower() for p in dest_dir.iterdir()}
    clean_stem = sanitize_filename(base_stem)

    dup_idx = 0
    while True:
        cand_stem = clean_stem if dup_idx == 0 else f"{clean_stem}_dup{dup_idx}"
        arch_names = [f"{cand_stem}{suf}" for suf in archive_suffixes]
        prev_names = [
            f"{cand_stem}{'' if idx == 0 else f'_{idx}'}{ext}"
            for idx, ext in enumerate(preview_exts)
        ]
        all_lower = [n.lower() for n in arch_names + prev_names]
        if len(all_lower) == len(set(all_lower)) and not any(n in used for n in all_lower):
            return cand_stem, arch_names, prev_names
        dup_idx += 1


def append_to_library_index(root: Path, new_entry: dict) -> None:
    index_path = root / "library_index.json"
    if index_path.is_file():
        data = json.loads(index_path.read_text(encoding="utf-8"))
    else:
        data = {"schema_version": 1, "root_path": str(root), "blocks": []}

    blocks = list(data.get("blocks", []))
    blocks.append(new_entry)
    data["blocks"] = blocks
    data["total_blocks"] = len(blocks)
    data["generated_at"] = datetime.now(timezone.utc).isoformat()
    index_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def build_local_id(rel_path: str, existing_ids: Set[str]) -> str:
    digest = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:12]
    cand = f"blk_{digest}"
    c = 1
    while cand in existing_ids:
        cand = f"blk_{digest}_{c}"
        c += 1
    return cand


def _make_asset_id(asset_type: str, rel_path: str) -> str:
    h = hashlib.sha1(f"{asset_type}:{rel_path.lower()}".encode("utf-8")).hexdigest()[:12]
    return f"{asset_type}_{h}"


def _resolve_unique_pack_dir(parent_dir: Path, stem: str) -> Tuple[str, Path]:
    parent_dir.mkdir(parents=True, exist_ok=True)
    used = {p.name.lower() for p in parent_dir.iterdir()}
    clean_stem = sanitize_filename(stem)
    dup_idx = 0
    while True:
        cand = clean_stem if dup_idx == 0 else f"{clean_stem}_dup{dup_idx}"
        if cand.lower() not in used:
            pack_dir = parent_dir / cand
            pack_dir.mkdir(parents=True, exist_ok=True)
            return cand, pack_dir
        dup_idx += 1


def _load_custom_extractor() -> str:
    if SETTINGS_FILE.is_file():
        try:
            return str(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("extractor_path") or "").strip()
        except Exception:
            pass
    return ""


def _safe_rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        try:
            return str(path.relative_to(PLUGIN_DIR)).replace("\\", "/")
        except ValueError:
            return str(path).replace("\\", "/")


def _classify_pbr_folder_pure(folder_dir: Path, library_root: Path, fallback_preview: str = "") -> Tuple[Dict[str, str], Optional[str]]:
    channels: Dict[str, str] = {}
    hint_previews: List[Path] = []
    other_images: List[Path] = []

    for dp_str, _dns, fns in os.walk(folder_dir):
        dp = Path(dp_str)
        for fn in sorted(fns, key=str.lower):
            fp = dp / fn
            if fp.suffix.lower() not in PREVIEW_IMAGE_EXTS:
                continue
            if "_preview" in fp.stem.lower():
                hint_previews.append(fp)
                continue
            stem = fp.stem
            matched_chan: Optional[str] = None
            for chan_name, pat in PBR_CHANNEL_PATTERNS:
                if pat.search(stem):
                    matched_chan = chan_name
                    break
            if matched_chan:
                if matched_chan not in channels:
                    channels[matched_chan] = _safe_rel(fp, library_root)
            else:
                if PBR_PREVIEW_HINT_PAT.search(stem):
                    hint_previews.append(fp)
                else:
                    other_images.append(fp)

    if not channels and other_images:
        channels["diffuse"] = _safe_rel(other_images[0], library_root)

    chosen_preview: Optional[str] = None
    if hint_previews:
        chosen_preview = _safe_rel(hint_previews[0], library_root)
    elif fallback_preview:
        chosen_preview = fallback_preview
    elif "diffuse" in channels:
        chosen_preview = channels["diffuse"]
    elif other_images:
        chosen_preview = _safe_rel(other_images[0], library_root)
    elif channels:
        chosen_preview = next(iter(channels.values()))

    return channels, chosen_preview


def _upsert_assets_index(new_entries: Sequence[dict]) -> None:
    if ASSETS_INDEX_PATH.is_file():
        try:
            data = json.loads(ASSETS_INDEX_PATH.read_text(encoding="utf-8"))
            assets = list(data.get("assets", []))
        except Exception:
            assets = []
    else:
        assets = []

    by_id = {a.get("id", ""): idx for idx, a in enumerate(assets) if a.get("id")}
    for entry in new_entries:
        aid = entry.get("id", "")
        if not aid:
            continue
        if aid in by_id:
            assets[by_id[aid]] = entry
        else:
            by_id[aid] = len(assets)
            assets.append(entry)

    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "assets": assets,
    }
    ASSETS_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = ASSETS_INDEX_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, ASSETS_INDEX_PATH)


def _install_downloaded_asset(
    root: Path,
    asset_type: str,
    cand_stem: str,
    pack_dir: Path,
    downloaded_files: List[Path],
    preview_files: List[Path],
    tags: List[str],
    material_category: str = "",
    telegram_file_unique_ids: Sequence[str] = (),
    model_uid: str = "",
) -> dict:
    """
    Extract compressed asset pack if needed inside pack_dir, remove raw archive parts
    on success, register entry/entries into assets_index.json, and return the primary entry.
    """
    primary_file = downloaded_files[0]
    ext_l = primary_file.suffix.lower()
    is_archive = ext_l in ARCHIVE_EXTS or bool(re.match(r"^\.(?:7z|zip)\.\d{3}$", ext_l))

    if is_archive:
        custom_ext = _load_custom_extractor()
        extracted_ok = False
        if ext_l == ".zip":
            try:
                _extract_with_zipfile(primary_file, pack_dir)
                extracted_ok = True
            except Exception:
                cli = detect_archive_tools().preferred_for(".zip", custom_ext)
                if cli:
                    _extract_with_cli(cli, primary_file, pack_dir)
                    extracted_ok = True
        else:
            cli = detect_archive_tools().preferred_for(ext_l if ext_l in ARCHIVE_EXTS else ".rar", custom_ext)
            if cli:
                _extract_with_cli(cli, primary_file, pack_dir)
                extracted_ok = True
        if extracted_ok:
            # Verify something besides raw archives + preview files was extracted before deleting archive parts
            raw_set = {p.resolve() for p in downloaded_files + preview_files}
            has_new = any(p.is_file() and p.resolve() not in raw_set for p in pack_dir.rglob("*"))
            if has_new:
                for arch_p in downloaded_files:
                    try:
                        arch_p.unlink()
                    except OSError:
                        pass

    preview_rels = [_safe_rel(p, root) for p in preview_files if p.is_file()]
    subcat = pack_dir.name if pack_dir.parent != (root / ASSET_TYPE_FOLDERS[asset_type]) else "General"
    folder_rel = _safe_rel(pack_dir, root)
    entries: List[dict] = []

    if asset_type == "ies":
        ies_files = sorted([p for p in pack_dir.rglob("*.ies") if p.is_file()], key=lambda p: str(p).lower())
        for fp in ies_files:
            rel = _safe_rel(fp, root)
            aid = _make_asset_id("ies", rel)
            entries.append({
                "id": aid,
                "asset_type": "ies",
                "subtype": "ies",
                "name": fp.stem,
                "subcategory": subcat,
                "file_path": rel,
                "folder_path": _safe_rel(fp.parent, root),
                "preview_images": preview_rels,
                "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 3),
                "tags": list(dict.fromkeys([*tags, "ies", "photometric", "light"])),
            })

    elif asset_type == "hdri":
        hdr_files = sorted(
            [p for p in pack_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".hdr", ".exr"}],
            key=lambda p: str(p).lower(),
        )
        for fp in hdr_files:
            rel = _safe_rel(fp, root)
            aid = _make_asset_id("hdri", rel)
            entries.append({
                "id": aid,
                "asset_type": "hdri",
                "subtype": fp.suffix.lstrip(".").lower(),
                "name": fp.stem,
                "subcategory": subcat,
                "file_path": rel,
                "folder_path": _safe_rel(fp.parent, root),
                "preview_images": preview_rels,
                "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
                "tags": list(dict.fromkeys([*tags, "hdri", "environment", "sky"])),
            })

    elif asset_type == "material":
        mat_cat = (
            material_category
            if material_category in MATERIAL_CATEGORIES
            else classify_material_category(cand_stem, "", tags)
        )
        mat_files = sorted([p for p in pack_dir.rglob("*.mat") if p.is_file()], key=lambda p: str(p).lower())
        sbsar_files = sorted([p for p in pack_dir.rglob("*.sbsar") if p.is_file()], key=lambda p: str(p).lower())
        max_files = sorted(
            [p for p in pack_dir.rglob("*.max") if p.is_file()],
            key=lambda p: ("backup" in p.name.lower(), str(p).lower()),
        )
        if mat_files:
            for fp in mat_files:
                rel = _safe_rel(fp, root)
                entries.append({
                    "id": _make_asset_id("material", rel),
                    "asset_type": "material",
                    "subtype": "mat_lib",
                    "name": fp.stem,
                    "category": mat_cat,
                    "subcategory": mat_cat,
                    "file_path": rel,
                    "folder_path": _safe_rel(fp.parent, root),
                    "preview_images": preview_rels,
                    "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
                    "tags": list(dict.fromkeys([*tags, "material", "matlib"])),
                })
        elif sbsar_files:
            for fp in sbsar_files:
                rel = _safe_rel(fp, root)
                entries.append({
                    "id": _make_asset_id("material", rel),
                    "asset_type": "material",
                    "subtype": "sbsar",
                    "name": fp.stem,
                    "category": mat_cat,
                    "subcategory": mat_cat,
                    "file_path": rel,
                    "folder_path": _safe_rel(fp.parent, root),
                    "preview_images": preview_rels,
                    "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
                    "tags": list(dict.fromkeys([*tags, "material", "sbsar", "substance"])),
                })
        elif max_files:
            fp = max_files[0]
            rel = _safe_rel(fp, root)
            total_bytes = sum(p.stat().st_size for p in pack_dir.rglob("*") if p.is_file())
            entries.append({
                "id": _make_asset_id("material", rel),
                "asset_type": "material",
                "subtype": "mat_lib",
                "name": cand_stem,
                "category": mat_cat,
                "subcategory": mat_cat,
                "file_path": rel,
                "folder_path": folder_rel,
                "preview_images": preview_rels,
                "file_size_mb": round(total_bytes / (1024 * 1024), 2),
                "tags": list(dict.fromkeys([*tags, "material", "matlib"])),
            })
        else:
            channels, chosen_prev = _classify_pbr_folder_pure(
                pack_dir,
                root,
                fallback_preview=preview_rels[0] if preview_rels else "",
            )
            total_bytes = sum(p.stat().st_size for p in pack_dir.rglob("*") if p.is_file())
            entries.append({
                "id": _make_asset_id("material", folder_rel),
                "asset_type": "material",
                "subtype": "pbr_folder",
                "name": cand_stem,
                "category": mat_cat,
                "subcategory": mat_cat,
                "file_path": folder_rel,
                "folder_path": folder_rel,
                "channels": channels,
                "preview_images": [chosen_prev] if chosen_prev else preview_rels,
                "file_size_mb": round(total_bytes / (1024 * 1024), 2),
                "tags": list(dict.fromkeys([*tags, "pbr", *channels.keys()])),
            })

    if not entries:
        # Fallback if archive wasn't extracted (e.g. missing WinRAR/7z): still record cleanly
        rel = _safe_rel(primary_file, root)
        total_bytes = sum(p.stat().st_size for p in pack_dir.rglob("*") if p.is_file())
        fallback_cat = (
            (material_category if material_category in MATERIAL_CATEGORIES else classify_material_category(cand_stem, "", tags))
            if asset_type == "material"
            else subcat
        )
        entries.append({
            "id": _make_asset_id(asset_type, rel),
            "asset_type": asset_type,
            "subtype": "archive_pack",
            "name": cand_stem,
            "category": fallback_cat,
            "subcategory": fallback_cat if asset_type == "material" else subcat,
            "file_path": rel,
            "folder_path": folder_rel,
            "preview_images": preview_rels,
            "file_size_mb": round(total_bytes / (1024 * 1024), 2),
            "tags": tags,
        })

    extra_dedup: Dict[str, Any] = {}
    if telegram_file_unique_ids:
        extra_dedup["telegram_file_unique_ids"] = list(telegram_file_unique_ids)
    if model_uid:
        extra_dedup["model_uid"] = model_uid
    if extra_dedup:
        for e in entries:
            e.update(extra_dedup)

    _upsert_assets_index(entries)
    return entries[0]


async def cmd_check_status(cfg: dict) -> None:
    api_id = str(cfg.get("api_id") or "").strip()
    api_hash = str(cfg.get("api_hash") or "").strip()
    if not api_id or not api_hash:
        emit({"type": "status", "configured": False, "authorized": False, "message": "API credentials missing"})
        return

    session_file = Path(f"{SESSION_BASE}.session")
    if not session_file.is_file():
        emit({"type": "status", "configured": True, "authorized": False, "message": "Not logged in yet"})
        return

    client = build_client(cfg)
    try:
        await client.connect()
        authed = await client.is_user_authorized()
        user_label = ""
        if authed:
            me = await client.get_me()
            user_label = getattr(me, "username", None) or getattr(me, "first_name", "") or "Authorized"
        emit({"type": "status", "configured": True, "authorized": bool(authed), "user": user_label})
    finally:
        await client.disconnect()


async def cmd_login(cfg: dict) -> None:
    client = build_client(cfg)
    print("=== Telegram One-Time Login ===")
    await client.start()
    me = await client.get_me()
    name = getattr(me, "username", None) or getattr(me, "first_name", "User")
    print(f"[OK] Logged in successfully as: {name}")
    print(f"[OK] Session saved at: {SESSION_BASE}.session")
    await client.disconnect()


async def _process_and_index_cloud_messages(
    client: TelegramClient,
    ch_id: str,
    ch_title: str,
    msgs: List[Any],
    root: Path,
    existing_blocks: List[dict],
    known_cloud_ids: Set[str],
    progress_base: float = 0.0,
    progress_span: float = 100.0,
    required_asset_type: Optional[str] = None,
    query_words: Sequence[str] = (),
    dedup_idx: Optional[DedupIndex] = None,
    auto_dedup: bool = True,
) -> Dict[str, int]:
    """Pair messages, run 3-layer auto-dedup, download previews, classify, and append unique cloud items."""
    paired = pair_channel_messages(msgs)
    ch_prev_dir = PREVIEWS_DIR / ch_id
    ch_prev_dir.mkdir(parents=True, exist_ok=True)
    added = 0
    merged_duplicates = 0
    matched_local = 0
    total_paired = max(1, len(paired))

    for idx_b, blk in enumerate(paired):
        arch_msg_ids = [p[1].id for p in blk["archive_parts"]]
        photo_msg_ids = [p.id for p in blk["photo_msgs"]]
        cloud_id = f"tg_{ch_id}_{arch_msg_ids[0]}"
        if cloud_id in known_cloud_ids:
            continue

        suffixes = [p[2] for p in blk["archive_parts"]]
        atype = classify_asset_type(blk["base_stem"], blk["caption"], suffixes)
        if required_asset_type and atype != required_asset_type:
            continue
        if query_words:
            hay = f"{blk['base_stem']} {blk['caption']}".lower()
            if not all(w in hay for w in query_words):
                continue

        pct = progress_base + ((idx_b + 1) / total_paired) * progress_span
        emit({"type": "progress", "percent": round(min(99.0, pct), 1), "message": f"Indexing {ch_title}: {blk['base_stem']} ({idx_b + 1}/{total_paired})"})

        if atype == "block":
            cat = classify_block_category(blk["base_stem"], blk["caption"])
        elif atype == "material":
            cat = classify_material_category(blk["base_stem"], blk["caption"])
        else:
            cat = ASSET_TYPE_FOLDERS[atype]
        tags = extract_tags(blk["base_stem"], blk["caption"], cat)
        engine = detect_engine_from_text(blk["base_stem"], blk["caption"])
        file_size_mb = round(blk["total_bytes"] / (1024 * 1024), 3)
        tg_file_uids = extract_telegram_file_unique_ids(blk["archive_parts"])
        part_filenames = [p[3] for p in blk["archive_parts"]]

        cand_sig = build_signature(
            name=blk["base_stem"],
            caption=blk["caption"],
            asset_type=atype,
            file_size_mb=file_size_mb,
            telegram_file_unique_ids=tg_file_uids,
            extra_texts=part_filenames,
        )
        candidate_rec: Dict[str, Any] = {
            "cloud_id": cloud_id,
            "channel_id": ch_id,
            "channel_title": ch_title,
            "archive_message_ids": arch_msg_ids,
            "photo_message_ids": photo_msg_ids,
            "archive_suffixes": suffixes,
            "asset_type": atype,
            "name": blk["base_stem"],
            "category": cat,
            "tags": tags,
            "preview_images": [],
            "file_size_mb": file_size_mb,
            "render_engine": engine,
            "caption": blk["caption"],
            "downloaded_local_id": None,
            "hidden": False,
            "telegram_file_unique_ids": tg_file_uids,
            "model_uid": cand_sig.get("model_uid", ""),
            "img_hash_full": "",
            "img_hash_center": "",
            "alt_sources": [],
        }

        # Pre-download Layer 1 check (instant text/file_id dedup before downloading previews)
        if auto_dedup and dedup_idx is not None:
            loc_hit = dedup_idx.find_local_match(cand_sig, check_visual=False)
            if loc_hit is not None:
                local_entry, _reason = loc_hit
                known_cloud_ids.add(cloud_id)
                candidate_rec["downloaded_local_id"] = local_entry.get("id")
                candidate_rec["hidden"] = True
                existing_blocks.append(candidate_rec)
                matched_local += 1
                merged_duplicates += 1
                continue

            cloud_hit = dedup_idx.find_cloud_match(cand_sig, check_visual=False)
            if cloud_hit is not None:
                canon_rec, _reason = cloud_hit
                merge_into_canonical_cloud_record(canon_rec, candidate_rec)
                known_cloud_ids.add(cloud_id)
                merged_duplicates += 1
                continue

        preview_rels: List[str] = []
        for p_i, p_msg in enumerate(blk["photo_msgs"][:4]):
            dst_prev = ch_prev_dir / f"{cloud_id}_{p_i}.jpg"
            if not dst_prev.is_file():
                await download_with_floodwait(client, p_msg, dst_prev)
                await asyncio.sleep(0.05)
            if dst_prev.is_file():
                preview_rels.append(_safe_rel(dst_prev, root))

        if not preview_rels:
            primary_msg = blk["archive_parts"][0][1]
            if getattr(primary_msg.document, "thumbs", None):
                dst_prev = ch_prev_dir / f"{cloud_id}_0.jpg"
                await client.download_media(primary_msg, file=str(dst_prev), thumb=-1)
                if dst_prev.is_file():
                    preview_rels.append(_safe_rel(dst_prev, root))

        is_direct_previewable = any(str(s).lower() in {".ies", ".hdr", ".exr"} for s in suffixes)
        if not preview_rels and not is_direct_previewable:
            continue

        h_full = ""
        h_center = ""
        if preview_rels:
            abs_p0 = resolve_preview_abs(root, PLUGIN_DIR, preview_rels[0])
            h_full, h_center = compute_dhash_pair(abs_p0)

        cand_sig["img_hash_full"] = h_full
        cand_sig["img_hash_center"] = h_center
        candidate_rec["preview_images"] = preview_rels
        candidate_rec["img_hash_full"] = h_full
        candidate_rec["img_hash_center"] = h_center

        # Post-preview Layer 2 visual check (watermark-resistant center dHash + full dHash)
        if auto_dedup and dedup_idx is not None and (h_full or h_center):
            loc_vis = dedup_idx.find_local_match(cand_sig, check_visual=True)
            if loc_vis is not None:
                local_entry, _reason = loc_vis
                _unlink_preview_files(root, preview_rels)
                known_cloud_ids.add(cloud_id)
                candidate_rec["preview_images"] = []
                candidate_rec["downloaded_local_id"] = local_entry.get("id")
                candidate_rec["hidden"] = True
                existing_blocks.append(candidate_rec)
                matched_local += 1
                merged_duplicates += 1
                continue

            cloud_vis = dedup_idx.find_cloud_match(cand_sig, check_visual=True)
            if cloud_vis is not None:
                canon_rec, _reason = cloud_vis
                canon_keep = {resolve_preview_abs(root, PLUGIN_DIR, pr).resolve() for pr in (canon_rec.get("preview_images") or [])}
                _unlink_preview_files(root, preview_rels, keep_paths=canon_keep)
                merge_into_canonical_cloud_record(canon_rec, candidate_rec)
                known_cloud_ids.add(cloud_id)
                merged_duplicates += 1
                continue

        known_cloud_ids.add(cloud_id)
        existing_blocks.append(candidate_rec)
        if dedup_idx is not None:
            dedup_idx.register_cloud_record(candidate_rec, cand_sig)
        added += 1

    return {"added": added, "merged_duplicates": merged_duplicates, "matched_local": matched_local}


async def cmd_sync_cloud(cfg: dict) -> None:
    channels = [c.strip() for c in (cfg.get("cloud_channels") or []) if str(c).strip()]
    if not channels:
        emit({"type": "result", "command": "sync-cloud", "added": 0, "merged_duplicates": 0, "matched_local": 0, "channels_synced": 0, "message": "No cloud channels configured."})
        return

    client = build_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        emit({"type": "error", "message": "Telegram is not logged in. Open Telegram Settings -> Login to Telegram."})
        sys.exit(1)

    root = get_library_root(cfg)
    state = load_state()
    cloud_state = state.setdefault("cloud", {})
    cloud_idx = load_cloud_index()
    existing_blocks = list(cloud_idx.get("blocks", []))
    known_cloud_ids = _collect_all_known_cloud_ids(existing_blocks)
    auto_dedup = bool(cfg.get("auto_dedup", True))
    dedup_idx = DedupIndex(root, PLUGIN_DIR, cloud_blocks=existing_blocks) if auto_dedup else None
    initial_limit = int(cfg.get("initial_fetch_limit") or 200)
    added_total = 0
    merged_total = 0
    matched_local_total = 0

    try:
        span = 100.0 / max(1, len(channels))
        for ch_idx, ch_ref in enumerate(channels):
            emit({"type": "progress", "percent": round(ch_idx * span, 1), "message": f"Syncing cloud channel: {ch_ref}"})
            entity = await client.get_entity(ch_ref)
            ch_id = str(entity.id)
            ch_title = getattr(entity, "title", None) or getattr(entity, "username", None) or ch_ref
            cursor = get_channel_cursor(cloud_state, ch_id)
            newest_id = cursor["newest_message_id"]
            oldest_id = cursor["oldest_message_id"]

            msgs = await fetch_messages_incremental(client, entity, newest_id, initial_limit)
            if not msgs:
                continue

            batch_min_id = min(m.id for m in msgs)
            batch_max_id = max(m.id for m in msgs)
            stats = await _process_and_index_cloud_messages(
                client, ch_id, ch_title, msgs, root, existing_blocks, known_cloud_ids,
                progress_base=ch_idx * span, progress_span=span,
                dedup_idx=dedup_idx, auto_dedup=auto_dedup,
            )
            added_total += stats["added"]
            merged_total += stats["merged_duplicates"]
            matched_local_total += stats["matched_local"]

            new_newest = max(newest_id, batch_max_id)
            new_oldest = batch_min_id if oldest_id == 0 else min(oldest_id, batch_min_id)
            cloud_state[ch_id] = {
                "newest_message_id": new_newest,
                "oldest_message_id": new_oldest,
            }

        cloud_idx["blocks"] = existing_blocks
        save_cloud_index(cloud_idx)
        save_state(state)
        if dedup_idx is not None:
            dedup_idx.save_local_cache()
        emit(
            {
                "type": "result",
                "command": "sync-cloud",
                "added": added_total,
                "merged_duplicates": merged_total,
                "matched_local": matched_local_total,
                "channels_synced": len(channels),
                "total_cloud_blocks": len(existing_blocks),
            }
        )
    finally:
        await client.disconnect()


async def cmd_fetch_older(cfg: dict, limit_override: Optional[int], channel_filter: Optional[str]) -> None:
    channels = [channel_filter.strip()] if (channel_filter and channel_filter.strip()) else [
        c.strip() for c in (cfg.get("cloud_channels") or []) if str(c).strip()
    ]
    if not channels:
        emit({"type": "result", "command": "fetch-older", "added": 0, "merged_duplicates": 0, "matched_local": 0, "channels_synced": 0, "message": "No cloud channels configured."})
        return

    client = build_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        emit({"type": "error", "message": "Telegram is not logged in. Open Telegram Settings -> Login to Telegram."})
        sys.exit(1)

    root = get_library_root(cfg)
    state = load_state()
    cloud_state = state.setdefault("cloud", {})
    cloud_idx = load_cloud_index()
    existing_blocks = list(cloud_idx.get("blocks", []))
    known_cloud_ids = _collect_all_known_cloud_ids(existing_blocks)
    auto_dedup = bool(cfg.get("auto_dedup", True))
    dedup_idx = DedupIndex(root, PLUGIN_DIR, cloud_blocks=existing_blocks) if auto_dedup else None
    limit = int(limit_override or cfg.get("backfill_fetch_limit") or 500)
    added_total = 0
    merged_total = 0
    matched_local_total = 0
    scanned_msgs_total = 0

    try:
        span = 100.0 / max(1, len(channels))
        for ch_idx, ch_ref in enumerate(channels):
            emit({"type": "progress", "percent": round(ch_idx * span, 1), "message": f"Fetching older posts (+{limit}) from: {ch_ref}"})
            entity = await client.get_entity(ch_ref)
            ch_id = str(entity.id)
            ch_title = getattr(entity, "title", None) or getattr(entity, "username", None) or ch_ref
            cursor = get_channel_cursor(cloud_state, ch_id)
            newest_id = cursor["newest_message_id"]
            oldest_id = cursor["oldest_message_id"]

            # If upgraded from legacy state where oldest_message_id wasn't saved, infer from cloud index or newest_id
            if oldest_id == 0:
                oldest_id = infer_oldest_from_cloud_index(existing_blocks, ch_id) or newest_id

            msgs = await fetch_messages_older(client, entity, oldest_id, limit)
            if not msgs:
                emit({"type": "progress", "percent": round((ch_idx + 1) * span, 1), "message": f"Reached beginning of {ch_title}."})
                continue

            scanned_msgs_total += len(msgs)
            batch_min_id = min(m.id for m in msgs)
            batch_max_id = max(m.id for m in msgs)

            stats = await _process_and_index_cloud_messages(
                client, ch_id, ch_title, msgs, root, existing_blocks, known_cloud_ids,
                progress_base=ch_idx * span, progress_span=span,
                dedup_idx=dedup_idx, auto_dedup=auto_dedup,
            )
            added_total += stats["added"]
            merged_total += stats["merged_duplicates"]
            matched_local_total += stats["matched_local"]

            new_newest = max(newest_id, batch_max_id)
            new_oldest = batch_min_id if oldest_id == 0 else min(oldest_id, batch_min_id)
            cloud_state[ch_id] = {
                "newest_message_id": new_newest,
                "oldest_message_id": new_oldest,
            }

        cloud_idx["blocks"] = existing_blocks
        save_cloud_index(cloud_idx)
        save_state(state)
        if dedup_idx is not None:
            dedup_idx.save_local_cache()
        emit(
            {
                "type": "result",
                "command": "fetch-older",
                "added": added_total,
                "merged_duplicates": merged_total,
                "matched_local": matched_local_total,
                "messages_scanned": scanned_msgs_total,
                "channels_synced": len(channels),
                "total_cloud_blocks": len(existing_blocks),
            }
        )
    finally:
        await client.disconnect()


def cmd_reclassify_cloud() -> None:
    """Reclassify all existing entries in telegram_cloud_index.json by asset_type without re-downloading."""
    cloud_idx = load_cloud_index()
    blocks = list(cloud_idx.get("blocks", []))
    counts: Dict[str, int] = {"block": 0, "ies": 0, "hdri": 0, "material": 0}
    changed = 0

    for blk in blocks:
        old_t = blk.get("asset_type") or ""
        new_t = classify_asset_type(
            blk.get("name", ""),
            blk.get("caption", ""),
            blk.get("archive_suffixes") or [],
        )
        blk["asset_type"] = new_t
        if new_t == "block":
            blk["category"] = classify_block_category(blk.get("name", ""), blk.get("caption", ""), blk.get("tags") or [])
        elif new_t == "material":
            blk["category"] = classify_material_category(blk.get("name", ""), blk.get("caption", ""), blk.get("tags") or [])
        elif new_t in ASSET_TYPE_FOLDERS:
            blk["category"] = ASSET_TYPE_FOLDERS[new_t]
        counts[new_t] = counts.get(new_t, 0) + 1
        if old_t != new_t:
            changed += 1

    cloud_idx["blocks"] = blocks
    save_cloud_index(cloud_idx)
    emit(
        {
            "type": "result",
            "command": "reclassify-cloud",
            "total": len(blocks),
            "changed": changed,
            "counts": counts,
        }
    )


async def _fetch_search_hits_with_floodwait(client: TelegramClient, entity: Any, term: str, limit: int) -> List[int]:
    while True:
        try:
            hit_ids: List[int] = []
            async for m in client.iter_messages(entity, search=term, limit=max(1, limit)):
                if m and getattr(m, "id", None):
                    hit_ids.append(int(m.id))
            return hit_ids
        except FloodWaitError as fw:
            wait_s = int(fw.seconds) + 1
            emit({"type": "progress", "percent": 0, "message": f"Telegram FloodWait: waiting {wait_s}s..."})
            await asyncio.sleep(wait_s)


async def _fetch_ids_with_floodwait(client: TelegramClient, entity: Any, msg_ids: Sequence[int]) -> List[Any]:
    out: List[Any] = []
    for start in range(0, len(msg_ids), 100):
        chunk = list(msg_ids[start : start + 100])
        while True:
            try:
                res = await client.get_messages(entity, ids=chunk)
                if isinstance(res, list):
                    out.extend(m for m in res if m is not None)
                elif res is not None:
                    out.append(res)
                break
            except FloodWaitError as fw:
                wait_s = int(fw.seconds) + 1
                emit({"type": "progress", "percent": 0, "message": f"Telegram FloodWait: waiting {wait_s}s..."})
                await asyncio.sleep(wait_s)
        await asyncio.sleep(0.1)
    return out


async def cmd_search_assets(cfg: dict, asset_type: str, query: str, limit_override: Optional[int]) -> None:
    """Search cloud channels directly via Telegram search API for IES, HDRI, or Materials."""
    channels = [c.strip() for c in (cfg.get("cloud_channels") or []) if str(c).strip()]
    if not channels:
        emit({"type": "result", "command": "search-assets", "asset_type": asset_type, "query": query, "added": 0, "merged_duplicates": 0, "matched_local": 0, "message": "No cloud channels configured."})
        return

    client = build_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        emit({"type": "error", "message": "Telegram is not logged in. Open Telegram Settings -> Login to Telegram."})
        sys.exit(1)

    root = get_library_root(cfg)
    cloud_idx = load_cloud_index()
    existing_blocks = list(cloud_idx.get("blocks", []))
    known_cloud_ids = _collect_all_known_cloud_ids(existing_blocks)
    auto_dedup = bool(cfg.get("auto_dedup", True))
    dedup_idx = DedupIndex(root, PLUGIN_DIR, cloud_blocks=existing_blocks) if auto_dedup else None

    limit = int(limit_override or 100)
    q_clean = str(query or "").strip()
    terms = [q_clean] if q_clean else list(DEFAULT_SEARCH_TERMS.get(asset_type, [asset_type]))
    q_words = [w.strip().lower() for w in q_clean.split() if w.strip()] if q_clean else []
    added_total = 0
    merged_total = 0
    matched_local_total = 0

    try:
        span = 100.0 / max(1, len(channels))
        for ch_idx, ch_ref in enumerate(channels):
            base_pct = ch_idx * span
            emit({"type": "progress", "percent": round(base_pct, 1), "message": f"Searching {ch_ref} for {asset_type.upper()}..."})
            entity = await client.get_entity(ch_ref)
            ch_id = str(entity.id)
            ch_title = getattr(entity, "title", None) or getattr(entity, "username", None) or ch_ref

            hit_ids: Set[int] = set()
            for t_i, term in enumerate(terms):
                t_pct = base_pct + ((t_i + 0.5) / max(1, len(terms))) * (span * 0.45)
                emit({"type": "progress", "percent": round(t_pct, 1), "message": f"Searching {ch_title}: '{term}'..."})
                ids_found = await _fetch_search_hits_with_floodwait(client, entity, term, limit)
                hit_ids.update(ids_found)
                await asyncio.sleep(0.15)

            if not hit_ids:
                continue

            # Expand id-3 .. id+3 around every search hit to capture paired photo/archive pairs
            neighbor_ids: Set[int] = set()
            for hid in sorted(hit_ids):
                for offset in range(-3, 4):
                    if hid + offset > 0:
                        neighbor_ids.add(hid + offset)

            msgs = await _fetch_ids_with_floodwait(client, entity, sorted(neighbor_ids))
            msgs_asc = sorted(msgs, key=lambda m: int(m.id))
            if not msgs_asc:
                continue

            stats = await _process_and_index_cloud_messages(
                client,
                ch_id,
                ch_title,
                msgs_asc,
                root,
                existing_blocks,
                known_cloud_ids,
                progress_base=base_pct + span * 0.45,
                progress_span=span * 0.55,
                required_asset_type=asset_type,
                query_words=q_words,
                dedup_idx=dedup_idx,
                auto_dedup=auto_dedup,
            )
            added_total += stats["added"]
            merged_total += stats["merged_duplicates"]
            matched_local_total += stats["matched_local"]

        cloud_idx["blocks"] = existing_blocks
        save_cloud_index(cloud_idx)
        if dedup_idx is not None:
            dedup_idx.save_local_cache()
        total_of_type = sum(1 for b in existing_blocks if b.get("asset_type") == asset_type and not b.get("hidden") and not b.get("downloaded_local_id"))
        emit(
            {
                "type": "result",
                "command": "search-assets",
                "asset_type": asset_type,
                "query": q_clean,
                "added": added_total,
                "merged_duplicates": merged_total,
                "matched_local": matched_local_total,
                "total_of_type": total_of_type,
            }
        )
    finally:
        await client.disconnect()


async def cmd_sync_inbox(cfg: dict) -> None:
    inbox_ref = str(cfg.get("inbox_channel") or "").strip()
    if not inbox_ref:
        emit({"type": "result", "command": "sync-inbox", "added": 0, "skipped_local_duplicates": 0, "message": "No inbox channel configured."})
        return

    client = build_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        emit({"type": "error", "message": "Telegram is not logged in. Open Telegram Settings -> Login to Telegram."})
        sys.exit(1)

    root = get_library_root(cfg)
    state = load_state()
    inbox_state = state.setdefault("inbox", {})
    initial_limit = int(cfg.get("initial_fetch_limit") or 200)
    auto_dedup = bool(cfg.get("auto_dedup", True))
    dedup_idx = DedupIndex(root, PLUGIN_DIR) if auto_dedup else None

    index_path = root / "library_index.json"
    existing_ids = set()
    if index_path.is_file():
        existing_ids = {b.get("id", "") for b in json.loads(index_path.read_text(encoding="utf-8")).get("blocks", [])}

    added = 0
    skipped_local = 0
    inbox_tmp_dir = PREVIEWS_DIR / "_inbox_tmp"
    try:
        emit({"type": "progress", "percent": 5, "message": f"Checking inbox channel: {inbox_ref}"})
        entity = await client.get_entity(inbox_ref)
        ch_id = str(entity.id)
        last_id = int(inbox_state.get(ch_id, 0))

        msgs = await fetch_messages_incremental(client, entity, last_id, initial_limit)
        if not msgs:
            emit({"type": "result", "command": "sync-inbox", "added": 0, "skipped_local_duplicates": 0, "message": "No new inbox messages."})
            return

        max_id = max(m.id for m in msgs)
        paired = pair_channel_messages(msgs)

        for idx_b, blk in enumerate(paired):
            suffixes = [p[2] for p in blk["archive_parts"]]
            atype = classify_asset_type(blk["base_stem"], blk["caption"], suffixes)
            if not blk["photo_msgs"] and atype == "block":
                continue

            file_size_mb = round(blk["total_bytes"] / (1024 * 1024), 3)
            tg_file_uids = extract_telegram_file_unique_ids(blk["archive_parts"])
            part_filenames = [p[3] for p in blk["archive_parts"]]
            cand_sig = build_signature(
                name=blk["base_stem"],
                caption=blk["caption"],
                asset_type=atype,
                file_size_mb=file_size_mb,
                telegram_file_unique_ids=tg_file_uids,
                extra_texts=part_filenames,
            )

            # Layer 1 pre-check: avoid downloading anything if already in local library
            if auto_dedup and dedup_idx is not None:
                loc_hit = dedup_idx.find_local_match(cand_sig, check_visual=False)
                if loc_hit is not None:
                    skipped_local += 1
                    emit({"type": "progress", "percent": min(99.0, round(((idx_b + 1) / max(1, len(paired))) * 100.0, 1)), "message": f"Inbox skip (already in local library): {blk['base_stem']}"})
                    continue

            # Download small preview photos to temp folder first so Layer 2 visual check saves archive bandwidth
            temp_prev_paths: List[Path] = []
            try:
                if blk["photo_msgs"]:
                    inbox_tmp_dir.mkdir(parents=True, exist_ok=True)
                    batch_key = f"{ch_id}_{blk['archive_parts'][0][1].id}"
                    for p_i, p_msg in enumerate(blk["photo_msgs"][:4]):
                        tmp_p = inbox_tmp_dir / f"{batch_key}_{p_i}.jpg"
                        await download_with_floodwait(client, p_msg, tmp_p)
                        if tmp_p.is_file():
                            temp_prev_paths.append(tmp_p)

                if temp_prev_paths:
                    h_full, h_center = compute_dhash_pair(temp_prev_paths[0])
                    cand_sig["img_hash_full"] = h_full
                    cand_sig["img_hash_center"] = h_center

                if auto_dedup and dedup_idx is not None and (cand_sig.get("img_hash_full") or cand_sig.get("img_hash_center")):
                    loc_vis = dedup_idx.find_local_match(cand_sig, check_visual=True)
                    if loc_vis is not None:
                        for tp in temp_prev_paths:
                            try:
                                if tp.is_file():
                                    tp.unlink()
                            except OSError:
                                pass
                        skipped_local += 1
                        emit({"type": "progress", "percent": min(99.0, round(((idx_b + 1) / max(1, len(paired))) * 100.0, 1)), "message": f"Inbox skip (visual match in local library): {blk['base_stem']}"})
                        continue

                if atype in ASSET_TYPE_FOLDERS:
                    mat_cat = classify_material_category(blk["base_stem"], blk["caption"]) if atype == "material" else ""
                    target_root = root / ASSET_TYPE_FOLDERS[atype] / mat_cat if mat_cat else root / ASSET_TYPE_FOLDERS[atype]
                    cand_stem, pack_dir = _resolve_unique_pack_dir(target_root, blk["base_stem"])
                    total_bytes = max(1, blk["total_bytes"])
                    downloaded_so_far = 0
                    dl_paths: List[Path] = []
                    for (_pnum, msg, suf, _fn) in blk["archive_parts"]:
                        part_size = int(getattr(msg.document, "size", 0) or 0)
                        out_path = pack_dir / f"{cand_stem}{suf}"

                        def _pcb_asset(cur: int, _tot: int, base_off: int = downloaded_so_far, name: str = cand_stem) -> None:
                            pct = min(99.0, ((base_off + cur) / total_bytes) * 100.0)
                            emit({"type": "progress", "percent": round(pct, 1), "message": f"Inbox downloading {name} ({idx_b + 1}/{len(paired)})"})

                        await download_with_floodwait(client, msg, out_path, progress_cb=_pcb_asset)
                        dl_paths.append(out_path)
                        downloaded_so_far += part_size

                    prev_paths: List[Path] = []
                    for p_i, tmp_p in enumerate(temp_prev_paths):
                        dst_p = pack_dir / f"{cand_stem}{'_preview' if p_i == 0 else f'_preview_{p_i}'}{tmp_p.suffix or '.jpg'}"
                        shutil.move(str(tmp_p), str(dst_p))
                        if dst_p.is_file():
                            prev_paths.append(dst_p)

                    tags = extract_tags(cand_stem, blk["caption"], mat_cat or ASSET_TYPE_FOLDERS[atype])
                    installed_entry = _install_downloaded_asset(
                        root,
                        atype,
                        cand_stem,
                        pack_dir,
                        dl_paths,
                        prev_paths,
                        tags,
                        material_category=mat_cat,
                        telegram_file_unique_ids=tg_file_uids,
                        model_uid=cand_sig.get("model_uid", ""),
                    )
                    if dedup_idx is not None:
                        dedup_idx.register_local_record(installed_entry, cand_sig)
                    added += 1
                    continue

                cat = classify_text(blk["base_stem"], blk["caption"])
                dest_dir = root / cat
                prev_exts = [p.suffix or ".jpg" for p in temp_prev_paths]
                cand_stem, arch_names, prev_names = resolve_unique_archive_dest(dest_dir, blk["base_stem"], suffixes, prev_exts)

                total_bytes = max(1, blk["total_bytes"])
                downloaded_so_far = 0
                for (_pnum, msg, _suf, _fn), out_name in zip(blk["archive_parts"], arch_names):
                    part_size = int(getattr(msg.document, "size", 0) or 0)

                    def _pcb(cur: int, _tot: int, base_off: int = downloaded_so_far, name: str = cand_stem) -> None:
                        pct = min(99.0, ((base_off + cur) / total_bytes) * 100.0)
                        emit({"type": "progress", "percent": round(pct, 1), "message": f"Inbox downloading {name} ({idx_b + 1}/{len(paired)})"})

                    await download_with_floodwait(client, msg, dest_dir / out_name, progress_cb=_pcb)
                    downloaded_so_far += part_size

                prev_rels: List[str] = []
                for tmp_p, p_name in zip(temp_prev_paths, prev_names):
                    dst_p = dest_dir / p_name
                    shutil.move(str(tmp_p), str(dst_p))
                    if dst_p.is_file():
                        prev_rels.append(_safe_rel(dst_p, root))

                primary_rel = f"{cat}/{arch_names[0]}"
                new_id = build_local_id(primary_rel, existing_ids)
                existing_ids.add(new_id)
                local_entry: Dict[str, Any] = {
                    "id": new_id,
                    "name": cand_stem,
                    "category": cat,
                    "entry_type": "archive",
                    "tags": extract_tags(cand_stem, blk["caption"], cat),
                    "archive_path": primary_rel,
                    "preview_images": prev_rels,
                    "file_size_mb": file_size_mb,
                    "render_engine": detect_engine_from_text(cand_stem, blk["caption"]),
                }
                if tg_file_uids:
                    local_entry["telegram_file_unique_ids"] = tg_file_uids
                if cand_sig.get("model_uid"):
                    local_entry["model_uid"] = cand_sig["model_uid"]
                append_to_library_index(root, local_entry)
                if dedup_idx is not None:
                    dedup_idx.register_local_record(local_entry, cand_sig)
                added += 1
            finally:
                for tp in temp_prev_paths:
                    try:
                        if tp.is_file():
                            tp.unlink()
                    except OSError:
                        pass

        inbox_state[ch_id] = max_id
        save_state(state)
        if dedup_idx is not None:
            dedup_idx.save_local_cache()
        emit({"type": "result", "command": "sync-inbox", "added": added, "skipped_local_duplicates": skipped_local})
    finally:
        try:
            if inbox_tmp_dir.is_dir() and not any(inbox_tmp_dir.iterdir()):
                inbox_tmp_dir.rmdir()
        except OSError:
            pass
        await client.disconnect()


async def cmd_download_block(cfg: dict, cloud_id: str) -> None:
    cloud_idx = load_cloud_index()
    target_blk = next((b for b in cloud_idx.get("blocks", []) if b.get("cloud_id") == cloud_id), None)
    if not target_blk:
        emit({"type": "error", "message": f"Cloud block not found: {cloud_id}"})
        sys.exit(1)

    root = get_library_root(cfg)
    atype = target_blk.get("asset_type") or classify_asset_type(
        target_blk.get("name", ""),
        target_blk.get("caption", ""),
        target_blk.get("archive_suffixes") or [],
    )

    index_path = root / "library_index.json"
    existing_blocks = []
    if index_path.is_file():
        existing_blocks = json.loads(index_path.read_text(encoding="utf-8")).get("blocks", [])

    # If already downloaded locally and present, return immediately
    if target_blk.get("downloaded_local_id"):
        if atype in ASSET_TYPE_FOLDERS and ASSETS_INDEX_PATH.is_file():
            existing_assets = json.loads(ASSETS_INDEX_PATH.read_text(encoding="utf-8")).get("assets", [])
            found_asset = next((a for a in existing_assets if a.get("id") == target_blk["downloaded_local_id"]), None)
            if found_asset and (root / found_asset["file_path"]).exists():
                emit({"type": "result", "command": "download-block", "cloud_id": cloud_id, "asset_type": atype, "local_entry": found_asset})
                return
        else:
            found_local = next((b for b in existing_blocks if b.get("id") == target_blk["downloaded_local_id"]), None)
            if found_local and (root / found_local["archive_path"]).is_file():
                emit({"type": "result", "command": "download-block", "cloud_id": cloud_id, "asset_type": "block", "local_entry": found_local})
                return

    client = build_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        emit({"type": "error", "message": "Telegram is not logged in. Open Telegram Settings -> Login to Telegram."})
        sys.exit(1)

    async def _download_from_any_source(
        candidate_sources: List[dict],
        make_dest_names,
        label_stem: str,
    ) -> Tuple[List[Path], int, List[str]]:
        """Try primary source then fallback sequentially across alt_sources on deleted/failed downloads."""
        last_exc: Optional[Exception] = None
        for src_idx, src in enumerate(candidate_sources):
            created_paths: List[Path] = []
            try:
                ch_id = int(src["channel_id"])
                entity = await client.get_entity(ch_id)
                arch_msg_ids = list(src["archive_message_ids"])
                msgs = await client.get_messages(entity, ids=arch_msg_ids)
                msgs = [m for m in (msgs if isinstance(msgs, list) else [msgs]) if m is not None and getattr(m, "document", None) is not None]
                if len(msgs) != len(arch_msg_ids):
                    raise RuntimeError("Archive message(s) missing or deleted in channel.")

                suffixes = list(src.get("archive_suffixes") or [Path(get_message_filename(m)).suffix or ".rar" for m in msgs])
                dest_paths = make_dest_names(suffixes)
                total_bytes = max(1, sum(int(getattr(m.document, "size", 0) or 0) for m in msgs))
                downloaded_offset = 0
                last_emit = 0.0

                for m, out_p in zip(msgs, dest_paths):
                    part_size = int(getattr(m.document, "size", 0) or 0)

                    def _pcb(cur: int, _tot: int, base_off: int = downloaded_offset) -> None:
                        nonlocal last_emit
                        now = time.monotonic()
                        total_done = base_off + cur
                        if now - last_emit >= 0.2 or total_done >= total_bytes:
                            last_emit = now
                            pct = min(100.0, (total_done / total_bytes) * 100.0)
                            emit(
                                {
                                    "type": "progress",
                                    "cloud_id": cloud_id,
                                    "percent": round(pct, 1),
                                    "downloaded_mb": round(total_done / (1024 * 1024), 2),
                                    "total_mb": round(total_bytes / (1024 * 1024), 2),
                                    "message": f"Downloading {label_stem}: {pct:.1f}%",
                                }
                            )

                    await download_with_floodwait(client, m, out_p, progress_cb=_pcb)
                    created_paths.append(out_p)
                    downloaded_offset += part_size

                return created_paths, total_bytes, extract_telegram_file_unique_ids(msgs)
            except Exception as exc:
                last_exc = exc
                for cp in created_paths:
                    try:
                        if cp.is_file():
                            cp.unlink()
                    except OSError:
                        pass
                if src_idx + 1 < len(candidate_sources):
                    emit({"type": "progress", "cloud_id": cloud_id, "percent": 0.0, "message": f"Primary source unavailable, switching to mirror #{src_idx + 2}..."})
                    continue
        raise RuntimeError(f"All download sources failed for {cloud_id}: {last_exc}")

    try:
        candidate_sources = [
            {
                "channel_id": target_blk["channel_id"],
                "channel_title": target_blk.get("channel_title", ""),
                "archive_message_ids": list(target_blk["archive_message_ids"]),
                "archive_suffixes": list(target_blk.get("archive_suffixes") or []),
            }
        ] + [
            dict(a)
            for a in (target_blk.get("alt_sources") or [])
            if a.get("channel_id") and a.get("archive_message_ids")
        ]

        cached_previews = [
            p for p in (
                (root / rel if (root / rel).is_file() else PLUGIN_DIR / rel)
                for rel in (target_blk.get("preview_images") or [])
            )
            if p.is_file()
        ]
        prev_exts = [p.suffix for p in cached_previews] or [".jpg"]
        model_uid = target_blk.get("model_uid") or extract_model_uid(target_blk.get("name", ""), target_blk.get("caption", ""))

        if atype in ASSET_TYPE_FOLDERS:
            mat_cat = ""
            if atype == "material":
                raw_cat = target_blk.get("category") or ""
                mat_cat = (
                    raw_cat
                    if raw_cat in MATERIAL_CATEGORIES
                    else classify_material_category(target_blk.get("name", ""), target_blk.get("caption", ""), target_blk.get("tags") or [])
                )
                target_root = root / ASSET_TYPE_FOLDERS[atype] / mat_cat
            else:
                target_root = root / ASSET_TYPE_FOLDERS[atype]
            cand_stem, pack_dir = _resolve_unique_pack_dir(target_root, target_blk["name"])

            dl_paths, total_bytes, tg_file_uids = await _download_from_any_source(
                candidate_sources,
                lambda sufs: [pack_dir / f"{cand_stem}{s}" for s in sufs],
                cand_stem,
            )

            prev_paths: List[Path] = []
            for p_i, src_p in enumerate(cached_previews):
                dst_p = pack_dir / f"{cand_stem}{'_preview' if p_i == 0 else f'_preview_{p_i}'}{src_p.suffix}"
                shutil.copy2(str(src_p), str(dst_p))
                prev_paths.append(dst_p)

            primary_entry = _install_downloaded_asset(
                root=root,
                asset_type=atype,
                cand_stem=cand_stem,
                pack_dir=pack_dir,
                downloaded_files=dl_paths,
                preview_files=prev_paths,
                tags=list(target_blk.get("tags") or []),
                material_category=mat_cat,
                telegram_file_unique_ids=tg_file_uids or list(target_blk.get("telegram_file_unique_ids") or []),
                model_uid=model_uid,
            )
            target_blk["downloaded_local_id"] = primary_entry["id"]
            target_blk["asset_type"] = atype
            save_cloud_index(cloud_idx)
            emit(
                {
                    "type": "result",
                    "command": "download-block",
                    "cloud_id": cloud_id,
                    "asset_type": atype,
                    "local_entry": primary_entry,
                }
            )
            return

        cat = target_blk.get("category") or "_99_Needs_Visual_Check"
        dest_dir = root / cat
        resolved_arch_names: List[str] = []
        resolved_prev_names: List[str] = []
        resolved_cand_stem = target_blk["name"]

        def _make_block_dest_paths(sufs: Sequence[str]) -> List[Path]:
            nonlocal resolved_cand_stem, resolved_arch_names, resolved_prev_names
            c_stem, a_names, p_names = resolve_unique_archive_dest(dest_dir, target_blk["name"], sufs, prev_exts)
            resolved_cand_stem = c_stem
            resolved_arch_names = a_names
            resolved_prev_names = p_names
            return [dest_dir / n for n in a_names]

        _dl_paths, total_bytes, tg_file_uids = await _download_from_any_source(
            candidate_sources,
            _make_block_dest_paths,
            target_blk["name"],
        )

        # Copy preview image(s) alongside archive in local library
        local_previews: List[str] = []
        for src_p, p_name in zip(cached_previews, resolved_prev_names):
            dst_p = dest_dir / p_name
            shutil.copy2(str(src_p), str(dst_p))
            local_previews.append(_safe_rel(dst_p, root))

        primary_rel = f"{cat}/{resolved_arch_names[0]}"
        existing_ids = {b.get("id", "") for b in existing_blocks}
        local_id = build_local_id(primary_rel, existing_ids)

        local_entry: Dict[str, Any] = {
            "id": local_id,
            "name": resolved_cand_stem,
            "category": cat,
            "entry_type": "archive",
            "tags": list(target_blk.get("tags") or []),
            "archive_path": primary_rel,
            "preview_images": local_previews,
            "file_size_mb": round(total_bytes / (1024 * 1024), 3),
            "render_engine": target_blk.get("render_engine") or "Unknown",
        }
        all_uids = tg_file_uids or list(target_blk.get("telegram_file_unique_ids") or [])
        if all_uids:
            local_entry["telegram_file_unique_ids"] = all_uids
        if model_uid:
            local_entry["model_uid"] = model_uid
        append_to_library_index(root, local_entry)

        target_blk["downloaded_local_id"] = local_id
        save_cloud_index(cloud_idx)

        emit({"type": "result", "command": "download-block", "cloud_id": cloud_id, "asset_type": "block", "local_entry": local_entry})
    finally:
        await client.disconnect()


def cmd_dedup_existing(cfg: dict) -> None:
    """
    Offline 3-layer deduplication of existing telegram_cloud_index.json across all channels
    and against the local library, merging alt_sources + enriching metadata and pruning orphan previews.
    """
    root = get_library_root(cfg)
    cloud_idx = load_cloud_index()
    records = list(cloud_idx.get("blocks", []))
    before_count = len(records)
    if before_count == 0:
        emit(
            {
                "type": "result",
                "command": "dedup-existing",
                "before_count": 0,
                "after_count": 0,
                "merged_duplicates": 0,
                "linked_local": 0,
                "orphans_deleted": 0,
            }
        )
        return

    emit({"type": "progress", "percent": 5, "message": "Indexing local library fingerprints..."})
    dedup_idx = DedupIndex(root, PLUGIN_DIR, cloud_blocks=None)

    # Prefer active records with existing preview thumbnails when selecting canonical card
    inactive_stubs: List[dict] = []
    active_records: List[dict] = []
    for r in records:
        if r.get("downloaded_local_id") or r.get("hidden"):
            inactive_stubs.append(r)
        else:
            active_records.append(r)

    def _has_existing_preview(rec: dict) -> int:
        for rel in rec.get("preview_images") or ():
            if resolve_preview_abs(root, PLUGIN_DIR, rel).is_file():
                return 0
        return 1

    active_records.sort(key=_has_existing_preview)

    kept_active: List[dict] = []
    id_remap: Dict[str, str] = {}
    merged_duplicates = 0
    linked_local = 0
    total_active = max(1, len(active_records))

    for i, rec in enumerate(active_records):
        if i % 100 == 0 or i + 1 == total_active:
            pct = 10.0 + ((i + 1) / total_active) * 75.0
            emit({"type": "progress", "percent": round(pct, 1), "message": f"Deduplicating cloud posts ({i + 1}/{total_active})..."})

        previews = rec.get("preview_images") or []
        sig = build_signature(
            name=rec.get("name", ""),
            caption=rec.get("caption", ""),
            asset_type=rec.get("asset_type") or "block",
            file_size_mb=float(rec.get("file_size_mb") or 0.0),
            telegram_file_unique_ids=rec.get("telegram_file_unique_ids") or (),
            preview_rel=previews[0] if previews else "",
            library_root=root,
            plugin_dir=PLUGIN_DIR,
            img_hash_full=rec.get("img_hash_full", ""),
            img_hash_center=rec.get("img_hash_center", ""),
            cache=None,
        )
        if sig.get("model_uid"):
            rec["model_uid"] = sig["model_uid"]
        if sig.get("img_hash_full"):
            rec["img_hash_full"] = sig["img_hash_full"]
        if sig.get("img_hash_center"):
            rec["img_hash_center"] = sig["img_hash_center"]

        loc_hit = dedup_idx.find_local_match(sig, check_visual=True)
        if loc_hit is not None:
            local_entry, _reason = loc_hit
            rec["downloaded_local_id"] = local_entry.get("id")
            rec["hidden"] = True
            rec["preview_images"] = []
            inactive_stubs.append(rec)
            linked_local += 1
            continue

        cloud_hit = dedup_idx.find_cloud_match(sig, check_visual=True)
        if cloud_hit is not None:
            canon_rec, _reason = cloud_hit
            merge_into_canonical_cloud_record(canon_rec, rec)
            dup_cid = rec.get("cloud_id") or ""
            canon_cid = canon_rec.get("cloud_id") or ""
            if dup_cid and canon_cid and dup_cid != canon_cid:
                id_remap[dup_cid] = canon_cid
            merged_duplicates += 1
            continue

        kept_active.append(rec)
        dedup_idx.register_cloud_record(rec, sig)

    _remap_collections_cloud_ids(id_remap)

    # Prune orphan preview images under _tg_previews not referenced by kept active records
    emit({"type": "progress", "percent": 90, "message": "Cleaning orphan preview images..."})
    referenced_abs: Set[Path] = set()
    for rec in kept_active:
        for rel in rec.get("preview_images") or ():
            referenced_abs.add(resolve_preview_abs(root, PLUGIN_DIR, rel).resolve())

    orphans_deleted = 0
    if PREVIEWS_DIR.is_dir():
        for root_dir, _dirs, files in os.walk(PREVIEWS_DIR):
            dp = Path(root_dir)
            for fn in files:
                fp = dp / fn
                try:
                    if fp.resolve() not in referenced_abs:
                        fp.unlink()
                        orphans_deleted += 1
                except OSError:
                    pass
        for root_dir, _dirs, _files in os.walk(PREVIEWS_DIR, topdown=False):
            dp = Path(root_dir)
            if dp != PREVIEWS_DIR:
                try:
                    if not any(dp.iterdir()):
                        dp.rmdir()
                except OSError:
                    pass

    all_kept = kept_active + inactive_stubs
    cloud_idx["blocks"] = all_kept
    save_cloud_index(cloud_idx)
    dedup_idx.save_local_cache()

    emit(
        {
            "type": "result",
            "command": "dedup-existing",
            "before_count": before_count,
            "after_count": len(kept_active),
            "total_stored": len(all_kept),
            "merged_duplicates": merged_duplicates,
            "linked_local": linked_local,
            "orphans_deleted": orphans_deleted,
        }
    )


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Telegram Hybrid Worker for 3ds Max Block Library.")
    grp = parser.add_mutually_exclusive_group(required=True)
    grp.add_argument("--check-status", action="store_true", help="Check config & Telegram authorization.")
    grp.add_argument("--login", action="store_true", help="Interactive terminal login to Telegram.")
    grp.add_argument("--sync-cloud", action="store_true", help="Incrementally sync newer cloud channel posts.")
    grp.add_argument("--fetch-older", action="store_true", help="Backfill older cloud channel posts using oldest_message_id.")
    grp.add_argument("--sync-inbox", action="store_true", help="Incrementally sync personal inbox channel.")
    grp.add_argument("--download-block", metavar="CLOUD_ID", help="Download a cloud block or asset to local library.")
    grp.add_argument("--reclassify-cloud", action="store_true", help="Reclassify all existing records in telegram_cloud_index.json.")
    grp.add_argument("--dedup-existing", action="store_true", help="Deduplicate existing telegram_cloud_index.json across channels & local library.")
    grp.add_argument("--search-assets", action="store_true", help="Search Telegram cloud channels for IES, HDRI, or Materials.")
    parser.add_argument("--asset-type", choices=["hdri", "ies", "material"], default="hdri", help="Asset type for --search-assets.")
    parser.add_argument("--query", type=str, default="", help="Optional search keyword for --search-assets.")
    parser.add_argument("--limit", type=int, default=None, help="Message fetch/search limit per channel.")
    parser.add_argument("--channel", type=str, default=None, help="Optional single channel reference for --fetch-older.")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
    cfg = load_config()
    try:
        if args.check_status:
            api_id = str(cfg.get("api_id") or "").strip()
            api_hash = str(cfg.get("api_hash") or "").strip()
            if not api_id or not api_hash:
                emit({"type": "status", "configured": False, "authorized": False, "message": "API credentials missing"})
                return
            session_file = Path(f"{SESSION_BASE}.session")
            if not session_file.is_file():
                emit({"type": "status", "configured": True, "authorized": False, "message": "Not logged in yet"})
                return
            asyncio.run(cmd_check_status(cfg))
        elif args.login:
            asyncio.run(cmd_login(cfg))
        elif args.sync_cloud:
            asyncio.run(cmd_sync_cloud(cfg))
        elif args.fetch_older:
            asyncio.run(cmd_fetch_older(cfg, args.limit, args.channel))
        elif args.sync_inbox:
            asyncio.run(cmd_sync_inbox(cfg))
        elif args.download_block:
            asyncio.run(cmd_download_block(cfg, args.download_block))
        elif args.reclassify_cloud:
            cmd_reclassify_cloud()
        elif args.dedup_existing:
            cmd_dedup_existing(cfg)
        elif args.search_assets:
            asyncio.run(cmd_search_assets(cfg, args.asset_type, args.query, args.limit))
    except Exception as exc:
        emit({"type": "error", "message": str(exc)})
        sys.exit(1)


if __name__ == "__main__":
    main()
