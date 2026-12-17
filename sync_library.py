"""
sync_library.py
Incremental folder scanner for 3ds Max Block Library.
Preserves all existing entries in library_index.json (ids, edited tags, edited previews),
prunes blocks deleted from disk, discovers newly added archives / max_folders inside
01_Seating..10_Full_Scenes, filters out texture maps & normal/grayscale images using Qt QImage,
and updates library_index.json cleanly.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from thumb_cache import AspectRatioMode, QtGui, TransformationMode
from categories_config import BLOCK_CATEGORIES

MAIN_CATEGORIES: List[str] = list(BLOCK_CATEGORIES)

ARCHIVE_EXTS: Set[str] = {".rar", ".zip", ".7z"}
IMAGE_EXTS: Set[str] = {".jpg", ".jpeg", ".png", ".webp"}

CHANNEL_KEYWORDS_PAT = re.compile(
    r"(?:^|[_\-\s\.\(\[])(?:"
    r"diff|diffuse|albedo|refl|reflect|reflection|gloss|glossiness|rough|roughness|"
    r"bump|norm|normal|nrm|disp|displace|displacement|ao|opac|opacity|alpha|mask|"
    r"spec|specular|metal|metallic|height|sss|tex|texture|textures|map|maps|"
    r"seamless|uv|bw|3d66mat|dust|dirt"
    r")(?:$|[_\-\s\.\)\]\d])",
    re.IGNORECASE,
)
SHORT_CHANNEL_SUFFIX_PAT = re.compile(r"(?:[_\-](?:d|b|n|r|g|s|m)(?:[_\-]?\d+)?)$", re.IGNORECASE)
MATERIAL_NOUN_PAT = re.compile(
    r"(?:^|[_\-\s\.\(\[])(?:"
    r"wood|fabric|cloth|marble|concrete|plaster|leather|granite|carpet|velvet|tile|tiles"
    r")(?:$|[_\-\s\.\)\]\d])",
    re.IGNORECASE,
)
PREVIEW_HINT_PAT = re.compile(
    r"(?:preview|render|final|shot|view|persp|corona|vray|превью|рендер|3d66model)",
    re.IGNORECASE,
)
TEXTURE_SUBDIR_NAMES: Set[str] = {
    "maps",
    "map",
    "textures",
    "texture",
    "tex",
    "tx",
    "mat",
    "materials",
    "matlib",
    "0- map alll",
}
PREVIEW_SUBDIR_NAMES: Set[str] = {"preview", "previews", "render", "renders", "рендер"}
TAG_STOPWORDS: Set[str] = {
    "3d", "model", "models", "free", "download", "by", "file", "files", "3dsmax", "max",
    "new", "folder", "part", "vol", "set", "pack", "the", "and", "for", "with", "of",
    "in", "to", "a", "an", "block", "blocks", "3d66", "com", "3dsky", "3dbrute", "3dzip",
    "om", "drive", "scene", "scenes", "dup1", "dup2", "dup3",
}


@dataclass
class SyncReport:
    added_count: int = 0
    removed_count: int = 0
    no_preview_count: int = 0
    skipped_no_preview: List[str] = field(default_factory=list)
    added_names: List[str] = field(default_factory=list)
    removed_ids: List[str] = field(default_factory=list)
    total_blocks: int = 0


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


def match_preview_suffix(img_stem: str, arch_stem: str) -> Optional[str]:
    if img_stem.lower() == arch_stem.lower():
        return ""
    if not img_stem.lower().startswith(arch_stem.lower()):
        return None
    rem = img_stem[len(arch_stem):]
    if not rem:
        return ""
    suffix_pat = re.compile(
        r"^(?:[_\-\s]+(?:\d+|scene|preview\d*|render\d*|view\d*|persp\d*|[a-z]\d*)|(?:\s*\(\d+\))+|(?:\s*\[\d+\])+|[a-z]?-scene)$",
        re.IGNORECASE,
    )
    return rem if suffix_pat.match(rem) else None


def analyze_image_qt(img_path: Path) -> Tuple[bool, Optional[str]]:
    """
    Validate image readability and reject Normal Maps / Pure Grayscale texture maps
    using QtGui.QImageReader/QImage (zero Pillow dependency inside 3ds Max).
    """
    try:
        reader = QtGui.QImageReader(str(img_path))
        reader.setAutoTransform(True)
        orig_sz = reader.size()
        if orig_sz.isValid() and (orig_sz.width() > 64 or orig_sz.height() > 64):
            reader.setScaledSize(orig_sz.scaled(64, 64, AspectRatioMode.KeepAspectRatio))
        img = reader.read()
        if img.isNull():
            return False, "corrupt_image"

        is_gray_fmt = img.isGrayscale()
        rgb = img.convertToFormat(QtGui.QImage.Format_RGB32)
        if rgb.width() > 64 or rgb.height() > 64:
            rgb = rgb.scaled(64, 64, AspectRatioMode.KeepAspectRatio, TransformationMode.FastTransformation)

        w, h = rgb.width(), rgb.height()
        total = w * h
        if total == 0:
            return False, "empty_image"

        normal_like = 0
        gray_like = 0
        for y in range(h):
            for x in range(w):
                c = rgb.pixel(x, y)
                r = (c >> 16) & 0xFF
                g = (c >> 8) & 0xFF
                b = c & 0xFF
                if b >= 165 and (b - r) >= 25 and (b - g) >= 25 and 60 <= r <= 200 and 60 <= g <= 205:
                    normal_like += 1
                if max(r, g, b) - min(r, g, b) <= 5:
                    gray_like += 1

        if normal_like / total >= 0.55:
            return True, "normal_map_color"
        if is_gray_fmt or (gray_like / total >= 0.98):
            return True, "grayscale_map_color"
        return True, None
    except Exception:
        return False, "read_error"


def is_texture_subpath(rel_inside_bundle: Path) -> bool:
    parent_parts_l = [p.lower() for p in rel_inside_bundle.parts[:-1]]
    in_preview_dir = any(p in PREVIEW_SUBDIR_NAMES for p in parent_parts_l)
    if not in_preview_dir:
        for p in parent_parts_l:
            if p in TEXTURE_SUBDIR_NAMES or "map" in p or "texture" in p:
                return True

    stem = rel_inside_bundle.stem
    if CHANNEL_KEYWORDS_PAT.search(stem) and not (in_preview_dir and PREVIEW_HINT_PAT.search(stem)):
        return True
    if SHORT_CHANNEL_SUFFIX_PAT.search(stem):
        return True
    if MATERIAL_NOUN_PAT.search(stem) and not in_preview_dir and not PREVIEW_HINT_PAT.search(stem):
        return True
    return False


def score_bundle_candidate(rel_inside_bundle: Path, bundle_name: str, max_stems: Set[str]) -> int:
    score = 0
    stem_l = rel_inside_bundle.stem.lower()
    parts_l = [p.lower() for p in rel_inside_bundle.parts[:-1]]
    if any(p in PREVIEW_SUBDIR_NAMES for p in parts_l):
        score += 120
    if PREVIEW_HINT_PAT.search(stem_l):
        score += 100
    if stem_l == bundle_name.lower() or any(stem_l.startswith(ms) and ms for ms in max_stems):
        score += 70
    if len(rel_inside_bundle.parts) == 1:
        score += 40
    if re.match(r"^(?:0?\d{1,2}|shot|view|render|cam)", stem_l, re.IGNORECASE):
        score += 20
    if MATERIAL_NOUN_PAT.search(stem_l):
        score -= 25
    return score


def extract_tags(names: Sequence[str], category: str) -> List[str]:
    seen: Set[str] = set()
    tags: List[str] = []
    for raw in list(names) + [category]:
        norm = re.sub(r"[\s_\.\-+]+", " ", raw)
        for tok in re.split(r"[\s/\\,;|()\[\]{}]+", norm):
            t = tok.strip().lower()
            if len(t) < 2 or t in TAG_STOPWORDS or re.fullmatch(r"[0-9a-f]{10,}", t):
                continue
            if t not in seen:
                seen.add(t)
                tags.append(t)
    return tags[:25]


def detect_render_engine(target: Path, extra_names: Sequence[str] = ()) -> str:
    tokens: List[str] = [target.name, *extra_names]
    if target.is_file() and target.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(target, "r") as zf:
                tokens.extend(zf.namelist()[:400])
        except Exception:
            pass
    elif target.is_dir():
        for _dp, _, fns in os.walk(target):
            tokens.extend(fns[:150])
            if len(tokens) > 500:
                break

    joined = " ".join(tokens).lower()
    has_c = bool(re.search(r"(?:corona|\.cgeo\b|[_\-\s]cr[_\-\s\.]|\bcr\b)", joined))
    has_v = bool(re.search(r"(?:v[\-_]?ray|\.vrmesh\b|[_\-\s]vr[_\-\s\.]|\bvr\b)", joined))
    if has_c and has_v:
        return "Corona / VRay"
    if has_c:
        return "Corona"
    if has_v:
        return "VRay"
    return "Unknown"


def build_block_id(rel_path: str, used_ids: Set[str]) -> str:
    digest = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:12]
    cand = f"blk_{digest}"
    counter = 1
    while cand in used_ids:
        cand = f"blk_{digest}_{counter}"
        counter += 1
    used_ids.add(cand)
    return cand


def _norm_rel(rel_str: str) -> str:
    return rel_str.replace("\\", "/").strip("/").lower()


def _scan_dir_for_archives(
    dp: Path,
    root: Path,
    category: str,
    known_archive_rels: Set[str],
    used_ids: Set[str],
    report: SyncReport,
    new_blocks: List[dict],
) -> None:
    grouped: Dict[str, List[Tuple[int, Path]]] = defaultdict(list)
    images: List[Path] = []

    for entry in sorted(dp.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        parsed = split_archive_filename(entry.name)
        if parsed is not None:
            stem, _suf, part_num = parsed
            grouped[stem.lower()].append((part_num, entry))
        elif entry.suffix.lower() in IMAGE_EXTS:
            images.append(entry)

    if not grouped:
        return

    arch_entries: List[Tuple[str, Path, List[Path]]] = []
    for _k, parts in grouped.items():
        parts.sort(key=lambda item: (item[0], item[1].name.lower()))
        primary = parts[0][1]
        parsed = split_archive_filename(primary.name)
        assert parsed is not None
        arch_entries.append((parsed[0], primary, [p for _, p in parts]))
    arch_entries.sort(key=lambda item: len(item[0]), reverse=True)

    paired: Dict[Path, List[Path]] = defaultdict(list)
    for img in images:
        matched: Optional[Path] = None
        for stem, primary, _parts in arch_entries:
            if img.stem.lower() == stem.lower():
                matched = primary
                break
        if matched is None:
            for stem, primary, _parts in arch_entries:
                if match_preview_suffix(img.stem, stem) is not None:
                    matched = primary
                    break
        if matched is not None:
            paired[matched].append(img)

    for stem, primary, parts in sorted(arch_entries, key=lambda x: x[1].name.lower()):
        rel_arch = str(primary.relative_to(root)).replace("\\", "/")
        if _norm_rel(rel_arch) in known_archive_rels:
            continue

        valid_previews: List[str] = []
        for img in paired.get(primary, []):
            if CHANNEL_KEYWORDS_PAT.search(img.stem) and not PREVIEW_HINT_PAT.search(img.stem):
                continue
            if SHORT_CHANNEL_SUFFIX_PAT.search(img.stem):
                continue
            ok_img, col_reason = analyze_image_qt(img)
            if ok_img and col_reason is None:
                valid_previews.append(str(img.relative_to(root)).replace("\\", "/"))

        if not valid_previews:
            report.no_preview_count += 1

        total_bytes = sum(p.stat().st_size for p in parts if p.exists())
        known_archive_rels.add(_norm_rel(rel_arch))
        new_blocks.append(
            {
                "id": build_block_id(rel_arch, used_ids),
                "name": stem,
                "category": category,
                "entry_type": "archive",
                "tags": extract_tags([stem], category),
                "archive_path": rel_arch,
                "preview_images": valid_previews,
                "file_size_mb": round(total_bytes / (1024 * 1024), 3),
                "render_engine": detect_render_engine(primary, [stem]),
            }
        )
        report.added_count += 1
        report.added_names.append(stem)


def _scan_new_max_folder(
    folder: Path,
    root: Path,
    category: str,
    known_folder_rels: Set[str],
    used_ids: Set[str],
    report: SyncReport,
    new_blocks: List[dict],
) -> None:
    rel_folder = str(folder.relative_to(root)).replace("\\", "/")
    if _norm_rel(rel_folder) in known_folder_rels:
        return

    max_files = sorted(folder.rglob("*.max"), key=lambda p: str(p).lower())
    if not max_files:
        return

    max_stems = {p.stem.lower() for p in max_files if len(p.stem) >= 3}
    raw_candidates: List[Tuple[int, Path, Path, str]] = []
    total_bytes = 0

    for dp_str, _dns, fns in os.walk(folder):
        dp = Path(dp_str)
        for fn in sorted(fns):
            p = dp / fn
            try:
                total_bytes += p.stat().st_size
            except OSError:
                pass
            if p.suffix.lower() not in IMAGE_EXTS:
                continue
            rel_sub = p.relative_to(folder)
            if is_texture_subpath(rel_sub):
                continue
            sc = score_bundle_candidate(rel_sub, folder.name, max_stems)
            raw_candidates.append((sc, p, rel_sub, str(p.relative_to(root)).replace("\\", "/")))

    raw_candidates.sort(key=lambda x: (-x[0], x[3].lower()))
    valid_previews: List[str] = []
    for _sc, p, rel_sub, rel_from_root in raw_candidates[:20]:
        ok_img, col_reason = analyze_image_qt(p)
        if not ok_img or col_reason is not None:
            if col_reason == "grayscale_map_color" and (
                any(pt.lower() in PREVIEW_SUBDIR_NAMES for pt in rel_sub.parts[:-1])
                or PREVIEW_HINT_PAT.search(p.stem)
            ):
                pass
            else:
                continue
        valid_previews.append(rel_from_root)
        if len(valid_previews) >= 6:
            break

    if not valid_previews:
        report.no_preview_count += 1

    primary_max_rel = str(max_files[0].relative_to(root)).replace("\\", "/")
    known_folder_rels.add(_norm_rel(rel_folder))
    new_blocks.append(
        {
            "id": build_block_id(rel_folder, used_ids),
            "name": folder.name,
            "category": category,
            "entry_type": "max_folder",
            "tags": extract_tags([folder.name] + [m.stem for m in max_files[:3]], category),
            "archive_path": primary_max_rel,
            "folder_path": rel_folder,
            "preview_images": valid_previews,
            "file_size_mb": round(total_bytes / (1024 * 1024), 3),
            "render_engine": detect_render_engine(folder, [folder.name]),
        }
    )
    report.added_count += 1
    report.added_names.append(folder.name)


def _scan_dir_for_max_files(
    dp: Path,
    root: Path,
    category: str,
    known_max_rels: Set[str],
    used_ids: Set[str],
    report: SyncReport,
    new_blocks: List[dict],
) -> None:
    max_files: List[Path] = []
    images: List[Path] = []
    for entry in sorted(dp.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        suf = entry.suffix.lower()
        if suf == ".max":
            max_files.append(entry)
        elif suf in IMAGE_EXTS:
            images.append(entry)

    if not max_files:
        return

    for mf in max_files:
        rel_max = str(mf.relative_to(root)).replace("\\", "/")
        if _norm_rel(rel_max) in known_max_rels:
            continue

        valid_previews: List[str] = []
        for img in images:
            if img.stem.lower() == mf.stem.lower() or match_preview_suffix(img.stem, mf.stem) is not None:
                if CHANNEL_KEYWORDS_PAT.search(img.stem) and not PREVIEW_HINT_PAT.search(img.stem):
                    continue
                if SHORT_CHANNEL_SUFFIX_PAT.search(img.stem):
                    continue
                ok_img, col_reason = analyze_image_qt(img)
                if ok_img and col_reason is None:
                    valid_previews.append(str(img.relative_to(root)).replace("\\", "/"))

        if not valid_previews:
            report.no_preview_count += 1

        try:
            fsize = mf.stat().st_size
        except OSError:
            fsize = 0
        rel_parent = str(dp.relative_to(root)).replace("\\", "/")
        known_max_rels.add(_norm_rel(rel_max))
        new_blocks.append(
            {
                "id": build_block_id(rel_max, used_ids),
                "name": mf.stem,
                "category": category,
                "entry_type": "max_file",
                "tags": extract_tags([mf.stem], category),
                "archive_path": rel_max,
                "folder_path": rel_parent,
                "preview_images": valid_previews,
                "file_size_mb": round(fsize / (1024 * 1024), 3),
                "render_engine": detect_render_engine(mf, [mf.stem]),
            }
        )
        report.added_count += 1
        report.added_names.append(mf.stem)


def sync_library_index(root: Path) -> SyncReport:
    """
    Incrementally sync <library_root>/library_index.json against disk:
      1. Preserve existing entries (id, tags, preview_images) if still on disk.
      2. Remove entries whose files/folders no longer exist on disk.
      3. Recursively discover new .max / .zip / .rar / .7z blocks in all category folders.
    """
    root = Path(os.path.normpath(str(root)))
    index_path = root / "library_index.json"
    if index_path.is_file():
        with index_path.open("r", encoding="utf-8") as f:
            index_data = json.load(f)
    else:
        index_data = {"schema_version": 1, "root_path": str(root), "blocks": []}

    existing_blocks: List[dict] = list(index_data.get("blocks", []))
    kept_blocks: List[dict] = []
    known_archive_rels: Set[str] = set()
    known_max_rels: Set[str] = set()
    known_folder_rels: Set[str] = set()
    used_ids: Set[str] = set()
    report = SyncReport()

    # 1. Preserve existing valid blocks and prune manually deleted ones
    for blk in existing_blocks:
        etype = blk.get("entry_type", "archive")
        rel = blk.get("archive_path", "") if etype in ("archive", "max_file") else blk.get("folder_path", "")
        rel_norm = rel.replace("\\", "/").lstrip("/") if rel else ""
        abs_target = Path(os.path.normpath(str(root / rel_norm))) if rel_norm else None
        if abs_target is None or not abs_target.exists():
            report.removed_count += 1
            if blk.get("id"):
                report.removed_ids.append(blk["id"])
            continue

        # Keep existing block intact (preserve id, tags, preview_images)
        kept_blocks.append(blk)
        if blk.get("id"):
            used_ids.add(blk["id"])
        if etype == "archive":
            known_archive_rels.add(_norm_rel(rel_norm))
        elif etype == "max_file":
            known_max_rels.add(_norm_rel(rel_norm))
        else:
            known_folder_rels.add(_norm_rel(rel_norm))

    # 2. Incrementally scan all category folders recursively for newly added blocks
    new_blocks: List[dict] = []
    for cat in MAIN_CATEGORIES:
        cat_dir = root / cat
        if not cat_dir.is_dir():
            continue

        # Scan archives and standalone .max files directly inside cat_dir
        _scan_dir_for_archives(cat_dir, root, cat, known_archive_rels, used_ids, report, new_blocks)
        _scan_dir_for_max_files(cat_dir, root, cat, known_max_rels, used_ids, report, new_blocks)

        # Scan subdirectories in cat_dir recursively
        for sub in sorted(cat_dir.iterdir(), key=lambda p: p.name.lower()):
            if not sub.is_dir():
                continue
            rel_sub = _norm_rel(str(sub.relative_to(root)))
            if rel_sub in known_folder_rels:
                continue

            has_archives = False
            has_max = False
            for dp_str, _dns, fns in os.walk(sub):
                for fn in fns:
                    if fn.lower().endswith(".max"):
                        has_max = True
                    elif split_archive_filename(fn) is not None:
                        has_archives = True
                if has_archives and has_max:
                    break

            if has_max and not has_archives:
                _scan_new_max_folder(sub, root, cat, known_folder_rels, used_ids, report, new_blocks)
            else:
                for dp_str, _dns, _fns in os.walk(sub):
                    dp = Path(dp_str)
                    _scan_dir_for_archives(dp, root, cat, known_archive_rels, used_ids, report, new_blocks)
                    _scan_dir_for_max_files(dp, root, cat, known_max_rels, used_ids, report, new_blocks)

    final_blocks = kept_blocks + new_blocks
    report.total_blocks = len(final_blocks)

    if report.added_count > 0 or report.removed_count > 0 or not index_path.is_file():
        index_data["blocks"] = final_blocks
        index_data["total_blocks"] = len(final_blocks)
        index_data["generated_at"] = datetime.now(timezone.utc).isoformat()
        with index_path.open("w", encoding="utf-8") as f:
            json.dump(index_data, f, ensure_ascii=False, indent=2)

    return report
