"""
maintenance_manager.py
Storage & Cache Audit + Library Doctor (Health Check & Auto-Repair)
for 3D Block Library plugin. Pure Python stdlib (zero hardcoded paths).
Safe to invoke from background worker threads (QThreadPool).
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

PROTECTED_JSON_NAMES = {
    "library_index.json",
    "assets_index.json",
    "telegram_cloud_index.json",
    "collections.json",
    "shared_collections.json",
    "settings.json",
    "tg_config.json",
    "tg_state.json",
    "team_config.json",
    "local_dedup_cache.json",
    "color_palette_cache.json",
}

BACKUP_GLOB_PATTERNS = (
    "*.before_*.json",
    "*.before_*.*",
    "*_undo.json",
    "*.backup.*",
)


def _load_json_safe(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _resolve_rel_path(rel_or_abs: str, library_root: Path, plugin_dir: Path) -> Optional[Path]:
    raw = str(rel_or_abs or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if p.is_absolute():
        return p
    cand_lib = library_root / raw
    if cand_lib.exists():
        return cand_lib
    cand_plug = plugin_dir / raw
    if cand_plug.exists():
        return cand_plug
    return cand_lib


def _norm_key(path: Path) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except Exception:
        return str(path).lower().replace("/", "\\")


def _dir_stats(path: Path) -> Tuple[int, int]:
    if not path.exists() or not path.is_dir():
        return 0, 0
    file_cnt = 0
    total_bytes = 0
    for root, _, files in os.walk(str(path)):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                total_bytes += os.path.getsize(fp)
                file_cnt += 1
            except OSError:
                pass
    return file_cnt, total_bytes


def _safe_remove_file(path: Path, errors: List[str]) -> Tuple[int, int]:
    try:
        sz = path.stat().st_size if path.exists() else 0
        path.unlink()
        return 1, sz
    except Exception as exc:
        errors.append(f"{path.name}: {exc}")
        return 0, 0


def _clear_dir_contents(path: Path, errors: List[str]) -> Tuple[int, int]:
    if not path.exists() or not path.is_dir():
        return 0, 0
    removed_files = 0
    freed_bytes = 0
    for child in list(path.iterdir()):
        try:
            if child.is_dir():
                c_files, c_bytes = _dir_stats(child)
                shutil.rmtree(str(child))
                removed_files += c_files
                freed_bytes += c_bytes
            else:
                sz = child.stat().st_size
                child.unlink()
                removed_files += 1
                freed_bytes += sz
        except Exception as exc:
            errors.append(f"{child.name}: {exc}")
    return removed_files, freed_bytes


def _prune_empty_subdirs(root_dir: Path) -> None:
    if not root_dir.is_dir():
        return
    for cur_root, dirs, files in os.walk(str(root_dir), topdown=False):
        if Path(cur_root) == root_dir:
            continue
        if not dirs and not files:
            try:
                Path(cur_root).rmdir()
            except OSError:
                pass


def _collect_valid_ids_and_previews(library_root: Path, plugin_dir: Path) -> dict:
    lib_data = _load_json_safe(library_root / "library_index.json", {})
    blocks = lib_data.get("blocks", []) if isinstance(lib_data, dict) else (lib_data if isinstance(lib_data, list) else [])

    assets_data = _load_json_safe(plugin_dir / "assets_index.json", {})
    assets = assets_data.get("assets", []) if isinstance(assets_data, dict) else (assets_data if isinstance(assets_data, list) else [])

    cloud_data = _load_json_safe(plugin_dir / "telegram_cloud_index.json", {})
    cloud_blocks = cloud_data.get("blocks", []) if isinstance(cloud_data, dict) else (cloud_data if isinstance(cloud_data, list) else [])

    valid_ids: Set[str] = set()
    referenced_thumb_files: Set[str] = set()
    referenced_tg_previews: Set[str] = set()

    for rec in blocks:
        if not isinstance(rec, dict):
            continue
        bid = str(rec.get("id") or "").strip()
        if bid:
            valid_ids.add(bid)
        for pv in rec.get("preview_images") or []:
            rp = _resolve_rel_path(str(pv), library_root, plugin_dir)
            if rp is not None:
                referenced_thumb_files.add(_norm_key(rp))

    for rec in assets:
        if not isinstance(rec, dict):
            continue
        aid = str(rec.get("id") or "").strip()
        if aid:
            valid_ids.add(aid)
        for pv in rec.get("preview_images") or []:
            rp = _resolve_rel_path(str(pv), library_root, plugin_dir)
            if rp is not None:
                referenced_thumb_files.add(_norm_key(rp))

    for rec in cloud_blocks:
        if not isinstance(rec, dict):
            continue
        for key_field in ("cloud_id", "id"):
            cid = str(rec.get(key_field) or "").strip()
            if cid:
                valid_ids.add(cid)
        for pv in rec.get("preview_images") or []:
            rp = _resolve_rel_path(str(pv), library_root, plugin_dir)
            if rp is not None:
                nk = _norm_key(rp)
                referenced_tg_previews.add(nk)
                referenced_thumb_files.add(nk)

    return {
        "valid_ids": valid_ids,
        "referenced_thumb_files": referenced_thumb_files,
        "referenced_tg_previews": referenced_tg_previews,
    }


def _find_orphaned_thumbnails(library_root: Path, plugin_dir: Path, ref_info: Optional[dict] = None) -> Tuple[List[Path], int, int, int]:
    """Return (orphan_files, orphan_bytes, total_files, total_bytes)."""
    thumb_dir = plugin_dir / "_thumb_cache"
    if not thumb_dir.is_dir():
        return [], 0, 0, 0

    info = ref_info or _collect_valid_ids_and_previews(library_root, plugin_dir)
    valid_ids: Set[str] = info["valid_ids"]
    referenced_files: Set[str] = info["referenced_thumb_files"]

    orphans: List[Path] = []
    orphan_bytes = 0
    total_files = 0
    total_bytes = 0

    for item in thumb_dir.iterdir():
        if not item.is_file():
            continue
        try:
            sz = item.stat().st_size
        except OSError:
            sz = 0
        total_files += 1
        total_bytes += sz

        stem = item.stem
        nk = _norm_key(item)
        is_valid = (
            stem in valid_ids
            or (stem.startswith("asset_") and stem[6:] in valid_ids)
            or (nk in referenced_files)
        )
        if not is_valid:
            orphans.append(item)
            orphan_bytes += sz

    return orphans, orphan_bytes, total_files, total_bytes


def _find_orphaned_tg_previews(library_root: Path, plugin_dir: Path, ref_info: Optional[dict] = None) -> Tuple[List[Path], int, int, int]:
    """Return (orphan_files, orphan_bytes, total_files, total_bytes)."""
    tg_dir = plugin_dir / "_tg_previews"
    if not tg_dir.is_dir():
        return [], 0, 0, 0

    info = ref_info or _collect_valid_ids_and_previews(library_root, plugin_dir)
    referenced_tg: Set[str] = info["referenced_tg_previews"]

    orphans: List[Path] = []
    orphan_bytes = 0
    total_files = 0
    total_bytes = 0

    for root, _, files in os.walk(str(tg_dir)):
        for fn in files:
            fp = Path(root) / fn
            try:
                sz = fp.stat().st_size
            except OSError:
                sz = 0
            total_files += 1
            total_bytes += sz
            if _norm_key(fp) not in referenced_tg:
                orphans.append(fp)
                orphan_bytes += sz

    return orphans, orphan_bytes, total_files, total_bytes


def _find_old_backup_files(library_root: Path, plugin_dir: Path) -> Tuple[List[Path], int]:
    found: List[Path] = []
    seen: Set[str] = set()
    total_bytes = 0
    for search_dir in (library_root, plugin_dir):
        if not search_dir.is_dir():
            continue
        for item in search_dir.iterdir():
            if not item.is_file():
                continue
            fname_low = item.name.lower()
            if fname_low in PROTECTED_JSON_NAMES:
                continue
            if any(fnmatch.fnmatch(fname_low, pat) for pat in BACKUP_GLOB_PATTERNS):
                nk = _norm_key(item)
                if nk not in seen:
                    seen.add(nk)
                    found.append(item)
                    try:
                        total_bytes += item.stat().st_size
                    except OSError:
                        pass
    return found, total_bytes


def _find_proxy_cache_stats(library_root: Path, valid_ids: Set[str]) -> dict:
    proxy_dir = library_root / "_proxy_cache"
    total_files, total_bytes = _dir_stats(proxy_dir)
    orphan_dirs: List[Path] = []
    orphan_files = 0
    orphan_bytes = 0
    if proxy_dir.is_dir():
        for child in proxy_dir.iterdir():
            if child.is_dir() and child.name not in valid_ids:
                orphan_dirs.append(child)
                cf, cb = _dir_stats(child)
                orphan_files += cf
                orphan_bytes += cb
    return {
        "path": proxy_dir,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "orphan_dirs": orphan_dirs,
        "orphan_files": orphan_files,
        "orphan_bytes": orphan_bytes,
    }


def _fmt_cat(key: str, label: str, path_str: str, file_count: int, nbytes: int, extra_info: str = "") -> dict:
    return {
        "key": key,
        "label": label,
        "path": path_str,
        "file_count": int(file_count),
        "bytes": int(nbytes),
        "mb": round(nbytes / (1024 * 1024), 2),
        "gb": round(nbytes / (1024 * 1024 * 1024), 3),
        "extra_info": extra_info,
    }


def scan_storage_audit(
    library_root: Path,
    plugin_dir: Path,
    extracted_cache_root: Optional[Path] = None,
) -> dict:
    """Read-only storage & cache audit across 6 categories. Deletes nothing."""
    lib_root = Path(library_root)
    plug_dir = Path(plugin_dir)
    ext_dir = Path(extracted_cache_root) if extracted_cache_root else (lib_root / "_extracted_cache")

    ref_info = _collect_valid_ids_and_previews(lib_root, plug_dir)
    valid_ids = ref_info["valid_ids"]

    ext_files, ext_bytes = _dir_stats(ext_dir)
    orph_thumbs, orph_thumb_bytes, tot_thumbs, tot_thumb_bytes = _find_orphaned_thumbnails(lib_root, plug_dir, ref_info)
    orph_tg, orph_tg_bytes, tot_tg, tot_tg_bytes = _find_orphaned_tg_previews(lib_root, plug_dir, ref_info)
    proxy_info = _find_proxy_cache_stats(lib_root, valid_ids)
    backup_files, backup_bytes = _find_old_backup_files(lib_root, plug_dir)
    trash_dir = lib_root / "_97_No_Preview_To_Delete"
    trash_files, trash_bytes = _dir_stats(trash_dir)

    categories = {
        "temp_extraction": _fmt_cat(
            "temp_extraction",
            "Temp Extraction Cache (_extracted_cache)",
            str(ext_dir),
            ext_files,
            ext_bytes,
            "Safe to clear anytime (archives re-extract on demand).",
        ),
        "orphaned_thumbs": _fmt_cat(
            "orphaned_thumbs",
            "Orphaned Thumbnails (_thumb_cache)",
            str(plug_dir / "_thumb_cache"),
            len(orph_thumbs),
            orph_thumb_bytes,
            f"Total cache: {tot_thumbs} files ({tot_thumb_bytes / (1024 * 1024):.1f} MB)",
        ),
        "orphaned_tg_previews": _fmt_cat(
            "orphaned_tg_previews",
            "Orphaned Telegram Previews (_tg_previews)",
            str(plug_dir / "_tg_previews"),
            len(orph_tg),
            orph_tg_bytes,
            f"Total TG previews: {tot_tg} files ({tot_tg_bytes / (1024 * 1024):.1f} MB)",
        ),
        "proxy_cache": _fmt_cat(
            "proxy_cache",
            "Auto-Proxy Cache (_proxy_cache)",
            str(proxy_info["path"]),
            proxy_info["total_files"],
            proxy_info["total_bytes"],
            f"Orphaned proxy files: {proxy_info['orphan_files']} ({proxy_info['orphan_bytes'] / (1024 * 1024):.1f} MB)",
        ),
        "old_backups": _fmt_cat(
            "old_backups",
            "Old Backups & Undo Logs",
            f"{lib_root} / {plug_dir}",
            len(backup_files),
            backup_bytes,
            "*.before_*, *_undo.json, *.backup.*",
        ),
        "trash_folder": _fmt_cat(
            "trash_folder",
            "Trash Folder (_97_No_Preview_To_Delete)",
            str(trash_dir),
            trash_files,
            trash_bytes,
            "Excluded/deleted blocks awaiting manual review.",
        ),
    }

    reclaimable_safe_bytes = ext_bytes + orph_thumb_bytes + orph_tg_bytes
    total_bytes = sum(c["bytes"] for c in categories.values())
    total_files = sum(c["file_count"] for c in categories.values())

    return {
        "categories": categories,
        "total_bytes": total_bytes,
        "total_files": total_files,
        "reclaimable_safe_bytes": reclaimable_safe_bytes,
        "total_thumb_files": tot_thumbs,
        "total_thumb_bytes": tot_thumb_bytes,
        "total_tg_files": tot_tg,
        "total_tg_bytes": tot_tg_bytes,
    }


def clean_temp_extraction(extracted_cache_root: Path) -> dict:
    errors: List[str] = []
    removed, freed = _clear_dir_contents(Path(extracted_cache_root), errors)
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def clean_orphaned_thumbnails(library_root: Path, plugin_dir: Path) -> dict:
    orphans, _, _, _ = _find_orphaned_thumbnails(Path(library_root), Path(plugin_dir))
    errors: List[str] = []
    removed = 0
    freed = 0
    for fp in orphans:
        r, b = _safe_remove_file(fp, errors)
        removed += r
        freed += b
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def clean_all_thumbnails(plugin_dir: Path) -> dict:
    errors: List[str] = []
    removed, freed = _clear_dir_contents(Path(plugin_dir) / "_thumb_cache", errors)
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def clean_orphaned_tg_previews(library_root: Path, plugin_dir: Path) -> dict:
    orphans, _, _, _ = _find_orphaned_tg_previews(Path(library_root), Path(plugin_dir))
    errors: List[str] = []
    removed = 0
    freed = 0
    for fp in orphans:
        r, b = _safe_remove_file(fp, errors)
        removed += r
        freed += b
    _prune_empty_subdirs(Path(plugin_dir) / "_tg_previews")
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def clean_orphaned_proxies(library_root: Path, plugin_dir: Path) -> dict:
    info = _collect_valid_ids_and_previews(Path(library_root), Path(plugin_dir))
    proxy_info = _find_proxy_cache_stats(Path(library_root), info["valid_ids"])
    errors: List[str] = []
    removed = 0
    freed = 0
    for d in proxy_info["orphan_dirs"]:
        try:
            cf, cb = _dir_stats(d)
            shutil.rmtree(str(d))
            removed += cf
            freed += cb
        except Exception as exc:
            errors.append(f"{d.name}: {exc}")
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def clean_all_proxies(library_root: Path) -> dict:
    errors: List[str] = []
    removed, freed = _clear_dir_contents(Path(library_root) / "_proxy_cache", errors)
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def clean_old_backups(library_root: Path, plugin_dir: Path) -> dict:
    files, _ = _find_old_backup_files(Path(library_root), Path(plugin_dir))
    errors: List[str] = []
    removed = 0
    freed = 0
    for fp in files:
        r, b = _safe_remove_file(fp, errors)
        removed += r
        freed += b
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def empty_trash_folder(library_root: Path) -> dict:
    """Permanently delete files inside _97_No_Preview_To_Delete. Call ONLY after user confirmation."""
    errors: List[str] = []
    trash_dir = Path(library_root) / "_97_No_Preview_To_Delete"
    removed, freed = _clear_dir_contents(trash_dir, errors)
    return {"removed_files": removed, "freed_bytes": freed, "errors": errors}


def quick_safe_cleanup(
    library_root: Path,
    plugin_dir: Path,
    extracted_cache_root: Optional[Path] = None,
) -> dict:
    """Safe cleanup: clears temp extraction cache + orphaned thumbs + orphaned TG previews ONLY."""
    ext_dir = Path(extracted_cache_root) if extracted_cache_root else (Path(library_root) / "_extracted_cache")
    r1 = clean_temp_extraction(ext_dir)
    r2 = clean_orphaned_thumbnails(library_root, plugin_dir)
    r3 = clean_orphaned_tg_previews(library_root, plugin_dir)
    return {
        "removed_files": r1["removed_files"] + r2["removed_files"] + r3["removed_files"],
        "freed_bytes": r1["freed_bytes"] + r2["freed_bytes"] + r3["freed_bytes"],
        "errors": r1["errors"] + r2["errors"] + r3["errors"],
        "details": {"temp": r1, "orphaned_thumbs": r2, "orphaned_tg": r3},
    }


def _block_main_path_exists(rec: dict, library_root: Path) -> bool:
    ap = str(rec.get("archive_path") or "").strip()
    fp = str(rec.get("folder_path") or "").strip()
    if ap and (library_root / ap).exists():
        return True
    if fp and (library_root / fp).exists():
        return True
    return False


def _asset_main_path_exists(rec: dict, library_root: Path) -> bool:
    fp = str(rec.get("file_path") or "").strip()
    fld = str(rec.get("folder_path") or "").strip()
    if fp and (library_root / fp).exists():
        return True
    if fld and (library_root / fld).exists():
        return True
    return False


def _preview_is_healthy(rel_or_abs: str, library_root: Path, plugin_dir: Path) -> bool:
    rp = _resolve_rel_path(rel_or_abs, library_root, plugin_dir)
    if rp is None or not rp.is_file():
        return False
    try:
        return rp.stat().st_size > 0
    except OSError:
        return False


def run_health_check(
    library_root: Path,
    plugin_dir: Path,
    personal_collections_path: Optional[Path] = None,
    shared_collections_path: Optional[Path] = None,
) -> dict:
    """Library Doctor (Read-Only): inspect index consistency without modifying disk files."""
    lib_root = Path(library_root)
    plug_dir = Path(plugin_dir)
    pers_col_path = Path(personal_collections_path) if personal_collections_path else (plug_dir / "collections.json")
    sh_col_path = Path(shared_collections_path) if shared_collections_path else (plug_dir / "shared_collections.json")

    lib_data = _load_json_safe(lib_root / "library_index.json", {})
    blocks = lib_data.get("blocks", []) if isinstance(lib_data, dict) else []

    assets_data = _load_json_safe(plug_dir / "assets_index.json", {})
    assets = assets_data.get("assets", []) if isinstance(assets_data, dict) else []

    cloud_data = _load_json_safe(plug_dir / "telegram_cloud_index.json", {})
    cloud_blocks = cloud_data.get("blocks", []) if isinstance(cloud_data, dict) else []

    missing_block_files: List[dict] = []
    broken_block_previews: List[dict] = []
    valid_ids: Set[str] = set()

    for rec in blocks:
        if not isinstance(rec, dict):
            continue
        bid = str(rec.get("id") or "")
        if not _block_main_path_exists(rec, lib_root):
            missing_block_files.append({"id": bid, "name": rec.get("name", ""), "path": rec.get("archive_path") or rec.get("folder_path", "")})
            continue
        if bid:
            valid_ids.add(bid)
        for pv in rec.get("preview_images") or []:
            if not _preview_is_healthy(str(pv), lib_root, plug_dir):
                broken_block_previews.append({"id": bid, "name": rec.get("name", ""), "preview": str(pv)})

    missing_asset_files: List[dict] = []
    broken_asset_previews: List[dict] = []

    for rec in assets:
        if not isinstance(rec, dict):
            continue
        aid = str(rec.get("id") or "")
        if not _asset_main_path_exists(rec, lib_root):
            missing_asset_files.append({"id": aid, "name": rec.get("name", ""), "path": rec.get("file_path") or rec.get("folder_path", "")})
            continue
        if aid:
            valid_ids.add(aid)
        for pv in rec.get("preview_images") or []:
            if not _preview_is_healthy(str(pv), lib_root, plug_dir):
                broken_asset_previews.append({"id": aid, "name": rec.get("name", ""), "preview": str(pv)})

    for rec in cloud_blocks:
        if not isinstance(rec, dict):
            continue
        cid = str(rec.get("cloud_id") or rec.get("id") or "")
        if cid:
            valid_ids.add(cid)

    # Collections stale IDs
    pers_data = _load_json_safe(pers_col_path, {})
    stale_personal_favorites: List[str] = []
    stale_personal_col_refs = 0
    if isinstance(pers_data, dict):
        for fid in pers_data.get("favorites") or []:
            if str(fid) not in valid_ids:
                stale_personal_favorites.append(str(fid))
        for cname, cids in (pers_data.get("collections") or {}).items():
            for cid in cids or []:
                if str(cid) not in valid_ids:
                    stale_personal_col_refs += 1

    sh_data = _load_json_safe(sh_col_path, {})
    stale_shared_col_refs = 0
    if isinstance(sh_data, dict):
        for cname, cids in (sh_data.get("collections") or {}).items():
            for cid in cids or []:
                if str(cid) not in valid_ids:
                    stale_shared_col_refs += 1

    total_issues = (
        len(missing_block_files)
        + len(broken_block_previews)
        + len(missing_asset_files)
        + len(broken_asset_previews)
        + len(stale_personal_favorites)
        + stale_personal_col_refs
        + stale_shared_col_refs
    )

    return {
        "checked_blocks": len(blocks),
        "checked_assets": len(assets),
        "checked_cloud": len(cloud_blocks),
        "missing_block_files_count": len(missing_block_files),
        "broken_block_previews_count": len(broken_block_previews),
        "missing_asset_files_count": len(missing_asset_files),
        "broken_asset_previews_count": len(broken_asset_previews),
        "stale_personal_favorites_count": len(stale_personal_favorites),
        "stale_personal_collection_refs_count": stale_personal_col_refs,
        "stale_shared_collection_refs_count": stale_shared_col_refs,
        "total_issues": total_issues,
        "samples": {
            "missing_block_files": missing_block_files[:30],
            "broken_block_previews": broken_block_previews[:30],
            "missing_asset_files": missing_asset_files[:30],
            "broken_asset_previews": broken_asset_previews[:30],
        },
    }


def auto_repair_index(
    library_root: Path,
    plugin_dir: Path,
    personal_collections_path: Optional[Path] = None,
    shared_collections_path: Optional[Path] = None,
) -> dict:
    """
    Auto-Repair broken index references cleanly after creating timestamped backups.
    Never deletes actual user asset/archive files on disk.
    """
    lib_root = Path(library_root)
    plug_dir = Path(plugin_dir)
    pers_col_path = Path(personal_collections_path) if personal_collections_path else (plug_dir / "collections.json")
    sh_col_path = Path(shared_collections_path) if shared_collections_path else (plug_dir / "shared_collections.json")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    backups_created: List[str] = []
    removed_missing_blocks = 0
    stripped_broken_block_previews = 0
    removed_missing_assets = 0
    stripped_broken_asset_previews = 0
    pruned_collection_refs = 0

    def _make_backup(src: Path) -> None:
        if not src.is_file():
            return
        bkp = src.with_name(f"{src.stem}.before_repair_{stamp}{src.suffix}")
        shutil.copy2(str(src), str(bkp))
        backups_created.append(str(bkp))

    valid_ids: Set[str] = set()

    # 1. library_index.json
    lib_idx_path = lib_root / "library_index.json"
    lib_data = _load_json_safe(lib_idx_path, None)
    if isinstance(lib_data, dict) and isinstance(lib_data.get("blocks"), list):
        dirty_lib = False
        new_blocks = []
        for rec in lib_data["blocks"]:
            if not isinstance(rec, dict):
                continue
            if not _block_main_path_exists(rec, lib_root):
                removed_missing_blocks += 1
                dirty_lib = True
                continue
            bid = str(rec.get("id") or "")
            if bid:
                valid_ids.add(bid)
            pvs = list(rec.get("preview_images") or [])
            clean_pvs = [pv for pv in pvs if _preview_is_healthy(str(pv), lib_root, plug_dir)]
            if len(clean_pvs) != len(pvs):
                stripped_broken_block_previews += len(pvs) - len(clean_pvs)
                rec = dict(rec)
                rec["preview_images"] = clean_pvs
                dirty_lib = True
            new_blocks.append(rec)
        if dirty_lib:
            _make_backup(lib_idx_path)
            lib_data["blocks"] = new_blocks
            lib_data["total_blocks"] = len(new_blocks)
            _save_json_atomic(lib_idx_path, lib_data)

    # 2. assets_index.json
    assets_idx_path = plug_dir / "assets_index.json"
    assets_data = _load_json_safe(assets_idx_path, None)
    if isinstance(assets_data, dict) and isinstance(assets_data.get("assets"), list):
        dirty_assets = False
        new_assets = []
        for rec in assets_data["assets"]:
            if not isinstance(rec, dict):
                continue
            if not _asset_main_path_exists(rec, lib_root):
                removed_missing_assets += 1
                dirty_assets = True
                continue
            aid = str(rec.get("id") or "")
            if aid:
                valid_ids.add(aid)
            pvs = list(rec.get("preview_images") or [])
            clean_pvs = [pv for pv in pvs if _preview_is_healthy(str(pv), lib_root, plug_dir)]
            if len(clean_pvs) != len(pvs):
                stripped_broken_asset_previews += len(pvs) - len(clean_pvs)
                rec = dict(rec)
                rec["preview_images"] = clean_pvs
                dirty_assets = True
            new_assets.append(rec)
        if dirty_assets:
            _make_backup(assets_idx_path)
            assets_data["assets"] = new_assets
            _save_json_atomic(assets_idx_path, assets_data)

    # Add cloud IDs so collections containing cloud items are preserved
    cloud_data = _load_json_safe(plug_dir / "telegram_cloud_index.json", {})
    for rec in (cloud_data.get("blocks") or []) if isinstance(cloud_data, dict) else []:
        if isinstance(rec, dict):
            cid = str(rec.get("cloud_id") or rec.get("id") or "")
            if cid:
                valid_ids.add(cid)

    # 3. collections.json
    pers_data = _load_json_safe(pers_col_path, None)
    if isinstance(pers_data, dict):
        dirty_pers = False
        favs = list(pers_data.get("favorites") or [])
        clean_favs = [fid for fid in favs if str(fid) in valid_ids]
        if len(clean_favs) != len(favs):
            pruned_collection_refs += len(favs) - len(clean_favs)
            pers_data["favorites"] = clean_favs
            dirty_pers = True
        cols = pers_data.get("collections") or {}
        if isinstance(cols, dict):
            for cname, cids in list(cols.items()):
                orig_list = list(cids or [])
                clean_list = [cid for cid in orig_list if str(cid) in valid_ids]
                if len(clean_list) != len(orig_list):
                    pruned_collection_refs += len(orig_list) - len(clean_list)
                    cols[cname] = clean_list
                    dirty_pers = True
        if dirty_pers:
            _make_backup(pers_col_path)
            _save_json_atomic(pers_col_path, pers_data)

    # 4. shared_collections.json
    sh_data = _load_json_safe(sh_col_path, None)
    if isinstance(sh_data, dict) and isinstance(sh_data.get("collections"), dict):
        dirty_sh = False
        cols = sh_data["collections"]
        for cname, cids in list(cols.items()):
            orig_list = list(cids or [])
            clean_list = [cid for cid in orig_list if str(cid) in valid_ids]
            if len(clean_list) != len(orig_list):
                pruned_collection_refs += len(orig_list) - len(clean_list)
                cols[cname] = clean_list
                dirty_sh = True
        if dirty_sh:
            _make_backup(sh_col_path)
            _save_json_atomic(sh_col_path, sh_data)

    return {
        "backups_created": backups_created,
        "removed_missing_blocks": removed_missing_blocks,
        "stripped_broken_block_previews": stripped_broken_block_previews,
        "removed_missing_assets": removed_missing_assets,
        "stripped_broken_asset_previews": stripped_broken_asset_previews,
        "pruned_collection_refs": pruned_collection_refs,
    }
