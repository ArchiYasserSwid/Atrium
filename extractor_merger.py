"""
extractor_merger.py
Archive extraction (.zip / .rar / .7z), texture path registration, project texture
copying, and safe 3ds Max scene merging with Auto-Group via pymxs.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

TEXTURE_EXTS: Set[str] = {
    ".jpg",
    ".jpeg",
    ".png",
    ".tif",
    ".tiff",
    ".tga",
    ".bmp",
    ".exr",
    ".hdr",
    ".tx",
    ".webp",
}

EXTRACT_MARKER = ".extract_done"


def safe_float(val: object, default: Optional[float] = 0.0) -> Optional[float]:
    """Safely coerce numbers, numeric strings, or pymxs wrappers to float."""
    if val is None:
        return default
    if isinstance(val, bool):
        return float(int(val))
    if isinstance(val, (int, float)):
        return float(val)
    try:
        s = str(val).strip().replace(",", "")
        if not s:
            return default
        return float(s)
    except (ValueError, TypeError):
        return default


def safe_int(val: object, default: int = 0) -> int:
    """Safely coerce numbers, numeric strings, or pymxs wrappers to int."""
    fval = safe_float(val, None)
    if fval is None:
        return default
    try:
        return int(round(fval))
    except (ValueError, TypeError, OverflowError):
        return default


@dataclass
class DetectedExtractors:
    seven_zip: Optional[str] = None
    winrar: Optional[str] = None
    unrar: Optional[str] = None

    def preferred_for(self, ext: str, custom_path: str = "") -> Optional[str]:
        if custom_path and os.path.isfile(custom_path):
            return custom_path
        ext_l = ext.lower()
        if ext_l == ".rar":
            return self.unrar or self.winrar or self.seven_zip
        if ext_l == ".7z":
            return self.seven_zip or self.winrar
        return self.seven_zip or self.winrar or self.unrar

    def summary_list(self) -> List[str]:
        found: List[str] = []
        if self.seven_zip:
            found.append(f"7-Zip: {self.seven_zip}")
        if self.winrar:
            found.append(f"WinRAR: {self.winrar}")
        if self.unrar:
            found.append(f"UnRAR: {self.unrar}")
        return found


def detect_archive_tools() -> DetectedExtractors:
    """Auto-detect 7z.exe, WinRAR.exe, and UnRAR.exe in standard Windows paths and PATH."""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    def pick(candidates: Sequence[Optional[str]]) -> Optional[str]:
        for c in candidates:
            if c and os.path.isfile(c):
                return c
        return None

    seven_zip = pick(
        [
            os.path.join(pf, "7-Zip", "7z.exe"),
            os.path.join(pf86, "7-Zip", "7z.exe"),
            shutil.which("7z"),
            shutil.which("7za"),
        ]
    )
    winrar = pick(
        [
            os.path.join(pf, "WinRAR", "WinRAR.exe"),
            os.path.join(pf86, "WinRAR", "WinRAR.exe"),
            shutil.which("WinRAR"),
        ]
    )
    unrar = pick(
        [
            os.path.join(pf, "WinRAR", "UnRAR.exe"),
            os.path.join(pf86, "WinRAR", "UnRAR.exe"),
            shutil.which("UnRAR"),
        ]
    )
    return DetectedExtractors(seven_zip=seven_zip, winrar=winrar, unrar=unrar)


def _run_silent(cmd: Sequence[str]) -> Tuple[int, str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )
    return proc.returncode, proc.stdout


class CorruptArchiveError(RuntimeError):
    """Raised when all extraction backends fail on a damaged or incomplete archive."""

    def __init__(self, archive_path: Path, detail: str = "") -> None:
        self.archive_path = Path(archive_path)
        self.detail = detail
        super().__init__(
            f"Archive is corrupt or download is incomplete: {self.archive_path.name}"
            + (f"\n{detail}" if detail else "")
        )


def _detect_archive_magic(archive_path: Path) -> str:
    """Detect real archive format from header magic bytes (.zip, .7z, .rar, or '')."""
    try:
        with archive_path.open("rb") as f:
            hdr = f.read(16)
    except OSError:
        return ""
    if hdr.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return ".zip"
    if hdr.startswith(b"7z\xbc\xaf\x27\x1c"):
        return ".7z"
    if hdr.startswith(b"Rar!\x1a\x07"):
        return ".rar"
    return ""


def _extract_with_zipfile(archive_path: Path, dest_dir: Path) -> None:
    """Safely extract .zip archives using stdlib zipfile with zip-slip protection."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename
            # Handle legacy non-UTF8 zip headers cleanly
            if not (info.flag_bits & 0x800):
                try:
                    raw_name = info.filename.encode("cp437").decode("utf-8")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass

            rel_parts = [p for p in Path(raw_name.replace("\\", "/")).parts if p not in ("", ".", "..", "/")]
            if not rel_parts:
                continue
            target_path = (dest_resolved / Path(*rel_parts)).resolve()
            if not str(target_path).startswith(str(dest_resolved)):
                continue
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_f, target_path.open("wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f)


def _extract_with_cli(tool_path: str, archive_path: Path, dest_dir: Path) -> None:
    tool_name = Path(tool_path).name.lower()
    if "7z" in tool_name:
        cmd = [tool_path, "x", "-y", f"-o{dest_dir}", str(archive_path)]
    elif "winrar" in tool_name:
        cmd = [tool_path, "x", "-o+", "-y", "-ibck", str(archive_path), str(dest_dir) + os.sep]
    else:  # UnRAR.exe or compatible
        cmd = [tool_path, "x", "-o+", "-y", str(archive_path), str(dest_dir) + os.sep]

    code, output = _run_silent(cmd)
    if code != 0:
        raise RuntimeError(f"Extraction failed (code {code}) using {tool_path}:\n{output[-600:]}")


def ensure_extracted(
    block_id: str,
    archive_path: Path,
    extracted_cache_root: Path,
    custom_extractor: str = "",
) -> Path:
    """
    Extract archive_path to <extracted_cache_root>/<block_id>/ if not already cached.
    Uses magic-byte detection and automatic 7-Zip fallback if UnRAR fails (e.g. code 13).
    """
    if not archive_path.is_file():
        raise FileNotFoundError(f"Archive file not found: {archive_path}")

    dest_dir = extracted_cache_root / block_id
    marker = dest_dir / EXTRACT_MARKER
    if marker.is_file() and any(p.name != EXTRACT_MARKER for p in dest_dir.iterdir()):
        return dest_dir

    dest_dir.mkdir(parents=True, exist_ok=True)
    ext_l = archive_path.suffix.lower()
    magic_ext = _detect_archive_magic(archive_path)
    effective_ext = magic_ext or ext_l
    tools = detect_archive_tools()
    last_err = ""

    if effective_ext == ".zip":
        try:
            _extract_with_zipfile(archive_path, dest_dir)
            marker.write_text("ok\n", encoding="utf-8")
            return dest_dir
        except (NotImplementedError, zipfile.BadZipFile, RuntimeError) as exc:
            last_err = str(exc)

    cli_candidates: List[str] = []
    primary = tools.preferred_for(effective_ext, custom_extractor)
    if primary:
        cli_candidates.append(primary)
    for extra in (tools.seven_zip, tools.winrar, tools.unrar):
        if extra and extra not in cli_candidates:
            cli_candidates.append(extra)

    if not cli_candidates and effective_ext != ".zip":
        raise RuntimeError(
            f"No extractor tool found for '{ext_l}' archive. "
            "Please install 7-Zip or WinRAR, or set the executable path in Settings."
        )

    for cli in cli_candidates:
        try:
            _extract_with_cli(cli, archive_path, dest_dir)
            marker.write_text("ok\n", encoding="utf-8")
            return dest_dir
        except Exception as exc:
            last_err = str(exc)

    raise CorruptArchiveError(archive_path, last_err)


def find_max_files(folder_dir: Path) -> List[Path]:
    """Find all .max files inside folder_dir, prioritizing non-backup files."""
    if not folder_dir.is_dir():
        return []
    primary: List[Path] = []
    backups: List[Path] = []
    for p in sorted(folder_dir.rglob("*.max"), key=lambda x: str(x).lower()):
        name_l = p.stem.lower()
        if name_l.endswith(("_backup", "_recover", ".bak")) or "autoback" in str(p).lower():
            backups.append(p)
        else:
            primary.append(p)
    return primary + backups


def collect_texture_dirs(folder_dir: Path) -> List[Path]:
    """Return sorted list of directories inside folder_dir that contain texture/image files."""
    dirs: Set[Path] = set()
    if not folder_dir.is_dir():
        return []
    for dp_str, _dns, fns in os.walk(folder_dir):
        dp = Path(dp_str)
        for f in fns:
            if Path(f).suffix.lower() in TEXTURE_EXTS:
                dirs.add(dp)
                break
    return sorted(dirs, key=lambda p: str(p).lower())


def _normalize_win_path(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _add_map_paths_in_max(rt: object, dirs: Sequence[Path]) -> int:
    """Register texture directories in 3ds Max mapPaths without adding duplicates."""
    existing: Set[str] = set()
    try:
        cnt = int(rt.mapPaths.count())
        for idx in range(1, cnt + 1):
            val = rt.mapPaths.get(idx)
            if val:
                existing.add(_normalize_win_path(val))
    except Exception:
        pass

    added = 0
    for d in dirs:
        norm = _normalize_win_path(d)
        if norm not in existing:
            rt.mapPaths.add(str(d))
            existing.add(norm)
            added += 1
    return added


def _copy_textures_to_project_maps(rt: object, texture_dirs: Sequence[Path]) -> Tuple[Optional[Path], int]:
    """
    Copy textures into <current_scene_dir>/maps/ if a .max project scene is currently saved/open.
    Returns (maps_dir_or_none, copied_count).
    """
    scene_dir_str = ""
    try:
        scene_dir_str = str(rt.maxFilePath or "").strip()
    except Exception:
        scene_dir_str = ""

    if not scene_dir_str:
        return None, 0

    maps_dir = Path(scene_dir_str) / "maps"
    maps_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for tdir in texture_dirs:
        if not tdir.is_dir():
            continue
        for entry in tdir.iterdir():
            if not entry.is_file() or entry.suffix.lower() not in TEXTURE_EXTS:
                continue
            dst = maps_dir / entry.name
            if dst.exists():
                try:
                    if dst.stat().st_size == entry.stat().st_size:
                        continue
                except OSError:
                    pass
            shutil.copy2(str(entry), str(dst))
            copied += 1

    _add_map_paths_in_max(rt, [maps_dir])
    return maps_dir, copied


def sanitize_group_name(name: str) -> str:
    cleaned = re.sub(r"[^\w\-\s]+", "_", name, flags=re.UNICODE).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:48] or "Merged_Block"


def _collect_node_materials(rt: object, nodes: Sequence[object]) -> List[object]:
    """Collect unique materials (including nested sub-materials) referenced by nodes."""
    mats: List[object] = []

    def _visit(mat: object) -> None:
        if mat is None:
            return
        if any(mat == existing for existing in mats):
            return
        mats.append(mat)
        try:
            sub_cnt = int(rt.getNumSubMtls(mat))
        except Exception:
            sub_cnt = 0
        for idx in range(1, sub_cnt + 1):
            try:
                _visit(rt.getSubMtl(mat, idx))
            except Exception:
                pass

    for node in nodes:
        try:
            _visit(getattr(node, "material", None))
        except Exception:
            pass
    return mats


def detect_active_renderer() -> str:
    """Detect active production renderer inside 3ds Max ('Corona', 'VRay', 'Other (...)', or 'Not in Max')."""
    try:
        from pymxs import runtime as rt  # type: ignore
    except ImportError:
        return "Not in Max"

    try:
        renderer = rt.renderers.current
        if renderer is None:
            renderer = rt.renderers.production
        cls_name = str(rt.classOf(renderer)) if renderer is not None else ""
    except Exception:
        return "Unknown"

    low = cls_name.lower()
    if "corona" in low:
        return "Corona"
    if "v_ray" in low or "vray" in low:
        return "VRay"
    return f"Other ({cls_name})" if cls_name else "Other"


def check_vantage_compatibility(rt: object, nodes: Sequence[object]) -> List[str]:
    """
    Inspect merged nodes' materials and texture paths for Chaos Vantage compatibility.
    Returns a list of non-blocking warning strings.
    """
    warnings: List[str] = []
    mats = _collect_node_materials(rt, nodes)

    corona_mats: List[str] = []
    missing_maps: List[str] = []
    visited_tex: List[object] = []

    def _visit_tex(tex: object) -> None:
        if tex is None:
            return
        if any(tex == t for t in visited_tex):
            return
        visited_tex.append(tex)

        for attr in ("filename", "HDRIMapName", "fileName"):
            try:
                val = getattr(tex, attr, None)
            except Exception:
                val = None
            if val:
                fpath = str(val).strip()
                if fpath and not Path(fpath).is_file():
                    resolved = ""
                    try:
                        resolved = str(rt.mapPaths.getFullFilePath(fpath) or "").strip()
                    except Exception:
                        resolved = ""
                    if not resolved or not Path(resolved).is_file():
                        name = Path(fpath).name or fpath
                        if name not in missing_maps:
                            missing_maps.append(name)

        try:
            sub_t = int(rt.getNumSubTexmaps(tex))
        except Exception:
            sub_t = 0
        for idx in range(1, sub_t + 1):
            try:
                _visit_tex(rt.getSubTexmap(tex, idx))
            except Exception:
                pass

    for mat in mats:
        try:
            cls_name = str(rt.classOf(mat))
        except Exception:
            cls_name = ""
        if "corona" in cls_name.lower():
            if cls_name not in corona_mats:
                corona_mats.append(cls_name)
        try:
            sub_t = int(rt.getNumSubTexmaps(mat))
        except Exception:
            sub_t = 0
        for idx in range(1, sub_t + 1):
            try:
                _visit_tex(rt.getSubTexmap(mat, idx))
            except Exception:
                pass

    if corona_mats:
        warnings.append(
            f"Vantage Check: Found Corona material class(es) ({', '.join(corona_mats[:4])}); convert to V-Ray/Physical for Chaos Vantage."
        )
    if missing_maps:
        sample = ", ".join(missing_maps[:5])
        extra = f" (+{len(missing_maps) - 5} more)" if len(missing_maps) > 5 else ""
        warnings.append(f"Vantage Check: {len(missing_maps)} missing texture file(s): {sample}{extra}")

    return warnings


def convert_materials_to_active_renderer(rt: object, nodes: Sequence[object], active_renderer: str) -> str:
    """
    Safely convert merged materials to match active_renderer ('Corona' or 'VRay') when mismatched
    materials exist, using available Max/Corona/V-Ray converters without crashing if absent.
    """
    if active_renderer not in ("Corona", "VRay") or not nodes:
        return ""

    mats = _collect_node_materials(rt, nodes)
    if not mats:
        return ""

    classes = []
    for m in mats:
        try:
            classes.append(str(rt.classOf(m)))
        except Exception:
            pass

    has_vray = any("vray" in c.lower() or "v_ray" in c.lower() for c in classes)
    has_corona = any("corona" in c.lower() for c in classes)

    if active_renderer == "Corona" and not has_vray:
        return ""
    if active_renderer == "VRay" and not has_corona:
        return ""

    if active_renderer == "Corona":
        try:
            has_cc = bool(rt.execute("try (CoronaConverter != undefined) catch (false)"))
            if has_cc:
                rt.execute(
                    "CoronaConverterSuppressGui = true; "
                    "try (CoronaConverter.converterTools.convertToCorona()) catch ("
                    "try (CoronaConverter.convertScene()) catch ())"
                )
                return "Converted materials via CoronaConverter"
        except Exception:
            pass
        try:
            has_fp = bool(rt.execute("try (CoronaRenderer != undefined and CoronaRenderer.CoronaFp != undefined) catch (false)"))
            if has_fp:
                rt.execute("try (CoronaRenderer.CoronaFp.convertScene()) catch ()")
                return "Converted materials via CoronaFp"
        except Exception:
            pass
        return "Auto-Convert skipped: CoronaConverter not installed/loaded (VRay materials detected)"

    # active_renderer == "VRay"
    try:
        has_vc = bool(rt.execute("try (vrayMtlConverter != undefined) catch (false)"))
        if has_vc:
            rt.execute("try (vrayMtlConverter.convertSelected()) catch (try (vrayMtlConverter.convertScene()) catch ())")
            return "Converted materials via vrayMtlConverter"
    except Exception:
        pass
    try:
        has_sc = bool(rt.execute("try (VRaySceneConverter != undefined) catch (false)"))
        if has_sc:
            rt.execute("try (VRaySceneConverter.convertScene()) catch ()")
            return "Converted materials via VRaySceneConverter"
    except Exception:
        pass
    return "Auto-Convert skipped: V-Ray scene converter not installed/loaded (Corona materials detected)"


def _count_nodes_faces(rt: object, nodes: Sequence[object]) -> int:
    """Count total triangle/polygon faces across geometry nodes safely."""
    total = 0
    for node in nodes:
        try:
            if rt.superClassOf(node) != rt.GeometryClass:
                continue
        except Exception:
            continue
        try:
            res = rt.getPolygonCount(node)
            if res and len(res) >= 1:
                total += int(res[0])
                continue
        except Exception:
            pass
        try:
            total += int(node.mesh.numfaces)
        except Exception:
            pass
    return total


def find_cached_proxy(
    block_id: str,
    proxy_cache_root: Path,
    active_renderer: str,
) -> Optional[Tuple[Path, Optional[Path], str]]:
    """
    Look up cached .cgeo (Corona) or .vrmesh (VRay) proxy in _proxy_cache/<block_id>/.
    Returns (proxy_file, mat_file_or_none, proxy_kind) or None.
    """
    if not block_id or not proxy_cache_root:
        return None
    cache_dir = proxy_cache_root / block_id
    if not cache_dir.is_dir():
        return None

    ext_order: List[Tuple[str, str]] = []
    if active_renderer == "Corona":
        ext_order = [(".cgeo", "corona")]
    elif active_renderer == "VRay":
        ext_order = [(".vrmesh", "vray")]
    else:
        ext_order = [(".cgeo", "corona"), (".vrmesh", "vray")]

    for ext, kind in ext_order:
        matches = sorted(cache_dir.glob(f"*{ext}"))
        if matches and matches[0].stat().st_size > 0:
            mats = sorted(cache_dir.glob("*.mat"))
            return matches[0], (mats[0] if mats else None), kind
    return None


def _get_system_unit_to_cm_factor(rt: object) -> float:
    """Return multiplier converting active 3ds Max system units into centimeters."""
    try:
        units_per_cm = float(rt.units.decodeValue("1cm"))
        if units_per_cm > 0.0:
            return 1.0 / units_per_cm
    except Exception:
        pass
    try:
        sys_type = str(rt.units.SystemType).lower()
        sys_scale = safe_float(getattr(rt.units, "SystemScale", 1.0), 1.0) or 1.0
        cm_map = {
            "millimeters": 0.1,
            "centimeters": 1.0,
            "meters": 100.0,
            "kilometers": 100000.0,
            "inches": 2.54,
            "feet": 30.48,
            "miles": 160934.4,
        }
        for key, mult in cm_map.items():
            if key in sys_type:
                return mult * sys_scale
    except Exception:
        pass
    return 1.0


def _compute_nodes_bbox(rt: object, nodes: Sequence[object]) -> Optional[Tuple[float, float, float, float, float, float]]:
    """Compute world-space AABB (min_x, min_y, min_z, max_x, max_y, max_z) across valid nodes."""
    valid = [n for n in nodes if rt.isValidNode(n)]
    if not valid:
        return None
    geom = [
        n for n in valid
        if rt.superClassOf(n) in (rt.GeometryClass, rt.shape) and not rt.isGroupHead(n)
    ]
    pool = geom if geom else ([n for n in valid if not rt.isGroupHead(n)] or valid)

    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    found = False
    for n in pool:
        try:
            mn = n.min
            mx = n.max
            nx0 = safe_float(mn.x, None)
            ny0 = safe_float(mn.y, None)
            nz0 = safe_float(mn.z, None)
            nx1 = safe_float(mx.x, None)
            ny1 = safe_float(mx.y, None)
            nz1 = safe_float(mx.z, None)
            if None in (nx0, ny0, nz0, nx1, ny1, nz1):
                continue
            if nx0 < min_x:
                min_x = nx0
            if ny0 < min_y:
                min_y = ny0
            if nz0 < min_z:
                min_z = nz0
            if nx1 > max_x:
                max_x = nx1
            if ny1 > max_y:
                max_y = ny1
            if nz1 > max_z:
                max_z = nz1
            found = True
        except Exception:
            pass
    if not found:
        return None
    return (min_x, min_y, min_z, max_x, max_y, max_z)


def _compute_dimensions_cm(rt: object, nodes: Sequence[object]) -> Optional[Dict[str, int]]:
    """Compute real-world bounding box dimensions (w, d, h) in centimeters."""
    bbox = _compute_nodes_bbox(rt, nodes)
    if bbox is None:
        return None
    factor = _get_system_unit_to_cm_factor(rt)
    w = int(round(max(0.0, (bbox[3] - bbox[0]) * factor)))
    d = int(round(max(0.0, (bbox[4] - bbox[1]) * factor)))
    h = int(round(max(0.0, (bbox[5] - bbox[2]) * factor)))
    if w == 0 and d == 0 and h == 0:
        return None
    return {"w": w, "d": d, "h": h}


def _collect_live_layer_names(rt: object) -> Set[str]:
    names: Set[str] = set()
    try:
        cnt = int(rt.LayerManager.count)
        for i in range(cnt):
            lyr = rt.LayerManager.getLayer(i)
            if lyr is not None:
                names.add(str(lyr.name))
    except Exception:
        pass
    return names


def _sanitize_merged_nodes(rt: object, new_nodes: Sequence[object], block_category: str) -> Tuple[List[object], int]:
    """
    Remove unwanted merged cameras, lights/suns (respecting 04* Lighting and 10_Full_Scenes exemptions),
    and unlinked empty helpers from newly merged nodes.
    """
    cat = str(block_category or "").strip()
    keep_lights = cat.startswith("04") or cat == "10_Full_Scenes"
    keep_cameras = (cat == "10_Full_Scenes")

    junk_handles: Set[int] = set()
    junk_nodes: List[object] = []
    kept_target_handles: Set[int] = set()

    def _mark_junk(node: object) -> None:
        if not rt.isValidNode(node):
            return
        try:
            h = int(node.inode.handle)
        except Exception:
            return
        if h not in junk_handles:
            junk_handles.add(h)
            junk_nodes.append(node)

    # First pass: collect targets belonging to kept cameras/lights
    for n in new_nodes:
        if not rt.isValidNode(n):
            continue
        try:
            sc = rt.superClassOf(n)
            cls_low = str(rt.classOf(n)).lower()
            is_cam = (sc == rt.camera) or ("camera" in cls_low) or ("coronacam" in cls_low)
            is_lgt = (sc == rt.light) or any(tok in cls_low for tok in ("sun", "skyportal"))
            if (is_cam and keep_cameras) or (is_lgt and keep_lights):
                tgt = getattr(n, "target", None)
                if tgt is not None and rt.isValidNode(tgt):
                    kept_target_handles.add(int(tgt.inode.handle))
        except Exception:
            pass

    # Second pass: identify junk cameras, lights, and unlinked empty helpers
    for n in new_nodes:
        if not rt.isValidNode(n):
            continue
        try:
            h = int(n.inode.handle)
            sc = rt.superClassOf(n)
            cls_low = str(rt.classOf(n)).lower()
            is_cam = (sc == rt.camera) or ("camera" in cls_low) or ("coronacam" in cls_low)
            is_lgt = (sc == rt.light) or any(tok in cls_low for tok in ("sun", "skyportal"))

            if is_cam and not keep_cameras:
                _mark_junk(n)
                tgt = getattr(n, "target", None)
                if tgt is not None and rt.isValidNode(tgt):
                    _mark_junk(tgt)
                continue

            if is_lgt and not keep_lights:
                _mark_junk(n)
                tgt = getattr(n, "target", None)
                if tgt is not None and rt.isValidNode(tgt):
                    _mark_junk(tgt)
                continue

            if sc == rt.helper:
                is_tgt = "targetobject" in cls_low
                if is_tgt:
                    if h not in kept_target_handles:
                        _mark_junk(n)
                    continue
                if rt.isGroupHead(n) or rt.isGroupMember(n):
                    continue
                has_children = len(list(n.children)) > 0
                has_parent = getattr(n, "parent", None) is not None
                if not has_children and not has_parent:
                    _mark_junk(n)
        except Exception:
            pass

    removed = 0
    for jn in junk_nodes:
        try:
            if rt.isValidNode(jn):
                rt.delete(jn)
                removed += 1
        except Exception:
            pass

    surviving = [n for n in new_nodes if rt.isValidNode(n)]
    return surviving, removed


def _cleanup_empty_new_layers(rt: object, pre_layer_names: Set[str], keep_layer_name: str = "") -> int:
    """Delete any newly imported layers that are completely empty (never touches layer 0)."""
    removed = 0
    try:
        cnt = int(rt.LayerManager.count)
        for i in range(cnt - 1, 0, -1):
            lyr = rt.LayerManager.getLayer(i)
            if lyr is None:
                continue
            lname = str(lyr.name)
            if lname in pre_layer_names or (keep_layer_name and lname == keep_layer_name):
                continue
            try:
                if rt.LayerManager.deleteLayerByName(lname):
                    removed += 1
            except Exception:
                pass
    except Exception:
        pass
    return removed


def _apply_bottom_center_pivot(rt: object, target_nodes: Sequence[object], bbox_nodes: Sequence[object]) -> Optional[object]:
    """Place pivot at [center_x, center_y, min_z] of bbox_nodes onto target_nodes."""
    bbox = _compute_nodes_bbox(rt, bbox_nodes)
    if bbox is None:
        return None
    pivot_pt = rt.Point3((bbox[0] + bbox[3]) * 0.5, (bbox[1] + bbox[4]) * 0.5, bbox[2])
    for n in target_nodes:
        try:
            if rt.isValidNode(n):
                n.pivot = pivot_pt
        except Exception:
            pass
    return pivot_pt


def _assign_nodes_to_category_layer(rt: object, nodes: Sequence[object], block_category: str) -> str:
    """Create Lib_<category> layer if absent and move all nodes into it."""
    safe_cat = re.sub(r"[^A-Za-z0-9_]+", "_", str(block_category or "Uncategorized").strip()).strip("_") or "Uncategorized"
    layer_name = f"Lib_{safe_cat}"
    try:
        lyr = rt.LayerManager.getLayerFromName(layer_name)
        if lyr is None:
            lyr = rt.LayerManager.newLayerFromName(layer_name)
        if lyr is not None:
            for n in nodes:
                if rt.isValidNode(n):
                    lyr.addNode(n)
    except Exception:
        pass
    return layer_name


def _activate_smart_place_tool(rt: object) -> bool:
    """Activate 3ds Max interactive 'Select and Place' tool (or safely fall back to Move)."""
    try:
        rt.macros.run("Tools", "Place")
        return True
    except Exception:
        pass
    try:
        rt.actionMan.executeAction(0, "40806")
        return True
    except Exception:
        pass
    try:
        rt.toolMode.Move()
    except Exception:
        pass
    return False


def merge_cached_proxy_in_max(
    proxy_file: Path,
    mat_file: Optional[Path],
    proxy_kind: str,
    block_name: str,
    asset_root_dir: Optional[Path] = None,
    auto_add_map_paths: bool = True,
    copy_textures_to_project: bool = False,
    block_category: str = "",
    bottom_center_pivot: bool = True,
    auto_assign_layer: bool = True,
    smart_place_after_merge: bool = False,
    auto_check_unit_scale: bool = True,
) -> dict:
    """Load a cached .cgeo or .vrmesh proxy into the active 3ds Max scene cleanly."""
    try:
        import pymxs  # type: ignore
        from pymxs import runtime as rt  # type: ignore
    except ImportError as exc:
        raise RuntimeError("pymxs is only available when running inside 3ds Max.") from exc

    added_paths = 0
    copied_textures = 0
    project_maps_dir: Optional[Path] = None

    tex_dirs: List[Path] = [proxy_file.parent]
    if asset_root_dir is not None and asset_root_dir.is_dir():
        for d in collect_texture_dirs(asset_root_dir):
            if d not in tex_dirs:
                tex_dirs.append(d)

    if auto_add_map_paths and tex_dirs:
        added_paths = _add_map_paths_in_max(rt, tex_dirs)
    if copy_textures_to_project and tex_dirs:
        project_maps_dir, copied_textures = _copy_textures_to_project_maps(rt, tex_dirs)

    proxy_name = sanitize_group_name(block_name) + "_Proxy"
    layer_name = ""
    proxy_node = None
    with pymxs.undo(True, "Merge Library Proxy"):
        if proxy_kind == "corona":
            proxy_node = rt.CProxy(name=proxy_name)
            proxy_node.filename = str(proxy_file)
        elif proxy_kind == "vray":
            proxy_node = rt.VRayProxy(name=proxy_name)
            try:
                proxy_node.fileName = str(proxy_file)
            except Exception:
                proxy_node.filename = str(proxy_file)

        if proxy_node is None:
            raise RuntimeError(f"Failed to instantiate {proxy_kind} proxy node.")

        if mat_file is not None and mat_file.is_file():
            try:
                mlib = rt.loadTempMaterialLibrary(str(mat_file))
                if mlib is not None and len(mlib) > 0:
                    proxy_node.material = mlib[0]
            except Exception:
                pass

        if bottom_center_pivot:
            _apply_bottom_center_pivot(rt, [proxy_node], [proxy_node])
        if auto_assign_layer and block_category:
            layer_name = _assign_nodes_to_category_layer(rt, [proxy_node], block_category)

        rt.clearSelection()
        rt.select(proxy_node)

    rt.redrawViews()
    if smart_place_after_merge:
        _activate_smart_place_tool(rt)
    return {
        "merged_count": 1,
        "grouped_name": str(proxy_node.name),
        "added_map_paths": added_paths,
        "copied_textures": copied_textures,
        "project_maps_dir": str(project_maps_dir) if project_maps_dir else "",
        "proxy_used": str(proxy_file),
        "converted_msg": "",
        "warnings": [],
        "total_faces": 0,
        "poly_count": 0,
        "dimensions_cm": None,
        "layer_name": layer_name,
    }


def _export_nodes_to_proxy(
    rt: object,
    nodes: Sequence[object],
    block_id: str,
    block_name: str,
    proxy_cache_root: Path,
    active_renderer: str,
) -> Optional[Path]:
    """
    Export merged geometry nodes to a cached .cgeo (Corona) or .vrmesh (VRay) proxy
    and replace the merged nodes with the proxy in-scene if export succeeds.
    """
    if not block_id or active_renderer not in ("Corona", "VRay"):
        return None

    geom_nodes = []
    for n in nodes:
        try:
            if rt.superClassOf(n) == rt.GeometryClass:
                geom_nodes.append(n)
        except Exception:
            pass
    if not geom_nodes:
        return None

    safe_name = sanitize_group_name(block_name)
    cache_dir = proxy_cache_root / block_id
    cache_dir.mkdir(parents=True, exist_ok=True)
    mat_path = cache_dir / f"{safe_name}.mat"

    rt.clearSelection()
    rt.select(geom_nodes)

    if active_renderer == "VRay":
        proxy_path = cache_dir / f"{safe_name}.vrmesh"
        try:
            pre_handles = {int(o.inode.handle) for o in rt.objects}
            rt.vrayMeshExport(
                meshFile=str(proxy_path),
                exportMultiple=False,
                autoCreateProxies=True,
                animation=False,
            )
            if proxy_path.is_file() and proxy_path.stat().st_size > 0:
                new_proxies = [
                    o for o in rt.objects
                    if int(o.inode.handle) not in pre_handles
                ]
                if new_proxies and getattr(new_proxies[0], "material", None) is not None:
                    try:
                        mlib = rt.materialLibrary(new_proxies[0].material)
                        rt.saveTempMaterialLibrary(mlib, str(mat_path))
                    except Exception:
                        pass
                return proxy_path
        except Exception:
            return None

    elif active_renderer == "Corona":
        proxy_path = cache_dir / f"{safe_name}.cgeo"
        try:
            has_exporter = bool(rt.execute("try (CProxyExporter != undefined) catch (false)"))
            if has_exporter:
                # Save material from first valid geometry node as fallback material library
                first_mat = None
                for gn in geom_nodes:
                    if getattr(gn, "material", None) is not None:
                        first_mat = gn.material
                        break
                ok = rt.CProxyExporter.exportSelected(str(proxy_path))
                if ok and proxy_path.is_file() and proxy_path.stat().st_size > 0:
                    if first_mat is not None:
                        try:
                            rt.saveTempMaterialLibrary(rt.materialLibrary(first_mat), str(mat_path))
                        except Exception:
                            pass
                    # Replace merged nodes with CProxy pointing to exported .cgeo
                    pnode = rt.CProxy(name=f"{safe_name}_Proxy")
                    pnode.filename = str(proxy_path)
                    if first_mat is not None:
                        pnode.material = first_mat
                    for old_n in list(nodes):
                        try:
                            if rt.isValidNode(old_n):
                                rt.delete(old_n)
                        except Exception:
                            pass
                    rt.clearSelection()
                    rt.select(pnode)
                    return proxy_path
        except Exception:
            return None

    return None


def clear_proxy_cache(proxy_cache_root: Path) -> int:
    """Delete all cached proxy directories under _proxy_cache."""
    removed = 0
    if not proxy_cache_root.is_dir():
        return 0
    for entry in list(proxy_cache_root.iterdir()):
        try:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _clone_nodes_undoable(
    pymxs_mod: object,
    rt: object,
    src_nodes: Sequence[object],
    clone_type_name: str = "copy",
) -> List[object]:
    """Clone nodes via maxOps.cloneNodes so node creation is recorded on the 3ds Max Undo Stack."""
    valid_src = [n for n in src_nodes if rt.isValidNode(n)]
    if not valid_src:
        return []
    ok_clone, cloned_arr = rt.maxOps.cloneNodes(
        valid_src,
        cloneType=rt.name(clone_type_name),
        newNodes=pymxs_mod.byref(None),
    )
    if not ok_clone or cloned_arr is None:
        return []
    return [c for c in cloned_arr if rt.isValidNode(c)]


def _delete_nodes_safely(rt: object, nodes: Sequence[object]) -> None:
    """Safely delete unique valid nodes without failing on already-removed group children."""
    seen: Set[int] = set()
    for n in nodes:
        try:
            if n is not None and rt.isValidNode(n):
                h = int(n.inode.handle)
                if h not in seen:
                    seen.add(h)
                    rt.delete(n)
        except Exception:
            pass


def _find_top_level_nodes(rt: object, nodes: Sequence[object]) -> List[object]:
    valid = [n for n in nodes if rt.isValidNode(n)]
    handle_set: Set[int] = set()
    for n in valid:
        try:
            handle_set.add(int(n.inode.handle))
        except Exception:
            pass
    top_nodes = [
        n for n in valid
        if getattr(n, "parent", None) is None
        or (rt.isValidNode(n.parent) and int(n.parent.inode.handle) not in handle_set)
    ]
    return top_nodes if top_nodes else valid


def _finalize_cloned_block(
    rt: object,
    cloned_nodes: List[object],
    block_name: str,
    block_category: str,
    auto_group: bool,
    force_single_group: bool,
    proxy_used: str,
    bottom_center_pivot: bool,
    auto_assign_layer: bool,
) -> Tuple[List[object], List[object], str, str]:
    """Group (optional), apply Bottom-Center Pivot, and assign Category Layer on cloned undo-tracked nodes."""
    top_nodes = _find_top_level_nodes(rt, cloned_nodes)
    grouped_name = ""
    root_nodes: List[object] = list(top_nodes)

    # Prefer existing single GroupHead if source .max already contained a unified group
    has_single_root = len(top_nodes) == 1
    should_group = (
        (auto_group and not (has_single_root and rt.isGroupHead(top_nodes[0])))
        or (force_single_group and len(top_nodes) > 1)
    ) and not proxy_used

    if should_group and top_nodes:
        grp_name = sanitize_group_name(block_name)
        try:
            grp = rt.group(top_nodes, name=grp_name)
            if grp is not None and rt.isValidNode(grp):
                grouped_name = str(grp.name)
                root_nodes = [grp]
                if grp not in cloned_nodes:
                    cloned_nodes.append(grp)
        except Exception:
            root_nodes = top_nodes
    elif has_single_root and rt.isGroupHead(top_nodes[0]):
        grouped_name = str(top_nodes[0].name)

    if bottom_center_pivot and root_nodes:
        _apply_bottom_center_pivot(rt, root_nodes, cloned_nodes)

    layer_name = ""
    if auto_assign_layer and cloned_nodes and block_category:
        layer_name = _assign_nodes_to_category_layer(rt, cloned_nodes, block_category)

    return root_nodes, cloned_nodes, grouped_name, layer_name


def _check_and_fix_unit_scale(rt, nodes: List[object], block_category: str = "") -> str:
    """
    Detect obvious 10x/100x unit-scale mismatches (e.g., mm/m imported into cm scene)
    for furniture/decor blocks and rescale non-scene blocks cleanly.
    """
    if not nodes or str(block_category).startswith("10_"):
        return ""
    dims_cm = _compute_dimensions_cm(rt, nodes)
    if not dims_cm:
        return ""
    dim_vals = [safe_float(dims_cm.get(k), 0.0) or 0.0 for k in ("w", "d", "h")]
    max_cm = max(dim_vals) if dim_vals else 0.0
    if max_cm <= 0.0:
        return ""
    scale_factor = 1.0
    note = ""
    if max_cm > 2500.0:
        scale_factor = 0.1 if max_cm < 12000.0 else 0.01
        note = f"Unit scale auto-adjusted x{scale_factor:g} (oversized {max_cm:.0f}cm)"
    elif max_cm > 0.0 and max_cm < 12.0 and not str(block_category).startswith("05_"):
        scale_factor = 10.0 if max_cm >= 1.5 else 100.0
        note = f"Unit scale auto-adjusted x{scale_factor:g} (undersized {max_cm:.1f}cm)"
    if scale_factor == 1.0:
        return ""

    bbox = _compute_nodes_bbox(rt, nodes)
    pivot = rt.Point3((bbox[0] + bbox[3]) * 0.5, (bbox[1] + bbox[4]) * 0.5, bbox[2]) if bbox else rt.Point3(0, 0, 0)
    top_nodes = [n for n in nodes if rt.isValidNode(n) and (getattr(n, "parent", None) is None or n.parent not in nodes)]
    for n in top_nodes:
        try:
            pos = n.pos
            n.scale = rt.Point3(n.scale.x * scale_factor, n.scale.y * scale_factor, n.scale.z * scale_factor)
            n.pos = rt.Point3(
                pivot.x + (pos.x - pivot.x) * scale_factor,
                pivot.y + (pos.y - pivot.y) * scale_factor,
                pivot.z + (pos.z - pivot.z) * scale_factor,
            )
        except Exception:
            pass
    return note


def _merge_and_prepare_temp(
    rt: object,
    max_file: Path,
    block_name: str,
    asset_root_dir: Path,
    auto_add_map_paths: bool = True,
    copy_textures_to_project: bool = False,
    block_id: str = "",
    block_category: str = "",
    proxy_cache_root: Optional[Path] = None,
    auto_convert_materials: bool = False,
    vantage_ready_check: bool = False,
    auto_proxy: bool = False,
    proxy_face_threshold: int = 150000,
    clean_merged_block: bool = True,
    auto_check_unit_scale: bool = True,
) -> dict:
    """
    Phase A (intended to run inside `with pymxs.undo(False):`):
    Merge .max into temporary ungrouped nodes, sanitize cameras/lights/helpers,
    convert materials, compute dimensions & poly count, and optionally convert to proxy.
    """
    if not max_file.is_file():
        raise FileNotFoundError(f".max file not found: {max_file}")

    texture_dirs = collect_texture_dirs(asset_root_dir)
    if max_file.parent not in texture_dirs and any(
        p.suffix.lower() in TEXTURE_EXTS for p in max_file.parent.iterdir() if p.is_file()
    ):
        texture_dirs.append(max_file.parent)

    added_paths = 0
    copied_textures = 0
    project_maps_dir: Optional[Path] = None

    if auto_add_map_paths and texture_dirs:
        added_paths = _add_map_paths_in_max(rt, texture_dirs)

    if copy_textures_to_project and texture_dirs:
        project_maps_dir, copied_textures = _copy_textures_to_project_maps(rt, texture_dirs)

    pre_handles: Set[int] = set()
    for obj in rt.objects:
        try:
            pre_handles.add(int(obj.inode.handle))
        except Exception:
            pass
    pre_layer_names = _collect_live_layer_names(rt)

    ok = rt.mergeMAXFile(
        str(max_file),
        rt.name("autoRenameDups"),
        rt.name("useMergedMtlDups"),
        quiet=True,
    )
    if not ok:
        raise RuntimeError(f"3ds Max mergeMAXFile returned false for: {max_file}")

    temp_nodes = []
    for obj in rt.objects:
        try:
            if int(obj.inode.handle) not in pre_handles:
                temp_nodes.append(obj)
        except Exception:
            pass

    sanitized_removed = 0
    if clean_merged_block and temp_nodes:
        temp_nodes, sanitized_removed = _sanitize_merged_nodes(rt, temp_nodes, block_category)

    active_renderer = detect_active_renderer()
    converted_msg = ""
    if auto_convert_materials and temp_nodes:
        converted_msg = convert_materials_to_active_renderer(rt, temp_nodes, active_renderer)

    warnings: List[str] = []
    if auto_check_unit_scale and temp_nodes:
        unit_note = _check_and_fix_unit_scale(rt, temp_nodes, block_category)
        if unit_note:
            warnings.append(unit_note)
    if vantage_ready_check and temp_nodes:
        warnings.extend(check_vantage_compatibility(rt, temp_nodes))

    total_faces = safe_int(_count_nodes_faces(rt, temp_nodes) if temp_nodes else 0, 0)
    dimensions_cm = _compute_dimensions_cm(rt, temp_nodes) if temp_nodes else None

    proxy_used = ""
    if (
        auto_proxy
        and proxy_cache_root is not None
        and block_id
        and temp_nodes
        and total_faces > max(1000, safe_int(proxy_face_threshold, 150000))
    ):
        exported_proxy = _export_nodes_to_proxy(
            rt=rt,
            nodes=temp_nodes,
            block_id=block_id,
            block_name=block_name,
            proxy_cache_root=proxy_cache_root,
            active_renderer=active_renderer,
        )
        if exported_proxy is not None:
            proxy_used = str(exported_proxy)
            temp_nodes = [
                obj for obj in rt.objects
                if int(obj.inode.handle) not in pre_handles
            ]

    return {
        "added_map_paths": added_paths,
        "copied_textures": copied_textures,
        "project_maps_dir": str(project_maps_dir) if project_maps_dir else "",
        "converted_msg": converted_msg,
        "warnings": warnings,
        "proxy_used": proxy_used,
        "total_faces": total_faces,
        "poly_count": total_faces,
        "dimensions_cm": dimensions_cm,
        "sanitized_removed": sanitized_removed,
        "_temp_nodes": [n for n in temp_nodes if rt.isValidNode(n)],
        "_pre_layer_names": pre_layer_names,
    }


def merge_into_3ds_max(
    max_file: Path,
    block_name: str,
    asset_root_dir: Path,
    auto_group: bool = True,
    auto_add_map_paths: bool = True,
    copy_textures_to_project: bool = False,
    block_id: str = "",
    proxy_cache_root: Optional[Path] = None,
    auto_convert_materials: bool = False,
    vantage_ready_check: bool = False,
    auto_proxy: bool = False,
    proxy_face_threshold: int = 150000,
    block_category: str = "",
    clean_merged_block: bool = True,
    bottom_center_pivot: bool = True,
    auto_assign_layer: bool = True,
    smart_place_after_merge: bool = False,
    auto_check_unit_scale: bool = True,
) -> dict:
    """
    Merge max_file with full Ctrl+Z Undo support:
      Phase A (undo False): merge into temporary nodes, sanitize, convert materials, measure dims/polys.
      Phase B (undo True):  clone temp nodes via cloneNodes, group, set Bottom-Center Pivot & Category Layer.
      Phase C (undo False): delete temporary merged nodes and empty imported layers.
    """
    try:
        import pymxs  # type: ignore
        from pymxs import runtime as rt  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "pymxs is only available when running inside 3ds Max."
        ) from exc

    with pymxs.undo(False):
        prep = _merge_and_prepare_temp(
            rt=rt,
            max_file=max_file,
            block_name=block_name,
            asset_root_dir=asset_root_dir,
            auto_add_map_paths=auto_add_map_paths,
            copy_textures_to_project=copy_textures_to_project,
            block_id=block_id,
            block_category=block_category,
            proxy_cache_root=proxy_cache_root,
            auto_convert_materials=auto_convert_materials,
            vantage_ready_check=vantage_ready_check,
            auto_proxy=auto_proxy,
            proxy_face_threshold=proxy_face_threshold,
            clean_merged_block=clean_merged_block,
            auto_check_unit_scale=auto_check_unit_scale,
        )

    temp_nodes: List[object] = list(prep.pop("_temp_nodes", []))
    pre_layer_names: Set[str] = set(prep.pop("_pre_layer_names", set()))
    grouped_name = ""
    layer_name = ""
    final_count = 0

    try:
        with pymxs.undo(True, "Merge Library Block"):
            cloned = _clone_nodes_undoable(pymxs, rt, temp_nodes, clone_type_name="copy")
            if not cloned and temp_nodes:
                raise RuntimeError("cloneNodes returned no nodes after merge.")
            root_nodes, all_cloned, grouped_name, layer_name = _finalize_cloned_block(
                rt=rt,
                cloned_nodes=cloned,
                block_name=block_name,
                block_category=block_category,
                auto_group=auto_group,
                force_single_group=False,
                proxy_used=prep.get("proxy_used", ""),
                bottom_center_pivot=bottom_center_pivot,
                auto_assign_layer=auto_assign_layer,
            )
            final_count = len([n for n in all_cloned if rt.isValidNode(n) and not rt.isGroupHead(n)]) or len(all_cloned)
            if root_nodes:
                rt.clearSelection()
                rt.select(root_nodes if len(root_nodes) == 1 else all_cloned)
    finally:
        with pymxs.undo(False):
            _delete_nodes_safely(rt, temp_nodes)
            empty_layers_removed = (
                _cleanup_empty_new_layers(rt, pre_layer_names, keep_layer_name=layer_name)
                if clean_merged_block
                else 0
            )

    rt.redrawViews()
    if smart_place_after_merge and final_count > 0:
        _activate_smart_place_tool(rt)

    prep["merged_count"] = final_count
    prep["grouped_name"] = grouped_name
    prep["layer_name"] = layer_name
    prep["empty_layers_removed"] = empty_layers_removed
    return prep


def _outermost_target_root(rt: object, node: object) -> object:
    cur = node
    seen: Set[int] = set()
    while cur is not None and rt.isValidNode(cur):
        h = int(cur.inode.handle)
        if h in seen:
            break
        seen.add(h)
        parent = getattr(cur, "parent", None)
        if parent is not None and rt.isValidNode(parent) and (rt.isGroupMember(cur) or rt.isGroupHead(parent)):
            cur = parent
            continue
        break
    return cur


def _collect_node_subtree(rt: object, root_node: object) -> List[object]:
    out: List[object] = []
    seen: Set[int] = set()
    stack = [root_node]
    while stack:
        cur = stack.pop(0)
        if cur is None or not rt.isValidNode(cur):
            continue
        h = int(cur.inode.handle)
        if h in seen:
            continue
        seen.add(h)
        out.append(cur)
        try:
            for ch in cur.children:
                stack.append(ch)
        except Exception:
            pass
    return out


def replace_selected_in_3ds_max(
    max_file: Path,
    block_name: str,
    asset_root_dir: Path,
    block_category: str = "",
    auto_group: bool = True,
    auto_add_map_paths: bool = True,
    copy_textures_to_project: bool = False,
    block_id: str = "",
    proxy_cache_root: Optional[Path] = None,
    auto_convert_materials: bool = False,
    vantage_ready_check: bool = False,
    auto_proxy: bool = False,
    proxy_face_threshold: int = 150000,
    clean_merged_block: bool = True,
    auto_assign_layer: bool = True,
    auto_check_unit_scale: bool = True,
) -> dict:
    """
    Replace all selected object(s)/group(s) with full single-step Ctrl+Z Undo:
      Phase A (undo False): merge into temporary ungrouped nodes, sanitize, convert materials, measure.
      Phase B (undo True):  clone temp_nodes -> group/pivot/layer -> instance for multi-targets ->
                            position & Z-rotate -> delete old target nodes -> select new nodes.
      Phase C (undo False): delete temporary nodes and empty imported layers.
    """
    try:
        import pymxs  # type: ignore
        from pymxs import runtime as rt  # type: ignore
    except ImportError as exc:
        raise RuntimeError("pymxs is only available when running inside 3ds Max.") from exc

    raw_sel = [n for n in rt.selection if rt.isValidNode(n)]
    if not raw_sel:
        raise ValueError("No objects selected in the 3ds Max scene to replace.")

    targets: List[Tuple[Tuple[float, float, float], float, List[object]]] = []
    seen_roots: Set[int] = set()
    for node in raw_sel:
        t_root = _outermost_target_root(rt, node)
        try:
            rh = int(t_root.inode.handle)
        except Exception:
            continue
        if rh in seen_roots:
            continue
        seen_roots.add(rh)
        subtree = _collect_node_subtree(rt, t_root)
        bbox = _compute_nodes_bbox(rt, subtree)
        if bbox is not None:
            pos_bc = ((bbox[0] + bbox[3]) * 0.5, (bbox[1] + bbox[4]) * 0.5, bbox[2])
        else:
            p = t_root.pos
            pos_bc = (float(p.x), float(p.y), float(p.z))
        try:
            z_rot = float(rt.quatToEuler(t_root.transform.rotationPart).z)
        except Exception:
            z_rot = 0.0
        targets.append((pos_bc, z_rot, subtree))

    if not targets:
        raise ValueError("Could not resolve valid target objects from selection.")

    # Phase A: Merge and prepare temporary nodes outside Undo Stack
    with pymxs.undo(False):
        prep = _merge_and_prepare_temp(
            rt=rt,
            max_file=max_file,
            block_name=block_name,
            asset_root_dir=asset_root_dir,
            auto_add_map_paths=auto_add_map_paths,
            copy_textures_to_project=copy_textures_to_project,
            block_id=block_id,
            block_category=block_category,
            proxy_cache_root=proxy_cache_root,
            auto_convert_materials=auto_convert_materials,
            vantage_ready_check=vantage_ready_check,
            auto_proxy=auto_proxy,
            proxy_face_threshold=proxy_face_threshold,
            clean_merged_block=clean_merged_block,
            auto_check_unit_scale=auto_check_unit_scale,
        )

    temp_nodes: List[object] = list(prep.pop("_temp_nodes", []))
    pre_layer_names: Set[str] = set(prep.pop("_pre_layer_names", set()))
    grouped_name = ""
    layer_name = ""

    # Phase B: Clone via cloneNodes (undo-tracked), finalize, instance, transform, delete old targets
    try:
        with pymxs.undo(True, "Replace Library Block"):
            cloned_master = _clone_nodes_undoable(pymxs, rt, temp_nodes, clone_type_name="copy")
            if not cloned_master:
                raise RuntimeError("Merged block produced no clonable objects.")

            master_roots, master_all, grouped_name, layer_name = _finalize_cloned_block(
                rt=rt,
                cloned_nodes=cloned_master,
                block_name=block_name,
                block_category=block_category,
                auto_group=auto_group,
                force_single_group=True,
                proxy_used=prep.get("proxy_used", ""),
                bottom_center_pivot=True,
                auto_assign_layer=auto_assign_layer,
            )
            if not master_roots:
                raise RuntimeError("Failed to resolve root node for cloned replacement block.")

            master_root = master_roots[0]
            if len(master_roots) > 1:
                try:
                    grp = rt.group(master_roots, name=sanitize_group_name(block_name))
                    if grp is not None and rt.isValidNode(grp):
                        master_root = grp
                        grouped_name = str(grp.name)
                        if grp not in master_all:
                            master_all.append(grp)
                        _apply_bottom_center_pivot(rt, [master_root], master_all)
                        if auto_assign_layer and block_category:
                            layer_name = _assign_nodes_to_category_layer(rt, [master_root], block_category)
                except Exception:
                    pass

            master_tree = _collect_node_subtree(rt, master_root)
            placed_roots: List[object] = [master_root]

            for _k in range(1, len(targets)):
                cloned_inst = _clone_nodes_undoable(pymxs, rt, master_tree, clone_type_name="instance")
                if not cloned_inst:
                    continue
                if auto_assign_layer and block_category:
                    _assign_nodes_to_category_layer(rt, cloned_inst, block_category)
                c_tops = _find_top_level_nodes(rt, cloned_inst)
                c_root = next(
                    (c for c in c_tops if rt.isGroupHead(c)),
                    c_tops[0] if c_tops else None,
                )
                if c_root is not None:
                    placed_roots.append(c_root)

            for inst_root, (pos_bc, z_rot, _old_sub) in zip(placed_roots, targets):
                try:
                    if abs(z_rot) > 1e-4:
                        rt.rotate(inst_root, rt.EulerAngles(0.0, 0.0, z_rot))
                    inst_root.pos = rt.Point3(pos_bc[0], pos_bc[1], pos_bc[2])
                except Exception:
                    pass

            old_nodes_to_delete: List[object] = []
            for _pos_bc, _z_rot, old_sub in targets:
                old_nodes_to_delete.extend(old_sub)
            _delete_nodes_safely(rt, old_nodes_to_delete)

            rt.clearSelection()
            rt.select(placed_roots)
    finally:
        # Phase C: Delete temporary un-tracked mergeMAXFile nodes and any empty layers outside Undo
        with pymxs.undo(False):
            _delete_nodes_safely(rt, temp_nodes)
            empty_layers_removed = (
                _cleanup_empty_new_layers(rt, pre_layer_names, keep_layer_name=layer_name)
                if clean_merged_block
                else 0
            )

    rt.redrawViews()
    prep["merged_count"] = len(placed_roots)
    prep["grouped_name"] = grouped_name
    prep["layer_name"] = layer_name
    prep["empty_layers_removed"] = empty_layers_removed
    prep["replaced_count"] = len(targets)
    return prep


def resolve_block_max_candidates(
    block: dict,
    library_root: Path,
    extracted_cache_root: Path,
    custom_extractor: str = "",
    choose_callback: Optional[Callable[[List[Path]], Optional[Path]]] = None,
) -> Tuple[Optional[Path], Path]:
    """
    Resolve (chosen_max_file, asset_root_dir) for an archive or max_folder block.
    If multiple .max files exist and choose_callback is provided, asks user to choose.
    """
    entry_type = block.get("entry_type", "archive")
    if entry_type == "archive":
        archive_abs = library_root / block["archive_path"]
        asset_root = ensure_extracted(
            block_id=block["id"],
            archive_path=archive_abs,
            extracted_cache_root=extracted_cache_root,
            custom_extractor=custom_extractor,
        )
        candidates = find_max_files(asset_root)
    else:
        folder_rel = block.get("folder_path") or str(Path(block["archive_path"]).parent)
        asset_root = library_root / folder_rel
        primary_max = library_root / block["archive_path"]
        candidates = find_max_files(asset_root)
        if primary_max.is_file() and primary_max not in candidates:
            candidates.insert(0, primary_max)
        elif primary_max.is_file() and candidates and candidates[0] != primary_max:
            candidates.remove(primary_max)
            candidates.insert(0, primary_max)

    if not candidates:
        raise FileNotFoundError(f"No .max files found inside: {asset_root}")

    if len(candidates) == 1:
        return candidates[0], asset_root

    if choose_callback is not None:
        chosen = choose_callback(candidates)
        return chosen, asset_root

    return candidates[0], asset_root


def clear_extracted_cache(extracted_cache_root: Path) -> int:
    """Delete all cached extracted block directories under _extracted_cache."""
    removed = 0
    if not extracted_cache_root.is_dir():
        return 0
    for entry in list(extracted_cache_root.iterdir()):
        try:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError:
            pass
    return removed
