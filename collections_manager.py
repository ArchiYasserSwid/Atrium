"""
collections_manager.py
Favorites & Project Collections manager + Qt-native PNG/PDF Moodboard exporter.
Stores data in <library_root>\_max_plugin\collections.json and requires zero external libraries.
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from thumb_cache import (
    AlignmentFlag,
    AspectRatioMode,
    QtCore,
    QtGui,
    TransformationMode,
)


class CollectionsManager:
    """
    Manage personal favorites & named collections in collections.json,
    plus optional Shared Office Collections in shared_collections.json.
    """

    def __init__(
        self,
        json_path: Path,
        shared_json_path: Optional[Path] = None,
        can_edit_shared: bool = True,
    ) -> None:
        self.json_path = Path(json_path)
        self.shared_json_path = Path(shared_json_path) if shared_json_path else None
        self.can_edit_shared = bool(can_edit_shared)
        self.favorites: List[str] = []
        self.recent: List[str] = []
        self.recent_entries: List[dict] = []
        self.collections: Dict[str, List[str]] = {}
        self._shared_collections: Dict[str, List[str]] = {}
        self.load()

    def load(self) -> None:
        if self.json_path.is_file():
            try:
                data = json.loads(self.json_path.read_text(encoding="utf-8"))
                self.favorites = list(dict.fromkeys(str(x) for x in data.get("favorites", []) if x))
                self.recent = list(dict.fromkeys(str(x) for x in data.get("recent", []) if x))[:30]
                raw_entries = data.get("recent_entries") or []
                self.recent_entries = []
                for ent in raw_entries:
                    if isinstance(ent, dict) and (ent.get("id") or ent.get("cloud_id") or ent.get("path")):
                        self.recent_entries.append(dict(ent))
                if not self.recent_entries and self.recent:
                    self.recent_entries = [{"id": rid, "timestamp": 0.0} for rid in self.recent]
                self.recent_entries = self.recent_entries[:30]
                raw_cols = data.get("collections", {}) or {}
                self.collections = {
                    str(k): list(dict.fromkeys(str(x) for x in v if x))
                    for k, v in raw_cols.items()
                    if str(k).strip()
                }
            except Exception:
                self.favorites = []
                self.recent = []
                self.recent_entries = []
                self.collections = {}
        else:
            self.favorites = []
            self.recent = []
            self.recent_entries = []
            self.collections = {}

        if self.shared_json_path and self.shared_json_path.is_file():
            try:
                sdata = json.loads(self.shared_json_path.read_text(encoding="utf-8"))
                raw_shared = sdata.get("collections", {}) or {}
                self._shared_collections = {
                    str(k): list(dict.fromkeys(str(x) for x in v if x))
                    for k, v in raw_shared.items()
                    if str(k).strip()
                }
            except Exception:
                self._shared_collections = {}
        else:
            self._shared_collections = {}

    def save(self) -> None:
        payload = {
            "schema_version": 1,
            "favorites": self.favorites,
            "recent": self.recent[:30],
            "recent_entries": self.recent_entries[:30],
            "collections": self.collections,
        }
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.json_path.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.json_path))

    @staticmethod
    def _norm_path_key(raw: object) -> str:
        return str(raw or "").replace("\\", "/").strip().lstrip("/").lower()

    @classmethod
    def _item_keys(cls, item: dict) -> tuple[set[str], set[str]]:
        ids: set[str] = set()
        paths: set[str] = set()
        for k in ("id", "cloud_id", "downloaded_local_id"):
            v = str(item.get(k) or "").strip()
            if v:
                ids.add(v)
        for pk in ("archive_path", "file_path", "folder_path", "path"):
            p = cls._norm_path_key(item.get(pk))
            if p:
                paths.add(p)
        return ids, paths

    def record_recent(self, item_id: str, max_items: int = 30) -> None:
        sid = str(item_id or "").strip()
        if not sid:
            return
        self.record_recent_item({"id": sid}, max_items=max_items)

    def record_recent_item(self, item: dict, max_items: int = 30) -> None:
        if not isinstance(item, dict):
            return
        ids, paths = self._item_keys(item)
        if not ids and not paths:
            return
        primary_id = str(item.get("id") or item.get("cloud_id") or "").strip()
        primary_path = (
            self._norm_path_key(item.get("archive_path"))
            or self._norm_path_key(item.get("file_path"))
            or self._norm_path_key(item.get("folder_path"))
            or self._norm_path_key(item.get("path"))
        )
        new_entry = {
            "id": primary_id,
            "cloud_id": str(item.get("cloud_id") or "").strip(),
            "downloaded_local_id": str(item.get("downloaded_local_id") or "").strip(),
            "path": primary_path,
            "asset_type": str(item.get("asset_type") or "block"),
            "name": str(item.get("name") or ""),
            "timestamp": time.time(),
        }

        filtered: List[dict] = []
        for ent in self.recent_entries:
            e_ids, e_paths = self._item_keys(ent)
            if (ids & e_ids) or (paths & e_paths):
                continue
            filtered.append(ent)

        self.recent_entries = [new_entry] + filtered
        self.recent_entries = self.recent_entries[:max_items]
        self.recent = [
            str(e.get("id") or e.get("cloud_id") or e.get("path"))
            for e in self.recent_entries
            if (e.get("id") or e.get("cloud_id") or e.get("path"))
        ][:max_items]
        self.save()

    def match_recent_rank(self, item: dict) -> Optional[int]:
        if not self.recent_entries:
            return None
        ids, paths = self._item_keys(item)
        if not ids and not paths:
            return None
        for idx, ent in enumerate(self.recent_entries):
            e_ids, e_paths = self._item_keys(ent)
            if (ids & e_ids) or (paths & e_paths):
                return idx
        return None

    def get_recent(self) -> List[str]:
        return list(self.recent)

    def save_shared(self) -> None:
        if not self.shared_json_path or not self.can_edit_shared:
            return
        payload = {
            "schema_version": 1,
            "collections": self._shared_collections,
        }
        self.shared_json_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.shared_json_path.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.shared_json_path))

    # --- Favorites ---
    def is_favorite(self, block_id: str) -> bool:
        return block_id in self.favorites

    def toggle_favorite(self, block_id: str) -> bool:
        if block_id in self.favorites:
            self.favorites.remove(block_id)
            self.save()
            return False
        self.favorites.append(block_id)
        self.save()
        return True

    def favorites_count(self) -> int:
        return len(self.favorites)

    # --- Personal Project Collections ---
    def list_collections(self) -> List[str]:
        return sorted(self.collections.keys(), key=lambda s: s.lower())

    def get_collection_ids(self, name: str) -> List[str]:
        return list(self.collections.get(name, []))

    def create_collection(self, name: str) -> bool:
        clean = name.strip()
        if not clean or clean in self.collections:
            return False
        self.collections[clean] = []
        self.save()
        return True

    def delete_collection(self, name: str) -> bool:
        if name not in self.collections:
            return False
        del self.collections[name]
        self.save()
        return True

    def add_to_collection(self, name: str, block_id: str) -> bool:
        clean = name.strip()
        if not clean:
            return False
        items = self.collections.setdefault(clean, [])
        if block_id not in items:
            items.append(block_id)
            self.save()
            return True
        return False

    def remove_from_collection(self, name: str, block_id: str) -> bool:
        items = self.collections.get(name)
        if not items or block_id not in items:
            return False
        items.remove(block_id)
        self.save()
        return True

    def collections_containing(self, block_id: str) -> List[str]:
        return [name for name in self.list_collections() if block_id in self.collections[name]]

    # --- Shared Office Collections (Admin-editable, Team-readable) ---
    def list_shared_collections(self) -> List[str]:
        return sorted(self._shared_collections.keys(), key=lambda s: s.lower())

    def get_shared_collection_ids(self, name: str) -> List[str]:
        return list(self._shared_collections.get(name, []))

    def create_shared_collection(self, name: str) -> bool:
        if not self.can_edit_shared or not self.shared_json_path:
            return False
        clean = name.strip()
        if not clean or clean in self._shared_collections:
            return False
        self._shared_collections[clean] = []
        self.save_shared()
        return True

    def delete_shared_collection(self, name: str) -> bool:
        if not self.can_edit_shared or name not in self._shared_collections:
            return False
        del self._shared_collections[name]
        self.save_shared()
        return True

    def add_to_shared_collection(self, name: str, block_id: str) -> bool:
        if not self.can_edit_shared or not self.shared_json_path:
            return False
        clean = name.strip()
        if not clean:
            return False
        items = self._shared_collections.setdefault(clean, [])
        if block_id not in items:
            items.append(block_id)
            self.save_shared()
            return True
        return False

    def remove_from_shared_collection(self, name: str, block_id: str) -> bool:
        if not self.can_edit_shared:
            return False
        items = self._shared_collections.get(name)
        if not items or block_id not in items:
            return False
        items.remove(block_id)
        self.save_shared()
        return True

    def shared_collections_containing(self, block_id: str) -> List[str]:
        return [name for name in self.list_shared_collections() if block_id in self._shared_collections[name]]

    def get_collection_ids_any(self, name: str, is_shared: bool = False) -> List[str]:
        if is_shared:
            return self.get_shared_collection_ids(name)
        return self.get_collection_ids(name)


def _load_preview_image(img_path: Optional[Path], target_w: int, target_h: int) -> Optional[QtGui.QImage]:
    if img_path is None or not img_path.is_file():
        return None
    reader = QtGui.QImageReader(str(img_path))
    reader.setAutoTransform(True)
    orig = reader.size()
    if orig.isValid() and (orig.width() > target_w or orig.height() > target_h):
        reader.setScaledSize(orig.scaled(target_w, target_h, AspectRatioMode.KeepAspectRatio))
    im = reader.read()
    if im.isNull():
        return None
    return im.scaled(target_w, target_h, AspectRatioMode.KeepAspectRatio, TransformationMode.SmoothTransformation)


def _paint_moodboard_header(
    painter: QtGui.QPainter,
    width: int,
    header_h: int,
    project_name: str,
    item_count: int,
    page_label: str = "",
) -> None:
    painter.fillRect(0, 0, width, header_h, QtGui.QColor("#22333B"))
    painter.fillRect(0, header_h - 3, width, 3, QtGui.QColor("#C6AC8F"))

    title_font = QtGui.QFont("Segoe UI", 20, QtGui.QFont.Bold)
    sub_font = QtGui.QFont("Segoe UI", 10)

    painter.setFont(title_font)
    painter.setPen(QtGui.QColor("#EAE0D5"))
    painter.drawText(
        QtCore.QRect(36, 14, width - 360, 44),
        AlignmentFlag.AlignVCenter | AlignmentFlag.AlignLeft,
        f"ATRIUM  \u2022  {project_name}",
    )

    painter.setFont(sub_font)
    painter.setPen(QtGui.QColor("#B7ADA0"))
    date_str = datetime.now().strftime("%Y-%m-%d")
    right_txt = f"{item_count} Asset(s)  |  {date_str}  |  Atrium"
    if page_label:
        right_txt += f"  |  {page_label}"
    painter.drawText(
        QtCore.QRect(width - 380, 14, 344, 44),
        AlignmentFlag.AlignVCenter | AlignmentFlag.AlignRight,
        right_txt,
    )


def _paint_moodboard_card(
    painter: QtGui.QPainter,
    rect: QtCore.QRect,
    blk: dict,
    library_root: Path,
) -> None:
    painter.save()
    aa_hint = getattr(QtGui.QPainter, "Antialiasing", None) or QtGui.QPainter.RenderHint.Antialiasing
    painter.setRenderHint(aa_hint, True)

    painter.setBrush(QtGui.QColor("#22333B"))
    painter.setPen(QtGui.QPen(QtGui.QColor("#2E424C"), 1))
    painter.drawRoundedRect(rect, 10, 10)

    pad = 12
    caption_h = 68
    img_rect = QtCore.QRect(
        rect.left() + pad,
        rect.top() + pad,
        rect.width() - pad * 2,
        rect.height() - pad * 2 - caption_h,
    )
    painter.setBrush(QtGui.QColor("#11191E"))
    painter.setPen(QtGui.QColor("#2E424C"))
    painter.drawRoundedRect(img_rect, 6, 6)

    previews = blk.get("preview_images") or []
    prev_path = (library_root / previews[0]) if previews else None
    qimg = _load_preview_image(prev_path, img_rect.width() - 8, img_rect.height() - 8)
    if qimg is not None:
        ix = img_rect.left() + (img_rect.width() - qimg.width()) // 2
        iy = img_rect.top() + (img_rect.height() - qimg.height()) // 2
        painter.drawImage(ix, iy, qimg)
    else:
        painter.setPen(QtGui.QColor("#857E75"))
        painter.drawText(img_rect, AlignmentFlag.AlignCenter, "NO PREVIEW")

    bold_w = getattr(QtGui.QFont, "Bold", None) or QtGui.QFont.Weight.Bold
    elide_r = getattr(QtCore.Qt, "ElideRight", None) or QtCore.Qt.TextElideMode.ElideRight
    name_font = QtGui.QFont("Segoe UI", 10, bold_w)
    meta_font = QtGui.QFont("Segoe UI", 8)

    name_rect = QtCore.QRect(rect.left() + pad, img_rect.bottom() + 8, rect.width() - pad * 2, 22)
    painter.setFont(name_font)
    painter.setPen(QtGui.QColor("#EAE0D5"))
    elided_name = QtGui.QFontMetrics(name_font).elidedText(blk.get("name", ""), elide_r, name_rect.width())
    painter.drawText(name_rect, AlignmentFlag.AlignLeft | AlignmentFlag.AlignVCenter, elided_name)

    cat = blk.get("category", "")
    eng = blk.get("render_engine", "Unknown")
    sz = blk.get("file_size_mb", 0)
    tags = ", ".join((blk.get("tags") or [])[:4])
    meta_line = f"{cat}  |  {eng}  |  {sz} MB"

    meta_rect = QtCore.QRect(rect.left() + pad, name_rect.bottom() + 2, rect.width() - pad * 2, 18)
    painter.setFont(meta_font)
    painter.setPen(QtGui.QColor("#C6AC8F"))
    painter.drawText(meta_rect, AlignmentFlag.AlignLeft | AlignmentFlag.AlignVCenter, QtGui.QFontMetrics(meta_font).elidedText(meta_line, elide_r, meta_rect.width()))

    tags_rect = QtCore.QRect(rect.left() + pad, meta_rect.bottom() + 2, rect.width() - pad * 2, 16)
    painter.setPen(QtGui.QColor("#B7ADA0"))
    painter.drawText(tags_rect, AlignmentFlag.AlignLeft | AlignmentFlag.AlignVCenter, QtGui.QFontMetrics(meta_font).elidedText(tags, elide_r, tags_rect.width()))

    painter.restore()


def export_moodboard(
    project_name: str,
    blocks: Sequence[dict],
    library_root: Path,
    out_path: Path,
) -> Path:
    """
    Render a high-resolution PNG or multi-page PDF moodboard using QtGui directly.
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ext = out_path.suffix.lower()

    if not blocks:
        raise ValueError("No blocks in this collection to export.")

    if ext == ".pdf":
        pdf = QtGui.QPdfWriter(str(out_path))
        page_size_cls = getattr(QtGui, "QPageSize", None)
        if page_size_cls is not None:
            a4_id = getattr(page_size_cls, "A4", None)
            if a4_id is None and hasattr(page_size_cls, "PageSizeId"):
                a4_id = page_size_cls.PageSizeId.A4
            if a4_id is not None:
                pdf.setPageSize(page_size_cls(a4_id))
        layout_cls = getattr(QtGui, "QPageLayout", None)
        if layout_cls is not None:
            land_id = getattr(layout_cls, "Landscape", None)
            if land_id is None and hasattr(layout_cls, "Orientation"):
                land_id = layout_cls.Orientation.Landscape
            if land_id is not None:
                pdf.setPageOrientation(land_id)
        pdf.setResolution(150)

        w = pdf.width()
        h = pdf.height()
        header_h = 84
        margin = 36
        cols = 3
        rows_per_page = 2
        per_page = cols * rows_per_page
        gap = 20
        card_w = (w - margin * 2 - gap * (cols - 1)) // cols
        card_h = (h - header_h - margin * 2 - gap * (rows_per_page - 1)) // rows_per_page

        total_pages = max(1, math.ceil(len(blocks) / per_page))
        painter = QtGui.QPainter(pdf)
        try:
            for page_idx in range(total_pages):
                if page_idx > 0:
                    pdf.newPage()
                painter.fillRect(0, 0, w, h, QtGui.QColor("#11191E"))
                _paint_moodboard_header(painter, w, header_h, project_name, len(blocks), f"Page {page_idx + 1}/{total_pages}")
                batch = blocks[page_idx * per_page : (page_idx + 1) * per_page]
                for ci, blk in enumerate(batch):
                    r, c = ci // cols, ci % cols
                    x = margin + c * (card_w + gap)
                    y = header_h + margin + r * (card_h + gap)
                    _paint_moodboard_card(painter, QtCore.QRect(x, y, card_w, card_h), blk, library_root)
        finally:
            painter.end()
        return out_path

    # High-resolution PNG board
    cols = 4 if len(blocks) >= 7 else max(1, min(3, len(blocks)))
    rows = max(1, math.ceil(len(blocks) / cols))
    header_h = 90
    margin = 36
    gap = 24
    card_w = 380
    card_h = 400
    board_w = max(1280, margin * 2 + cols * card_w + max(0, cols - 1) * gap)
    if cols < 4:
        card_w = (board_w - margin * 2 - max(0, cols - 1) * gap) // cols
    board_h = header_h + margin * 2 + rows * card_h + max(0, rows - 1) * gap

    fmt_rgb32 = getattr(QtGui.QImage, "Format_RGB32", None) or QtGui.QImage.Format.Format_RGB32
    canvas = QtGui.QImage(board_w, board_h, fmt_rgb32)
    canvas.fill(QtGui.QColor("#11191E"))
    painter = QtGui.QPainter(canvas)
    try:
        _paint_moodboard_header(painter, board_w, header_h, project_name, len(blocks))
        for idx, blk in enumerate(blocks):
            r, c = idx // cols, idx % cols
            x = margin + c * (card_w + gap)
            y = header_h + margin + r * (card_h + gap)
            _paint_moodboard_card(painter, QtCore.QRect(x, y, card_w, card_h), blk, library_root)
    finally:
        painter.end()

    if not canvas.save(str(out_path), "PNG"):
        raise RuntimeError(f"Failed to save moodboard PNG: {out_path}")
    return out_path
