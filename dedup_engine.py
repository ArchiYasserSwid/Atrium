"""
dedup_engine.py
Portable 3-layer Cross-Channel & Local Auto-Deduplication Engine for 3ds Max Block Library.
Runs inside _tg_venv (Telethon + Pillow) with zero hardcoded host paths.

Layers:
  1. Deterministic ID / Filename Fingerprint:
       - telegram_file_unique_ids (Telethon document.file_unique_id / document.id)
       - model_uid (e.g., 3dsky/3ddd 6982365.66d779725188e regex)
       - specific normalized name + file size within 1% tolerance
  2. Watermark-Resistant Visual Fingerprint (Pillow 64-bit dHash):
       - img_hash_full (full preview image)
       - img_hash_center (center crop removing 12% margin on each side)
       - Matches only within identical asset_type and center Hamming <= 4 or full <= 5
  3. Local Library Deduplication:
       - Indexes library_index.json and assets_index.json with persistent local_dedup_cache.json
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    from PIL import Image, ImageOps  # type: ignore
except ImportError:  # pragma: no cover - handled gracefully when Pillow is missing
    Image = None  # type: ignore
    ImageOps = None  # type: ignore

PLUGIN_DIR = Path(__file__).resolve().parent
LOCAL_DEDUP_CACHE_PATH = PLUGIN_DIR / "local_dedup_cache.json"
DEFAULT_ASSETS_INDEX_PATH = PLUGIN_DIR / "assets_index.json"

MODEL_UID_RE = re.compile(r"(?<![A-Za-z0-9])(\d{4,9}\.[0-9a-fA-F]{10,16})(?![A-Za-z0-9])")

_GENERIC_NORM_NAMES: Set[str] = {
    "block",
    "model",
    "3d model",
    "3dmodel",
    "archive",
    "untitled",
    "sofa",
    "chair",
    "table",
    "lamp",
    "bed",
    "plant",
    "vase",
    "mirror",
    "rug",
    "curtain",
    "chandelier",
    "material",
    "materials",
    "texture",
    "textures",
    "hdri",
    "light",
    "ies",
    "decor",
    "scene",
}

_STRIP_EXT_RE = re.compile(
    r"(?:\.part\d+\.rar|\.(?:rar|zip|7z|max|mat|sbsar|ies|hdr|exr))$",
    re.IGNORECASE,
)
_COPY_SUFFIX_RE = re.compile(
    r"(?:_dup\d+|\s*\(\d+\)|\s*\[\d+\]|[\s_\-]+copy\d*)$",
    re.IGNORECASE,
)


def extract_model_uid(*texts: str) -> str:
    """Extract canonical lowercase 3dsky/3ddd model UID if present in any text."""
    for raw in texts:
        if not raw:
            continue
        m = MODEL_UID_RE.search(str(raw))
        if m:
            return m.group(1).lower()
    return ""


def extract_telegram_file_unique_ids(items: Sequence[Any]) -> List[str]:
    """
    Extract unique Telegram document identifiers from Telethon Messages,
    archive part tuples (part_num, msg, suffix, filename), or dicts.
    """
    seen: Set[str] = set()
    out: List[str] = []
    for item in items or ():
        doc = None
        if isinstance(item, dict):
            uid = str(item.get("file_unique_id") or item.get("id") or "").strip()
            if uid and uid not in seen:
                seen.add(uid)
                out.append(uid)
            continue
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            msg = item[1]
        else:
            msg = item
        doc = getattr(msg, "document", None) if msg is not None else None
        if doc is None:
            continue
        fuid = getattr(doc, "file_unique_id", None)
        if not fuid:
            raw_id = getattr(doc, "id", None)
            if raw_id is not None and str(raw_id).strip():
                fuid = str(raw_id).strip()
        else:
            fuid = str(fuid).strip()
        if fuid and fuid not in seen:
            seen.add(fuid)
            out.append(fuid)
    return out


def normalize_item_name(name: str) -> str:
    """Normalize block/asset name by removing extensions, copy markers, and punctuation."""
    s = str(name or "").strip()
    if not s:
        return ""
    # Strip extension & trailing copy tags iteratively
    for _ in range(3):
        prev = s
        s = _STRIP_EXT_RE.sub("", s).strip()
        s = _COPY_SUFFIX_RE.sub("", s).strip()
        if s == prev:
            break
    s = re.sub(r"[_\-\.\+/]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def is_specific_norm_name(norm_name: str) -> bool:
    """Guard against false Layer-1 matches on overly short or generic single words."""
    if not norm_name or len(norm_name) < 5:
        return False
    if norm_name.isdigit() and len(norm_name) < 6:
        return False
    if norm_name in _GENERIC_NORM_NAMES:
        return False
    return True


def sizes_within_tolerance(size_a_mb: float, size_b_mb: float, rel_tol: float = 0.01) -> bool:
    """Return True if both file sizes are positive and differ by at most 1%."""
    try:
        a = float(size_a_mb or 0.0)
        b = float(size_b_mb or 0.0)
    except (TypeError, ValueError):
        return False
    if a <= 0.0 or b <= 0.0:
        return False
    return abs(a - b) <= rel_tol * max(a, b)


def _to_opaque_grayscale(img: "Image.Image") -> "Image.Image":
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg.convert("L")
    if img.mode != "L":
        return img.convert("L")
    return img


def _dhash_64_from_gray(gray_img: "Image.Image") -> str:
    """
    2D Histogram-Equalized 64-bit perceptual dHash:
      - 32 horizontal gradient bits (9x4)
      - 32 vertical gradient bits (4x9)
    Eliminates 1D repeating-row collisions on studio white/gray backdrops.
    """
    resamp_ns = getattr(Image, "Resampling", Image)
    eq = ImageOps.equalize(gray_img) if ImageOps is not None else gray_img
    bits = 0

    sh = eq.resize((9, 4), resamp_ns.LANCZOS)
    pxh = sh.load()
    for y in range(4):
        for x in range(8):
            bits = (bits << 1) | (1 if pxh[x + 1, y] > pxh[x, y] else 0)

    sv = eq.resize((4, 9), resamp_ns.LANCZOS)
    pxv = sv.load()
    for y in range(8):
        for x in range(4):
            bits = (bits << 1) | (1 if pxv[x, y + 1] > pxv[x, y] else 0)

    return f"{bits:016x}"


def compute_dhash_pair(image_path: Path) -> Tuple[str, str]:
    """
    Compute (img_hash_full, img_hash_center) as 16-char 64-bit hex strings.
    Center crop removes 12% from all 4 borders to resist channel logos/watermarks.
    """
    if Image is None or not image_path or not Path(image_path).is_file():
        return "", ""
    try:
        with Image.open(image_path) as im:
            gray = _to_opaque_grayscale(im)
            ext = gray.getextrema()
            if not ext or (ext[1] - ext[0]) < 12:
                return "", ""
            h_full = _dhash_64_from_gray(gray)
            w, h = gray.size
            if w >= 16 and h >= 16:
                left = int(round(w * 0.12))
                top = int(round(h * 0.12))
                right = max(left + 2, int(round(w * 0.88)))
                bottom = max(top + 2, int(round(h * 0.88)))
                center = gray.crop((left, top, right, bottom))
                c_ext = center.getextrema()
                h_center = _dhash_64_from_gray(center) if (c_ext and (c_ext[1] - c_ext[0]) >= 12) else ""
            else:
                h_center = h_full
            return h_full, h_center
    except Exception:
        return "", ""


def _parse_hex64(h: str) -> Optional[int]:
    if not h or len(h) != 16:
        return None
    try:
        return int(h, 16)
    except ValueError:
        return None


def _bit_count(x: int) -> int:
    bc = getattr(x, "bit_count", None)
    if bc is not None:
        return bc()
    return bin(x).count("1")


def hamming_distance(hash_a: str, hash_b: str) -> int:
    """Compute 64-bit Hamming distance between two 16-char hex hashes (999 if invalid)."""
    ia = _parse_hex64(hash_a)
    ib = _parse_hex64(hash_b)
    if ia is None or ib is None:
        return 999
    return _bit_count(ia ^ ib)


def is_visual_duplicate(
    asset_type_a: str,
    full_a: str,
    center_a: str,
    asset_type_b: str,
    full_b: str,
    center_b: str,
    model_uid_a: str = "",
    model_uid_b: str = "",
) -> bool:
    """
    Conservative 2D visual duplicate check:
      - Same asset_type required
      - Veto if both items have non-empty, different model_uid values
      - Coupled threshold: (center <= 4 and full <= 16) OR (full <= 5 and center <= 8)
    """
    if (asset_type_a or "block") != (asset_type_b or "block"):
        return False
    if model_uid_a and model_uid_b and model_uid_a.lower() != model_uid_b.lower():
        return False
    dc = hamming_distance(center_a, center_b)
    df = hamming_distance(full_a, full_b)
    if dc <= 4 and (df == 999 or df <= 16):
        return True
    if df <= 5 and (dc == 999 or dc <= 8):
        return True
    return False


class LocalDedupCache:
    """Persistent cache (v2: 2D equalized dHash) for local library preview images."""

    CACHE_VERSION = 2

    def __init__(self, cache_path: Path = LOCAL_DEDUP_CACHE_PATH) -> None:
        self.cache_path = cache_path
        self.entries: Dict[str, dict] = {}
        self.dirty = False
        self._load()

    def _load(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version") == self.CACHE_VERSION:
                self.entries = dict(raw.get("entries") or {})
            else:
                self.entries = {}
        except Exception:
            self.entries = {}

    def get_or_compute(self, rel_path: str, abs_path: Path) -> Tuple[str, str]:
        if not rel_path or not abs_path.is_file():
            return "", ""
        norm_rel = rel_path.replace("\\", "/")
        try:
            st = abs_path.stat()
        except OSError:
            return "", ""
        mtime = float(st.st_mtime)
        fsize = int(st.st_size)

        cached = self.entries.get(norm_rel)
        if (
            isinstance(cached, dict)
            and abs(float(cached.get("mtime", -1.0)) - mtime) < 1e-3
            and int(cached.get("size", -1)) == fsize
        ):
            return str(cached.get("img_hash_full") or ""), str(cached.get("img_hash_center") or "")

        h_full, h_center = compute_dhash_pair(abs_path)
        self.entries[norm_rel] = {
            "mtime": mtime,
            "size": fsize,
            "img_hash_full": h_full,
            "img_hash_center": h_center,
        }
        self.dirty = True
        return h_full, h_center

    def save(self) -> None:
        if not self.dirty:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": self.CACHE_VERSION, "entries": self.entries}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.cache_path)
        self.dirty = False


def resolve_preview_abs(library_root: Path, plugin_dir: Path, rel_path: str) -> Path:
    p = Path(rel_path)
    if p.is_absolute():
        return p
    cand_root = library_root / rel_path
    if cand_root.is_file():
        return cand_root
    cand_plug = plugin_dir / rel_path
    if cand_plug.is_file():
        return cand_plug
    return cand_root


def build_signature(
    *,
    name: str,
    caption: str = "",
    asset_type: str = "block",
    file_size_mb: float = 0.0,
    telegram_file_unique_ids: Sequence[str] = (),
    preview_rel: str = "",
    library_root: Optional[Path] = None,
    plugin_dir: Path = PLUGIN_DIR,
    img_hash_full: str = "",
    img_hash_center: str = "",
    extra_texts: Sequence[str] = (),
    cache: Optional[LocalDedupCache] = None,
) -> dict:
    """Construct a multi-layer signature dict for matching."""
    uid = extract_model_uid(name, caption, *extra_texts)
    norm = normalize_item_name(name)
    h_full = str(img_hash_full or "")
    h_center = str(img_hash_center or "")
    if (not h_full or not h_center) and preview_rel and library_root is not None:
        abs_p = resolve_preview_abs(library_root, plugin_dir, preview_rel)
        if abs_p.is_file():
            if cache is not None:
                h_full, h_center = cache.get_or_compute(preview_rel, abs_p)
            else:
                h_full, h_center = compute_dhash_pair(abs_p)
    return {
        "asset_type": asset_type or "block",
        "telegram_file_unique_ids": [str(x).strip() for x in (telegram_file_unique_ids or ()) if str(x).strip()],
        "model_uid": uid,
        "norm_name": norm,
        "file_size_mb": float(file_size_mb or 0.0),
        "img_hash_full": h_full,
        "img_hash_center": h_center,
    }


def merge_into_canonical_cloud_record(canonical: dict, duplicate_info: dict) -> bool:
    """
    Silently merge duplicate_info as an alt_source of canonical and enrich tags/caption/category.
    Returns True if alt_sources or metadata changed.
    """
    changed = False
    alt_sources = canonical.setdefault("alt_sources", [])

    prim_ch = str(canonical.get("channel_id") or "")
    prim_mids = [int(x) for x in (canonical.get("archive_message_ids") or [])]

    dup_ch = str(duplicate_info.get("channel_id") or "")
    dup_mids = [int(x) for x in (duplicate_info.get("archive_message_ids") or [])]

    existing_keys: Set[Tuple[str, Tuple[int, ...]]] = set()
    if prim_ch and prim_mids:
        existing_keys.add((prim_ch, tuple(prim_mids)))
    for a in alt_sources:
        existing_keys.add((str(a.get("channel_id") or ""), tuple(int(x) for x in (a.get("archive_message_ids") or []))))

    dup_key = (dup_ch, tuple(dup_mids))
    if dup_ch and dup_mids and dup_key not in existing_keys:
        alt_entry = {
            "cloud_id": duplicate_info.get("cloud_id") or f"tg_{dup_ch}_{dup_mids[0]}",
            "channel_id": dup_ch,
            "channel_title": duplicate_info.get("channel_title") or "",
            "archive_message_ids": dup_mids,
            "archive_suffixes": list(duplicate_info.get("archive_suffixes") or []),
            "file_size_mb": round(float(duplicate_info.get("file_size_mb") or 0.0), 3),
        }
        alt_sources.append(alt_entry)
        changed = True

    # Merge unique Telegram document IDs
    cur_fuids = list(canonical.get("telegram_file_unique_ids") or [])
    cur_fuid_set = set(cur_fuids)
    for fuid in duplicate_info.get("telegram_file_unique_ids") or []:
        if fuid and fuid not in cur_fuid_set:
            cur_fuid_set.add(fuid)
            cur_fuids.append(fuid)
            changed = True
    if cur_fuids:
        canonical["telegram_file_unique_ids"] = cur_fuids

    # Fill missing model_uid and perceptual hashes
    for field in ("model_uid", "img_hash_full", "img_hash_center"):
        if not canonical.get(field) and duplicate_info.get(field):
            canonical[field] = duplicate_info[field]
            changed = True

    # Metadata Enrichment: Tags
    cur_tags = list(canonical.get("tags") or [])
    tag_seen = {str(t).strip().lower() for t in cur_tags if str(t).strip()}
    for t in duplicate_info.get("tags") or []:
        ts = str(t).strip()
        if ts and ts.lower() not in tag_seen:
            tag_seen.add(ts.lower())
            cur_tags.append(ts)
            changed = True
    if cur_tags:
        canonical["tags"] = cur_tags

    # Metadata Enrichment: Caption
    cur_cap = str(canonical.get("caption") or "").strip()
    dup_cap = str(duplicate_info.get("caption") or "").strip()
    if dup_cap and (not cur_cap or len(dup_cap) >= len(cur_cap) + 12):
        canonical["caption"] = dup_cap
        changed = True

    # Metadata Enrichment: Render Engine
    if str(canonical.get("render_engine") or "").strip() in ("", "Unknown"):
        dup_eng = str(duplicate_info.get("render_engine") or "").strip()
        if dup_eng and dup_eng != "Unknown":
            canonical["render_engine"] = dup_eng
            changed = True

    # Metadata Enrichment: Category (upgrade default/unspecified category)
    atype = canonical.get("asset_type") or "block"
    cur_cat = str(canonical.get("category") or "").strip()
    dup_cat = str(duplicate_info.get("category") or "").strip()
    is_cur_default = cur_cat in ("", "_99_Needs_Visual_Check") or (atype == "material" and cur_cat == "10_Other_Materials")
    is_dup_specific = bool(dup_cat) and dup_cat not in ("_99_Needs_Visual_Check",) and not (atype == "material" and dup_cat == "10_Other_Materials")
    if is_cur_default and is_dup_specific:
        canonical["category"] = dup_cat
        if atype == "material":
            canonical["subcategory"] = dup_cat
        changed = True

    return changed


def _split_trailing_number(norm_name: str) -> Tuple[str, str]:
    m = re.match(r"^(.*?)\s+(\d{1,4})$", norm_name or "")
    if m and len(m.group(1)) >= 4:
        return m.group(1), m.group(2)
    return norm_name or "", ""


def _conflicting_edition_number(norm_a: str, norm_b: str) -> bool:
    """Prevent merging numbered series volumes (e.g., 'hdri skies 18' vs 'hdri skies 23')."""
    if not norm_a or not norm_b:
        return False
    base_a, num_a = _split_trailing_number(norm_a)
    base_b, num_b = _split_trailing_number(norm_b)
    return bool(num_a and num_b and base_a == base_b and num_a != num_b)


class _BucketStore:
    """Fast lookup tables for one scope (local items or canonical cloud items)."""

    def __init__(self) -> None:
        self.by_tg_uid: Dict[str, dict] = {}
        self.by_model_uid: Dict[Tuple[str, str], dict] = {}
        self.by_norm_name: Dict[Tuple[str, str], List[Tuple[float, dict]]] = defaultdict(list)
        # asset_type -> [(int_full_or_None, int_center_or_None, model_uid, norm_name, record)]
        self.visual_items: Dict[str, List[Tuple[Optional[int], Optional[int], str, str, dict]]] = defaultdict(list)

    def add(self, record: dict, sig: dict) -> None:
        atype = sig.get("asset_type") or "block"
        for fuid in sig.get("telegram_file_unique_ids") or ():
            if fuid not in self.by_tg_uid:
                self.by_tg_uid[fuid] = record
        muid = sig.get("model_uid") or ""
        if muid and (atype, muid) not in self.by_model_uid:
            self.by_model_uid[(atype, muid)] = record
        nname = sig.get("norm_name") or ""
        if is_specific_norm_name(nname):
            self.by_norm_name[(atype, nname)].append((float(sig.get("file_size_mb") or 0.0), record))

        if_val = _parse_hex64(sig.get("img_hash_full") or "")
        ic_val = _parse_hex64(sig.get("img_hash_center") or "")
        if if_val is not None or ic_val is not None:
            self.visual_items[atype].append((if_val, ic_val, muid, nname, record))

    def find_match(self, sig: dict, check_visual: bool = True) -> Optional[Tuple[dict, str]]:
        atype = sig.get("asset_type") or "block"

        # Layer 1A: Telegram file_unique_id / document.id
        for fuid in sig.get("telegram_file_unique_ids") or ():
            hit = self.by_tg_uid.get(fuid)
            if hit is not None:
                return hit, "telegram_file_unique_id"

        # Layer 1B: model_uid (3dsky/3ddd)
        muid = sig.get("model_uid") or ""
        if muid:
            hit = self.by_model_uid.get((atype, muid))
            if hit is not None:
                return hit, "model_uid"

        # Layer 1C: specific normalized name + size within 1%
        nname = sig.get("norm_name") or ""
        fsize = float(sig.get("file_size_mb") or 0.0)
        if is_specific_norm_name(nname) and fsize > 0:
            for cand_size, cand_rec in self.by_norm_name.get((atype, nname), ()):
                if sizes_within_tolerance(fsize, cand_size, rel_tol=0.01):
                    return cand_rec, "norm_name_size"

        # Layer 2: Watermark-resistant coupled 2D perceptual dHash (with conflicting model_uid/edition veto)
        if check_visual:
            q_full = _parse_hex64(sig.get("img_hash_full") or "")
            q_center = _parse_hex64(sig.get("img_hash_center") or "")
            if q_full is not None or q_center is not None:
                for cand_full, cand_center, cand_muid, cand_nname, cand_rec in self.visual_items.get(atype, ()):
                    if muid and cand_muid and muid != cand_muid:
                        continue
                    if _conflicting_edition_number(nname, cand_nname):
                        continue
                    dc = _bit_count(q_center ^ cand_center) if (q_center is not None and cand_center is not None) else 999
                    df = _bit_count(q_full ^ cand_full) if (q_full is not None and cand_full is not None) else 999
                    if dc <= 4 and (df == 999 or df <= 16):
                        return cand_rec, "img_hash_center"
                    if df <= 5 and (dc == 999 or dc <= 8):
                        return cand_rec, "img_hash_full"
        return None


class DedupIndex:
    """Combined 3-layer deduplication index spanning local library + cloud channels."""

    def __init__(
        self,
        library_root: Path,
        plugin_dir: Path = PLUGIN_DIR,
        cloud_blocks: Optional[Sequence[dict]] = None,
        assets_index_path: Optional[Path] = None,
        local_cache_path: Optional[Path] = None,
    ) -> None:
        self.library_root = Path(library_root)
        self.plugin_dir = Path(plugin_dir)
        self.assets_index_path = assets_index_path or (self.plugin_dir / "assets_index.json")
        self.local_cache = LocalDedupCache(local_cache_path or (self.plugin_dir / "local_dedup_cache.json"))
        self.local_store = _BucketStore()
        self.cloud_store = _BucketStore()

        self._load_local_items()
        if cloud_blocks:
            for cb in cloud_blocks:
                if cb.get("downloaded_local_id") or cb.get("hidden"):
                    continue
                self.register_cloud_record(cb)

    def _load_local_items(self) -> None:
        lib_idx_path = self.library_root / "library_index.json"
        if lib_idx_path.is_file():
            try:
                data = json.loads(lib_idx_path.read_text(encoding="utf-8"))
                for b in data.get("blocks", []):
                    previews = b.get("preview_images") or []
                    first_prev = previews[0] if previews else ""
                    sig = build_signature(
                        name=b.get("name", ""),
                        caption=" ".join(str(t) for t in (b.get("tags") or [])),
                        asset_type="block",
                        file_size_mb=float(b.get("file_size_mb") or 0.0),
                        telegram_file_unique_ids=b.get("telegram_file_unique_ids") or (),
                        preview_rel=first_prev,
                        library_root=self.library_root,
                        plugin_dir=self.plugin_dir,
                        extra_texts=(b.get("archive_path", ""), b.get("folder_path", "")),
                        cache=self.local_cache,
                    )
                    self.local_store.add(b, sig)
            except Exception:
                pass

        if self.assets_index_path.is_file():
            try:
                adata = json.loads(self.assets_index_path.read_text(encoding="utf-8"))
                for a in adata.get("assets", []):
                    atype = a.get("asset_type") or ""
                    if not atype:
                        continue
                    previews = a.get("preview_images") or []
                    first_prev = previews[0] if previews else ""
                    sig = build_signature(
                        name=a.get("name", ""),
                        caption=" ".join(str(t) for t in (a.get("tags") or [])),
                        asset_type=atype,
                        file_size_mb=float(a.get("file_size_mb") or 0.0),
                        telegram_file_unique_ids=a.get("telegram_file_unique_ids") or (),
                        preview_rel=first_prev,
                        library_root=self.library_root,
                        plugin_dir=self.plugin_dir,
                        extra_texts=(a.get("file_path", ""), a.get("folder_path", "")),
                        cache=self.local_cache,
                    )
                    self.local_store.add(a, sig)
            except Exception:
                pass

    def register_local_record(self, record: dict, sig: Optional[dict] = None) -> dict:
        if sig is None:
            previews = record.get("preview_images") or []
            sig = build_signature(
                name=record.get("name", ""),
                caption=" ".join(str(t) for t in (record.get("tags") or [])),
                asset_type=record.get("asset_type") or "block",
                file_size_mb=float(record.get("file_size_mb") or 0.0),
                telegram_file_unique_ids=record.get("telegram_file_unique_ids") or (),
                preview_rel=previews[0] if previews else "",
                library_root=self.library_root,
                plugin_dir=self.plugin_dir,
                cache=self.local_cache,
            )
        self.local_store.add(record, sig)
        return sig

    def register_cloud_record(self, record: dict, sig: Optional[dict] = None) -> dict:
        if sig is None:
            previews = record.get("preview_images") or []
            sig = build_signature(
                name=record.get("name", ""),
                caption=record.get("caption", ""),
                asset_type=record.get("asset_type") or "block",
                file_size_mb=float(record.get("file_size_mb") or 0.0),
                telegram_file_unique_ids=record.get("telegram_file_unique_ids") or (),
                preview_rel=previews[0] if previews else "",
                library_root=self.library_root,
                plugin_dir=self.plugin_dir,
                img_hash_full=record.get("img_hash_full", ""),
                img_hash_center=record.get("img_hash_center", ""),
                cache=None,
            )
        # Persist computed fingerprint fields onto the record if absent
        if sig.get("model_uid") and not record.get("model_uid"):
            record["model_uid"] = sig["model_uid"]
        if sig.get("img_hash_full") and not record.get("img_hash_full"):
            record["img_hash_full"] = sig["img_hash_full"]
        if sig.get("img_hash_center") and not record.get("img_hash_center"):
            record["img_hash_center"] = sig["img_hash_center"]
        self.cloud_store.add(record, sig)
        return sig

    def find_local_match(self, sig: dict, check_visual: bool = True) -> Optional[Tuple[dict, str]]:
        return self.local_store.find_match(sig, check_visual=check_visual)

    def find_cloud_match(self, sig: dict, check_visual: bool = True) -> Optional[Tuple[dict, str]]:
        return self.cloud_store.find_match(sig, check_visual=check_visual)

    def save_local_cache(self) -> None:
        self.local_cache.save()
