"""
assets_manager.py
Incremental scanner, procedural thumbnail generator (IES photometric curves &
HDRI tone-mapped previews), and 1-click pymxs applier for:
  - 11_IES      (.ies photometric profiles)
  - 12_HDRI     (.hdr / .exr spherical environment maps)
  - 13_Materials (.mat libraries & PBR texture folders)
Stores index separately in <library_root>\_max_plugin\assets_index.json.
PySide6 & PySide2 compatible with zero external packages inside 3ds Max Python.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from thumb_cache import AlignmentFlag, AspectRatioMode, QtCore, QtGui, TransformationMode
from extractor_merger import _add_map_paths_in_max, detect_active_renderer, sanitize_group_name
from categories_config import MATERIAL_CATEGORIES, classify_material_category

PLUGIN_DIR = Path(__file__).resolve().parent
THUMB_CACHE_DIR = PLUGIN_DIR / "_thumb_cache"
ASSETS_INDEX_PATH = PLUGIN_DIR / "assets_index.json"

ASSET_FOLDERS: Dict[str, str] = {
    "ies": "11_IES",
    "hdri": "12_HDRI",
    "material": "13_Materials",
}

PREVIEW_IMAGE_EXTS: Set[str] = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
HDRI_EXTS: Set[str] = {".hdr", ".exr"}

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


def _qimg_format_rgb32():
    return getattr(QtGui.QImage, "Format_RGB32", None) or QtGui.QImage.Format.Format_RGB32


def _aa_hint():
    return getattr(QtGui.QPainter, "Antialiasing", None) or QtGui.QPainter.RenderHint.Antialiasing


def _bold_weight():
    return getattr(QtGui.QFont, "Bold", None) or QtGui.QFont.Weight.Bold


def ensure_asset_folders(library_root: Path) -> None:
    """Ensure 11_IES, 12_HDRI, 13_Materials, and the 10 material subfolders exist under library_root."""
    for folder_name in ASSET_FOLDERS.values():
        (library_root / folder_name).mkdir(parents=True, exist_ok=True)
    mat_root = library_root / ASSET_FOLDERS["material"]
    for mcat in MATERIAL_CATEGORIES:
        (mat_root / mcat).mkdir(parents=True, exist_ok=True)


def _resolve_material_category(item_path: Path, mat_root: Path, name: str) -> str:
    try:
        parts = item_path.relative_to(mat_root).parts
        if parts and parts[0] in MATERIAL_CATEGORIES:
            return parts[0]
    except ValueError:
        pass
    return classify_material_category(name)


def make_asset_id(asset_type: str, rel_path: str) -> str:
    h = hashlib.sha1(f"{asset_type}:{rel_path.lower()}".encode("utf-8")).hexdigest()[:12]
    return f"{asset_type}_{h}"


def resolve_asset_preview_path(library_root: Path, rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    if p.is_absolute():
        return p
    cand = library_root / rel_or_abs
    if cand.is_file():
        return cand
    return PLUGIN_DIR / rel_or_abs


def _rel_thumb_path(library_root: Path, thumb_abs: Path) -> str:
    try:
        return str(thumb_abs.relative_to(library_root)).replace("\\", "/")
    except ValueError:
        try:
            return str(thumb_abs.relative_to(PLUGIN_DIR)).replace("\\", "/")
        except ValueError:
            return str(thumb_abs)


def _find_sidecar_preview(target_file: Path, library_root: Path) -> Optional[str]:
    parent = target_file.parent
    stem = target_file.stem.lower()
    for cand in sorted(parent.iterdir(), key=lambda p: p.name.lower()):
        if not cand.is_file() or cand.suffix.lower() not in PREVIEW_IMAGE_EXTS:
            continue
        c_stem = cand.stem.lower()
        if c_stem == stem or c_stem in (f"{stem}_preview", f"{stem}_thumb", f"{stem}_render"):
            return str(cand.relative_to(library_root)).replace("\\", "/")
    return None


# ---------------------------------------------------------------------------
# Procedural Thumbnail Generators (IES Photometric Curve & Radiance HDRI)
# ---------------------------------------------------------------------------

def _parse_ies_candela_slice(ies_path: Path) -> Tuple[List[float], List[float], float]:
    """
    Parse IESNA LM-63 photometric file and return (vert_angles_deg, norm_values, total_lumens).
    Handles errors gracefully by returning empty lists.
    """
    text = ies_path.read_text(encoding="latin-1", errors="replace")
    lines = text.splitlines()
    tilt_idx = -1
    for i, ln in enumerate(lines):
        if ln.strip().upper().startswith("TILT="):
            tilt_idx = i
            break
    if tilt_idx < 0:
        return [], [], 0.0

    tilt_val = lines[tilt_idx].split("=", 1)[1].strip().upper()
    start_line = tilt_idx + 1
    if tilt_val == "INCLUDE":
        start_line += 4

    tokens: List[float] = []
    for ln in lines[start_line:]:
        for tok in ln.replace(",", " ").split():
            try:
                tokens.append(float(tok))
            except ValueError:
                pass

    if len(tokens) < 13:
        return [], [], 0.0

    num_lamps = max(1.0, tokens[0])
    lumens_per_lamp = max(0.0, tokens[1])
    candela_mult = tokens[2]
    n_vert = int(round(tokens[3]))
    n_horiz = int(round(tokens[4]))
    if n_vert < 2 or n_horiz < 1 or len(tokens) < 13 + n_vert + n_horiz + n_vert * n_horiz:
        return [], [], lumens_per_lamp * num_lamps

    pos = 13
    vert_angles = tokens[pos : pos + n_vert]
    pos += n_vert
    pos += n_horiz  # skip horiz_angles

    # Average across horizontal planes for clean symmetrical photometric curve
    avg_candelas = [0.0] * n_vert
    for h_i in range(n_horiz):
        slice_vals = tokens[pos + h_i * n_vert : pos + (h_i + 1) * n_vert]
        for v_i, val in enumerate(slice_vals):
            avg_candelas[v_i] += max(0.0, val * candela_mult)

    avg_candelas = [v / n_horiz for v in avg_candelas]
    peak = max(avg_candelas) if avg_candelas else 0.0
    if peak <= 1e-9:
        return [], [], lumens_per_lamp * num_lamps

    norm = [v / peak for v in avg_candelas]
    return vert_angles, norm, lumens_per_lamp * num_lamps


def generate_ies_preview(ies_path: Path, asset_id: str, library_root: Path) -> str:
    """Render an IES photometric distribution polar curve card into _thumb_cache."""
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_path = THUMB_CACHE_DIR / f"asset_{asset_id}.png"

    angles, values, lumens = _parse_ies_candela_slice(ies_path)
    w, h = 320, 320
    img = QtGui.QImage(w, h, _qimg_format_rgb32())
    img.fill(QtGui.QColor("#13161C"))

    painter = QtGui.QPainter(img)
    try:
        painter.setRenderHint(_aa_hint(), True)
        cx, cy = w * 0.5, 42.0
        max_r = 215.0

        # Polar grid rings & radial guides
        grid_pen = QtGui.QPen(QtGui.QColor("#272C37"), 1)
        painter.setPen(grid_pen)
        painter.setBrush(QtCore.Qt.NoBrush)
        for frac in (0.25, 0.5, 0.75, 1.0):
            r = max_r * frac
            painter.drawEllipse(QtCore.QPointF(cx, cy), r, r)

        for deg in (-90, -60, -30, 0, 30, 60, 90):
            rad = math.radians(deg)
            x2 = cx + max_r * math.sin(rad)
            y2 = cy + max_r * math.cos(rad)
            painter.drawLine(QtCore.QPointF(cx, cy), QtCore.QPointF(x2, y2))

        if angles and values:
            poly_pts: List[QtCore.QPointF] = []
            # Right side (0 -> max angle)
            for ang, val in zip(angles, values):
                rad = math.radians(min(180.0, max(0.0, ang)))
                r = max_r * val * 0.96
                poly_pts.append(QtCore.QPointF(cx + r * math.sin(rad), cy + r * math.cos(rad)))
            # Mirror left side (max angle -> 0)
            for ang, val in zip(reversed(angles), reversed(values)):
                rad = math.radians(min(180.0, max(0.0, ang)))
                r = max_r * val * 0.96
                poly_pts.append(QtCore.QPointF(cx - r * math.sin(rad), cy + r * math.cos(rad)))

            poly = QtGui.QPolygonF(poly_pts)
            painter.setBrush(QtGui.QColor(245, 158, 11, 88))
            painter.setPen(QtGui.QPen(QtGui.QColor("#FBBF24"), 2.2))
            painter.drawPolygon(poly)

            # Emitter point glow
            painter.setBrush(QtGui.QColor("#FEF08A"))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawEllipse(QtCore.QPointF(cx, cy), 4.5, 4.5)
        else:
            painter.setPen(QtGui.QColor("#94A3B8"))
            painter.drawText(QtCore.QRect(0, 120, w, 40), AlignmentFlag.AlignCenter, "IES PHOTOMETRIC")

        # Clean top-right/bottom caption bar
        font = QtGui.QFont("Segoe UI", 9, _bold_weight())
        painter.setFont(font)
        painter.setPen(QtGui.QColor("#FDE68A"))
        info = f"IES PROFILE" + (f"  |  {int(lumens)} lm" if lumens > 0 else "")
        painter.drawText(QtCore.QRect(12, h - 32, w - 24, 24), AlignmentFlag.AlignCenter, info)
    finally:
        painter.end()

    img.save(str(out_path), "PNG")
    return _rel_thumb_path(library_root, out_path)


def _decode_rgbe_scanline(fp, width: int) -> Optional[List[Tuple[int, int, int, int]]]:
    """Decode one Radiance .hdr RLE or raw RGBE scanline."""
    first4 = fp.read(4)
    if len(first4) < 4:
        return None
    if first4[0] != 2 or first4[1] != 2 or ((first4[2] << 8) | first4[3]) != width or width < 8 or width > 32768:
        # Uncompressed RGBE scanline
        rest = fp.read((width - 1) * 4)
        if len(rest) < (width - 1) * 4:
            return None
        raw = first4 + rest
        return [(raw[i], raw[i + 1], raw[i + 2], raw[i + 3]) for i in range(0, width * 4, 4)]

    # Adaptive RLE across 4 channels (R, G, B, E)
    channels: List[List[int]] = []
    for _ch in range(4):
        buf: List[int] = []
        while len(buf) < width:
            b = fp.read(1)
            if not b:
                return None
            cnt = b[0]
            if cnt > 128:
                run = cnt - 128
                val_b = fp.read(1)
                if not val_b:
                    return None
                buf.extend([val_b[0]] * run)
            else:
                if cnt == 0:
                    return None
                lit = fp.read(cnt)
                if len(lit) < cnt:
                    return None
                buf.extend(lit)
        channels.append(buf[:width])

    return [(channels[0][x], channels[1][x], channels[2][x], channels[3][x]) for x in range(width)]


def _decode_hdr_rgbe_thumbnail(hdr_path: Path, out_w: int = 320, out_h: int = 160) -> Optional[QtGui.QImage]:
    """Fast pure-Python subsampled Radiance .hdr decoder + Reinhard tone mapping -> QImage."""
    with hdr_path.open("rb") as fp:
        magic = fp.readline()
        if not magic.startswith(b"#?RADIANCE") and not magic.startswith(b"#?RGBE"):
            return None
        # Read header until empty line
        for _ in range(128):
            ln = fp.readline()
            if not ln or ln.strip() == b"":
                break
        res_line = fp.readline().decode("ascii", errors="ignore").strip()
        m = re.match(r"([+-][XY])\s+(\d+)\s+([+-][XY])\s+(\d+)", res_line)
        if not m:
            return None
        dim1_tag, dim1_val, dim2_tag, dim2_val = m.groups()
        if "Y" in dim1_tag:
            src_h, src_w = int(dim1_val), int(dim2_val)
        else:
            src_w, src_h = int(dim1_val), int(dim2_val)
        if src_w <= 0 or src_h <= 0:
            return None

        step_y = max(1, src_h // out_h)
        step_x = max(1, src_w // out_w)
        sampled_rows: List[List[Tuple[float, float, float]]] = []
        lum_samples: List[float] = []

        for y in range(src_h):
            scan = _decode_rgbe_scanline(fp, src_w)
            if scan is None:
                break
            if y % step_y != 0 or len(sampled_rows) >= out_h:
                continue
            row_rgb: List[Tuple[float, float, float]] = []
            for x in range(0, src_w, step_x):
                if len(row_rgb) >= out_w:
                    break
                r, g, b, e = scan[x]
                if e == 0:
                    row_rgb.append((0.0, 0.0, 0.0))
                else:
                    scale = math.ldexp(1.0, e - 128 - 8)
                    rf, gf, bf = r * scale, g * scale, b * scale
                    row_rgb.append((rf, gf, bf))
                    lum_samples.append(0.2126 * rf + 0.7152 * gf + 0.0722 * bf)
            sampled_rows.append(row_rgb)

    if not sampled_rows:
        return None

    # Auto-exposure based on median luminance
    lum_samples.sort()
    mid_lum = lum_samples[len(lum_samples) // 2] if lum_samples else 0.5
    exposure = 0.25 / max(1e-4, mid_lum)
    exposure = max(0.02, min(exposure, 20.0))

    h_actual = len(sampled_rows)
    w_actual = len(sampled_rows[0])
    rgb_bytes = bytearray(w_actual * h_actual * 3)
    inv_gamma = 1.0 / 2.2
    idx = 0
    for row in sampled_rows:
        for rf, gf, bf in row:
            # Reinhard tone mapping + gamma
            r_tm = (rf * exposure)
            g_tm = (gf * exposure)
            b_tm = (bf * exposure)
            r_tm = pow(max(0.0, r_tm / (1.0 + r_tm)), inv_gamma)
            g_tm = pow(max(0.0, g_tm / (1.0 + g_tm)), inv_gamma)
            b_tm = pow(max(0.0, b_tm / (1.0 + b_tm)), inv_gamma)
            rgb_bytes[idx] = min(255, int(r_tm * 255.0))
            rgb_bytes[idx + 1] = min(255, int(g_tm * 255.0))
            rgb_bytes[idx + 2] = min(255, int(b_tm * 255.0))
            idx += 3

    fmt_rgb888 = getattr(QtGui.QImage, "Format_RGB888", None) or QtGui.QImage.Format.Format_RGB888
    qimg = QtGui.QImage(bytes(rgb_bytes), w_actual, h_actual, w_actual * 3, fmt_rgb888).copy()
    return qimg


def generate_hdri_preview(hdri_path: Path, asset_id: str, library_root: Path) -> str:
    """Generate a tone-mapped HDRI thumbnail into _thumb_cache."""
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_path = THUMB_CACHE_DIR / f"asset_{asset_id}.png"

    qimg: Optional[QtGui.QImage] = None
    if hdri_path.suffix.lower() == ".hdr":
        try:
            qimg = _decode_hdr_rgbe_thumbnail(hdri_path)
        except Exception:
            qimg = None

    w, h = 320, 200
    canvas = QtGui.QImage(w, h, _qimg_format_rgb32())
    canvas.fill(QtGui.QColor("#14171F"))

    painter = QtGui.QPainter(canvas)
    try:
        painter.setRenderHint(_aa_hint(), True)
        if qimg is not None and not qimg.isNull():
            scaled = qimg.scaled(QtCore.QSize(w, h - 26), AspectRatioMode.KeepAspectRatioByExpanding, TransformationMode.SmoothTransformation)
            painter.drawImage(0, 0, scaled, 0, 0, w, h - 26)
        else:
            grad = QtGui.QLinearGradient(0, 0, 0, h - 26)
            grad.setColorAt(0.0, QtGui.QColor("#1E3A5F"))
            grad.setColorAt(0.55, QtGui.QColor("#334155"))
            grad.setColorAt(1.0, QtGui.QColor("#18181B"))
            painter.fillRect(0, 0, w, h - 26, grad)
            painter.setPen(QtGui.QColor("#7DD3FC"))
            painter.setFont(QtGui.QFont("Segoe UI", 12, _bold_weight()))
            painter.drawText(QtCore.QRect(0, 0, w, h - 26), AlignmentFlag.AlignCenter, f"{hdri_path.suffix.lstrip('.').upper()} 32-BIT HDRI")

        painter.fillRect(0, h - 26, w, 26, QtGui.QColor("#0F1218"))
        painter.setPen(QtGui.QColor("#38BDF8"))
        painter.setFont(QtGui.QFont("Segoe UI", 8, _bold_weight()))
        painter.drawText(QtCore.QRect(10, h - 26, w - 20, 26), AlignmentFlag.AlignCenter, f"360° ENVIRONMENT  |  {hdri_path.suffix.lstrip('.').upper()}")
    finally:
        painter.end()

    canvas.save(str(out_path), "PNG")
    return _rel_thumb_path(library_root, out_path)


# ---------------------------------------------------------------------------
# Scanning & assets_index.json Sync
# ---------------------------------------------------------------------------

def _classify_pbr_folder(folder_dir: Path, library_root: Path) -> Tuple[Dict[str, str], Optional[str]]:
    """
    Scan folder_dir (one level + maps subdir) for PBR texture channels and best preview image.
    """
    channels: Dict[str, str] = {}
    hint_previews: List[Path] = []
    other_images: List[Path] = []

    for dp_str, _dns, fns in os.walk(folder_dir):
        dp = Path(dp_str)
        for fn in sorted(fns, key=str.lower):
            fp = dp / fn
            if fp.suffix.lower() not in PREVIEW_IMAGE_EXTS:
                continue
            stem = fp.stem
            matched_chan: Optional[str] = None
            for chan_name, pat in PBR_CHANNEL_PATTERNS:
                if pat.search(stem):
                    matched_chan = chan_name
                    break
            if matched_chan:
                if matched_chan not in channels:
                    channels[matched_chan] = str(fp.relative_to(library_root)).replace("\\", "/")
            else:
                if PBR_PREVIEW_HINT_PAT.search(stem):
                    hint_previews.append(fp)
                else:
                    other_images.append(fp)

    if not channels and other_images:
        channels["diffuse"] = str(other_images[0].relative_to(library_root)).replace("\\", "/")

    chosen_preview: Optional[str] = None
    if hint_previews:
        chosen_preview = str(hint_previews[0].relative_to(library_root)).replace("\\", "/")
    elif "diffuse" in channels:
        chosen_preview = channels["diffuse"]
    elif other_images:
        chosen_preview = str(other_images[0].relative_to(library_root)).replace("\\", "/")
    elif channels:
        chosen_preview = next(iter(channels.values()))

    return channels, chosen_preview


def _build_asset_tags(name: str, subcat: str, extra: Sequence[str] = ()) -> List[str]:
    words = re.split(r"[^a-zA-Z0-9]+", f"{name} {subcat}")
    seen: Set[str] = set()
    out: List[str] = []
    for tok in [*words, *extra]:
        t = tok.strip().lower()
        if len(t) >= 2 and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def load_assets_index(index_path: Path = ASSETS_INDEX_PATH) -> List[dict]:
    if not index_path.is_file():
        return []
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
        return list(data.get("assets", []))
    except Exception:
        return []


def sync_assets_index(library_root: Path, index_path: Path = ASSETS_INDEX_PATH) -> dict:
    """
    Scan 11_IES, 12_HDRI, and 13_Materials under library_root, generate missing
    IES/HDRI thumbnails into _thumb_cache, and save assets_index.json.
    """
    ensure_asset_folders(library_root)
    existing_by_id: Dict[str, dict] = {a.get("id", ""): a for a in load_assets_index(index_path) if a.get("id")}
    assets: List[dict] = []

    # 1) 11_IES
    ies_root = library_root / ASSET_FOLDERS["ies"]
    for fp in sorted(ies_root.rglob("*"), key=lambda p: str(p).lower()):
        if not fp.is_file() or fp.suffix.lower() != ".ies":
            continue
        rel = str(fp.relative_to(library_root)).replace("\\", "/")
        aid = make_asset_id("ies", rel)
        subcat = fp.parent.name if fp.parent != ies_root else "General"
        sidecar = _find_sidecar_preview(fp, library_root)

        prev = existing_by_id.get(aid)
        previews: List[str] = []
        if sidecar:
            previews = [sidecar]
        elif prev and prev.get("preview_images"):
            p0 = resolve_asset_preview_path(library_root, prev["preview_images"][0])
            if p0.is_file():
                previews = prev["preview_images"]
        if not previews:
            previews = [generate_ies_preview(fp, aid, library_root)]

        assets.append({
            "id": aid,
            "asset_type": "ies",
            "subtype": "ies",
            "name": fp.stem,
            "subcategory": subcat,
            "file_path": rel,
            "folder_path": str(fp.parent.relative_to(library_root)).replace("\\", "/"),
            "preview_images": previews,
            "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 3),
            "tags": _build_asset_tags(fp.stem, subcat, ["ies", "photometric", "light"]),
        })

    # 2) 12_HDRI
    hdri_root = library_root / ASSET_FOLDERS["hdri"]
    for fp in sorted(hdri_root.rglob("*"), key=lambda p: str(p).lower()):
        if not fp.is_file() or fp.suffix.lower() not in HDRI_EXTS:
            continue
        rel = str(fp.relative_to(library_root)).replace("\\", "/")
        aid = make_asset_id("hdri", rel)
        subcat = fp.parent.name if fp.parent != hdri_root else "General"
        sidecar = _find_sidecar_preview(fp, library_root)

        prev = existing_by_id.get(aid)
        previews = []
        if sidecar:
            previews = [sidecar]
        elif prev and prev.get("preview_images"):
            p0 = resolve_asset_preview_path(library_root, prev["preview_images"][0])
            if p0.is_file():
                previews = prev["preview_images"]
        if not previews:
            previews = [generate_hdri_preview(fp, aid, library_root)]

        assets.append({
            "id": aid,
            "asset_type": "hdri",
            "subtype": fp.suffix.lstrip(".").lower(),
            "name": fp.stem,
            "subcategory": subcat,
            "file_path": rel,
            "folder_path": str(fp.parent.relative_to(library_root)).replace("\\", "/"),
            "preview_images": previews,
            "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
            "tags": _build_asset_tags(fp.stem, subcat, ["hdri", "environment", "sky", fp.suffix.lstrip(".").lower()]),
        })

    # 3) 13_Materials (.mat libraries + .sbsar + .max shader scenes + PBR folders)
    mat_root = library_root / ASSET_FOLDERS["material"]
    mat_file_dirs: Set[Path] = set()
    for fp in sorted(mat_root.rglob("*.mat"), key=lambda p: str(p).lower()):
        if not fp.is_file():
            continue
        mat_file_dirs.add(fp.parent)
        rel = str(fp.relative_to(library_root)).replace("\\", "/")
        aid = make_asset_id("material", rel)
        mat_cat = _resolve_material_category(fp, mat_root, fp.stem)
        sidecar = _find_sidecar_preview(fp, library_root)
        previews: List[str] = [sidecar] if sidecar else []
        if not previews:
            # Check any non-channel preview in the same folder if dedicated subfolder
            if fp.parent != mat_root and fp.parent.parent != mat_root:
                _chans, pbr_prev = _classify_pbr_folder(fp.parent, library_root)
                if pbr_prev:
                    previews = [pbr_prev]

        assets.append({
            "id": aid,
            "asset_type": "material",
            "subtype": "mat_lib",
            "name": fp.stem,
            "category": mat_cat,
            "subcategory": mat_cat,
            "file_path": rel,
            "folder_path": str(fp.parent.relative_to(library_root)).replace("\\", "/"),
            "preview_images": previews,
            "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
            "tags": _build_asset_tags(fp.stem, mat_cat, ["material", "matlib"]),
        })

    # Discover .sbsar Substance files under 13_Materials
    sbsar_dirs: Set[Path] = set()
    for fp in sorted(mat_root.rglob("*.sbsar"), key=lambda p: str(p).lower()):
        if not fp.is_file():
            continue
        sbsar_dirs.add(fp.parent)
        rel = str(fp.relative_to(library_root)).replace("\\", "/")
        aid = make_asset_id("material", rel)
        mat_cat = _resolve_material_category(fp, mat_root, fp.stem)
        sidecar = _find_sidecar_preview(fp, library_root)
        previews = [sidecar] if sidecar else []
        if not previews and fp.parent != mat_root and fp.parent.parent != mat_root:
            _chans, pbr_prev = _classify_pbr_folder(fp.parent, library_root)
            if pbr_prev:
                previews = [pbr_prev]
        assets.append({
            "id": aid,
            "asset_type": "material",
            "subtype": "sbsar",
            "name": fp.stem,
            "category": mat_cat,
            "subcategory": mat_cat,
            "file_path": rel,
            "folder_path": str(fp.parent.relative_to(library_root)).replace("\\", "/"),
            "preview_images": previews,
            "file_size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
            "tags": _build_asset_tags(fp.stem, mat_cat, ["material", "sbsar", "substance"]),
        })

    # Discover .max shader scenes and PBR folders
    seen_pbr_dirs: Set[Path] = set()
    for dp_str, dns, fns in os.walk(mat_root):
        dp = Path(dp_str)
        if dp == mat_root:
            continue
        # Do not treat the 10 top-level MATERIAL_CATEGORIES directories themselves as a single pack
        if dp.parent == mat_root and dp.name in MATERIAL_CATEGORIES:
            continue
        # Skip if already inside a registered material parent folder
        if any(parent in seen_pbr_dirs for parent in dp.parents):
            dns[:] = []
            continue
        if dp in mat_file_dirs or dp in sbsar_dirs:
            continue

        # Check for .max material scene (e.g., 3dsky material packs) inside dp or immediate subdir
        max_candidates = sorted(
            [p for p in dp.rglob("*.max") if p.is_file()],
            key=lambda p: ("backup" in p.name.lower(), str(p).lower()),
        )
        if max_candidates:
            seen_pbr_dirs.add(dp)
            dns[:] = []
            primary_max = max_candidates[0]
            rel = str(primary_max.relative_to(library_root)).replace("\\", "/")
            aid = make_asset_id("material", rel)
            mat_cat = _resolve_material_category(dp, mat_root, dp.name)
            _chans, pbr_prev = _classify_pbr_folder(dp, library_root)
            total_bytes = sum(p.stat().st_size for p in dp.rglob("*") if p.is_file())
            assets.append({
                "id": aid,
                "asset_type": "material",
                "subtype": "mat_lib",
                "name": dp.name,
                "category": mat_cat,
                "subcategory": mat_cat,
                "file_path": rel,
                "folder_path": str(dp.relative_to(library_root)).replace("\\", "/"),
                "preview_images": [pbr_prev] if pbr_prev else [],
                "file_size_mb": round(total_bytes / (1024 * 1024), 2),
                "tags": _build_asset_tags(dp.name, mat_cat, ["material", "matlib"]),
            })
            continue

        has_images = any(Path(fn).suffix.lower() in PREVIEW_IMAGE_EXTS for fn in fns)
        has_subdir_images = any(
            Path(f).suffix.lower() in PREVIEW_IMAGE_EXTS
            for d in dns
            for f in os.listdir(dp / d)
            if (dp / d / f).is_file()
        )
        if not (has_images or has_subdir_images):
            continue

        channels, chosen_prev = _classify_pbr_folder(dp, library_root)
        if not channels:
            continue
        seen_pbr_dirs.add(dp)
        dns[:] = []  # don't descend into texture subfolders of this PBR material

        rel_dir = str(dp.relative_to(library_root)).replace("\\", "/")
        aid = make_asset_id("material", rel_dir)
        mat_cat = _resolve_material_category(dp, mat_root, dp.name)
        total_bytes = sum(p.stat().st_size for p in dp.rglob("*") if p.is_file())
        assets.append({
            "id": aid,
            "asset_type": "material",
            "subtype": "pbr_folder",
            "name": dp.name,
            "category": mat_cat,
            "subcategory": mat_cat,
            "file_path": rel_dir,
            "folder_path": rel_dir,
            "channels": channels,
            "preview_images": [chosen_prev] if chosen_prev else [],
            "file_size_mb": round(total_bytes / (1024 * 1024), 2),
            "tags": _build_asset_tags(dp.name, mat_cat, ["pbr", *channels.keys()]),
        })

    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "assets": assets,
    }
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = index_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, index_path)
    return {
        "total": len(assets),
        "ies": sum(1 for a in assets if a["asset_type"] == "ies"),
        "hdri": sum(1 for a in assets if a["asset_type"] == "hdri"),
        "material": sum(1 for a in assets if a["asset_type"] == "material"),
    }


# ---------------------------------------------------------------------------
# 1-Click 3ds Max Appliers (pymxs)
# ---------------------------------------------------------------------------

def _get_rt():
    try:
        from pymxs import runtime as rt  # type: ignore
        return rt
    except ImportError as exc:
        raise RuntimeError("pymxs is only available when running inside 3ds Max.") from exc


def apply_ies_in_max(asset: dict, library_root: Path) -> str:
    """Apply .ies profile to selected lights or create a renderer-matched IES light at origin."""
    rt = _get_rt()
    ies_path = (library_root / asset["file_path"]).resolve()
    if not ies_path.is_file():
        raise FileNotFoundError(f"IES file not found: {ies_path}")

    updated = 0
    for node in list(rt.selection):
        try:
            if rt.superClassOf(node) != rt.light:
                continue
            if rt.isProperty(node, "iesFile"):
                node.iesFile = str(ies_path)
                if rt.isProperty(node, "iesOn"):
                    node.iesOn = True
                updated += 1
            elif rt.isProperty(node, "ies_file"):
                node.ies_file = str(ies_path)
                updated += 1
            elif rt.isProperty(node, "webFile"):
                node.distribution = 3
                node.webFile = str(ies_path)
                updated += 1
        except Exception:
            pass

    if updated > 0:
        rt.redrawViews()
        return f"Applied '{ies_path.name}' to {updated} selected light(s)."

    renderer = detect_active_renderer()
    light_name = sanitize_group_name(f"IES_{asset.get('name', 'Light')}")
    created = None
    if renderer == "Corona" and hasattr(rt, "CoronaLight"):
        created = rt.CoronaLight(name=light_name, pos=rt.Point3(0, 0, 220))
        created.iesOn = True
        created.iesFile = str(ies_path)
    elif renderer == "VRay" and hasattr(rt, "VRayIES"):
        created = rt.VRayIES(name=light_name, pos=rt.Point3(0, 0, 220))
        created.ies_file = str(ies_path)
    else:
        created = rt.Free_Light(name=light_name, pos=rt.Point3(0, 0, 220))
        try:
            created.distribution = 3
            created.webFile = str(ies_path)
        except Exception:
            pass

    if created is not None:
        rt.clearSelection()
        rt.select(created)
    rt.redrawViews()
    return f"Created {rt.classOf(created)} '{light_name}' with '{ies_path.name}'."


def _configure_hdri_texmap(tex: object, rotation_deg: float, multiplier: float) -> None:
    rt = _get_rt()
    try:
        if rt.isProperty(tex, "horizontalRotation"):
            tex.horizontalRotation = float(rotation_deg)
        elif rt.isProperty(tex, "uOffset"):
            tex.uOffset = float(rotation_deg) / 360.0
    except Exception:
        pass
    try:
        if rt.isProperty(tex, "overallMult"):
            tex.overallMult = float(multiplier)
        if rt.isProperty(tex, "renderMult"):
            tex.renderMult = float(multiplier)
        if rt.isProperty(tex, "output") and tex.output is not None and rt.isProperty(tex.output, "output_amount"):
            tex.output.output_amount = float(multiplier)
    except Exception:
        pass


def apply_hdri_in_max(asset: dict, library_root: Path, rotation_deg: float = 0.0, multiplier: float = 1.0) -> str:
    """Load HDRI into VRayLight Dome (if selected) or active scene Environment Map."""
    rt = _get_rt()
    hdri_path = (library_root / asset["file_path"]).resolve()
    if not hdri_path.is_file():
        raise FileNotFoundError(f"HDRI file not found: {hdri_path}")

    renderer = detect_active_renderer()
    selected_dome = None
    for node in list(rt.selection):
        try:
            if str(rt.classOf(node)) == "VRayLight" and int(getattr(node, "type", -1)) == 1:
                selected_dome = node
                break
        except Exception:
            pass

    tex = None
    if (selected_dome is not None or renderer == "VRay") and hasattr(rt, "VRayBitmap"):
        tex = rt.VRayBitmap(HDRIMapName=str(hdri_path))
        try:
            tex.mappingType = 2  # Spherical
        except Exception:
            pass
    elif (selected_dome is not None or renderer == "VRay") and hasattr(rt, "VRayHDRI"):
        tex = rt.VRayHDRI(HDRIMapName=str(hdri_path))
        try:
            tex.mappingType = 2
        except Exception:
            pass
    elif renderer == "Corona" and hasattr(rt, "CoronaBitmap"):
        tex = rt.CoronaBitmap(filename=str(hdri_path))
        try:
            tex.uvwType = 1  # Environment
            tex.enviroMapping = 0  # Spherical
        except Exception:
            pass
    else:
        tex = rt.Bitmaptexture(filename=str(hdri_path))
        try:
            tex.coords.mappingType = 1  # Environment
            tex.coords.mapping = 0  # Spherical
        except Exception:
            pass

    _configure_hdri_texmap(tex, rotation_deg, multiplier)

    if selected_dome is not None:
        selected_dome.texmap = tex
        selected_dome.texmap_on = True
        try:
            selected_dome.multiplier = float(multiplier)
        except Exception:
            pass
        rt.redrawViews()
        return f"Applied HDRI '{hdri_path.name}' to VRay Dome '{selected_dome.name}'."

    rt.environmentMap = tex
    rt.useEnvironmentMap = True
    rt.redrawViews()
    return f"Loaded HDRI '{hdri_path.name}' into Scene Environment ({renderer})."


def update_active_hdri_params(rotation_deg: float, multiplier: float) -> str:
    """Update rotation & multiplier on active EnvironmentMap or selected VRay Dome in real time."""
    rt = _get_rt()
    updated = 0
    for node in list(rt.selection):
        try:
            if str(rt.classOf(node)) == "VRayLight" and int(getattr(node, "type", -1)) == 1:
                if getattr(node, "texmap", None) is not None:
                    _configure_hdri_texmap(node.texmap, rotation_deg, multiplier)
                    node.multiplier = float(multiplier)
                    updated += 1
        except Exception:
            pass

    env = getattr(rt, "environmentMap", None)
    if env is not None:
        _configure_hdri_texmap(env, rotation_deg, multiplier)
        updated += 1

    rt.redrawViews()
    if updated == 0:
        return "No active Environment Map or VRay Dome found."
    return f"Updated HDRI Rotation={rotation_deg:.0f} deg, Mult={multiplier:.2f}"


def list_mat_library_names(mat_path: Path) -> List[str]:
    """Return list of material names stored inside a .mat file when inside 3ds Max."""
    rt = _get_rt()
    if not mat_path.is_file():
        return []
    mlib = rt.loadTempMaterialLibrary(str(mat_path))
    if mlib is None:
        return []
    return [str(m.name) for m in mlib]


def _make_tex_node(rt: object, renderer: str, img_path: Path, linear: bool = False):
    if renderer == "Corona" and hasattr(rt, "CoronaBitmap"):
        t = rt.CoronaBitmap(filename=str(img_path))
        if linear:
            try:
                t.gamma = 1.0
            except Exception:
                pass
        return t
    if renderer == "VRay" and hasattr(rt, "VRayBitmap"):
        t = rt.VRayBitmap(HDRIMapName=str(img_path))
        if linear:
            try:
                t.color_space = 0  # None / Linear
            except Exception:
                pass
        return t
    return rt.Bitmaptexture(filename=str(img_path))


def _place_in_slate_editor(rt: object, materials: Sequence[object]) -> None:
    try:
        rt.SME.Open()
        view_idx = int(rt.SME.activeView)
        view = rt.SME.GetView(view_idx) if view_idx > 0 else None
        if view is None:
            idx = rt.SME.CreateView("Library_Materials")
            view = rt.SME.GetView(idx)
        for i, mat in enumerate(materials):
            view.CreateNode(mat, rt.Point2((i % 4) * 240, (i // 4) * 200))
    except Exception:
        pass


def apply_material_in_max(
    asset: dict,
    library_root: Path,
    mat_name_in_lib: Optional[str] = None,
    extracted_cache_root: Optional[Path] = None,
    custom_extractor: str = "",
) -> str:
    """
    Apply a PBR folder material, .mat library, .max material scene, or archive_pack
    to selected objects, or preview 1 or more unique materials on Atrium_Material_Preview
    spheres + Material Slots + Slate Material Editor.
    """
    rt = _get_rt()
    subtype = asset.get("subtype", "pbr_folder")
    renderer = detect_active_renderer()
    file_rel = str(asset.get("file_path") or "")
    file_ext = Path(file_rel).suffix.lower() if file_rel else ""

    if subtype == "sbsar":
        sbsar_path = (library_root / file_rel).resolve()
        if not sbsar_path.is_file():
            raise FileNotFoundError(f"Substance .sbsar file not found: {sbsar_path}")
        _add_map_paths_in_max(rt, [sbsar_path.parent])
        if hasattr(rt, "Substance2"):
            snode = rt.Substance2(name=sanitize_group_name(asset.get("name", "Substance")))
            try:
                snode.package = str(sbsar_path)
            except Exception:
                pass
            _place_in_slate_editor(rt, [snode])
            rt.redrawViews()
            return f"Loaded Substance2 '{sbsar_path.name}' into Slate Material Editor."
        return f"Substance2 plugin not detected in Max; .sbsar saved at: {sbsar_path}"

    if subtype == "mat_lib" or file_ext == ".mat":
        mat_path = (library_root / file_rel).resolve()
        if not mat_path.is_file():
            raise FileNotFoundError(f"Material file not found: {mat_path}")
        tex_dirs = [p for p in [mat_path.parent, *[d for d in mat_path.parent.rglob("*") if d.is_dir()]]]
        _add_map_paths_in_max(rt, tex_dirs)
        mats_list = _collect_unique_materials_from_mat_lib(rt, mat_path)
        if not mats_list:
            raise RuntimeError(f"No materials found inside: {mat_path.name}")
        return _apply_materials_preview_and_slots(
            rt,
            mats_list,
            mat_name_in_lib=mat_name_in_lib,
            source_label=mat_path.name,
        )

    if subtype == "archive_pack" or file_ext in (".rar", ".zip", ".7z", ".max"):
        src_path = (library_root / file_rel).resolve()
        if not src_path.is_file():
            raise FileNotFoundError(f"Material pack not found: {src_path}")
        if file_ext in (".rar", ".zip", ".7z"):
            from extractor_merger import collect_texture_dirs, ensure_extracted

            cache_root = extracted_cache_root or (library_root / "_extracted_cache")
            aid = str(asset.get("id") or src_path.stem)
            work_dir = ensure_extracted(aid, src_path, cache_root, custom_extractor=custom_extractor)
            _add_map_paths_in_max(rt, collect_texture_dirs(work_dir) or [work_dir])
        else:
            work_dir = src_path.parent
            _add_map_paths_in_max(rt, [work_dir, *[d for d in work_dir.rglob("*") if d.is_dir()]])

        mat_files = sorted(work_dir.rglob("*.mat"), key=lambda p: str(p).lower()) if work_dir.is_dir() else []
        max_files = [src_path] if file_ext == ".max" else sorted(work_dir.rglob("*.max"), key=lambda p: str(p).lower())

        collected_mats: List[object] = []
        source_lbl = src_path.name
        for mf in mat_files:
            collected_mats.extend(_collect_unique_materials_from_mat_lib(rt, mf))
            if collected_mats:
                source_lbl = mf.name
                break
        if not collected_mats and max_files:
            collected_mats = _extract_unique_materials_from_max_file(rt, max_files[0])
            source_lbl = max_files[0].name
        if collected_mats:
            return _apply_materials_preview_and_slots(
                rt,
                collected_mats,
                mat_name_in_lib=mat_name_in_lib,
                source_label=source_lbl,
            )

        # Fallback to PBR channels inside extracted folder if no .mat / .max materials found
        channels = detect_pbr_channels(work_dir) if work_dir.is_dir() else {}
        if channels:
            asset = dict(asset)
            asset["channels"] = {k: str(v) for k, v in channels.items()}
            asset["folder_path"] = str(work_dir)
            folder_abs = work_dir
        else:
            raise RuntimeError(f"No .mat, .max materials, or PBR textures found inside: {src_path.name}")
    else:
        # PBR Folder assembly
        folder_abs = (library_root / (asset.get("folder_path") or file_rel)).resolve()
        if folder_abs.is_dir():
            _add_map_paths_in_max(rt, [folder_abs, *[d for d in folder_abs.rglob("*") if d.is_dir()]])

    channels = asset.get("channels") or {}
    mat_name = sanitize_group_name(asset.get("name", "PBR_Material"))

    if renderer == "Corona" and hasattr(rt, "CoronaPhysicalMtl"):
        mtl = rt.CoronaPhysicalMtl(name=mat_name)
        if "diffuse" in channels:
            mtl.baseTexmap = _make_tex_node(rt, renderer, library_root / channels["diffuse"], linear=False)
        if "roughness" in channels:
            mtl.roughnessMode = 0
            mtl.baseRoughnessTexmap = _make_tex_node(rt, renderer, library_root / channels["roughness"], linear=True)
        elif "glossiness" in channels:
            mtl.roughnessMode = 1
            mtl.baseRoughnessTexmap = _make_tex_node(rt, renderer, library_root / channels["glossiness"], linear=True)
        if "normal" in channels:
            ntex = _make_tex_node(rt, renderer, library_root / channels["normal"], linear=True)
            if hasattr(rt, "CoronaNormal"):
                cn = rt.CoronaNormal(normalMap=ntex)
                try:
                    cn.addGammaToInput = True
                except Exception:
                    pass
                mtl.baseBumpTexmap = cn
            else:
                mtl.baseBumpTexmap = ntex
        elif "bump" in channels:
            mtl.baseBumpTexmap = _make_tex_node(rt, renderer, library_root / channels["bump"], linear=True)
        if "displacement" in channels:
            mtl.displacementTexmap = _make_tex_node(rt, renderer, library_root / channels["displacement"], linear=True)
        if "metallic" in channels:
            mtl.metalnessTexmap = _make_tex_node(rt, renderer, library_root / channels["metallic"], linear=True)
        if "opacity" in channels:
            mtl.opacityTexmap = _make_tex_node(rt, renderer, library_root / channels["opacity"], linear=True)

    elif renderer == "VRay" and hasattr(rt, "VRayMtl"):
        mtl = rt.VRayMtl(name=mat_name)
        if "diffuse" in channels:
            mtl.texmap_diffuse = _make_tex_node(rt, renderer, library_root / channels["diffuse"], linear=False)
        try:
            mtl.reflection = rt.Color(255, 255, 255)
        except Exception:
            pass
        if "roughness" in channels:
            try:
                mtl.brdf_useRoughness = True
            except Exception:
                pass
            mtl.texmap_reflectionGlossiness = _make_tex_node(rt, renderer, library_root / channels["roughness"], linear=True)
        elif "glossiness" in channels:
            try:
                mtl.brdf_useRoughness = False
            except Exception:
                pass
            mtl.texmap_reflectionGlossiness = _make_tex_node(rt, renderer, library_root / channels["glossiness"], linear=True)
        if "normal" in channels:
            ntex = _make_tex_node(rt, renderer, library_root / channels["normal"], linear=True)
            if hasattr(rt, "VRayNormalMap"):
                vn = rt.VRayNormalMap(normal_map=ntex)
                mtl.texmap_bump = vn
            else:
                mtl.texmap_bump = ntex
        elif "bump" in channels:
            mtl.texmap_bump = _make_tex_node(rt, renderer, library_root / channels["bump"], linear=True)
        if "displacement" in channels:
            mtl.texmap_displacement = _make_tex_node(rt, renderer, library_root / channels["displacement"], linear=True)
        if "metallic" in channels:
            try:
                mtl.texmap_metalness = _make_tex_node(rt, renderer, library_root / channels["metallic"], linear=True)
            except Exception:
                pass
        if "opacity" in channels:
            mtl.texmap_opacity = _make_tex_node(rt, renderer, library_root / channels["opacity"], linear=True)

    else:
        mtl = rt.PhysicalMaterial(name=mat_name)
        if "diffuse" in channels:
            mtl.base_color_map = _make_tex_node(rt, "Other", library_root / channels["diffuse"], linear=False)
        if "roughness" in channels:
            mtl.roughness_map = _make_tex_node(rt, "Other", library_root / channels["roughness"], linear=True)
        if "normal" in channels or "bump" in channels:
            key = "normal" if "normal" in channels else "bump"
            mtl.bump_map = _make_tex_node(rt, "Other", library_root / channels[key], linear=True)
        if "displacement" in channels:
            mtl.displacement_map = _make_tex_node(rt, "Other", library_root / channels["displacement"], linear=True)

    return _apply_materials_preview_and_slots(rt, [mtl], source_label=mat_name)


PREVIEW_SPHERE_NAME = "Atrium_Material_Preview"
_STUDIO_IGNORE_PAT = re.compile(
    r"(?:studio|backdrop|back_?ground|cyclorama|stage|floor|ground|plane|sky|dome|light|camera|env|hdr|shadow|catcher)",
    re.IGNORECASE,
)


def _dedupe_materials(mats: Sequence[object]) -> List[object]:
    unique: List[object] = []
    seen_names: Set[str] = set()
    for m in mats:
        if m is None:
            continue
        mname = str(getattr(m, "name", "") or "").strip()
        key = mname.lower() if mname else str(id(m))
        if key in seen_names:
            continue
        seen_names.add(key)
        unique.append(m)
    return unique


def _collect_unique_materials_from_mat_lib(rt, mat_path: Path) -> List[object]:
    try:
        mlib = rt.loadTempMaterialLibrary(str(mat_path))
    except Exception:
        return []
    if mlib is None:
        return []
    return _dedupe_materials(list(mlib))


def _extract_unique_materials_from_max_file(rt, max_path: Path) -> List[object]:
    """
    Temporarily merge a .max material scene outside Undo, collect unique materials
    from geometry nodes (ignoring lights/cameras/studio backdrops), then clean up.
    """
    import pymxs  # type: ignore

    pre_handles: Set[int] = set()
    for obj in rt.objects:
        try:
            pre_handles.add(int(obj.inode.handle))
        except Exception:
            pass
    pre_layers: Set[str] = set()
    try:
        for i in range(int(rt.LayerManager.count)):
            lyr = rt.LayerManager.getLayer(i)
            if lyr is not None:
                pre_layers.add(str(lyr.name))
    except Exception:
        pass

    merged_nodes: List[object] = []
    real_mats: List[object] = []
    fallback_mats: List[object] = []
    with pymxs.undo(False):
        try:
            ok = rt.mergeMAXFile(
                str(max_path),
                rt.name("autoRenameDups"),
                rt.name("useMergedMtlDups"),
                quiet=True,
            )
            if ok:
                for obj in rt.objects:
                    try:
                        if int(obj.inode.handle) not in pre_handles:
                            merged_nodes.append(obj)
                    except Exception:
                        pass
                for obj in merged_nodes:
                    try:
                        if rt.superClassOf(obj) != rt.GeometryClass or rt.isGroupHead(obj):
                            continue
                    except Exception:
                        continue
                    mtl = getattr(obj, "material", None)
                    if mtl is None:
                        continue
                    obj_name = str(getattr(obj, "name", "") or "")
                    mtl_name = str(getattr(mtl, "name", "") or "")
                    # Unwrap Multi/Sub-Object if present
                    sub_mats: List[object] = []
                    try:
                        if hasattr(mtl, "materialList") and len(mtl.materialList) > 0:
                            sub_mats = [sm for sm in list(mtl.materialList) if sm is not None]
                    except Exception:
                        sub_mats = []
                    candidates = sub_mats if sub_mats else [mtl]
                    for cm in candidates:
                        cname = str(getattr(cm, "name", "") or "")
                        if _STUDIO_IGNORE_PAT.search(obj_name) or _STUDIO_IGNORE_PAT.search(cname or mtl_name):
                            fallback_mats.append(cm)
                        else:
                            real_mats.append(cm)
        finally:
            to_del = [n for n in merged_nodes if rt.isValidNode(n)]
            if to_del:
                try:
                    rt.delete(to_del)
                except Exception:
                    for n in to_del:
                        try:
                            if rt.isValidNode(n):
                                rt.delete(n)
                        except Exception:
                            pass
            try:
                for i in range(int(rt.LayerManager.count) - 1, -1, -1):
                    lyr = rt.LayerManager.getLayer(i)
                    if lyr is None:
                        continue
                    lname = str(lyr.name)
                    if lname not in pre_layers and lname != "0":
                        try:
                            rt.LayerManager.deleteLayerByName(lname)
                        except Exception:
                            pass
            except Exception:
                pass

    unique = _dedupe_materials(real_mats)
    if not unique:
        unique = _dedupe_materials(fallback_mats)
    if not unique:
        unique = _collect_unique_materials_from_mat_lib(rt, max_path)
    return unique


def _assign_materials_to_slots(rt, mats: Sequence[object]) -> List[int]:
    """Place up to 24 materials into empty/default Material Editor slots and enable viewport display."""
    assigned_slots: List[int] = []
    try:
        scene_mats = {getattr(n, "material", None) for n in rt.objects}
        empty_slots: List[int] = []
        for idx in range(1, 25):
            slot_m = rt.meditMaterials[idx]
            slot_name = str(getattr(slot_m, "name", "") or "")
            if slot_m not in scene_mats and (
                "default" in slot_name.lower() or slot_name.startswith(("01 - ", "02 - ", "03 - ", "Material #"))
            ):
                empty_slots.append(idx)
        for m_i, mtl in enumerate(list(mats)[:24]):
            try:
                rt.showTextureMap(mtl, True)
            except Exception:
                pass
            if m_i < len(empty_slots):
                slot_idx = empty_slots[m_i]
            else:
                slot_idx = ((int(getattr(rt, "activeMeditSlot", 1) or 1) - 1 + m_i) % 24) + 1
            try:
                rt.meditMaterials[slot_idx] = mtl
                assigned_slots.append(slot_idx)
            except Exception:
                pass
        if assigned_slots:
            try:
                rt.activeMeditSlot = assigned_slots[0]
            except Exception:
                pass
    except Exception:
        pass
    return assigned_slots


def _delete_preview_spheres_rt(rt) -> int:
    """Delete Atrium_Material_Preview and all Atrium_Material_Preview_* spheres."""
    to_del = []
    for obj in rt.objects:
        try:
            name = str(getattr(obj, "name", "") or "")
            if name == PREVIEW_SPHERE_NAME or name.startswith(f"{PREVIEW_SPHERE_NAME}_"):
                to_del.append(obj)
        except Exception:
            pass
    if to_del:
        try:
            rt.delete(to_del)
        except Exception:
            for obj in to_del:
                try:
                    if rt.isValidNode(obj):
                        rt.delete(obj)
                except Exception:
                    pass
    return len(to_del)


def _create_preview_sphere_node(rt, name: str, x_pos: float, radius: float, mtl: object) -> None:
    sphere = rt.Sphere(name=name, radius=radius, segs=48, mapcoords=True)
    try:
        sphere.pos = rt.Point3(float(x_pos), 0.0, float(radius))
    except Exception:
        pass
    try:
        uvw = rt.UVWMap(maptype=2)
        rt.addModifier(sphere, uvw)
    except Exception:
        pass
    try:
        sphere.material = mtl
        rt.showTextureMap(mtl, True)
    except Exception:
        pass


def _apply_materials_preview_and_slots(
    rt,
    mats: List[object],
    mat_name_in_lib: Optional[str] = None,
    source_label: str = "",
) -> str:
    mats = _dedupe_materials(mats)
    if not mats:
        raise RuntimeError("No valid materials found to apply.")

    if mat_name_in_lib:
        filtered = [m for m in mats if str(getattr(m, "name", "")) == mat_name_in_lib]
        if filtered:
            mats = filtered

    sel = [
        o for o in rt.selection
        if not str(getattr(o, "name", "") or "").startswith(PREVIEW_SPHERE_NAME)
    ]

    if len(mats) == 1:
        mtl = mats[0]
        mname = str(getattr(mtl, "name", "") or source_label or "Material")
        _assign_materials_to_slots(rt, [mtl])
        if sel:
            for obj in sel:
                try:
                    obj.material = mtl
                except Exception:
                    pass
            rt.redrawViews()
            return f"Assigned '{mname}' to {len(sel)} object(s) & Material Slot."

        # Remove multi-spheres if switching back to single preview sphere
        for obj in list(rt.objects):
            try:
                if str(getattr(obj, "name", "") or "").startswith(f"{PREVIEW_SPHERE_NAME}_"):
                    rt.delete(obj)
            except Exception:
                pass
        sphere = rt.getNodeByName(PREVIEW_SPHERE_NAME)
        if sphere is None or not rt.isValidNode(sphere):
            _create_preview_sphere_node(rt, PREVIEW_SPHERE_NAME, 0.0, 40.0, mtl)
        else:
            try:
                sphere.material = mtl
                rt.showTextureMap(mtl, True)
            except Exception:
                pass
        _place_in_slate_editor(rt, [mtl])
        rt.redrawViews()
        return f"Loaded '{mname}' into Material Slot & Preview Sphere ({PREVIEW_SPHERE_NAME})."

    # Multi-material (2+): delete old preview spheres and lay out a neat row
    _delete_preview_spheres_rt(rt)
    spacing = 95.0
    start_x = -0.5 * (len(mats) - 1) * spacing
    for idx, mtl in enumerate(mats, start=1):
        x_pos = start_x + (idx - 1) * spacing
        _create_preview_sphere_node(rt, f"{PREVIEW_SPHERE_NAME}_{idx}", x_pos, 35.0, mtl)

    _assign_materials_to_slots(rt, mats[:24])
    _place_in_slate_editor(rt, mats[:24])
    rt.redrawViews()
    lbl = f" from '{source_label}'" if source_label else ""
    return f"Loaded & previewed {len(mats)} materials{lbl} on {PREVIEW_SPHERE_NAME}_1..{len(mats)} (Material Slots & Slate)."


def delete_material_preview_sphere() -> int:
    """Delete all Atrium_Material_Preview* spheres from the active 3ds Max scene."""
    rt = _get_rt()
    cnt = _delete_preview_spheres_rt(rt)
    if cnt > 0:
        rt.redrawViews()
    return cnt


def apply_material_to_viewport_cursor(
    asset: dict,
    library_root: Path,
    screen_x: int,
    screen_y: int,
    extracted_cache_root: Optional[Path] = None,
    custom_extractor: str = "",
) -> str:
    """
    Apply material on drop: if a scene object is under/selected in the viewport,
    assign to it; otherwise assign to Material Slot & Atrium_Material_Preview sphere(s).
    """
    rt = _get_rt()
    picked = None
    try:
        ms_cmd = (
            "try ("
            "local r = mapScreenToView mouse.pos 0;"
            "local hits = intersectRayScene r;"
            "if hits.count > 0 then hits[1][1] else undefined"
            ") catch (undefined)"
        )
        cand = rt.execute(ms_cmd)
        if cand is not None and rt.isValidNode(cand):
            picked = cand
    except Exception:
        picked = None

    if picked is not None:
        try:
            rt.select(picked)
        except Exception:
            pass
    return apply_material_in_max(
        asset,
        library_root,
        extracted_cache_root=extracted_cache_root,
        custom_extractor=custom_extractor,
    )
