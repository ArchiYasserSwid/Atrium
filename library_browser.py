"""
library_browser.py
Atrium — Architectural Dark Slate & Warm Sand Studio Asset Browser (PySide6 & PySide2 compatible).
Reads <library_root>/library_index.json, renders fast async thumbnails via thumb_cache.py,
and extracts/merges blocks with texture linking & auto-grouping via extractor_merger.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from thumb_cache import (  # noqa: E402
    AlignmentFlag,
    AspectRatioMode,
    CheckState,
    ContextMenuPolicy,
    CursorShape,
    DockWidgetArea,
    ItemDataRole,
    Orientation,
    QActionCompat,
    QtCore,
    QtGui,
    QtWidgets,
    ThumbnailCache,
    TransformationMode,
    exec_dialog,
    exec_menu,
)
from extractor_merger import (  # noqa: E402
    clear_extracted_cache,
    clear_proxy_cache,
    CorruptArchiveError,
    detect_active_renderer,
    detect_archive_tools,
    find_cached_proxy,
    merge_cached_proxy_in_max,
    merge_into_3ds_max,
    replace_selected_in_3ds_max,
    resolve_block_max_candidates,
    safe_float,
    safe_int,
)
from collections_manager import (  # noqa: E402
    CollectionsManager,
    export_moodboard,
)
from sync_library import (  # noqa: E402
    MAIN_CATEGORIES,
    SyncReport,
    match_preview_suffix,
    split_archive_filename,
    sync_library_index,
)
from categories_config import (  # noqa: E402
    BLOCK_CATEGORIES,
    MATERIAL_CATEGORIES,
    classify_material_category,
)
from assets_manager import (  # noqa: E402
    ASSETS_INDEX_PATH,
    apply_hdri_in_max,
    apply_ies_in_max,
    apply_material_in_max,
    apply_material_to_viewport_cursor,
    delete_material_preview_sphere,
    ensure_asset_folders,
    list_mat_library_names,
    load_assets_index,
    make_asset_id,
    resolve_asset_preview_path,
    sync_assets_index,
    update_active_hdri_params,
)
from updater import (  # noqa: E402
    APP_VERSION,
    RELEASES_PAGE_URL,
    check_for_updates,
    download_and_apply_update,
)
from ui_theme import (  # noqa: E402
    PALETTE,
    SidebarItemDelegate,
    build_studio_stylesheet,
    make_vector_icon,
    paint_vector_glyph,
)
from team_manager import (  # noqa: E402
    TeamContext,
    generate_team_client_script,
    get_current_hostname,
    is_network_path,
    load_team_config,
    resolve_team_context,
    save_team_config,
)
import maintenance_manager  # noqa: E402

CATEGORY_ORDER: List[str] = list(BLOCK_CATEGORIES) + [
    "_99_Needs_Visual_Check",
    "_98_Exact_Duplicates",
]

SETTINGS_FILE = PLUGIN_DIR / "settings.json"
DEFAULT_LIBRARY_ROOT = PLUGIN_DIR.parent
TG_VENV_PYTHON = PLUGIN_DIR / "_tg_venv" / "Scripts" / "python.exe"
TG_WORKER_PATH = PLUGIN_DIR / "tg_worker.py"
TG_CONFIG_PATH = PLUGIN_DIR / "tg_config.json"
TG_CLOUD_INDEX_PATH = PLUGIN_DIR / "telegram_cloud_index.json"
AI_VENV_PYTHON = PLUGIN_DIR / "_ai_venv" / "Scripts" / "python.exe"
AI_WORKER_PATH = PLUGIN_DIR / "ai_search_worker.py"
AI_EMBEDDINGS_PATH = PLUGIN_DIR / "clip_embeddings.npz"
COLOR_PALETTE_CACHE_PATH = PLUGIN_DIR / "color_palette_cache.json"
AI_QUERY_IMG_DIR = PLUGIN_DIR / "_ai_query_tmp"
IMAGE_SEARCH_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

ARCHITECTURAL_PALETTE: List[Tuple[str, str]] = [
    ("White/Ivory", "#F3EFE6"),
    ("Warm Beige/Cream", "#DCCCB4"),
    ("Natural Oak/Tan", "#C29563"),
    ("Walnut/Dark Wood", "#6B452A"),
    ("Warm Grey/Taupe", "#968E84"),
    ("Charcoal/Black", "#2E3035"),
    ("Olive/Sage Green", "#6E8264"),
    ("Terracotta/Rust", "#B85D3B"),
    ("Brass/Gold", "#C9A246"),
    ("Muted Blue/Teal", "#4E7D8C"),
    ("Pastel/Other", "#C99DA9"),
]

DARK_STYLESHEET = build_studio_stylesheet()


def load_settings(settings_file: Optional[Path] = None) -> dict:
    defaults = {
        "library_root": str(DEFAULT_LIBRARY_ROOT),
        "extractor_path": "",
        "thumb_size": 150,
        "auto_group": True,
        "auto_add_map_paths": True,
        "copy_textures_to_project": False,
        "auto_convert_materials": True,
        "vantage_ready_check": False,
        "auto_proxy": False,
        "proxy_face_threshold": 150000,
        "clean_merged_block": True,
        "bottom_center_pivot": True,
        "auto_assign_layer": True,
        "smart_place_after_merge": True,
        "auto_check_unit_scale": True,
        "inspector_visible": True,
        "last_browse_mode": "blocks",
        "last_category": "ALL",
        "last_source_filter": "ALL",
    }
    target = Path(settings_file) if settings_file else SETTINGS_FILE
    if target.is_file():
        try:
            with target.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            defaults.update({k: v for k, v in loaded.items() if k in defaults})
        except Exception:
            pass
    return defaults


def save_settings(settings: dict, settings_file: Optional[Path] = None) -> None:
    target = Path(settings_file) if settings_file else SETTINGS_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp.json")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=2)
        os.replace(str(tmp), str(target))
    except Exception:
        pass


def bootstrap_first_run(library_root: Path, plugin_dir: Path = PLUGIN_DIR) -> None:
    """
    Safely initialize default folders and empty JSON files on first run in a clean directory.
    Never overwrites any existing configuration, index, session, or collections file.
    """
    library_root.mkdir(parents=True, exist_ok=True)
    plugin_dir.mkdir(parents=True, exist_ok=True)

    for cat in MAIN_CATEGORIES:
        (library_root / cat).mkdir(parents=True, exist_ok=True)
    ensure_asset_folders(library_root)

    index_path = library_root / "library_index.json"
    if not index_path.exists():
        index_path.write_text(
            json.dumps({"version": 1, "blocks": []}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    collections_path = plugin_dir / "collections.json"
    if not collections_path.exists():
        collections_path.write_text(
            json.dumps({"favorites": [], "collections": {}}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    tg_cfg_path = plugin_dir / "tg_config.json"
    if not tg_cfg_path.exists():
        default_tg = {
            "api_id": "",
            "api_hash": "",
            "inbox_channel": "",
            "cloud_channels": [],
            "initial_fetch_limit": 200,
            "backfill_fetch_limit": 500,
            "auto_save_cloud_to_local": True,
            "auto_dedup": True,
            "library_root": str(library_root),
        }
        tg_cfg_path.write_text(
            json.dumps(default_tg, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


class SearchLineEdit(QtWidgets.QLineEdit):
    """Search bar supporting Drag & Drop and Ctrl+V image paste for CLIP Search-by-Image."""

    imageSubmitted = QtCore.Signal(str)

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    @staticmethod
    def _extract_image_from_mime(mime: QtCore.QMimeData) -> Optional[str]:
        if mime is None:
            return None
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    p = Path(url.toLocalFile())
                    if p.is_file() and p.suffix.lower() in IMAGE_SEARCH_EXTS:
                        return str(p)
        if mime.hasImage():
            img = mime.imageData()
            if isinstance(img, QtGui.QPixmap):
                img = img.toImage()
            if isinstance(img, QtGui.QImage) and not img.isNull():
                for candidate_dir in (
                    AI_QUERY_IMG_DIR,
                    Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "3DBlockLibrary" / "_ai_query_tmp",
                ):
                    try:
                        candidate_dir.mkdir(parents=True, exist_ok=True)
                        out = candidate_dir / "query_clipboard_drop.png"
                        if img.save(str(out), "PNG"):
                            return str(out)
                    except Exception:
                        continue
        return None

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime.hasImage() or any(
            u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in IMAGE_SEARCH_EXTS
            for u in (mime.urls() if mime.hasUrls() else [])
        ):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        mime = event.mimeData()
        if mime.hasImage() or any(
            u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in IMAGE_SEARCH_EXTS
            for u in (mime.urls() if mime.hasUrls() else [])
        ):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        img_path = self._extract_image_from_mime(event.mimeData())
        if img_path:
            event.acceptProposedAction()
            self.imageSubmitted.emit(img_path)
            return
        super().dropEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        ctrl_mod = getattr(QtCore.Qt, "ControlModifier", None) or QtCore.Qt.KeyboardModifier.ControlModifier
        key_v = getattr(QtCore.Qt, "Key_V", None) or QtCore.Qt.Key.Key_V
        is_paste = event.matches(QtGui.QKeySequence.Paste) or (
            bool(event.modifiers() & ctrl_mod) and event.key() == key_v
        )
        if is_paste:
            cb = QtGui.QGuiApplication.clipboard()
            img_path = self._extract_image_from_mime(cb.mimeData())
            if img_path:
                self.imageSubmitted.emit(img_path)
                return
        super().keyPressEvent(event)


class LibraryListModel(QtCore.QAbstractListModel):
    """High-performance model holding filtered 3D block entries."""

    def __init__(self, parent: Optional[QtCore.QObject] = None) -> None:
        super().__init__(parent)
        self._items: List[dict] = []
        self._id_to_row: Dict[str, int] = {}

    def set_items(self, items: List[dict]) -> None:
        self.beginResetModel()
        self._items = items
        self._id_to_row = {b["id"]: idx for idx, b in enumerate(items) if "id" in b}
        self.endResetModel()

    def rowCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def data(self, index: QtCore.QModelIndex, role: int = ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        blk = self._items[index.row()]
        if role == ItemDataRole.DisplayRole:
            return blk.get("name", "")
        if role == ItemDataRole.UserRole:
            return blk
        if role == ItemDataRole.ToolTipRole:
            tags = ", ".join(blk.get("tags", [])[:8])
            src_lbl = "Cloud (Telegram)" if blk.get("source") == "cloud" else "Local"
            return (
                f"{blk.get('name', '')}\n"
                f"Source: {src_lbl} | Category: {blk.get('category', '')}\n"
                f"Type: {blk.get('entry_type', '')} | {blk.get('file_size_mb', 0)} MB | {blk.get('render_engine', 'Unknown')}\n"
                f"Tags: {tags}"
            )
        return None

    def block_at(self, row: int) -> Optional[dict]:
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def notify_block_updated(self, block_id: str) -> None:
        row = self._id_to_row.get(block_id)
        if row is not None:
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [ItemDataRole.DecorationRole, ItemDataRole.DisplayRole])


class LibraryItemDelegate(QtWidgets.QStyledItemDelegate):
    """Custom card renderer for each 3D block thumbnail tile."""

    def __init__(
        self,
        thumb_cache: ThumbnailCache,
        get_library_root,
        is_favorite_fn: Optional[Callable[[str], bool]] = None,
        get_ai_score_fn: Optional[Callable[[str], Optional[int]]] = None,
        parent: Optional[QtCore.QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.thumb_cache = thumb_cache
        self.get_library_root = get_library_root
        self.is_favorite_fn = is_favorite_fn
        self.get_ai_score_fn = get_ai_score_fn
        self.card_size = 150

    def set_card_size(self, px: int) -> None:
        self.card_size = px

    @staticmethod
    def star_rect_for(option_rect: QtCore.QRect) -> QtCore.QRect:
        rect = option_rect.adjusted(5, 5, -5, -5)
        thumb_area = QtCore.QRect(rect.left() + 7, rect.top() + 7, rect.width() - 14, rect.height() - 38)
        return QtCore.QRect(thumb_area.right() - 26, thumb_area.bottom() - 26, 22, 22)

    def sizeHint(self, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> QtCore.QSize:
        return QtCore.QSize(self.card_size + 18, self.card_size + 46)

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex,
    ) -> None:
        blk = index.data(ItemDataRole.UserRole)
        if not isinstance(blk, dict):
            return

        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)

        rect = option.rect.adjusted(5, 5, -5, -5)
        is_selected = bool(option.state & QtWidgets.QStyle.State_Selected)
        is_hover = bool(option.state & QtWidgets.QStyle.State_MouseOver)
        is_cloud = (blk.get("source") == "cloud")

        # Studio layered card surface & subtle hairline border
        if is_selected:
            bg_color = QtGui.QColor(PALETTE["bg_card_selected"])
            border_color = QtGui.QColor(PALETTE["accent"])
            pen_w = 1.6
        elif is_hover:
            bg_color = QtGui.QColor(PALETTE["bg_card_hover"])
            border_color = QtGui.QColor(PALETTE["border_strong"])
            pen_w = 1.0
        else:
            bg_color = QtGui.QColor(PALETTE["bg_card"])
            border_color = QtGui.QColor(PALETTE["border"])
            pen_w = 1.0

        painter.setBrush(bg_color)
        painter.setPen(QtGui.QPen(border_color, pen_w))
        painter.drawRoundedRect(rect, 10, 10)

        # Inner preview stage with subtle hairline frame
        thumb_area = QtCore.QRect(rect.left() + 7, rect.top() + 7, rect.width() - 14, rect.height() - 38)
        painter.setBrush(QtGui.QColor(PALETTE["bg_app"]))
        painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["border"]), 1))
        painter.drawRoundedRect(thumb_area, 7, 7)

        previews = blk.get("preview_images") or []
        first_preview = (
            resolve_asset_preview_path(Path(self.get_library_root()), previews[0])
            if previews
            else None
        )
        pm = self.thumb_cache.get_pixmap(blk["id"], first_preview)

        if pm is not None and not pm.isNull():
            inner_rect = thumb_area.adjusted(2, 2, -2, -2)
            scaled = pm.scaled(inner_rect.size(), AspectRatioMode.KeepAspectRatio, TransformationMode.SmoothTransformation)
            px_x = inner_rect.left() + (inner_rect.width() - scaled.width()) // 2
            px_y = inner_rect.top() + (inner_rect.height() - scaled.height()) // 2
            clip_path = QtGui.QPainterPath()
            clip_path.addRoundedRect(QtCore.QRectF(inner_rect), 5.0, 5.0)
            painter.save()
            painter.setClipPath(clip_path)
            painter.drawPixmap(px_x, px_y, scaled)
            painter.restore()
        else:
            painter.setPen(QtGui.QColor(PALETTE["text_muted"]))
            label_txt = "NO PREVIEW" if not previews else "LOADING..."
            painter.drawText(thumb_area, AlignmentFlag.AlignCenter, label_txt)

        # Top-left frosted badge (CLOUD / IES / HDR / PBR / MAT / MAX / RAR)
        asset_type = blk.get("asset_type", "")
        etype = blk.get("entry_type", "archive")
        badge_fg = QtGui.QColor(PALETTE["text_primary"])
        badge_bg = QtGui.QColor(17, 25, 30, 224)
        badge_border = QtGui.QColor(PALETTE["border"])
        if is_cloud:
            badge_txt = "CLOUD"
            badge_fg = QtGui.QColor(PALETTE["text_primary"])
            badge_bg = QtGui.QColor(94, 80, 63, 232)
            badge_border = QtGui.QColor(PALETTE["accent"])
            badge_w = 56
        elif asset_type == "ies":
            badge_txt = "IES"
            badge_fg = QtGui.QColor(PALETTE["accent"])
            badge_w = 34
        elif asset_type == "hdri":
            badge_txt = str(blk.get("subtype", "HDR")).upper()[:4]
            badge_fg = QtGui.QColor(PALETTE["accent_hover"])
            badge_w = 38
        elif asset_type == "material":
            badge_txt = "MAT" if blk.get("subtype") == "mat_lib" else "PBR"
            badge_fg = QtGui.QColor(PALETTE["accent"])
            badge_w = 38
        elif etype == "max_folder":
            badge_txt = "MAX"
            badge_fg = QtGui.QColor(PALETTE["accent"])
            badge_w = 38
        else:
            ext = Path(blk.get("archive_path", "")).suffix.lstrip(".").upper() or "ARC"
            badge_txt = ext[:4]
            badge_fg = QtGui.QColor(PALETTE["text_primary"])
            badge_w = 38

        badge_rect = QtCore.QRect(thumb_area.left() + 6, thumb_area.top() + 6, badge_w, 18)
        painter.setBrush(badge_bg)
        painter.setPen(QtGui.QPen(badge_border, 1))
        painter.drawRoundedRect(badge_rect, 4, 4)

        badge_font = QtGui.QFont(option.font)
        badge_font.setPointSize(7)
        badge_font.setBold(True)
        painter.setFont(badge_font)
        painter.setPen(badge_fg)
        if is_cloud:
            c_rect = QtCore.QRectF(badge_rect.left() + 5, badge_rect.top() + 3, 12, 12)
            paint_vector_glyph(painter, "cloud", c_rect, badge_fg)
            t_rect = QtCore.QRect(badge_rect.left() + 18, badge_rect.top(), badge_rect.width() - 20, badge_rect.height())
            painter.drawText(t_rect, AlignmentFlag.AlignLeft | AlignmentFlag.AlignVCenter, badge_txt)
        else:
            painter.drawText(badge_rect, AlignmentFlag.AlignCenter, badge_txt)

        # Top-right badge: file size for cloud/assets, or render engine for local blocks
        if is_cloud or asset_type:
            size_txt = f"{float(blk.get('file_size_mb', 0)):.1f}M"
            sz_rect = QtCore.QRect(thumb_area.right() - 46, thumb_area.top() + 6, 40, 18)
            painter.setBrush(QtGui.QColor(94, 80, 63, 225) if is_cloud else QtGui.QColor(17, 25, 30, 224))
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["accent"] if is_cloud else PALETTE["border_strong"]), 1))
            painter.drawRoundedRect(sz_rect, 4, 4)
            painter.setPen(QtGui.QColor(PALETTE["text_primary"] if is_cloud else PALETTE["text_secondary"]))
            painter.drawText(sz_rect, AlignmentFlag.AlignCenter, size_txt)
        else:
            engine = blk.get("render_engine", "Unknown")
            if engine and engine != "Unknown":
                eng_txt = "CR/VR" if "/" in engine else engine.upper()[:6]
                eng_rect = QtCore.QRect(thumb_area.right() - 48, thumb_area.top() + 6, 42, 18)
                painter.setBrush(QtGui.QColor(17, 25, 30, 224))
                painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["border_strong"]), 1))
                painter.drawRoundedRect(eng_rect, 4, 4)
                painter.setPen(QtGui.QColor(PALETTE["accent"]))
                painter.drawText(eng_rect, AlignmentFlag.AlignCenter, eng_txt)

        # Favorite vector star button (bottom-right of thumbnail area)
        is_fav = bool(self.is_favorite_fn and self.is_favorite_fn(blk.get("id", "")))
        if is_fav or is_hover or is_selected:
            s_rect = self.star_rect_for(option.rect)
            painter.setBrush(QtGui.QColor(17, 25, 30, 228 if is_fav else 190))
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["accent"] if is_fav else PALETTE["border_strong"]), 1))
            painter.drawRoundedRect(s_rect, 5, 5)
            glyph_rect = QtCore.QRectF(s_rect.left() + 4, s_rect.top() + 4, s_rect.width() - 8, s_rect.height() - 8)
            paint_vector_glyph(
                painter,
                "star_filled" if is_fav else "star_outline",
                glyph_rect,
                QtGui.QColor(PALETTE["accent"] if is_fav else PALETTE["text_secondary"]),
            )

        # AI Match percentage pill (bottom-left of thumbnail area)
        ai_pct = self.get_ai_score_fn(blk.get("id", "")) if self.get_ai_score_fn else None
        if ai_pct is not None:
            m_rect = QtCore.QRect(thumb_area.left() + 6, thumb_area.bottom() - 24, 54, 18)
            painter.setBrush(QtGui.QColor(198, 172, 143, 242))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(m_rect, 4, 4)
            m_font = QtGui.QFont(option.font)
            m_font.setPointSize(7)
            m_font.setBold(True)
            painter.setFont(m_font)
            painter.setPen(QtGui.QColor(PALETTE["text_on_accent"]))
            painter.drawText(m_rect, AlignmentFlag.AlignCenter, f"{ai_pct}% AI")

        # Clean bottom title with comfortable descender headroom
        title_rect = QtCore.QRect(rect.left() + 8, rect.bottom() - 27, rect.width() - 16, 22)
        title_font = QtGui.QFont(option.font)
        title_font.setPointSize(8)
        title_font.setBold(is_selected)
        painter.setFont(title_font)
        painter.setPen(QtGui.QColor(PALETTE["text_primary"] if is_selected else PALETTE["text_secondary"]))
        elided = QtGui.QFontMetrics(title_font).elidedText(
            blk.get("name", ""), QtCore.Qt.ElideRight, title_rect.width()
        )
        painter.drawText(title_rect, AlignmentFlag.AlignCenter, elided)

        painter.restore()


class MaxFilePickerDialog(QtWidgets.QDialog):
    """Dialog shown when a block contains multiple .max files (e.g. Corona vs VRay versions)."""

    def __init__(self, block_name: str, max_files: Sequence[Path], asset_root: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Atrium — Select .max File - {block_name}")
        self.resize(520, 300)
        self.selected_path: Optional[Path] = None

        layout = QtWidgets.QVBoxLayout(self)
        lbl = QtWidgets.QLabel(f"Multiple .max files were found in <b>{block_name}</b>. Select one to merge:")
        lbl.setWordWrap(True)
        layout.addWidget(lbl)

        self.list_widget = QtWidgets.QListWidget()
        for p in max_files:
            try:
                rel = str(p.relative_to(asset_root)).replace("\\", "/")
            except ValueError:
                rel = p.name
            size_mb = round(p.stat().st_size / (1024 * 1024), 2) if p.is_file() else 0
            item = QtWidgets.QListWidgetItem(f"{rel}   ({size_mb} MB)")
            item.setData(ItemDataRole.UserRole, p)
            self.list_widget.addItem(item)
        self.list_widget.setCurrentRow(0)
        self.list_widget.itemDoubleClicked.connect(self._accept_selected)
        layout.addWidget(self.list_widget)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        merge_btn = QtWidgets.QPushButton("Merge Selected")
        merge_btn.setObjectName("PrimaryBtn")
        merge_btn.clicked.connect(self._accept_selected)
        btns.addWidget(cancel_btn)
        btns.addWidget(merge_btn)
        layout.addLayout(btns)

    def _accept_selected(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            self.selected_path = item.data(ItemDataRole.UserRole)
            self.accept()


class EditTagsDialog(QtWidgets.QDialog):
    """Modal dialog to edit a block's tags and persist immediately to library_index.json."""

    def __init__(self, block: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Atrium — Edit Tags - {block.get('name', '')}")
        self.resize(440, 180)
        layout = QtWidgets.QVBoxLayout(self)

        layout.addWidget(QtWidgets.QLabel("Tags (comma-separated):"))
        self.tags_edit = QtWidgets.QPlainTextEdit(", ".join(block.get("tags", [])))
        layout.addWidget(self.tags_edit)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton("Save Tags")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def get_tags(self) -> List[str]:
        raw = self.tags_edit.toPlainText()
        out: List[str] = []
        seen = set()
        for p in raw.split(","):
            t = p.strip().lower()
            if t and t not in seen:
                seen.add(t)
                out.append(t)
        return out


class _MaintSignals(QtCore.QObject):
    finished = QtCore.Signal(str, object)
    failed = QtCore.Signal(str, str)


class _MaintTask(QtCore.QRunnable):
    def __init__(self, op_name: str, fn: Callable[[], Any], signals: _MaintSignals) -> None:
        super().__init__()
        self.op_name = op_name
        self.fn = fn
        self.signals = signals

    def run(self) -> None:
        try:
            res = self.fn()
            self.signals.finished.emit(self.op_name, res)
        except Exception as exc:
            self.signals.failed.emit(self.op_name, str(exc))


class _UpdateSignals(QtCore.QObject):
    check_done = QtCore.Signal(object)
    install_done = QtCore.Signal(object)
    failed = QtCore.Signal(str)


class _UpdateCheckWorker(QtCore.QRunnable):
    def __init__(self, signals: _UpdateSignals) -> None:
        super().__init__()
        self.signals = signals

    def run(self) -> None:
        try:
            info = check_for_updates()
            self.signals.check_done.emit(info)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class _UpdateInstallWorker(QtCore.QRunnable):
    def __init__(self, download_url: str, plugin_dir: Path, signals: _UpdateSignals) -> None:
        super().__init__()
        self.download_url = download_url
        self.plugin_dir = plugin_dir
        self.signals = signals

    def run(self) -> None:
        try:
            updated = download_and_apply_update(self.download_url, self.plugin_dir)
            self.signals.install_done.emit(updated)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class SettingsDialog(QtWidgets.QDialog):
    """Settings modal with General, Team Mode (Admin), and Storage & Maintenance (Admin) tabs."""

    def __init__(
        self,
        settings: dict,
        thumb_cache: ThumbnailCache,
        team_ctx: Optional[TeamContext] = None,
        on_rebuild_ai: Optional[Callable[[], None]] = None,
        on_index_repaired: Optional[Callable[[], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.team_ctx = team_ctx or resolve_team_context(PLUGIN_DIR)
        self.settings = dict(settings)
        self.thumb_cache = thumb_cache
        self.on_rebuild_ai = on_rebuild_ai
        self.on_index_repaired = on_index_repaired
        self.team_config_changed = False
        self._orig_team_cfg = load_team_config(PLUGIN_DIR)
        self._last_health_report: Optional[dict] = None
        self._maint_busy = False

        self._maint_signals = _MaintSignals(self)
        self._maint_signals.finished.connect(self._on_maint_finished)
        self._maint_signals.failed.connect(self._on_maint_failed)

        title = "Atrium Settings"
        if self.team_ctx.is_read_only:
            title += " (Team Read-Only)"
        self.setWindowTitle(title)
        self.resize(760, 540) if self.team_ctx.is_admin else self.resize(580, 310)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setObjectName("SettingsTabs")
        outer.addWidget(self.tabs, stretch=1)

        # ================= Tab 1: General =================
        gen_tab = QtWidgets.QWidget()
        gen_layout = QtWidgets.QVBoxLayout(gen_tab)
        gen_layout.setContentsMargins(12, 12, 12, 12)
        gen_layout.setSpacing(10)

        form = QtWidgets.QFormLayout()
        form.setSpacing(8)

        root_row = QtWidgets.QHBoxLayout()
        self.root_edit = QtWidgets.QLineEdit(self.settings.get("library_root", str(DEFAULT_LIBRARY_ROOT)))
        root_browse = QtWidgets.QPushButton("Browse...")
        root_browse.clicked.connect(self._browse_root)
        if self.team_ctx.is_read_only:
            self.root_edit.setReadOnly(True)
            root_browse.setEnabled(False)
            root_browse.setToolTip("Managed by Team Admin")
        root_row.addWidget(self.root_edit)
        root_row.addWidget(root_browse)
        form.addRow("Library Root:", root_row)

        ext_row = QtWidgets.QHBoxLayout()
        self.ext_edit = QtWidgets.QLineEdit(self.settings.get("extractor_path", ""))
        self.ext_edit.setPlaceholderText("Auto-detect (7-Zip / WinRAR / UnRAR)")
        ext_detect = QtWidgets.QPushButton("Auto-Detect")
        ext_detect.clicked.connect(self._auto_detect_extractor)
        ext_browse = QtWidgets.QPushButton("Browse...")
        ext_browse.clicked.connect(self._browse_extractor)
        ext_row.addWidget(self.ext_edit)
        ext_row.addWidget(ext_detect)
        ext_row.addWidget(ext_browse)
        form.addRow("7-Zip / WinRAR:", ext_row)

        tools = detect_archive_tools()
        detected_str = " | ".join(tools.summary_list()) if tools.summary_list() else "None detected in Program Files"
        detected_lbl = QtWidgets.QLabel(f"<span style='color:{PALETTE['text_secondary']};'>Detected: {detected_str}</span>")
        detected_lbl.setWordWrap(True)
        form.addRow("", detected_lbl)

        ext_cache_preview = self.team_ctx.resolve_extracted_cache_root(self._current_lib_root())
        net_note = " (Local Fast SSD Cache)" if is_network_path(self._current_lib_root()) or self.team_ctx.is_read_only else ""
        cache_loc_lbl = QtWidgets.QLabel(
            f"<span style='color:{PALETTE['text_secondary']};'>Temp Extract Path{net_note}: {ext_cache_preview}</span>"
        )
        cache_loc_lbl.setWordWrap(True)
        form.addRow("", cache_loc_lbl)

        gen_layout.addLayout(form)

        cache_row = QtWidgets.QHBoxLayout()
        clear_ext_btn = QtWidgets.QPushButton("Clear Temp Extracted Cache")
        clear_ext_btn.clicked.connect(self._clear_extracted)
        cache_row.addWidget(clear_ext_btn)
        if self.team_ctx.is_admin:
            clear_thumb_btn = QtWidgets.QPushButton("Clear Thumbnail Cache")
            clear_thumb_btn.clicked.connect(self._clear_thumbs)
            clear_proxy_btn = QtWidgets.QPushButton("Clear Proxy Cache")
            clear_proxy_btn.clicked.connect(self._clear_proxies)
            cache_row.addWidget(clear_thumb_btn)
            cache_row.addWidget(clear_proxy_btn)
        cache_row.addStretch()
        gen_layout.addLayout(cache_row)

        if self.team_ctx.is_admin:
            ai_row = QtWidgets.QHBoxLayout()
            rebuild_ai_btn = QtWidgets.QPushButton("Rebuild / Update AI Visual && Color Index")
            rebuild_ai_btn.setToolTip(
                "Incrementally encode all local & cloud previews with offline CLIP and extract architectural colors."
            )
            rebuild_ai_btn.clicked.connect(self._trigger_rebuild_ai)
            idx_info = (
                f"Index ready ({AI_EMBEDDINGS_PATH.stat().st_size / (1024 * 1024):.1f} MB)"
                if AI_EMBEDDINGS_PATH.is_file()
                else "Index not built yet"
            )
            ai_status_lbl = QtWidgets.QLabel(f"<span style='color:{PALETTE['text_secondary']};'>CLIP Offline Index: {idx_info}</span>")
            ai_row.addWidget(rebuild_ai_btn)
            ai_row.addWidget(ai_status_lbl, stretch=1)
            gen_layout.addLayout(ai_row)

        if self.team_ctx.is_read_only:
            ro_info = QtWidgets.QLabel(
                f"<span style='color:{PALETTE['accent_text']};'>Running in TEAM • READ-ONLY mode. "
                f"Personal settings & favorites are stored locally in:<br>{self.team_ctx.local_user_dir}</span>"
            )
            ro_info.setWordWrap(True)
            gen_layout.addWidget(ro_info)

        upd_row = QtWidgets.QHBoxLayout()
        self.check_updates_btn = QtWidgets.QPushButton("Check for Updates")
        self.check_updates_btn.setToolTip("Check GitHub Releases for a newer version of Atrium.")
        self.check_updates_btn.clicked.connect(self._start_update_check)
        self.version_status_lbl = QtWidgets.QLabel(
            f"<span style='color:{PALETTE['text_secondary']};'>Current Version: v{APP_VERSION}</span>"
        )
        upd_row.addWidget(self.check_updates_btn)
        upd_row.addWidget(self.version_status_lbl, stretch=1)
        gen_layout.addLayout(upd_row)

        gen_layout.addStretch()
        self.tabs.addTab(gen_tab, "General")

        # ================= Tab 2 & 3 (Admin Only) =================
        if self.team_ctx.is_admin:
            self._build_team_mode_tab()
            self._build_maintenance_tab()
            self.tabs.currentChanged.connect(self._on_tab_changed)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton("Save Settings")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        outer.addLayout(btns)

    def _current_lib_root(self) -> Path:
        return Path(self.root_edit.text().strip() or DEFAULT_LIBRARY_ROOT)

    def _build_team_mode_tab(self) -> None:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        cur_host = get_current_hostname() or "UNKNOWN-PC"
        hdr_lbl = QtWidgets.QLabel(
            f"Share this library over LAN/NAS safely. Only listed <b>Admin Hosts</b> can edit/sync/delete; "
            f"all other workstations run in <b>TEAM • READ-ONLY</b> mode with local settings & extraction cache."
            f"<br><span style='color:{PALETTE['text_secondary']};'>Current PC Hostname: <b>{cur_host}</b></span>"
        )
        hdr_lbl.setWordWrap(True)
        layout.addWidget(hdr_lbl)

        self.chk_team_enabled = QtWidgets.QCheckBox("Enable Team / Read-Only Mode (team_config.json)")
        self.chk_team_enabled.setChecked(bool(self._orig_team_cfg.get("team_mode_enabled", False)))
        layout.addWidget(self.chk_team_enabled)

        hosts_grp = QtWidgets.QGroupBox("Authorized Admin Hostnames")
        hosts_grp.setObjectName("StudioSection")
        hg_layout = QtWidgets.QVBoxLayout(hosts_grp)
        hg_layout.setSpacing(6)

        self.admin_hosts_list = QtWidgets.QListWidget()
        self.admin_hosts_list.setObjectName("SimpleList")
        self.admin_hosts_list.setMaximumHeight(110)
        for h in self._orig_team_cfg.get("admin_hosts") or []:
            self.admin_hosts_list.addItem(str(h))
        hg_layout.addWidget(self.admin_hosts_list)

        h_btns = QtWidgets.QHBoxLayout()
        add_cur_btn = QtWidgets.QPushButton(f"Add Current PC ({cur_host})")
        add_cur_btn.clicked.connect(lambda _chk=False: self._add_admin_host(cur_host))
        add_custom_btn = QtWidgets.QPushButton("Add Hostname...")
        add_custom_btn.clicked.connect(self._prompt_add_admin_host)
        rem_host_btn = QtWidgets.QPushButton("Remove Selected")
        rem_host_btn.clicked.connect(self._remove_selected_admin_host)
        h_btns.addWidget(add_cur_btn)
        h_btns.addWidget(add_custom_btn)
        h_btns.addWidget(rem_host_btn)
        h_btns.addStretch()
        hg_layout.addLayout(h_btns)
        layout.addWidget(hosts_grp)

        perms_grp = QtWidgets.QGroupBox("Team Workstation Permissions")
        perms_grp.setObjectName("StudioSection")
        pg_layout = QtWidgets.QVBoxLayout(perms_grp)
        pg_layout.setSpacing(6)
        self.chk_team_allow_cloud = QtWidgets.QCheckBox("Allow Cloud (Telegram) browsing tab for Team PCs (Read-Only)")
        self.chk_team_allow_cloud.setChecked(bool(self._orig_team_cfg.get("allow_cloud_tab_for_team", False)))
        self.chk_team_allow_ai = QtWidgets.QCheckBox("Allow Read-Only AI Search for Team PCs (if _ai_venv & index available)")
        self.chk_team_allow_ai.setChecked(bool(self._orig_team_cfg.get("allow_ai_search_for_team", True)))
        pg_layout.addWidget(self.chk_team_allow_cloud)
        pg_layout.addWidget(self.chk_team_allow_ai)
        layout.addWidget(perms_grp)

        client_row = QtWidgets.QHBoxLayout()
        gen_client_btn = QtWidgets.QPushButton("Generate Team Client Script (install_team_client.ms)")
        gen_client_btn.setObjectName("PrimaryBtn")
        gen_client_btn.clicked.connect(self._generate_team_client_ms)
        client_row.addWidget(gen_client_btn)
        client_row.addStretch()
        layout.addLayout(client_row)

        layout.addStretch()
        self.tabs.addTab(tab, "Team Mode")

    def _add_admin_host(self, hostname: str) -> None:
        h = (hostname or "").strip()
        if not h:
            return
        existing = {self.admin_hosts_list.item(i).text().strip().lower() for i in range(self.admin_hosts_list.count())}
        if h.lower() not in existing:
            self.admin_hosts_list.addItem(h)

    def _prompt_add_admin_host(self) -> None:
        text, ok = QtWidgets.QInputDialog.getText(self, "Add Admin Hostname", "Enter workstation hostname (e.g. STUDIO-PC-01):")
        if ok and text.strip():
            self._add_admin_host(text.strip())

    def _remove_selected_admin_host(self) -> None:
        row = self.admin_hosts_list.currentRow()
        if row >= 0:
            self.admin_hosts_list.takeItem(row)

    def _generate_team_client_ms(self) -> None:
        try:
            out_path = generate_team_client_script(PLUGIN_DIR)
            QtWidgets.QMessageBox.information(
                self,
                "Team Client Script Generated",
                f"Created:\n{out_path}\n\n"
                "Share this _max_plugin folder over LAN/NAS and tell designers to drag & drop "
                "install_team_client.ms into their 3ds Max viewport.\n"
                "It launches in TEAM • READ-ONLY mode directly from the shared folder.",
            )
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Generate Script Failed", str(exc))

    def _build_maintenance_tab(self) -> None:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        top_row = QtWidgets.QHBoxLayout()
        self.maint_refresh_btn = QtWidgets.QPushButton("Refresh Audit")
        self.maint_refresh_btn.clicked.connect(self._run_storage_audit)
        self.maint_quick_btn = QtWidgets.QPushButton("Quick Safe Cleanup (Temp + Orphans)")
        self.maint_quick_btn.setObjectName("PrimaryBtn")
        self.maint_quick_btn.setToolTip("Clears temp extracted files, orphaned thumbnails, and orphaned TG previews only. Never deletes Trash or original assets.")
        self.maint_quick_btn.clicked.connect(self._run_quick_safe_cleanup)
        self.maint_status_lbl = QtWidgets.QLabel("Click 'Refresh Audit' to scan storage & caches.")
        self.maint_status_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']};")
        top_row.addWidget(self.maint_refresh_btn)
        top_row.addWidget(self.maint_quick_btn)
        top_row.addWidget(self.maint_status_lbl, stretch=1)
        layout.addLayout(top_row)

        self.audit_table = QtWidgets.QTableWidget(6, 4)
        self.audit_table.setHorizontalHeaderLabels(["Category", "Files", "Size", "Actions"])
        self.audit_table.setAlternatingRowColors(True)
        no_edit = getattr(QtWidgets.QAbstractItemView, "NoEditTriggers", None) or QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        self.audit_table.setEditTriggers(no_edit)
        self.audit_table.verticalHeader().setVisible(False)
        hdr = self.audit_table.horizontalHeader()
        stretch_mode = getattr(QtWidgets.QHeaderView, "Stretch", None) or QtWidgets.QHeaderView.ResizeMode.Stretch
        contents_mode = getattr(QtWidgets.QHeaderView, "ResizeToContents", None) or QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        hdr.setSectionResizeMode(0, stretch_mode)
        hdr.setSectionResizeMode(1, contents_mode)
        hdr.setSectionResizeMode(2, contents_mode)
        hdr.setSectionResizeMode(3, contents_mode)
        self.audit_table.setFixedHeight(210)

        rows_spec = [
            ("temp_extraction", "Temp Extraction Cache (_extracted_cache)"),
            ("orphaned_thumbs", "Orphaned Thumbnails (_thumb_cache)"),
            ("orphaned_tg_previews", "Orphaned Telegram Previews (_tg_previews)"),
            ("proxy_cache", "Auto-Proxy Cache (_proxy_cache)"),
            ("old_backups", "Old Backups & Undo Logs"),
            ("trash_folder", "Trash Folder (_97_No_Preview_To_Delete)"),
        ]
        self._audit_row_map: Dict[str, int] = {}
        for r_idx, (cat_key, label) in enumerate(rows_spec):
            self._audit_row_map[cat_key] = r_idx
            self.audit_table.setItem(r_idx, 0, QtWidgets.QTableWidgetItem(label))
            self.audit_table.setItem(r_idx, 1, QtWidgets.QTableWidgetItem("-"))
            self.audit_table.setItem(r_idx, 2, QtWidgets.QTableWidgetItem("-"))
            self.audit_table.setRowHeight(r_idx, 30)

            act_w = QtWidgets.QWidget()
            act_l = QtWidgets.QHBoxLayout(act_w)
            act_l.setContentsMargins(4, 2, 4, 2)
            act_l.setSpacing(4)
            if cat_key == "temp_extraction":
                b = QtWidgets.QPushButton("Clear Temp")
                b.clicked.connect(lambda _chk=False: self._run_clean_op("clean_temp", "Clearing Temp Extracted Cache..."))
                act_l.addWidget(b)
            elif cat_key == "orphaned_thumbs":
                b1 = QtWidgets.QPushButton("Clean Orphans")
                b1.clicked.connect(lambda _chk=False: self._run_clean_op("clean_orph_thumbs", "Cleaning orphaned thumbnails..."))
                b2 = QtWidgets.QPushButton("Clear All")
                b2.clicked.connect(lambda _chk=False: self._run_clean_op("clean_all_thumbs", "Clearing all cached thumbnails..."))
                act_l.addWidget(b1)
                act_l.addWidget(b2)
            elif cat_key == "orphaned_tg_previews":
                b = QtWidgets.QPushButton("Clean Orphans")
                b.clicked.connect(lambda _chk=False: self._run_clean_op("clean_orph_tg", "Cleaning orphaned TG previews..."))
                act_l.addWidget(b)
            elif cat_key == "proxy_cache":
                b1 = QtWidgets.QPushButton("Clean Orphans")
                b1.clicked.connect(lambda _chk=False: self._run_clean_op("clean_orph_proxies", "Cleaning orphaned proxies..."))
                b2 = QtWidgets.QPushButton("Clear All")
                b2.clicked.connect(lambda _chk=False: self._run_clean_op("clean_all_proxies", "Clearing all proxy cache..."))
                act_l.addWidget(b1)
                act_l.addWidget(b2)
            elif cat_key == "old_backups":
                b = QtWidgets.QPushButton("Clean Backups")
                b.clicked.connect(lambda _chk=False: self._run_clean_op("clean_backups", "Cleaning old backups & undo logs..."))
                act_l.addWidget(b)
            elif cat_key == "trash_folder":
                b_open = QtWidgets.QPushButton("Open")
                b_open.clicked.connect(self._open_trash_folder)
                b_empty = QtWidgets.QPushButton("Empty Trash")
                b_empty.setObjectName("DangerBtn")
                b_empty.clicked.connect(self._confirm_empty_trash)
                act_l.addWidget(b_open)
                act_l.addWidget(b_empty)
            self.audit_table.setCellWidget(r_idx, 3, act_w)

        layout.addWidget(self.audit_table)

        # Library Doctor section
        doc_grp = QtWidgets.QGroupBox("Library Doctor (Index Integrity & Auto-Repair)")
        doc_grp.setObjectName("StudioSection")
        doc_l = QtWidgets.QVBoxLayout(doc_grp)
        doc_l.setSpacing(6)

        doc_hdr = QtWidgets.QHBoxLayout()
        self.doc_check_btn = QtWidgets.QPushButton("Run Health Check")
        self.doc_check_btn.clicked.connect(self._run_health_check)
        self.doc_repair_btn = QtWidgets.QPushButton("Auto-Repair Index (Safe Backup First)")
        self.doc_repair_btn.setObjectName("PrimaryBtn")
        self.doc_repair_btn.setEnabled(False)
        self.doc_repair_btn.clicked.connect(self._confirm_auto_repair)
        self.doc_summary_lbl = QtWidgets.QLabel("Not scanned yet.")
        self.doc_summary_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']};")
        doc_hdr.addWidget(self.doc_check_btn)
        doc_hdr.addWidget(self.doc_repair_btn)
        doc_hdr.addWidget(self.doc_summary_lbl, stretch=1)
        doc_l.addLayout(doc_hdr)

        self.doc_report_box = QtWidgets.QPlainTextEdit()
        self.doc_report_box.setReadOnly(True)
        self.doc_report_box.setFixedHeight(96)
        self.doc_report_box.setPlaceholderText("Library Doctor check details will appear here...")
        doc_l.addWidget(self.doc_report_box)

        layout.addWidget(doc_grp)
        self.maint_tab_index = self.tabs.addTab(tab, "Storage & Maintenance")
        self._audit_initialized = False

    def _on_tab_changed(self, idx: int) -> None:
        if hasattr(self, "maint_tab_index") and idx == self.maint_tab_index and not getattr(self, "_audit_initialized", False):
            self._audit_initialized = True
            self._run_storage_audit()

    def _start_maint_task(self, op_name: str, status_msg: str, fn: Callable[[], Any]) -> None:
        if self._maint_busy:
            QtWidgets.QMessageBox.information(self, "Maintenance Busy", "Another scan or cleanup task is currently running.")
            return
        self._maint_busy = True
        self.maint_status_lbl.setText(status_msg)
        task = _MaintTask(op_name, fn, self._maint_signals)
        QtCore.QThreadPool.globalInstance().start(task)

    def _run_storage_audit(self) -> None:
        lib_root = self._current_lib_root()
        ext_root = self.team_ctx.resolve_extracted_cache_root(lib_root)
        self._start_maint_task(
            "audit",
            "Scanning storage & caches...",
            lambda: maintenance_manager.scan_storage_audit(lib_root, PLUGIN_DIR, ext_root),
        )

    def _run_quick_safe_cleanup(self) -> None:
        lib_root = self._current_lib_root()
        ext_root = self.team_ctx.resolve_extracted_cache_root(lib_root)
        self._start_maint_task(
            "quick_clean",
            "Running Quick Safe Cleanup (Temp + Orphans)...",
            lambda: maintenance_manager.quick_safe_cleanup(lib_root, PLUGIN_DIR, ext_root),
        )

    def _run_clean_op(self, op_name: str, status_msg: str) -> None:
        lib_root = self._current_lib_root()
        ext_root = self.team_ctx.resolve_extracted_cache_root(lib_root)
        fn_map: Dict[str, Callable[[], dict]] = {
            "clean_temp": lambda: maintenance_manager.clean_temp_extraction(ext_root),
            "clean_orph_thumbs": lambda: maintenance_manager.clean_orphaned_thumbnails(lib_root, PLUGIN_DIR),
            "clean_all_thumbs": lambda: maintenance_manager.clean_all_thumbnails(PLUGIN_DIR),
            "clean_orph_tg": lambda: maintenance_manager.clean_orphaned_tg_previews(lib_root, PLUGIN_DIR),
            "clean_orph_proxies": lambda: maintenance_manager.clean_orphaned_proxies(lib_root, PLUGIN_DIR),
            "clean_all_proxies": lambda: maintenance_manager.clean_all_proxies(lib_root),
            "clean_backups": lambda: maintenance_manager.clean_old_backups(lib_root, PLUGIN_DIR),
        }
        fn = fn_map.get(op_name)
        if fn is None:
            return
        if op_name == "clean_all_thumbs":
            self.thumb_cache._mem_cache.clear()
        self._start_maint_task(op_name, status_msg, fn)

    def _open_trash_folder(self) -> None:
        trash_dir = self._current_lib_root() / "_97_No_Preview_To_Delete"
        trash_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(trash_dir))
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Open Folder", str(exc))

    def _confirm_empty_trash(self) -> None:
        trash_dir = self._current_lib_root() / "_97_No_Preview_To_Delete"
        res = QtWidgets.QMessageBox.warning(
            self,
            "Confirm Empty Trash",
            f"Permanently delete ALL files inside:\n{trash_dir}\n\nThis action CANNOT be undone!",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        yes_btn = getattr(QtWidgets.QMessageBox, "Yes", None) or QtWidgets.QMessageBox.StandardButton.Yes
        if res != yes_btn:
            return
        lib_root = self._current_lib_root()
        self._start_maint_task(
            "empty_trash",
            "Emptying Trash folder permanently...",
            lambda: maintenance_manager.empty_trash_folder(lib_root),
        )

    def _run_health_check(self) -> None:
        lib_root = self._current_lib_root()
        self._start_maint_task(
            "health_check",
            "Running Library Doctor health check...",
            lambda: maintenance_manager.run_health_check(
                lib_root,
                PLUGIN_DIR,
                self.team_ctx.personal_collections_path,
                self.team_ctx.shared_collections_path,
            ),
        )

    def _confirm_auto_repair(self) -> None:
        if not self._last_health_report or int(self._last_health_report.get("total_issues", 0)) <= 0:
            return
        cnt = int(self._last_health_report["total_issues"])
        res = QtWidgets.QMessageBox.question(
            self,
            "Confirm Auto-Repair Index",
            f"Library Doctor found {cnt} broken index/preview/collection reference(s).\n\n"
            "Timestamped backups (*.before_repair_*) will be created before cleaning index files.\n"
            "No original 3D assets on disk will be deleted. Proceed?",
        )
        yes_btn = getattr(QtWidgets.QMessageBox, "Yes", None) or QtWidgets.QMessageBox.StandardButton.Yes
        if res != yes_btn:
            return
        lib_root = self._current_lib_root()
        self._start_maint_task(
            "auto_repair",
            "Creating backups and repairing indexes...",
            lambda: maintenance_manager.auto_repair_index(
                lib_root,
                PLUGIN_DIR,
                self.team_ctx.personal_collections_path,
                self.team_ctx.shared_collections_path,
            ),
        )

    def _on_maint_finished(self, op_name: str, res: object) -> None:
        self._maint_busy = False
        if not isinstance(res, dict):
            return

        if op_name == "audit":
            cats = res.get("categories") or {}
            for cat_key, r_idx in self._audit_row_map.items():
                info = cats.get(cat_key) or {}
                fc = int(info.get("file_count", 0))
                mb = float(info.get("mb", 0.0))
                gb = float(info.get("gb", 0.0))
                sz_str = f"{gb:.2f} GB" if mb >= 1024 else f"{mb:.1f} MB"
                self.audit_table.item(r_idx, 1).setText(f"{fc:,}")
                self.audit_table.item(r_idx, 2).setText(sz_str)
            safe_mb = float(res.get("reclaimable_safe_bytes", 0)) / (1024 * 1024)
            tot_gb = float(res.get("total_bytes", 0)) / (1024 * 1024 * 1024)
            self.maint_status_lbl.setText(f"Audited: {tot_gb:.2f} GB total | Safe reclaimable: {safe_mb:.1f} MB")
            return

        if op_name == "health_check":
            self._last_health_report = res
            tot_issues = int(res.get("total_issues", 0))
            self.doc_repair_btn.setEnabled(tot_issues > 0)
            col = PALETTE["accent"] if tot_issues == 0 else PALETTE["text_primary"]
            self.doc_summary_lbl.setText(
                f"<span style='color:{col}; font-weight:600;'>{tot_issues} issue(s) found</span>"
            )
            lines = [
                f"Checked: {res.get('checked_blocks', 0)} blocks, {res.get('checked_assets', 0)} assets, {res.get('checked_cloud', 0)} cloud items",
                f"- Missing block main files: {res.get('missing_block_files_count', 0)}",
                f"- Broken/0-byte block previews: {res.get('broken_block_previews_count', 0)}",
                f"- Missing asset main files: {res.get('missing_asset_files_count', 0)}",
                f"- Broken/0-byte asset previews: {res.get('broken_asset_previews_count', 0)}",
                f"- Stale personal favorite IDs: {res.get('stale_personal_favorites_count', 0)}",
                f"- Stale personal collection refs: {res.get('stale_personal_collection_refs_count', 0)}",
                f"- Stale shared collection refs: {res.get('stale_shared_collection_refs_count', 0)}",
            ]
            samples = res.get("samples") or {}
            for s_key in ("missing_block_files", "broken_block_previews", "missing_asset_files", "broken_asset_previews"):
                items = samples.get(s_key) or []
                if items:
                    lines.append(f"  Sample {s_key}: " + ", ".join(str(x.get("name") or x.get("id")) for x in items[:5]))
            self.doc_report_box.setPlainText("\n".join(lines))
            self.maint_status_lbl.setText(f"Health check completed ({tot_issues} issues).")
            return

        if op_name == "auto_repair":
            lines = [
                "Auto-Repair completed cleanly:",
                f"- Backups created: {len(res.get('backups_created') or [])}",
                f"- Removed missing block entries: {res.get('removed_missing_blocks', 0)}",
                f"- Stripped broken block previews: {res.get('stripped_broken_block_previews', 0)}",
                f"- Removed missing asset entries: {res.get('removed_missing_assets', 0)}",
                f"- Stripped broken asset previews: {res.get('stripped_broken_asset_previews', 0)}",
                f"- Pruned stale collection refs: {res.get('pruned_collection_refs', 0)}",
            ]
            self.doc_report_box.setPlainText("\n".join(lines))
            self.doc_repair_btn.setEnabled(False)
            self.doc_summary_lbl.setText(f"<span style='color:{PALETTE['accent']};'>Repaired successfully.</span>")
            self.maint_status_lbl.setText("Index auto-repair finished.")
            if self.on_index_repaired is not None:
                self.on_index_repaired()
            return

        # Cleanup operations
        removed = int(res.get("removed_files", 0))
        freed_mb = float(res.get("freed_bytes", 0)) / (1024 * 1024)
        errs = res.get("errors") or []
        msg = f"Removed {removed:,} file(s), freed {freed_mb:.1f} MB."
        if errs:
            msg += f" ({len(errs)} error(s))"
        self.maint_status_lbl.setText(msg)
        self._run_storage_audit()

    def _on_maint_failed(self, op_name: str, err: str) -> None:
        self._maint_busy = False
        self.maint_status_lbl.setText(f"{op_name} failed: {err}")

    def _browse_root(self) -> None:
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Select 3D Library Root", self.root_edit.text())
        if chosen:
            self.root_edit.setText(chosen)

    def _browse_extractor(self) -> None:
        chosen, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select 7z.exe / WinRAR.exe / UnRAR.exe",
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            "Executables (*.exe)",
        )
        if chosen:
            self.ext_edit.setText(chosen)

    def _auto_detect_extractor(self) -> None:
        tools = detect_archive_tools()
        pref = tools.unrar or tools.winrar or tools.seven_zip or ""
        if pref:
            self.ext_edit.setText(pref)
        else:
            QtWidgets.QMessageBox.information(self, "Auto-Detect", "No 7z.exe, WinRAR.exe, or UnRAR.exe found.")

    def _clear_extracted(self) -> None:
        cache_dir = self.team_ctx.resolve_extracted_cache_root(self._current_lib_root())
        cnt = clear_extracted_cache(cache_dir)
        QtWidgets.QMessageBox.information(self, "Extracted Cache Cleared", f"Removed {cnt} cached folder(s) from:\n{cache_dir}")

    def _clear_thumbs(self) -> None:
        cnt = self.thumb_cache.clear_cache()
        QtWidgets.QMessageBox.information(self, "Thumbnail Cache Cleared", f"Removed {cnt} cached thumbnail(s).")

    def _clear_proxies(self) -> None:
        cache_dir = self._current_lib_root() / "_proxy_cache"
        cnt = clear_proxy_cache(cache_dir)
        QtWidgets.QMessageBox.information(self, "Proxy Cache Cleared", f"Removed {cnt} cached proxy folder(s) from:\n{cache_dir}")

    def _trigger_rebuild_ai(self) -> None:
        if self.on_rebuild_ai is not None:
            self._save()
            self.on_rebuild_ai()

    def _open_releases_page(self, url: str = RELEASES_PAGE_URL) -> None:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url or RELEASES_PAGE_URL))

    def _start_update_check(self) -> None:
        self.check_updates_btn.setEnabled(False)
        self.check_updates_btn.setText("Checking...")
        self.version_status_lbl.setText(
            f"<span style='color:{PALETTE['accent_text']};'>Checking GitHub for updates (v{APP_VERSION})...</span>"
        )
        self._upd_signals = _UpdateSignals(self)
        self._upd_signals.check_done.connect(self._on_update_check_done)
        self._upd_signals.failed.connect(self._on_update_check_failed)
        QtCore.QThreadPool.globalInstance().start(_UpdateCheckWorker(self._upd_signals))

    @QtCore.Slot(object)
    def _on_update_check_done(self, info: dict) -> None:
        self.check_updates_btn.setEnabled(True)
        self.check_updates_btn.setText("Check for Updates")
        self.version_status_lbl.setText(
            f"<span style='color:{PALETTE['text_secondary']};'>Current Version: v{APP_VERSION}</span>"
        )
        if not info.get("has_update"):
            QtWidgets.QMessageBox.information(
                self,
                "Atrium Updates",
                f"You're up to date (v{APP_VERSION}).",
            )
            return
        self._show_update_dialog(info)

    @QtCore.Slot(str)
    def _on_update_check_failed(self, err_msg: str) -> None:
        self.check_updates_btn.setEnabled(True)
        self.check_updates_btn.setText("Check for Updates")
        self.version_status_lbl.setText(
            f"<span style='color:{PALETTE['text_secondary']};'>Current Version: v{APP_VERSION}</span>"
        )
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle("Update Check Failed")
        box.setText(f"Could not check for updates:\n{err_msg}")
        open_btn = box.addButton("Open Download Page", QtWidgets.QMessageBox.ActionRole)
        box.addButton(QtWidgets.QMessageBox.Ok)
        box.exec_()
        if box.clickedButton() == open_btn:
            self._open_releases_page(RELEASES_PAGE_URL)

    def _show_update_dialog(self, info: dict) -> None:
        latest_ver = str(info.get("latest_version") or "")
        notes = str(info.get("release_notes") or "No release notes provided.")
        dl_url = str(info.get("download_url") or "")
        html_url = str(info.get("html_url") or RELEASES_PAGE_URL)

        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(f"Atrium Update Available — v{latest_ver}")
        dlg.setMinimumSize(460, 320)
        lay = QtWidgets.QVBoxLayout(dlg)

        hdr = QtWidgets.QLabel(
            f"<b>Atrium v{latest_ver}</b> is available (installed: v{APP_VERSION}).<br>"
            "<span style='color:#9AA8B0;'>Your settings, Telegram sessions, databases, and caches will be preserved.</span>"
        )
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        notes_box = QtWidgets.QPlainTextEdit()
        notes_box.setReadOnly(True)
        notes_box.setPlainText(notes)
        lay.addWidget(notes_box, stretch=1)

        btn_row = QtWidgets.QHBoxLayout()
        browser_btn = QtWidgets.QPushButton("Open Download Page")
        browser_btn.clicked.connect(lambda: self._open_releases_page(html_url))
        update_btn = QtWidgets.QPushButton("Update Now")
        update_btn.setObjectName("PrimaryBtn")
        update_btn.setEnabled(bool(dl_url))
        cancel_btn = QtWidgets.QPushButton("Later")
        cancel_btn.clicked.connect(dlg.reject)

        btn_row.addWidget(browser_btn)
        btn_row.addStretch()
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(update_btn)
        lay.addLayout(btn_row)

        def _do_install() -> None:
            update_btn.setEnabled(False)
            update_btn.setText("Updating...")
            cancel_btn.setEnabled(False)
            self._inst_signals = _UpdateSignals(dlg)
            self._inst_signals.install_done.connect(lambda files: _on_inst_ok(files, dlg))
            self._inst_signals.failed.connect(lambda err: _on_inst_err(err, dlg, update_btn, cancel_btn, html_url))
            QtCore.QThreadPool.globalInstance().start(
                _UpdateInstallWorker(dl_url, PLUGIN_DIR, self._inst_signals)
            )

        def _on_inst_ok(files: list, modal: QtWidgets.QDialog) -> None:
            modal.accept()
            QtWidgets.QMessageBox.information(
                self,
                "Atrium Updated",
                f"Successfully updated to Atrium v{latest_ver} ({len(files)} file(s) updated).\n\n"
                "Please close and reopen the Atrium window (or restart 3ds Max) to activate the new version.",
            )

        def _on_inst_err(
            err: str,
            modal: QtWidgets.QDialog,
            upd_b: QtWidgets.QPushButton,
            can_b: QtWidgets.QPushButton,
            page_url: str,
        ) -> None:
            upd_b.setEnabled(True)
            upd_b.setText("Update Now")
            can_b.setEnabled(True)
            box = QtWidgets.QMessageBox(modal)
            box.setIcon(QtWidgets.QMessageBox.Warning)
            box.setWindowTitle("Update Failed")
            box.setText(f"Could not apply update:\n{err}")
            open_b = box.addButton("Open Download Page", QtWidgets.QMessageBox.ActionRole)
            box.addButton(QtWidgets.QMessageBox.Ok)
            box.exec_()
            if box.clickedButton() == open_b:
                self._open_releases_page(page_url)

        update_btn.clicked.connect(_do_install)
        dlg.exec_()

    def _save(self) -> None:
        if not self.team_ctx.is_read_only:
            self.settings["library_root"] = self.root_edit.text().strip() or str(DEFAULT_LIBRARY_ROOT)
        self.settings["extractor_path"] = self.ext_edit.text().strip()

        if self.team_ctx.is_admin and hasattr(self, "chk_team_enabled"):
            hosts = [self.admin_hosts_list.item(i).text().strip() for i in range(self.admin_hosts_list.count())]
            new_cfg = {
                "team_mode_enabled": bool(self.chk_team_enabled.isChecked()),
                "admin_hosts": [h for h in hosts if h],
                "allow_cloud_tab_for_team": bool(self.chk_team_allow_cloud.isChecked()),
                "allow_ai_search_for_team": bool(self.chk_team_allow_ai.isChecked()),
            }
            cfg_exists = (PLUGIN_DIR / "team_config.json").is_file()
            if cfg_exists or new_cfg["team_mode_enabled"] or new_cfg != self._orig_team_cfg:
                save_team_config(PLUGIN_DIR, new_cfg)
                self.team_config_changed = True
        self.accept()


class TelegramSettingsDialog(QtWidgets.QDialog):
    """Settings & Login modal for Telegram Hybrid Cloud + Auto-Inbox."""

    def __init__(self, library_root: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Atrium — Telegram Hybrid Settings")
        self.resize(580, 480)
        self.library_root = library_root
        self._status_proc: Optional[QtCore.QProcess] = None
        self._status_buf = ""

        self.cfg = self._load_tg_config()
        self._build_ui()
        self._check_status_async()

    def _load_tg_config(self) -> dict:
        defaults = {
            "api_id": "",
            "api_hash": "",
            "inbox_channel": "",
            "cloud_channels": [],
            "initial_fetch_limit": 200,
            "backfill_fetch_limit": 500,
            "auto_save_cloud_to_local": True,
            "auto_dedup": True,
            "library_root": self.library_root,
        }
        if TG_CONFIG_PATH.is_file():
            try:
                loaded = json.loads(TG_CONFIG_PATH.read_text(encoding="utf-8"))
                defaults.update(loaded)
            except Exception:
                pass
        return defaults

    def _save_tg_config(self) -> None:
        channels = [self.cloud_list.item(i).text().strip() for i in range(self.cloud_list.count()) if self.cloud_list.item(i).text().strip()]
        payload = {
            "api_id": self.api_id_edit.text().strip(),
            "api_hash": self.api_hash_edit.text().strip(),
            "inbox_channel": self.inbox_edit.text().strip(),
            "cloud_channels": channels,
            "initial_fetch_limit": int(self.limit_spin.value()),
            "backfill_fetch_limit": int(self.backfill_spin.value()),
            "auto_save_cloud_to_local": bool(self.auto_save_chk.isChecked()),
            "auto_dedup": bool(self.auto_dedup_chk.isChecked()),
            "library_root": self.library_root,
        }
        TG_CONFIG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)

        # Connection status header
        status_row = QtWidgets.QHBoxLayout()
        self.status_badge = QtWidgets.QLabel("Status: Checking...")
        self.status_badge.setStyleSheet(
            f"font-weight: bold; padding: 6px 10px; border-radius: 5px; background-color: {PALETTE['border']}; color: {PALETTE['text_primary']};"
        )
        status_row.addWidget(self.status_badge, stretch=1)

        refresh_btn = QtWidgets.QPushButton("Refresh Status")
        refresh_btn.clicked.connect(self._check_status_async)
        status_row.addWidget(refresh_btn)

        login_btn = QtWidgets.QPushButton("Login to Telegram (Terminal)")
        login_btn.setObjectName("PrimaryBtn")
        login_btn.clicked.connect(self._launch_terminal_login)
        status_row.addWidget(login_btn)
        layout.addLayout(status_row)

        form = QtWidgets.QFormLayout()
        self.api_id_edit = QtWidgets.QLineEdit(str(self.cfg.get("api_id", "")))
        self.api_id_edit.setPlaceholderText("e.g. 12345678 (from my.telegram.org)")
        form.addRow("API ID:", self.api_id_edit)

        hash_row = QtWidgets.QHBoxLayout()
        self.api_hash_edit = QtWidgets.QLineEdit(str(self.cfg.get("api_hash", "")))
        echo_enum = getattr(QtWidgets.QLineEdit, "EchoMode", QtWidgets.QLineEdit)
        self.api_hash_edit.setEchoMode(echo_enum.Password)
        self.api_hash_edit.setPlaceholderText("32-character api_hash")
        show_chk = QtWidgets.QCheckBox("Show")
        show_chk.toggled.connect(lambda on: self.api_hash_edit.setEchoMode(echo_enum.Normal if on else echo_enum.Password))
        hash_row.addWidget(self.api_hash_edit)
        hash_row.addWidget(show_chk)
        form.addRow("API Hash:", hash_row)

        self.inbox_edit = QtWidgets.QLineEdit(str(self.cfg.get("inbox_channel", "")))
        self.inbox_edit.setPlaceholderText("@my_inbox_channel or https://t.me/...")
        form.addRow("Inbox Channel:", self.inbox_edit)

        self.limit_spin = QtWidgets.QSpinBox()
        self.limit_spin.setRange(10, 5000)
        self.limit_spin.setValue(int(self.cfg.get("initial_fetch_limit", 200)))
        form.addRow("Initial Fetch Limit:", self.limit_spin)

        self.backfill_spin = QtWidgets.QSpinBox()
        self.backfill_spin.setRange(50, 5000)
        self.backfill_spin.setSingleStep(100)
        self.backfill_spin.setValue(int(self.cfg.get("backfill_fetch_limit", 500)))
        form.addRow("Older Backfill Batch Size:", self.backfill_spin)

        self.auto_save_chk = QtWidgets.QCheckBox("Auto-save downloaded cloud blocks to local library")
        self.auto_save_chk.setChecked(bool(self.cfg.get("auto_save_cloud_to_local", True)))
        form.addRow("", self.auto_save_chk)

        self.auto_dedup_chk = QtWidgets.QCheckBox("Auto-Deduplicate Across Channels")
        self.auto_dedup_chk.setChecked(bool(self.cfg.get("auto_dedup", True)))
        form.addRow("", self.auto_dedup_chk)
        layout.addLayout(form)

        # Cloud channels list manager
        layout.addWidget(QtWidgets.QLabel("Cloud Channels (@username, t.me link, or channel ID):"))
        self.cloud_list = QtWidgets.QListWidget()
        for ch in self.cfg.get("cloud_channels") or []:
            self.cloud_list.addItem(str(ch))
        layout.addWidget(self.cloud_list, stretch=1)

        ch_add_row = QtWidgets.QHBoxLayout()
        self.new_ch_edit = QtWidgets.QLineEdit()
        self.new_ch_edit.setPlaceholderText("Add channel e.g. @3dsky_blocks")
        add_btn = QtWidgets.QPushButton("Add Channel")
        add_btn.clicked.connect(self._add_channel)
        rem_btn = QtWidgets.QPushButton("Remove Selected")
        rem_btn.clicked.connect(self._remove_selected_channel)
        ch_add_row.addWidget(self.new_ch_edit, stretch=1)
        ch_add_row.addWidget(add_btn)
        ch_add_row.addWidget(rem_btn)
        layout.addLayout(ch_add_row)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton("Save Telegram Settings")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _add_channel(self) -> None:
        val = self.new_ch_edit.text().strip()
        if not val:
            return
        existing = {self.cloud_list.item(i).text().strip().lower() for i in range(self.cloud_list.count())}
        if val.lower() not in existing:
            self.cloud_list.addItem(val)
        self.new_ch_edit.clear()

    def _remove_selected_channel(self) -> None:
        row = self.cloud_list.currentRow()
        if row >= 0:
            self.cloud_list.takeItem(row)

    def _launch_terminal_login(self) -> None:
        if not self.api_id_edit.text().strip() or not self.api_hash_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Missing Credentials", "Please enter both API ID and API Hash first.")
            return
        if not TG_VENV_PYTHON.is_file():
            QtWidgets.QMessageBox.information(
                self,
                "Telegram Setup Required",
                "Telegram environment (_tg_venv) is not installed yet.\n\n"
                f"To enable Telegram Cloud & Inbox sync, run:\n{PLUGIN_DIR / 'setup_telegram.bat'}\n\n"
                "Your local Atrium library continues to work normally without it.",
            )
            return
        self._save_tg_config()
        creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen(
            ["cmd.exe", "/k", str(TG_VENV_PYTHON), str(TG_WORKER_PATH), "--login"],
            creationflags=creationflags,
        )
        self.status_badge.setText("Status: Terminal login opened — click 'Refresh Status' after finishing.")

    def _check_status_async(self) -> None:
        if not TG_VENV_PYTHON.is_file() or not TG_WORKER_PATH.is_file():
            self.status_badge.setText("Status: Not installed — run setup_telegram.bat inside _max_plugin")
            self.status_badge.setStyleSheet(
                f"font-weight: bold; padding: 6px 10px; border-radius: 5px; background-color: #3B201C; color: {PALETTE['text_primary']};"
            )
            return
        if self._status_proc is not None:
            self._status_proc.kill()
        self._save_tg_config()
        self._status_buf = ""
        self.status_badge.setText("Status: Checking...")
        proc = QtCore.QProcess(self)
        proc.readyReadStandardOutput.connect(self._on_status_stdout)
        proc.finished.connect(self._on_status_done)
        self._status_proc = proc
        proc.start(str(TG_VENV_PYTHON), [str(TG_WORKER_PATH), "--check-status"])

    def _on_status_stdout(self) -> None:
        if self._status_proc is None:
            return
        raw = bytes(self._status_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._status_buf += raw
        while "\n" in self._status_buf:
            line, self._status_buf = self._status_buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if obj.get("type") == "status":
                if obj.get("authorized"):
                    user = obj.get("user", "Authorized")
                    self.status_badge.setText(f"Status: Connected ({user})")
                    self.status_badge.setStyleSheet(
                        f"font-weight: bold; padding: 6px 10px; border-radius: 5px; background-color: {PALETTE['border']}; color: {PALETTE['accent']};"
                    )
                elif not obj.get("configured"):
                    self.status_badge.setText("Status: Not Configured (enter API ID & Hash)")
                    self.status_badge.setStyleSheet(
                        f"font-weight: bold; padding: 6px 10px; border-radius: 5px; background-color: {PALETTE['mauve']}; color: {PALETTE['text_primary']};"
                    )
                else:
                    self.status_badge.setText("Status: Not Logged In (click Login to Telegram)")
                    self.status_badge.setStyleSheet(
                        f"font-weight: bold; padding: 6px 10px; border-radius: 5px; background-color: #3B201C; color: {PALETTE['text_primary']};"
                    )

    def _on_status_done(self) -> None:
        self._status_proc = None

    def closeEvent(self, event) -> None:
        if self._status_proc is not None:
            self._status_proc.kill()
            self._status_proc = None
        super().closeEvent(event)

    def _on_save(self) -> None:
        if self._status_proc is not None:
            self._status_proc.kill()
            self._status_proc = None
        self._save_tg_config()
        self.accept()


class AutoClassifyDialog(QtWidgets.QDialog):
    """Configuration modal for Zero-Shot CLIP Auto-Tagging & Auto-Categorization."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Atrium — AI Auto-Tag & Categorize (Offline CLIP)")
        self.resize(480, 250)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)

        intro = QtWidgets.QLabel(
            "Automatically enrich blocks or materials with architectural tags (and optionally assign categories) "
            "using your offline CLIP visual embeddings without overwriting manual tags."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {PALETTE['text_secondary']};")
        layout.addWidget(intro)

        form = QtWidgets.QFormLayout()
        form.setSpacing(8)

        self.mode_combo = QtWidgets.QComboBox()
        self.mode_combo.addItem("Tags Only (Safe — keep existing categories)", "tags_only")
        self.mode_combo.addItem("Tags + Category (Auto-classify & move/update)", "tags_and_category")
        form.addRow("Mode:", self.mode_combo)

        self.scope_combo = QtWidgets.QComboBox()
        self.scope_combo.addItem("Ambiguous Only (Numeric IDs, <2 tags, default/unknown category)", "ambiguous")
        self.scope_combo.addItem("All Items in Selected Asset Type", "all")
        form.addRow("Scope:", self.scope_combo)

        self.asset_combo = QtWidgets.QComboBox()
        self.asset_combo.addItem("Blocks", "block")
        self.asset_combo.addItem("Materials", "material")
        self.asset_combo.addItem("Both Blocks & Materials", "all")
        form.addRow("Asset Type:", self.asset_combo)

        self.conf_spin = QtWidgets.QDoubleSpinBox()
        self.conf_spin.setRange(0.15, 0.40)
        self.conf_spin.setSingleStep(0.01)
        self.conf_spin.setDecimals(2)
        self.conf_spin.setValue(0.23)
        form.addRow("Min Confidence:", self.conf_spin)

        layout.addLayout(form)
        layout.addStretch()

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        run_btn = QtWidgets.QPushButton("Run AI Auto-Tag & Categorize")
        run_btn.setObjectName("PrimaryBtn")
        run_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(run_btn)
        layout.addLayout(btns)

    def selected_options(self) -> dict:
        return {
            "mode": str(self.mode_combo.currentData()),
            "scope": str(self.scope_combo.currentData()),
            "asset_type": str(self.asset_combo.currentData()),
            "min_confidence": float(self.conf_spin.value()),
        }


class VisualDuplicatesDialog(QtWidgets.QDialog):
    """Side-by-side CLIP Visual Duplicate Finder & safe cleanup modal."""

    def __init__(self, browser: "LibraryBrowserWidget", parent=None) -> None:
        super().__init__(parent)
        self.browser = browser
        self.setWindowTitle("Atrium — Visual Duplicate Finder (CLIP)")
        self.resize(940, 660)
        self._scan_proc: Optional[QtCore.QProcess] = None
        self._stdout_buf = ""
        self._stderr_buf = ""
        self.groups: List[dict] = []

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QtWidgets.QLabel("Similarity Threshold:"))
        self.thresh_spin = QtWidgets.QSpinBox()
        self.thresh_spin.setRange(92, 99)
        self.thresh_spin.setValue(96)
        self.thresh_spin.setSuffix("%")
        top.addWidget(self.thresh_spin)

        top.addWidget(QtWidgets.QLabel("Type:"))
        self.atype_combo = QtWidgets.QComboBox()
        self.atype_combo.addItem("All (Blocks & Materials)", "all")
        self.atype_combo.addItem("Blocks Only", "block")
        self.atype_combo.addItem("Materials Only", "material")
        top.addWidget(self.atype_combo)

        self.scan_btn = QtWidgets.QPushButton("Scan Visual Duplicates")
        self.scan_btn.setObjectName("PrimaryBtn")
        self.scan_btn.clicked.connect(self.start_scan)
        top.addWidget(self.scan_btn)

        top.addStretch()

        self.keep_local_btn = QtWidgets.QPushButton("Keep Local && Hide Cloud Duplicates")
        self.keep_local_btn.setObjectName("SecondaryActionBtn")
        self.keep_local_btn.setEnabled(False)
        self.keep_local_btn.clicked.connect(self._keep_local_hide_cloud)
        top.addWidget(self.keep_local_btn)
        layout.addLayout(top)

        self.info_lbl = QtWidgets.QLabel("Click 'Scan Visual Duplicates' to compare normalized CLIP vectors across local and cloud items.")
        self.info_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']};")
        layout.addWidget(self.info_lbl)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll_body = QtWidgets.QWidget()
        self.scroll_layout = QtWidgets.QVBoxLayout(self.scroll_body)
        self.scroll_layout.setContentsMargins(6, 6, 6, 6)
        self.scroll_layout.setSpacing(10)
        self.scroll_layout.addStretch()
        self.scroll.setWidget(self.scroll_body)
        layout.addWidget(self.scroll, stretch=1)

        bottom = QtWidgets.QHBoxLayout()
        bottom.addStretch()
        close_btn = QtWidgets.QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)

    def start_scan(self) -> None:
        if not self.browser._ensure_ai_worker_ready() or not self.browser._ensure_ai_index_exists():
            return
        if self._scan_proc is not None:
            self._scan_proc.kill()
            self._scan_proc = None

        self._stdout_buf = ""
        self._stderr_buf = ""
        self.groups = []
        self._rebuild_cards()
        self.scan_btn.setEnabled(False)
        self.keep_local_btn.setEnabled(False)
        self.info_lbl.setText("Scanning CLIP vector matrix...")

        thresh = round(float(self.thresh_spin.value()) / 100.0, 2)
        atype = str(self.atype_combo.currentData())
        args = [
            str(AI_WORKER_PATH),
            "--library-root",
            str(self.browser.get_library_root()),
            "--embeddings",
            str(AI_EMBEDDINGS_PATH),
            "--find-visual-duplicates",
            "--threshold",
            str(thresh),
            "--asset-type",
            atype,
        ]
        proc = QtCore.QProcess(self)
        proc.readyReadStandardOutput.connect(self._on_stdout)
        proc.readyReadStandardError.connect(self._on_stderr)
        proc.finished.connect(self._on_finished)
        self._scan_proc = proc
        proc.start(str(AI_VENV_PYTHON), args)

    def _on_stdout(self) -> None:
        if self._scan_proc is None:
            return
        raw = bytes(self._scan_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._stdout_buf += raw
        while "\n" in self._stdout_buf:
            line, self._stdout_buf = self._stdout_buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            self._handle_msg(obj)

    def _on_stderr(self) -> None:
        if self._scan_proc is None:
            return
        self._stderr_buf += bytes(self._scan_proc.readAllStandardError()).decode("utf-8", errors="replace")

    def _handle_msg(self, obj: dict) -> None:
        mtype = obj.get("type")
        if mtype == "progress":
            self.info_lbl.setText(obj.get("message", "Scanning..."))
        elif mtype == "error":
            self.info_lbl.setText(f"Error: {obj.get('message', 'Unknown error')}")
        elif mtype == "visual_duplicates":
            self.groups = list(obj.get("groups") or [])
            self.info_lbl.setText(
                f"Found {len(self.groups)} duplicate group(s) ({obj.get('total_items', 0)} items) at >= {int(round(float(obj.get('threshold', 0.96)) * 100))}%."
            )
            self._rebuild_cards()

    def _on_finished(self, _exit_code: int, _exit_status: object = None) -> None:
        if self._stdout_buf.strip():
            try:
                self._handle_msg(json.loads(self._stdout_buf.strip()))
            except Exception:
                pass
        self._scan_proc = None
        self.scan_btn.setEnabled(True)
        has_local_cloud_pair = any(
            any(it.get("source") == "local" for it in g.get("items", []))
            and any(it.get("source") == "cloud" for it in g.get("items", []))
            for g in self.groups
        )
        self.keep_local_btn.setEnabled(has_local_cloud_pair)

    def _rebuild_cards(self) -> None:
        while self.scroll_layout.count() > 0:
            item = self.scroll_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        lib_root = self.browser.get_library_root()
        if not self.groups:
            empty_lbl = QtWidgets.QLabel("No duplicate groups to display.")
            empty_lbl.setStyleSheet(f"color: {PALETTE['text_muted']}; padding: 18px;")
            self.scroll_layout.addWidget(empty_lbl)
            self.scroll_layout.addStretch()
            return

        for g_idx, grp in enumerate(self.groups):
            card_box = QtWidgets.QFrame()
            card_box.setObjectName("DupGroupCard")
            g_lay = QtWidgets.QVBoxLayout(card_box)
            g_lay.setContentsMargins(10, 8, 10, 10)
            g_lay.setSpacing(8)

            hdr = QtWidgets.QLabel(
                f"Group #{g_idx + 1}   •   Max similarity: {grp.get('max_similarity_pct', 0)}%   •   {str(grp.get('asset_type', 'block')).upper()}"
            )
            hdr.setStyleSheet(f"font-weight: bold; color: {PALETTE['accent_text']}; background: transparent;")
            g_lay.addWidget(hdr)

            row_scroll = QtWidgets.QScrollArea()
            row_scroll.setWidgetResizable(True)
            row_scroll.setFixedHeight(238)
            row_scroll.setStyleSheet("border: none; background: transparent;")
            row_w = QtWidgets.QWidget()
            row_l = QtWidgets.QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(8)

            for it in grp.get("items", []):
                m_card = QtWidgets.QFrame()
                m_card.setObjectName("SurfacePanel")
                m_card.setFixedSize(164, 218)
                ml = QtWidgets.QVBoxLayout(m_card)
                ml.setContentsMargins(6, 6, 6, 6)
                ml.setSpacing(4)

                is_cloud = (it.get("source") == "cloud")
                badge_col = PALETTE["cloud"] if is_cloud else PALETTE["accent"]
                badge_txt = f"{'CLOUD' if is_cloud else 'LOCAL'}  •  {it.get('similarity_pct', 0)}%"
                b_lbl = QtWidgets.QLabel(badge_txt)
                b_lbl.setStyleSheet(f"color: {badge_col}; font-size: 10px; font-weight: bold; background: transparent;")
                ml.addWidget(b_lbl)

                img_lbl = QtWidgets.QLabel("No preview")
                img_lbl.setFixedSize(150, 108)
                img_lbl.setAlignment(AlignmentFlag.AlignCenter)
                img_lbl.setStyleSheet(f"background-color: {PALETTE['bg_input']}; border-radius: 5px; color: {PALETTE['text_muted']};")
                previews = it.get("preview_images") or []
                if previews:
                    abs_p = resolve_asset_preview_path(lib_root, previews[0])
                    if abs_p.is_file():
                        rd = QtGui.QImageReader(str(abs_p))
                        rd.setAutoTransform(True)
                        im = rd.read()
                        if not im.isNull():
                            pm = QtGui.QPixmap.fromImage(im).scaled(148, 106, AspectRatioMode.KeepAspectRatio, TransformationMode.SmoothTransformation)
                            img_lbl.setText("")
                            img_lbl.setPixmap(pm)
                ml.addWidget(img_lbl)

                nm = QtWidgets.QLabel(it.get("name", ""))
                nm.setToolTip(it.get("name", ""))
                nm.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 11px; font-weight: 600; background: transparent;")
                ml.addWidget(nm)

                meta = QtWidgets.QLabel(f"{it.get('category', '')} | {it.get('file_size_mb', 0)} MB")
                meta.setStyleSheet(f"color: {PALETTE['text_muted']}; font-size: 10px; background: transparent;")
                ml.addWidget(meta)

                act_btn = QtWidgets.QPushButton("Hide Cloud" if is_cloud else "Move to Trash")
                act_btn.setFixedHeight(24)
                act_btn.clicked.connect(lambda _chk=False, item_data=it, gi=g_idx: self._remove_item(item_data, gi))
                ml.addWidget(act_btn)
                row_l.addWidget(m_card)

            row_l.addStretch()
            row_scroll.setWidget(row_w)
            g_lay.addWidget(row_scroll)
            self.scroll_layout.addWidget(card_box)

        self.scroll_layout.addStretch()

    def _remove_item(self, item_data: dict, group_idx: int) -> None:
        bid = item_data.get("id", "")
        if not bid:
            return
        if item_data.get("source") == "cloud":
            self.browser._hide_cloud_block({"cloud_id": bid, "id": bid, "name": item_data.get("name", "")})
        else:
            canon = next((b for b in self.browser.all_blocks if b.get("id") == bid), None)
            if canon is not None:
                self.browser._move_local_block_to_trash_silent(canon)
            else:
                QtWidgets.QMessageBox.information(self, "Local Material", "Material item was not moved; remove local folder manually if unwanted.")
                return

        if 0 <= group_idx < len(self.groups):
            self.groups[group_idx]["items"] = [it for it in self.groups[group_idx]["items"] if it.get("id") != bid]
            self.groups = [g for g in self.groups if len(g.get("items", [])) >= 2]
        self._rebuild_cards()

    def _keep_local_hide_cloud(self) -> None:
        to_hide_ids: Set[str] = set()
        for grp in self.groups:
            items = grp.get("items") or []
            if any(it.get("source") == "local" for it in items):
                for it in items:
                    if it.get("source") == "cloud" and it.get("id"):
                        to_hide_ids.add(str(it["id"]))
        if not to_hide_ids:
            return

        if TG_CLOUD_INDEX_PATH.is_file():
            try:
                cdata = json.loads(TG_CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
                for cb in cdata.get("blocks", []):
                    if cb.get("cloud_id") in to_hide_ids:
                        cb["hidden"] = True
                tmp = TG_CLOUD_INDEX_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(cdata, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, TG_CLOUD_INDEX_PATH)
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, "Save Error", f"Could not update telegram_cloud_index.json:\n{exc}")
                return

        for g in self.groups:
            g["items"] = [it for it in g.get("items", []) if it.get("id") not in to_hide_ids]
        self.groups = [g for g in self.groups if len(g.get("items", [])) >= 2]
        self.browser.reload_index()
        self._rebuild_cards()
        self.info_lbl.setText(f"Hidden {len(to_hide_ids)} cloud duplicate(s) already present in your local library.")

    def closeEvent(self, event) -> None:
        if self._scan_proc is not None:
            self._scan_proc.kill()
            self._scan_proc = None
        super().closeEvent(event)


class _SyncSignals(QtCore.QObject):
    finished = QtCore.Signal(object, object)
    failed = QtCore.Signal(str)


class _SyncWorker(QtCore.QRunnable):
    def __init__(self, library_root: Path, signals: _SyncSignals) -> None:
        super().__init__()
        self.library_root = library_root
        self.signals = signals

    def run(self) -> None:
        try:
            report = sync_library_index(self.library_root)
            asset_stats = sync_assets_index(self.library_root)
            self.signals.finished.emit(report, asset_stats)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class LibraryBrowserWidget(QtWidgets.QWidget):
    """Main library browser UI (placed inside QDockWidget in 3ds Max or standalone window)."""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None, force_read_only: bool = False) -> None:
        super().__init__(parent)
        self._force_read_only = bool(force_read_only)
        self.team_ctx = resolve_team_context(PLUGIN_DIR, force_read_only=self._force_read_only)
        self.settings = load_settings(self.team_ctx.settings_path)
        self.all_blocks: List[dict] = []
        self.all_assets: List[dict] = []
        self.filtered_blocks: List[dict] = []
        self.current_block: Optional[dict] = None
        self.current_preview_idx: int = 0
        self.browse_mode: str = str(self.settings.get("last_browse_mode") or "blocks")
        if self.browse_mode not in ("blocks", "ies", "hdri", "material"):
            self.browse_mode = "blocks"
        self.source_filter: str = str(self.settings.get("last_source_filter") or "ALL")
        if self.source_filter not in ("ALL", "LOCAL", "CLOUD"):
            self.source_filter = "ALL"
        self._drag_start_pos: Optional[QtCore.QPoint] = None
        self._drag_asset: Optional[dict] = None
        self._dragging_asset: bool = False
        self.active_collection: Optional[str] = None
        self.active_collection_is_shared: bool = False
        self.collections_mgr = CollectionsManager(
            self.team_ctx.personal_collections_path,
            shared_json_path=self.team_ctx.shared_collections_path,
            can_edit_shared=self.team_ctx.is_admin,
        )

        self._tg_proc: Optional[QtCore.QProcess] = None
        self._tg_queue: List[dict] = []
        self._tg_active_task: Optional[dict] = None
        self._tg_stdout_buf: str = ""
        self._tg_stderr_buf: str = ""

        # Offline CLIP AI Search state & background processes
        self.ai_active_mode: str = ""  # "", "text", or "image"
        self.ai_scores: Dict[str, int] = {}
        self.ai_order: Dict[str, int] = {}
        self.ai_query_image_path: str = ""
        self.color_palette_map: Dict[str, List[str]] = {}
        self.selected_colors: Set[str] = set()
        self.color_swatch_buttons: Dict[str, QtWidgets.QPushButton] = {}
        self._ai_daemon_proc: Optional[QtCore.QProcess] = None
        self._ai_daemon_ready: bool = False
        self._ai_daemon_stdout_buf: str = ""
        self._ai_daemon_stderr_buf: str = ""
        self._ai_pending_req: Optional[dict] = None
        self._ai_req_counter: int = 0
        self._ai_index_proc: Optional[QtCore.QProcess] = None
        self._ai_index_stdout_buf: str = ""
        self._ai_index_stderr_buf: str = ""
        self._ai_search_timer = QtCore.QTimer(self)
        self._ai_search_timer.setSingleShot(True)
        self._ai_search_timer.setInterval(350)
        self._ai_search_timer.timeout.connect(self._trigger_ai_text_search)

        self.thumb_cache = ThumbnailCache(PLUGIN_DIR / "_thumb_cache", self)
        self.thumb_cache.thumbnail_loaded.connect(self._on_thumb_ready)

        self._build_ui()
        self.setStyleSheet(DARK_STYLESHEET)
        if self.team_ctx.is_admin:
            bootstrap_first_run(self.get_library_root(), PLUGIN_DIR)
            ensure_asset_folders(self.get_library_root())
        self._apply_team_mode_ui()
        self._restore_last_ui_state()
        self.reload_index()
        self._restore_last_category_selection()

    def get_library_root(self) -> Path:
        return Path(self.settings.get("library_root", str(DEFAULT_LIBRARY_ROOT)))

    def get_extracted_cache_root(self) -> Path:
        return self.team_ctx.resolve_extracted_cache_root(self.get_library_root())

    def _save_user_settings(self) -> None:
        save_settings(self.settings, self.team_ctx.settings_path)

    def _build_ui(self) -> None:
        root_layout = QtWidgets.QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 8)
        root_layout.setSpacing(8)

        # --- Header Strip: ATRIUM Brand + Asset Mode Tabs (Left) + Studio Actions (Right) ---
        header_bar = QtWidgets.QHBoxLayout()
        header_bar.setSpacing(6)

        brand_wrap = QtWidgets.QFrame()
        brand_wrap.setStyleSheet("background: transparent; border: none;")
        brand_l = QtWidgets.QHBoxLayout(brand_wrap)
        brand_l.setContentsMargins(4, 0, 8, 0)
        brand_l.setSpacing(6)
        brand_icon_lbl = QtWidgets.QLabel()
        brand_icon_lbl.setPixmap(make_vector_icon("atrium", PALETTE["accent"], 18).pixmap(18, 18))
        brand_icon_lbl.setStyleSheet("background: transparent; border: none;")
        brand_txt_lbl = QtWidgets.QLabel("ATRIUM")
        brand_txt_lbl.setObjectName("AtriumBrandText")
        brand_l.addWidget(brand_icon_lbl)
        brand_l.addWidget(brand_txt_lbl)
        header_bar.addWidget(brand_wrap)

        mode_frame = QtWidgets.QFrame()
        mode_frame.setObjectName("SegmentedFrame")
        mode_layout = QtWidgets.QHBoxLayout(mode_frame)
        mode_layout.setContentsMargins(3, 3, 3, 3)
        mode_layout.setSpacing(3)

        self.mode_group = QtWidgets.QButtonGroup(self)
        self.mode_buttons: Dict[str, QtWidgets.QPushButton] = {}
        for m_key, m_label, m_icon in (
            ("blocks", "Blocks", "cube"),
            ("ies", "IES Lights", "light"),
            ("hdri", "HDRI", "sun"),
            ("material", "Materials", "sphere"),
        ):
            btn = QtWidgets.QPushButton(m_label)
            btn.setObjectName("ModeTabBtn")
            btn.setCheckable(True)
            btn.setIcon(make_vector_icon(m_icon, PALETTE["text_on_accent"] if m_key == "blocks" else PALETTE["text_secondary"], 14))
            btn.setIconSize(QtCore.QSize(14, 14))
            btn.clicked.connect(lambda _chk=False, mk=m_key: self._set_browse_mode(mk))
            self.mode_group.addButton(btn)
            self.mode_buttons[m_key] = btn
            mode_layout.addWidget(btn)
        self.mode_buttons["blocks"].setChecked(True)
        header_bar.addWidget(mode_frame)

        self.team_badge = QtWidgets.QLabel("TEAM  \u2022  READ-ONLY")
        self.team_badge.setObjectName("TeamReadOnlyBadge")
        self.team_badge.setToolTip("Running in Team Read-Only mode. Shared library assets cannot be modified.")
        self.team_badge.setVisible(False)
        header_bar.addWidget(self.team_badge)

        header_bar.addStretch()

        self.inspector_toggle_btn = QtWidgets.QPushButton("Inspector")
        self.inspector_toggle_btn.setCheckable(True)
        self.inspector_toggle_btn.setChecked(bool(self.settings.get("inspector_visible", True)))
        self.inspector_toggle_btn.setIcon(make_vector_icon("panel", PALETTE["text_secondary"], 14))
        self.inspector_toggle_btn.toggled.connect(self._toggle_inspector)
        header_bar.addWidget(self.inspector_toggle_btn)

        reload_btn = QtWidgets.QPushButton("Reload")
        reload_btn.setIcon(make_vector_icon("refresh", PALETTE["text_secondary"], 14))
        reload_btn.clicked.connect(self.reload_index)
        header_bar.addWidget(reload_btn)

        self.sync_btn = QtWidgets.QPushButton("Sync Folders")
        self.sync_btn.setIcon(make_vector_icon("sync", PALETTE["text_secondary"], 14))
        self.sync_btn.setToolTip("Scan 01_Seating..10_Full_Scenes + 11_IES, 12_HDRI, 13_Materials")
        self.sync_btn.clicked.connect(self.start_sync_folders)
        header_bar.addWidget(self.sync_btn)

        self.tg_sync_btn = QtWidgets.QToolButton()
        self.tg_sync_btn.setText("Sync Telegram")
        self.tg_sync_btn.setIcon(make_vector_icon("cloud", PALETTE["cloud"], 14))
        btn_style_enum = getattr(QtCore.Qt, "ToolButtonTextBesideIcon", None) or QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        self.tg_sync_btn.setToolButtonStyle(btn_style_enum)
        self.tg_sync_btn.setPopupMode(getattr(QtWidgets.QToolButton, "ToolButtonPopupMode", QtWidgets.QToolButton).InstantPopup)
        tg_menu = QtWidgets.QMenu(self.tg_sync_btn)
        act_tg_inbox = QActionCompat("Sync Inbox Only", self)
        act_tg_cloud = QActionCompat("Sync Cloud Channels", self)
        self.act_tg_older = QActionCompat(f"Fetch Older Cloud Posts (+{self._get_backfill_limit()})", self)
        act_tg_both = QActionCompat("Sync Both (Inbox + Cloud)", self)
        act_tg_search_ies = QActionCompat("Search Telegram IES", self)
        act_tg_search_hdri = QActionCompat("Search Telegram HDRI", self)
        act_tg_search_mat = QActionCompat("Search Telegram Materials", self)
        act_tg_reclassify = QActionCompat("Reclassify Existing Cloud Posts", self)
        act_tg_dedup = QActionCompat("Deduplicate Cloud Library Now", self)
        act_tg_settings = QActionCompat("Telegram Settings...", self)
        act_tg_inbox.triggered.connect(lambda: self._enqueue_tg_task("sync-inbox"))
        act_tg_cloud.triggered.connect(lambda: self._enqueue_tg_task("sync-cloud"))
        self.act_tg_older.triggered.connect(lambda: self._enqueue_tg_task("fetch-older"))
        act_tg_both.triggered.connect(self._sync_telegram_both)
        act_tg_search_ies.triggered.connect(lambda: self._trigger_tg_asset_search("ies", switch_tab=True))
        act_tg_search_hdri.triggered.connect(lambda: self._trigger_tg_asset_search("hdri", switch_tab=True))
        act_tg_search_mat.triggered.connect(lambda: self._trigger_tg_asset_search("material", switch_tab=True))
        act_tg_reclassify.triggered.connect(lambda: self._enqueue_tg_task("reclassify-cloud"))
        act_tg_dedup.triggered.connect(lambda: self._enqueue_tg_task("dedup-existing"))
        act_tg_settings.triggered.connect(self._open_telegram_settings)
        tg_menu.addAction(act_tg_inbox)
        tg_menu.addAction(act_tg_cloud)
        tg_menu.addAction(self.act_tg_older)
        tg_menu.addAction(act_tg_both)
        tg_menu.addSeparator()
        tg_menu.addAction(act_tg_search_ies)
        tg_menu.addAction(act_tg_search_hdri)
        tg_menu.addAction(act_tg_search_mat)
        tg_menu.addAction(act_tg_reclassify)
        tg_menu.addAction(act_tg_dedup)
        tg_menu.addSeparator()
        tg_menu.addAction(act_tg_settings)
        self.tg_sync_btn.setMenu(tg_menu)
        header_bar.addWidget(self.tg_sync_btn)

        self.ai_tools_btn = QtWidgets.QToolButton()
        self.ai_tools_btn.setText("AI Tools")
        self.ai_tools_btn.setIcon(make_vector_icon("sparkles", PALETTE["ai_light"], 14))
        self.ai_tools_btn.setToolButtonStyle(btn_style_enum)
        self.ai_tools_btn.setPopupMode(getattr(QtWidgets.QToolButton, "ToolButtonPopupMode", QtWidgets.QToolButton).InstantPopup)
        ai_menu = QtWidgets.QMenu(self.ai_tools_btn)
        act_ai_rebuild = QActionCompat("Rebuild / Update AI Visual && Color Index", self)
        act_ai_classify = QActionCompat("AI Auto-Tag && Categorize...", self)
        act_ai_dups = QActionCompat("Find Visual Duplicates (CLIP)...", self)
        act_ai_colors = QActionCompat("Extract Architectural Color Palette", self)
        act_ai_rebuild.triggered.connect(lambda: self.start_ai_index_build(False))
        act_ai_classify.triggered.connect(self._open_auto_classify_dialog)
        act_ai_dups.triggered.connect(self._open_visual_duplicates_dialog)
        act_ai_colors.triggered.connect(lambda: self.start_color_extraction())
        ai_menu.addAction(act_ai_rebuild)
        ai_menu.addAction(act_ai_colors)
        ai_menu.addSeparator()
        ai_menu.addAction(act_ai_classify)
        ai_menu.addAction(act_ai_dups)
        self.ai_tools_btn.setMenu(ai_menu)
        header_bar.addWidget(self.ai_tools_btn)

        settings_btn = QtWidgets.QPushButton("Settings")
        settings_btn.setIcon(make_vector_icon("settings", PALETTE["text_secondary"], 14))
        settings_btn.clicked.connect(self._open_settings)
        header_bar.addWidget(settings_btn)

        root_layout.addLayout(header_bar)

        # --- Secondary Search & Filter Bar ---
        top_bar = QtWidgets.QHBoxLayout()
        top_bar.setSpacing(8)

        search_frame = QtWidgets.QFrame()
        search_frame.setObjectName("SearchBarFrame")
        search_layout = QtWidgets.QHBoxLayout(search_frame)
        search_layout.setContentsMargins(8, 2, 4, 2)
        search_layout.setSpacing(4)

        search_icon_lbl = QtWidgets.QLabel()
        search_icon_lbl.setPixmap(make_vector_icon("search", PALETTE["text_muted"], 14).pixmap(14, 14))
        search_icon_lbl.setStyleSheet("background: transparent; border: none;")
        search_layout.addWidget(search_icon_lbl)

        self.search_edit = SearchLineEdit()
        self.search_edit.setObjectName("InlineSearchInput")
        self.search_edit.setMinimumWidth(200)
        self.search_edit.setPlaceholderText("Search blocks, tags, or drop / Ctrl+V a reference image...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_text_changed)
        self.search_edit.returnPressed.connect(self._on_search_return)
        self.search_edit.imageSubmitted.connect(self._run_image_search)
        search_layout.addWidget(self.search_edit, stretch=1)

        self.ai_search_btn = QtWidgets.QPushButton("AI Search")
        self.ai_search_btn.setObjectName("InlineAiBtn")
        self.ai_search_btn.setCheckable(True)
        self.ai_search_btn.setIcon(make_vector_icon("sparkles", PALETTE["ai_light"], 13))
        self.ai_search_btn.setToolTip("Toggle offline CLIP free-text semantic search")
        self.ai_search_btn.toggled.connect(self._on_ai_mode_toggled)
        search_layout.addWidget(self.ai_search_btn)

        self.img_search_btn = QtWidgets.QPushButton("Image")
        self.img_search_btn.setObjectName("InlineAiBtn")
        self.img_search_btn.setIcon(make_vector_icon("image", PALETTE["text_secondary"], 13))
        self.img_search_btn.setToolTip("Search by reference image (Choose File / Paste Ctrl+V / Drag & Drop onto Search Bar)")
        img_menu = QtWidgets.QMenu(self)
        act_img_file = QActionCompat("Choose Image File...", self)
        act_img_paste = QActionCompat("Paste Image from Clipboard (Ctrl+V)", self)
        act_img_clear = QActionCompat("Clear Image Search Results", self)
        act_img_file.triggered.connect(self._browse_search_image)
        act_img_paste.triggered.connect(self._paste_search_image)
        act_img_clear.triggered.connect(self._clear_ai_search)
        img_menu.addAction(act_img_file)
        img_menu.addAction(act_img_paste)
        img_menu.addSeparator()
        img_menu.addAction(act_img_clear)
        self.img_search_btn.setMenu(img_menu)
        search_layout.addWidget(self.img_search_btn)

        self.color_filter_btn = QtWidgets.QPushButton()
        self.color_filter_btn.setObjectName("InlineAiBtn")
        self.color_filter_btn.setCheckable(True)
        self.color_filter_btn.setFixedSize(28, 24)
        self.color_filter_btn.setIcon(make_vector_icon("palette", PALETTE["text_secondary"], 14))
        self.color_filter_btn.setToolTip("Architectural Color Palette Filter")
        self.color_filter_btn.toggled.connect(self._toggle_color_bar)
        search_layout.addWidget(self.color_filter_btn)

        self.clear_img_btn = QtWidgets.QPushButton("Clear")
        self.clear_img_btn.setObjectName("InlineAiBtn")
        self.clear_img_btn.setIcon(make_vector_icon("close", PALETTE["text_primary"], 12))
        self.clear_img_btn.setToolTip("Clear reference image search filter")
        self.clear_img_btn.setVisible(False)
        self.clear_img_btn.clicked.connect(self._clear_ai_search)
        search_layout.addWidget(self.clear_img_btn)

        self.tg_asset_search_btn = QtWidgets.QPushButton("Search TG HDRI")
        self.tg_asset_search_btn.setObjectName("InlineAiBtn")
        self.tg_asset_search_btn.setIcon(make_vector_icon("cloud", PALETTE["cloud"], 13))
        self.tg_asset_search_btn.setToolTip(
            "Search Telegram cloud channels for this asset type (uses search box text if typed, or default keywords)"
        )
        self.tg_asset_search_btn.setVisible(False)
        self.tg_asset_search_btn.clicked.connect(self._on_tg_asset_search_clicked)
        search_layout.addWidget(self.tg_asset_search_btn)

        top_bar.addWidget(search_frame, stretch=1)

        # Segmented source filter pills: [All | Local | Cloud]
        self.src_frame = QtWidgets.QFrame()
        self.src_frame.setObjectName("SegmentedFrame")
        src_layout = QtWidgets.QHBoxLayout(self.src_frame)
        src_layout.setContentsMargins(3, 3, 3, 3)
        src_layout.setSpacing(2)

        self.src_group = QtWidgets.QButtonGroup(self)
        self.src_all_btn = QtWidgets.QPushButton("All")
        self.src_local_btn = QtWidgets.QPushButton("Local")
        self.src_cloud_btn = QtWidgets.QPushButton("Cloud")
        self.src_cloud_btn.setIcon(make_vector_icon("cloud", PALETTE["cloud"], 13))
        for btn, mode in ((self.src_all_btn, "ALL"), (self.src_local_btn, "LOCAL"), (self.src_cloud_btn, "CLOUD")):
            btn.setObjectName("SegPillBtn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _chk=False, m=mode: self._set_source_filter(m))
            self.src_group.addButton(btn)
            src_layout.addWidget(btn)
        self.src_all_btn.setChecked(True)
        top_bar.addWidget(self.src_frame)

        self.sort_combo = QtWidgets.QComboBox()
        self.sort_combo.setMinimumWidth(142)
        self.sort_combo.addItems(["Sort: Name (A-Z)", "Sort: Size (Largest)", "Sort: Size (Smallest)", "Sort: Category"])
        self.sort_combo.currentIndexChanged.connect(self._apply_filters)
        top_bar.addWidget(self.sort_combo)

        thumb_row = QtWidgets.QHBoxLayout()
        thumb_row.setSpacing(6)
        size_lbl = QtWidgets.QLabel("Size")
        size_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']};")
        thumb_row.addWidget(size_lbl)
        self.size_slider = QtWidgets.QSlider(Orientation.Horizontal)
        self.size_slider.setRange(96, 240)
        self.size_slider.setValue(int(self.settings.get("thumb_size", 150)))
        self.size_slider.setFixedWidth(96)
        self.size_slider.valueChanged.connect(self._on_thumb_size_changed)
        thumb_row.addWidget(self.size_slider)
        top_bar.addLayout(thumb_row)

        root_layout.addLayout(top_bar)

        # --- Collapsible Architectural Color Palette Filter Strip ---
        self.color_bar_frame = QtWidgets.QFrame()
        self.color_bar_frame.setObjectName("ColorFilterBar")
        self.color_bar_frame.setVisible(False)
        color_bar_l = QtWidgets.QHBoxLayout(self.color_bar_frame)
        color_bar_l.setContentsMargins(10, 5, 10, 5)
        color_bar_l.setSpacing(6)
        cb_lbl = QtWidgets.QLabel("Palette:")
        cb_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; background: transparent;")
        color_bar_l.addWidget(cb_lbl)

        for cname, chex in ARCHITECTURAL_PALETTE:
            sw = QtWidgets.QPushButton()
            sw.setCheckable(True)
            sw.setFixedSize(20, 20)
            sw.setToolTip(cname)
            sw.setStyleSheet(
                f"QPushButton {{ background-color: {chex}; border: 2px solid {PALETTE['border']}; border-radius: 10px; padding: 0px; }}"
                f"QPushButton:hover {{ border-color: {PALETTE['border_strong']}; }}"
                f"QPushButton:checked {{ border: 2px solid {PALETTE['accent']}; }}"
            )
            sw.toggled.connect(lambda checked, c=cname: self._on_color_swatch_toggled(c, checked))
            self.color_swatch_buttons[cname] = sw
            color_bar_l.addWidget(sw)

        self.color_active_lbl = QtWidgets.QLabel("")
        self.color_active_lbl.setStyleSheet(f"color: {PALETTE['accent_text']}; font-size: 11px; background: transparent;")
        color_bar_l.addWidget(self.color_active_lbl)
        color_bar_l.addStretch()

        clear_colors_btn = QtWidgets.QPushButton("Clear")
        clear_colors_btn.setFixedHeight(22)
        clear_colors_btn.clicked.connect(self._clear_color_filters)
        color_bar_l.addWidget(clear_colors_btn)
        root_layout.addWidget(self.color_bar_frame)

        # --- Main Splitter: Categories & Collections | Grid | Inspector ---
        self.splitter = QtWidgets.QSplitter(Orientation.Horizontal)

        # Left Sidebar: Categories + Project Collections
        self.left_sidebar = QtWidgets.QWidget()
        self.left_sidebar.setMinimumWidth(225)
        self.left_sidebar.setMaximumWidth(295)
        left_layout = QtWidgets.QVBoxLayout(self.left_sidebar)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        self.cat_list = QtWidgets.QListWidget()
        self.cat_list.setObjectName("CategorySidebar")
        self.cat_list.setMinimumWidth(190)
        self.cat_list.setMouseTracking(True)
        self.cat_list.setVerticalScrollMode(
            getattr(QtWidgets.QAbstractItemView, "ScrollMode", QtWidgets.QAbstractItemView).ScrollPerPixel
        )
        self.cat_list.setItemDelegate(SidebarItemDelegate(self.cat_list))
        self.cat_list.currentRowChanged.connect(self._on_category_row_changed)
        left_layout.addWidget(self.cat_list, stretch=3)

        self.col_box = QtWidgets.QFrame()
        self.col_box.setObjectName("SurfacePanel")
        col_layout = QtWidgets.QVBoxLayout(self.col_box)
        col_layout.setContentsMargins(8, 8, 8, 8)
        col_layout.setSpacing(6)

        col_hdr = QtWidgets.QHBoxLayout()
        col_title = QtWidgets.QLabel("PROJECT COLLECTIONS")
        col_title.setStyleSheet(
            f"border: none; background: transparent; font-size: 10px; font-weight: bold; color: {PALETTE['text_muted']}; letter-spacing: 0.6px;"
        )
        new_col_btn = QtWidgets.QPushButton("New")
        new_col_btn.setIcon(make_vector_icon("plus", PALETTE["accent_text"], 12))
        new_col_btn.setFixedHeight(24)
        new_col_btn.setToolTip("Create a new Personal Project Collection / Moodboard")
        new_col_btn.clicked.connect(lambda _chk=False: self._create_new_collection())
        self.new_shared_col_btn = QtWidgets.QPushButton("+ Team")
        self.new_shared_col_btn.setFixedHeight(24)
        self.new_shared_col_btn.setToolTip("Create a new Shared Office Collection visible to the whole team (Admin)")
        self.new_shared_col_btn.clicked.connect(lambda _chk=False: self._create_new_shared_collection())
        col_hdr.addWidget(col_title, stretch=1)
        col_hdr.addWidget(new_col_btn)
        col_hdr.addWidget(self.new_shared_col_btn)
        col_layout.addLayout(col_hdr)

        self.collections_list = QtWidgets.QListWidget()
        self.collections_list.setObjectName("CategorySidebar")
        self.collections_list.setStyleSheet("QListWidget#CategorySidebar { border: none; padding: 0px; background: transparent; }")
        self.collections_list.setMouseTracking(True)
        self.collections_list.setItemDelegate(SidebarItemDelegate(self.collections_list))
        self.collections_list.setMinimumHeight(105)
        self.collections_list.setContextMenuPolicy(ContextMenuPolicy.CustomContextMenu)
        self.collections_list.customContextMenuRequested.connect(self._show_collection_context_menu)
        self.collections_list.currentRowChanged.connect(self._on_collection_row_changed)
        col_layout.addWidget(self.collections_list, stretch=1)

        self.export_moodboard_btn = QtWidgets.QPushButton("Export Moodboard (PNG / PDF)")
        self.export_moodboard_btn.setObjectName("PrimaryBtn")
        self.export_moodboard_btn.setVisible(False)
        self.export_moodboard_btn.clicked.connect(self._export_active_moodboard)
        col_layout.addWidget(self.export_moodboard_btn)

        left_layout.addWidget(self.col_box, stretch=2)
        self.splitter.addWidget(self.left_sidebar)

        # Center IconMode Grid
        self.grid_view = QtWidgets.QListView()
        self.grid_view.setObjectName("BlockGrid")
        self.grid_view.setViewMode(QtWidgets.QListView.IconMode)
        self.grid_view.setResizeMode(QtWidgets.QListView.Adjust)
        self.grid_view.setLayoutMode(QtWidgets.QListView.Batched)
        self.grid_view.setBatchSize(60)
        self.grid_view.setUniformItemSizes(True)
        self.grid_view.setWordWrap(True)
        self.grid_view.setSpacing(6)
        self.grid_view.setMouseTracking(True)
        self.grid_view.setContextMenuPolicy(ContextMenuPolicy.CustomContextMenu)
        self.grid_view.customContextMenuRequested.connect(self._show_context_menu)
        self.grid_view.doubleClicked.connect(self._on_double_click)
        self.grid_view.viewport().installEventFilter(self)

        self.model = LibraryListModel(self)
        self.delegate = LibraryItemDelegate(
            self.thumb_cache,
            self.get_library_root,
            is_favorite_fn=self.collections_mgr.is_favorite,
            get_ai_score_fn=self._get_ai_score,
            parent=self,
        )
        self.delegate.set_card_size(self.size_slider.value())
        self.grid_view.setModel(self.model)
        self.grid_view.setItemDelegate(self.delegate)
        self.grid_view.selectionModel().currentChanged.connect(self._on_selection_changed)

        grid_empty_l = QtWidgets.QVBoxLayout(self.grid_view.viewport())
        grid_empty_l.setContentsMargins(24, 24, 24, 24)
        self.empty_grid_lbl = QtWidgets.QLabel("")
        self.empty_grid_lbl.setAlignment(AlignmentFlag.AlignCenter)
        self.empty_grid_lbl.setWordWrap(True)
        self.empty_grid_lbl.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; background: transparent; font-size: 13px; padding: 16px;"
        )
        self.empty_grid_lbl.setVisible(False)
        grid_empty_l.addWidget(self.empty_grid_lbl)

        self.splitter.addWidget(self.grid_view)

        # Right Collapsible Studio Inspector Panel (Scrollable Body + Pinned Primary CTA)
        self.inspector = QtWidgets.QFrame()
        self.inspector.setObjectName("InspectorPanel")
        self.inspector.setMinimumWidth(310)
        self.inspector.setMaximumWidth(405)
        insp_outer = QtWidgets.QVBoxLayout(self.inspector)
        insp_outer.setContentsMargins(10, 10, 12, 10)
        insp_outer.setSpacing(8)

        insp_scroll = QtWidgets.QScrollArea()
        insp_scroll.setWidgetResizable(True)
        h_off = getattr(QtCore.Qt, "ScrollBarAlwaysOff", None) or QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        insp_scroll.setHorizontalScrollBarPolicy(h_off)
        insp_body = QtWidgets.QWidget()
        insp_body.setStyleSheet("background: transparent;")
        insp_layout = QtWidgets.QVBoxLayout(insp_body)
        insp_layout.setContentsMargins(2, 0, 6, 0)
        insp_layout.setSpacing(8)

        # Preview image stage + navigation
        self.preview_label = QtWidgets.QLabel("Select an item to preview")
        self.preview_label.setAlignment(AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumHeight(195)
        self.preview_label.setMaximumHeight(225)
        self.preview_label.setStyleSheet(
            f"background-color: {PALETTE['bg_input']}; border: 1px solid {PALETTE['border']}; border-radius: 8px; color: {PALETTE['text_muted']};"
        )
        insp_layout.addWidget(self.preview_label)

        nav_row = QtWidgets.QHBoxLayout()
        nav_row.setSpacing(6)
        self.prev_img_btn = QtWidgets.QPushButton()
        self.prev_img_btn.setIcon(make_vector_icon("chevron_left", PALETTE["text_primary"], 13))
        self.prev_img_btn.setFixedSize(32, 26)
        self.prev_img_btn.clicked.connect(lambda: self._step_preview(-1))
        self.preview_counter_lbl = QtWidgets.QLabel("0 / 0")
        self.preview_counter_lbl.setAlignment(AlignmentFlag.AlignCenter)
        self.preview_counter_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        self.next_img_btn = QtWidgets.QPushButton()
        self.next_img_btn.setIcon(make_vector_icon("chevron_right", PALETTE["text_primary"], 13))
        self.next_img_btn.setFixedSize(32, 26)
        self.next_img_btn.clicked.connect(lambda: self._step_preview(1))
        nav_row.addWidget(self.prev_img_btn)
        nav_row.addWidget(self.preview_counter_lbl, stretch=1)
        nav_row.addWidget(self.next_img_btn)
        insp_layout.addLayout(nav_row)

        # Metadata labels & Tag Pills
        self.meta_name_lbl = QtWidgets.QLabel("-")
        self.meta_name_lbl.setWordWrap(True)
        self.meta_name_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {PALETTE['text_primary']};")
        insp_layout.addWidget(self.meta_name_lbl)

        self.meta_metrics_lbl = QtWidgets.QLabel("")
        self.meta_metrics_lbl.setObjectName("MetricsBadge")
        self.meta_metrics_lbl.setWordWrap(True)
        self.meta_metrics_lbl.setVisible(False)
        insp_layout.addWidget(self.meta_metrics_lbl)

        self.meta_info_lbl = QtWidgets.QLabel("")
        self.meta_info_lbl.setWordWrap(True)
        self.meta_info_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        insp_layout.addWidget(self.meta_info_lbl)

        self.meta_tags_lbl = QtWidgets.QLabel("")
        self.meta_tags_lbl.setWordWrap(True)
        self.meta_tags_lbl.setStyleSheet(
            f"background-color: {PALETTE['bg_input']}; border: 1px solid {PALETTE['border']}; padding: 6px; border-radius: 6px; color: {PALETTE['text_secondary']};"
        )
        insp_layout.addWidget(self.meta_tags_lbl)

        # Scene Render Status Badge + Refresh
        ren_row = QtWidgets.QHBoxLayout()
        ren_row.setSpacing(6)
        self.renderer_badge_lbl = QtWidgets.QLabel("")
        self.renderer_badge_lbl.setStyleSheet(
            f"background-color: {PALETTE['bg_input']}; border: 1px solid {PALETTE['border']}; border-radius: 6px; padding: 5px 9px; color: {PALETTE['text_secondary']}; font-weight: bold;"
        )
        refresh_ren_btn = QtWidgets.QPushButton()
        refresh_ren_btn.setIcon(make_vector_icon("refresh", PALETTE["text_secondary"], 13))
        refresh_ren_btn.setFixedSize(28, 28)
        refresh_ren_btn.setToolTip("Re-detect active 3ds Max scene renderer")
        refresh_ren_btn.clicked.connect(self._refresh_renderer_badge)
        ren_row.addWidget(self.renderer_badge_lbl, stretch=1)
        ren_row.addWidget(refresh_ren_btn)
        insp_layout.addLayout(ren_row)
        self._refresh_renderer_badge()

        # Merge Options (Blocks mode)
        self.opts_box = QtWidgets.QGroupBox("Merge && Render Options")
        self.opts_box.setObjectName("StudioSection")
        opts_layout = QtWidgets.QVBoxLayout(self.opts_box)
        opts_layout.setSpacing(6)
        self.chk_auto_group = QtWidgets.QCheckBox("Auto-Group merged objects")
        self.chk_auto_group.setChecked(bool(self.settings.get("auto_group", True)))
        self.chk_auto_group.stateChanged.connect(self._save_merge_options)

        self.chk_map_paths = QtWidgets.QCheckBox("Auto-add texture paths to 3ds Max")
        self.chk_map_paths.setChecked(bool(self.settings.get("auto_add_map_paths", True)))
        self.chk_map_paths.stateChanged.connect(self._save_merge_options)

        self.chk_copy_textures = QtWidgets.QCheckBox("Copy textures to project maps folder")
        self.chk_copy_textures.setChecked(bool(self.settings.get("copy_textures_to_project", False)))
        self.chk_copy_textures.stateChanged.connect(self._save_merge_options)

        self.chk_auto_convert = QtWidgets.QCheckBox("Auto-Convert materials to active renderer")
        self.chk_auto_convert.setChecked(bool(self.settings.get("auto_convert_materials", True)))
        self.chk_auto_convert.stateChanged.connect(self._save_merge_options)

        self.chk_vantage_check = QtWidgets.QCheckBox("Vantage Ready Check")
        self.chk_vantage_check.setChecked(bool(self.settings.get("vantage_ready_check", False)))
        self.chk_vantage_check.stateChanged.connect(self._save_merge_options)

        self.chk_auto_proxy = QtWidgets.QCheckBox("Auto-Proxy heavy blocks")
        self.chk_auto_proxy.setChecked(bool(self.settings.get("auto_proxy", False)))
        self.chk_auto_proxy.stateChanged.connect(self._save_merge_options)

        self.chk_clean_block = QtWidgets.QCheckBox("Clean Merged Block (cams/lights/layers)")
        self.chk_clean_block.setChecked(bool(self.settings.get("clean_merged_block", True)))
        self.chk_clean_block.stateChanged.connect(self._save_merge_options)

        self.chk_bottom_pivot = QtWidgets.QCheckBox("Bottom-Center Pivot")
        self.chk_bottom_pivot.setChecked(bool(self.settings.get("bottom_center_pivot", True)))
        self.chk_bottom_pivot.stateChanged.connect(self._save_merge_options)

        self.chk_assign_layer = QtWidgets.QCheckBox("Auto-Assign to Category Layer")
        self.chk_assign_layer.setChecked(bool(self.settings.get("auto_assign_layer", True)))
        self.chk_assign_layer.stateChanged.connect(self._save_merge_options)

        self.chk_smart_place = QtWidgets.QCheckBox("Smart Place After Merge")
        self.chk_smart_place.setChecked(bool(self.settings.get("smart_place_after_merge", True)))
        self.chk_smart_place.stateChanged.connect(self._save_merge_options)

        self.chk_unit_scale = QtWidgets.QCheckBox("Auto-Check Unit Scale")
        self.chk_unit_scale.setChecked(bool(self.settings.get("auto_check_unit_scale", True)))
        self.chk_unit_scale.stateChanged.connect(self._save_merge_options)

        proxy_thresh_row = QtWidgets.QHBoxLayout()
        proxy_thresh_row.setContentsMargins(22, 0, 0, 0)
        proxy_lbl = QtWidgets.QLabel("Max faces:")
        proxy_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        self.spin_proxy_faces = QtWidgets.QSpinBox()
        self.spin_proxy_faces.setRange(1000, 10000000)
        self.spin_proxy_faces.setSingleStep(25000)
        self.spin_proxy_faces.setSuffix(" faces")
        self.spin_proxy_faces.setValue(int(self.settings.get("proxy_face_threshold", 150000)))
        self.spin_proxy_faces.valueChanged.connect(self._save_merge_options)
        proxy_thresh_row.addWidget(proxy_lbl)
        proxy_thresh_row.addWidget(self.spin_proxy_faces, stretch=1)

        opts_layout.addWidget(self.chk_clean_block)
        opts_layout.addWidget(self.chk_bottom_pivot)
        opts_layout.addWidget(self.chk_assign_layer)
        opts_layout.addWidget(self.chk_smart_place)
        opts_layout.addWidget(self.chk_unit_scale)
        opts_layout.addWidget(self.chk_auto_group)
        opts_layout.addWidget(self.chk_map_paths)
        opts_layout.addWidget(self.chk_copy_textures)
        opts_layout.addWidget(self.chk_auto_convert)
        opts_layout.addWidget(self.chk_vantage_check)
        opts_layout.addWidget(self.chk_auto_proxy)
        opts_layout.addLayout(proxy_thresh_row)
        insp_layout.addWidget(self.opts_box)

        # IES Quick Controls
        self.ies_box = QtWidgets.QGroupBox("IES Light Action")
        self.ies_box.setObjectName("StudioSection")
        ies_l = QtWidgets.QVBoxLayout(self.ies_box)
        ies_note = QtWidgets.QLabel("Applies profile to selected lights, or creates a new Corona/VRay IES light at origin.")
        ies_note.setWordWrap(True)
        ies_note.setStyleSheet(f"color: {PALETTE['text_secondary']}; background: transparent;")
        ies_l.addWidget(ies_note)
        self.ies_box.setVisible(False)
        insp_layout.addWidget(self.ies_box)

        # HDRI Controls (Rotation & Multiplier)
        self.hdri_box = QtWidgets.QGroupBox("HDRI Environment Controls")
        self.hdri_box.setObjectName("StudioSection")
        hdri_l = QtWidgets.QVBoxLayout(self.hdri_box)
        hdri_l.setSpacing(6)
        rot_row = QtWidgets.QHBoxLayout()
        rot_row.addWidget(QtWidgets.QLabel("Rotation:"))
        self.hdri_rot_slider = QtWidgets.QSlider(Orientation.Horizontal)
        self.hdri_rot_slider.setRange(0, 360)
        self.hdri_rot_spin = QtWidgets.QDoubleSpinBox()
        self.hdri_rot_spin.setRange(0.0, 360.0)
        self.hdri_rot_spin.setSuffix("°")
        self.hdri_rot_slider.valueChanged.connect(lambda v: self.hdri_rot_spin.setValue(float(v)))
        self.hdri_rot_spin.valueChanged.connect(lambda v: self.hdri_rot_slider.setValue(int(round(v))))
        rot_row.addWidget(self.hdri_rot_slider, stretch=1)
        rot_row.addWidget(self.hdri_rot_spin)
        hdri_l.addLayout(rot_row)

        mult_row = QtWidgets.QHBoxLayout()
        mult_row.addWidget(QtWidgets.QLabel("Multiplier:"))
        self.hdri_mult_spin = QtWidgets.QDoubleSpinBox()
        self.hdri_mult_spin.setRange(0.05, 50.0)
        self.hdri_mult_spin.setSingleStep(0.25)
        self.hdri_mult_spin.setValue(1.0)
        mult_row.addWidget(self.hdri_mult_spin, stretch=1)
        hdri_l.addLayout(mult_row)

        hdri_live_btn = QtWidgets.QPushButton("Update Live Scene Env / Dome")
        hdri_live_btn.clicked.connect(self._update_live_hdri_clicked)
        hdri_l.addWidget(hdri_live_btn)
        self.hdri_box.setVisible(False)
        insp_layout.addWidget(self.hdri_box)

        # Materials Controls (PBR Channels / .mat Picker)
        self.mat_box = QtWidgets.QGroupBox("Material Details")
        self.mat_box.setObjectName("StudioSection")
        mat_l = QtWidgets.QVBoxLayout(self.mat_box)
        self.mat_channels_lbl = QtWidgets.QLabel("")
        self.mat_channels_lbl.setWordWrap(True)
        self.mat_channels_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; background: transparent;")
        mat_l.addWidget(self.mat_channels_lbl)

        self.mat_lib_widget = QtWidgets.QWidget()
        mat_lib_row = QtWidgets.QHBoxLayout(self.mat_lib_widget)
        mat_lib_row.setContentsMargins(0, 0, 0, 0)
        self.mat_lib_combo = QtWidgets.QComboBox()
        self.mat_lib_combo.addItem("(Load All / Slate Editor)")
        load_mat_btn = QtWidgets.QPushButton("Scan .mat")
        load_mat_btn.setToolTip("Inspect material names inside .mat file (inside 3ds Max)")
        load_mat_btn.clicked.connect(self._inspect_mat_lib_clicked)
        mat_lib_row.addWidget(self.mat_lib_combo, stretch=1)
        mat_lib_row.addWidget(load_mat_btn)
        mat_l.addWidget(self.mat_lib_widget)
        self.del_preview_sphere_btn = QtWidgets.QPushButton("Delete Preview Sphere")
        self.del_preview_sphere_btn.setToolTip("Remove Atrium_Material_Preview sphere from the 3ds Max scene")
        self.del_preview_sphere_btn.clicked.connect(self._delete_preview_sphere_clicked)
        mat_l.addWidget(self.del_preview_sphere_btn)
        self.mat_box.setVisible(False)
        insp_layout.addWidget(self.mat_box)

        insp_layout.addStretch()
        insp_scroll.setWidget(insp_body)
        insp_outer.addWidget(insp_scroll, stretch=1)

        action_row = QtWidgets.QHBoxLayout()
        action_row.setSpacing(6)
        self.merge_btn = QtWidgets.QPushButton("Merge into Scene")
        self.merge_btn.setObjectName("PrimaryBtn")
        self.merge_btn.setMinimumHeight(36)
        self.merge_btn.setEnabled(False)
        self.merge_btn.clicked.connect(self.apply_or_merge_current)
        action_row.addWidget(self.merge_btn, stretch=3)

        self.replace_btn = QtWidgets.QPushButton("Replace")
        self.replace_btn.setObjectName("SecondaryActionBtn")
        self.replace_btn.setMinimumHeight(36)
        self.replace_btn.setEnabled(False)
        self.replace_btn.setToolTip("Replace selected object(s) in 3ds Max scene (keeps position & Z-rotation, supports Undo)")
        self.replace_btn.clicked.connect(lambda _chk=False: self.replace_selected_block())
        action_row.addWidget(self.replace_btn, stretch=2)
        insp_outer.addLayout(action_row)

        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([240, 560, 320])
        self.inspector.setVisible(bool(self.settings.get("inspector_visible", True)))

        root_layout.addWidget(self.splitter, stretch=1)

        # --- Bottom Status & Background Progress Bar ---
        bottom_row = QtWidgets.QHBoxLayout()
        bottom_row.setSpacing(8)
        self.status_lbl = QtWidgets.QLabel("Ready.")
        self.status_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; padding: 2px 4px; font-size: 11px;")
        bottom_row.addWidget(self.status_lbl, stretch=1)

        self.tg_progress_bar = QtWidgets.QProgressBar()
        self.tg_progress_bar.setRange(0, 100)
        self.tg_progress_bar.setFixedWidth(220)
        self.tg_progress_bar.setTextVisible(True)
        self.tg_progress_bar.setVisible(False)
        bottom_row.addWidget(self.tg_progress_bar)

        self.tg_cancel_btn = QtWidgets.QPushButton("Cancel")
        self.tg_cancel_btn.setVisible(False)
        self.tg_cancel_btn.clicked.connect(self._cancel_tg_task)
        bottom_row.addWidget(self.tg_cancel_btn)

        root_layout.addLayout(bottom_row)

    def _toggle_inspector(self, visible: bool) -> None:
        self.inspector.setVisible(visible)
        self.settings["inspector_visible"] = visible
        self._save_user_settings()

    def _save_merge_options(self) -> None:
        self.settings["auto_group"] = self.chk_auto_group.isChecked()
        self.settings["auto_add_map_paths"] = self.chk_map_paths.isChecked()
        self.settings["copy_textures_to_project"] = self.chk_copy_textures.isChecked()
        self.settings["auto_convert_materials"] = self.chk_auto_convert.isChecked()
        self.settings["vantage_ready_check"] = self.chk_vantage_check.isChecked()
        self.settings["auto_proxy"] = self.chk_auto_proxy.isChecked()
        self.settings["proxy_face_threshold"] = self.spin_proxy_faces.value()
        self.settings["clean_merged_block"] = self.chk_clean_block.isChecked()
        self.settings["bottom_center_pivot"] = self.chk_bottom_pivot.isChecked()
        self.settings["auto_assign_layer"] = self.chk_assign_layer.isChecked()
        self.settings["smart_place_after_merge"] = self.chk_smart_place.isChecked()
        self.settings["auto_check_unit_scale"] = self.chk_unit_scale.isChecked()
        self._save_user_settings()

    def _restore_last_ui_state(self) -> None:
        try:
            mode = self.browse_mode
            is_blocks = (mode == "blocks")
            mode_btns = getattr(self, "mode_buttons", None) or {}
            for k, btn in mode_btns.items():
                if btn is not None:
                    btn.blockSignals(True)
                    btn.setChecked(k == mode)
                    btn.blockSignals(False)
            for m_key, m_icon in (("blocks", "cube"), ("ies", "light"), ("hdri", "sun"), ("material", "sphere")):
                btn = mode_btns.get(m_key)
                if btn is not None:
                    btn.setIcon(
                        make_vector_icon(
                            m_icon,
                            PALETTE["text_on_accent"] if m_key == mode else PALETTE["text_secondary"],
                            14,
                        )
                    )
            for btn, k in (
                (getattr(self, "src_all_btn", None), "ALL"),
                (getattr(self, "src_local_btn", None), "LOCAL"),
                (getattr(self, "src_cloud_btn", None), "CLOUD"),
            ):
                if btn is not None:
                    btn.blockSignals(True)
                    btn.setChecked(k == self.source_filter)
                    btn.blockSignals(False)
            for attr, vis in (
                ("col_box", is_blocks),
                ("opts_box", is_blocks),
                ("replace_btn", is_blocks),
                ("ies_box", mode == "ies"),
                ("hdri_box", mode == "hdri"),
                ("mat_box", mode == "material"),
            ):
                w = getattr(self, attr, None)
                if w is not None:
                    w.setVisible(vis)
            supports_color = mode in ("blocks", "material")
            cfb = getattr(self, "color_filter_btn", None)
            cbf = getattr(self, "color_bar_frame", None)
            if cfb is not None:
                cfb.setVisible(supports_color)
            if cbf is not None and cfb is not None:
                cbf.setVisible(supports_color and cfb.isChecked())
        except Exception:
            pass

    def _restore_last_category_selection(self) -> None:
        try:
            last_cat = str(self.settings.get("last_category") or "ALL")
            if not last_cat or last_cat == "ALL":
                return
            cat_list = getattr(self, "cat_list", None)
            if cat_list is None:
                return
            for row in range(cat_list.count()):
                it = cat_list.item(row)
                if it is not None and it.data(ItemDataRole.UserRole) == last_cat:
                    cat_list.setCurrentRow(row)
                    break
        except Exception:
            pass

    def _delete_preview_sphere_clicked(self) -> None:
        try:
            removed = delete_material_preview_sphere()
            if removed:
                self.status_lbl.setText(f"Deleted {removed} Atrium_Material_Preview sphere(s) from scene.")
            else:
                self.status_lbl.setText("No Atrium_Material_Preview sphere found in scene.")
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            QtWidgets.QMessageBox.warning(self, "Delete Preview Sphere", str(exc))

    def _record_recent_usage(self, item: Optional[dict]) -> None:
        if not item:
            return
        try:
            self.collections_mgr.record_recent_item(item, max_items=30)
            cat_list = getattr(self, "cat_list", None)
            if cat_list is not None:
                rec_count = self._count_recent_matches()
                for row in range(cat_list.count()):
                    it = cat_list.item(row)
                    if it is not None and it.data(ItemDataRole.UserRole) == "__RECENT__":
                        it.setText(f"Recent  ({rec_count})")
                        break
        except Exception:
            traceback.print_exc(file=sys.stderr)

    def _count_recent_matches(self) -> int:
        pool = self._recent_pool_for_active_tab()
        return sum(1 for it in pool if self.collections_mgr.match_recent_rank(it) is not None)

    def _recent_pool_for_active_tab(self) -> List[dict]:
        if self.browse_mode == "blocks":
            return [
                b for b in self.all_blocks
                if not b.get("asset_type") or b.get("asset_type") == "block"
            ]
        return [a for a in self.all_assets if a.get("asset_type") == self.browse_mode]

    def _refresh_renderer_badge(self) -> None:
        ren = detect_active_renderer()
        if ren in ("Corona", "VRay"):
            col = PALETTE["accent"]
        elif ren == "Not in Max":
            col = PALETTE["text_secondary"]
        else:
            col = PALETTE["text_primary"]
        self.renderer_badge_lbl.setText(f"Scene Renderer: <span style='color:{col};'>{ren}</span>")

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        press_type = getattr(QtCore.QEvent, "MouseButtonPress", None) or QtCore.QEvent.Type.MouseButtonPress
        move_type = getattr(QtCore.QEvent, "MouseMove", None) or QtCore.QEvent.Type.MouseMove
        rel_type = getattr(QtCore.QEvent, "MouseButtonRelease", None) or QtCore.QEvent.Type.MouseButtonRelease
        left_btn = getattr(QtCore.Qt, "LeftButton", None) or QtCore.Qt.MouseButton.LeftButton

        if obj is self.grid_view.viewport():
            etype = event.type()
            if etype == press_type and event.button() == left_btn:
                idx = self.grid_view.indexAt(event.pos())
                if idx.isValid():
                    s_rect = LibraryItemDelegate.star_rect_for(self.grid_view.visualRect(idx))
                    blk = self.model.block_at(idx.row())
                    if s_rect.contains(event.pos()):
                        if blk:
                            self._toggle_favorite(blk)
                        return True
                    if blk and blk.get("asset_type") in ("material", "hdri") and blk.get("source", "local") != "cloud":
                        self._drag_start_pos = QtCore.QPoint(event.pos())
                        self._drag_asset = blk
                        self._dragging_asset = False
            elif etype == move_type and self._drag_asset is not None and self._drag_start_pos is not None:
                if (event.pos() - self._drag_start_pos).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                    if not self._dragging_asset:
                        self._dragging_asset = True
                        QtWidgets.QApplication.setOverrideCursor(CursorShape.DragCopyCursor)
                    return True
            elif etype == rel_type and self._drag_asset is not None:
                was_dragging = self._dragging_asset
                dragged = self._drag_asset
                self._drag_start_pos = None
                self._drag_asset = None
                self._dragging_asset = False
                if was_dragging:
                    while QtWidgets.QApplication.overrideCursor() is not None:
                        QtWidgets.QApplication.restoreOverrideCursor()
                    gpos = event.globalPos() if hasattr(event, "globalPos") else QtGui.QCursor.pos()
                    win_rect = QtCore.QRect(self.mapToGlobal(QtCore.QPoint(0, 0)), self.size())
                    if not win_rect.contains(gpos):
                        self._apply_dropped_asset(dragged, gpos.x(), gpos.y())
                    return True
        return super().eventFilter(obj, event)

    def _apply_dropped_asset(self, blk: dict, screen_x: int, screen_y: int) -> None:
        atype = blk.get("asset_type", "")
        lib_root = self.get_library_root()
        try:
            self._refresh_renderer_badge()
            if atype == "material":
                msg = apply_material_to_viewport_cursor(
                    blk,
                    lib_root,
                    screen_x,
                    screen_y,
                    extracted_cache_root=self.get_extracted_cache_root(),
                    custom_extractor=self.settings.get("extractor_path", ""),
                )
            elif atype == "hdri":
                msg = apply_hdri_in_max(
                    blk,
                    lib_root,
                    rotation_deg=self.hdri_rot_spin.value(),
                    multiplier=self.hdri_mult_spin.value(),
                )
            else:
                return
            self._record_recent_usage(blk)
            self.status_lbl.setText(f"Dropped: {msg}")
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            self.status_lbl.setText(f"Drop apply error: {exc}")

    def _on_thumb_size_changed(self, val: int) -> None:
        self.delegate.set_card_size(val)
        self.grid_view.setGridSize(QtCore.QSize(val + 18, val + 46))
        self.settings["thumb_size"] = val
        self._save_user_settings()

    def _ai_allowed_for_current_user(self) -> bool:
        if self.team_ctx.is_admin:
            return True
        return (
            self.team_ctx.allow_ai_search
            and AI_VENV_PYTHON.is_file()
            and AI_EMBEDDINGS_PATH.is_file()
        )

    def _apply_team_mode_ui(self) -> None:
        ro = self.team_ctx.is_read_only
        self.team_badge.setVisible(ro)
        self.sync_btn.setVisible(not ro)
        self.tg_sync_btn.setVisible(not ro)
        self.ai_tools_btn.setVisible(not ro)
        self.new_shared_col_btn.setVisible(not ro)

        show_cloud = (not ro) or self.team_ctx.allow_cloud_tab
        self.src_cloud_btn.setVisible(show_cloud)
        if not show_cloud and self.source_filter == "CLOUD":
            self.source_filter = "ALL"
            self.src_all_btn.setChecked(True)

        allow_ai = self._ai_allowed_for_current_user()
        is_blocks = self.browse_mode == "blocks"
        self.ai_search_btn.setVisible(is_blocks and allow_ai)
        self.img_search_btn.setVisible(is_blocks and allow_ai)
        if not allow_ai and self.ai_search_btn.isChecked():
            self.ai_search_btn.setChecked(False)
            self._clear_ai_search()
        if ro:
            self.tg_asset_search_btn.setVisible(False)

    @QtCore.Slot(str)
    def _on_thumb_ready(self, block_id: str) -> None:
        self.model.notify_block_updated(block_id)

    def _set_browse_mode(self, mode: str) -> None:
        if mode == self.browse_mode:
            return
        self.browse_mode = mode
        self.settings["last_browse_mode"] = mode
        self._save_user_settings()
        is_blocks = (mode == "blocks")
        allow_ai = self._ai_allowed_for_current_user()
        self.ai_search_btn.setVisible(is_blocks and allow_ai)
        self.img_search_btn.setVisible(is_blocks and allow_ai)
        self.col_box.setVisible(is_blocks)
        supports_color = mode in ("blocks", "material")
        self.color_filter_btn.setVisible(supports_color)
        self.color_bar_frame.setVisible(supports_color and self.color_filter_btn.isChecked())
        self.src_frame.setVisible(True)
        tg_labels = {
            "ies": "Search TG IES",
            "hdri": "Search TG HDRI",
            "material": "Search TG Materials",
        }
        if mode in tg_labels and self.team_ctx.is_admin:
            self.tg_asset_search_btn.setText(tg_labels[mode])
            self.tg_asset_search_btn.setVisible(True)
        else:
            self.tg_asset_search_btn.setVisible(False)

        if not is_blocks:
            self.clear_img_btn.setVisible(False)
            self.active_collection = None
            self.active_collection_is_shared = False
        for m_key, m_icon in (("blocks", "cube"), ("ies", "light"), ("hdri", "sun"), ("material", "sphere")):
            btn = self.mode_buttons.get(m_key)
            if btn is not None:
                btn.setIcon(make_vector_icon(m_icon, PALETTE["text_on_accent"] if m_key == mode else PALETTE["text_secondary"], 14))
        self.opts_box.setVisible(is_blocks)
        self.replace_btn.setVisible(is_blocks)
        self.ies_box.setVisible(mode == "ies")
        self.hdri_box.setVisible(mode == "hdri")
        self.mat_box.setVisible(mode == "material")

        self.current_block = None
        self._populate_categories()
        self._apply_filters()
        self._refresh_inspector()

    def _source_filtered_assets(self, asset_type: str) -> List[dict]:
        scoped = [a for a in self.all_assets if a.get("asset_type") == asset_type]
        if self.source_filter == "LOCAL":
            return [a for a in scoped if a.get("source", "local") != "cloud"]
        if self.source_filter == "CLOUD":
            return [a for a in scoped if a.get("source") == "cloud" or a.get("was_cloud")]
        return scoped

    def _set_source_filter(self, mode: str) -> None:
        self.source_filter = mode
        self.settings["last_source_filter"] = mode
        self._save_user_settings()
        self.src_cloud_btn.setIcon(
            make_vector_icon("cloud", PALETTE["text_on_accent"] if mode == "CLOUD" else PALETTE["accent"], 13)
        )
        self._populate_categories()
        if self.browse_mode == "blocks":
            self._populate_collections()
        self._apply_filters()

    def reload_index(self) -> None:
        index_path = self.get_library_root() / "library_index.json"
        local_blocks: List[dict] = []
        if index_path.is_file():
            try:
                with index_path.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                for b in data.get("blocks", []):
                    b_copy = dict(b)
                    b_copy["source"] = "local"
                    local_blocks.append(b_copy)
            except Exception as exc:
                self.status_lbl.setText(f"Failed to load local index: {exc}")

        local_assets: List[dict] = []
        for a in load_assets_index(ASSETS_INDEX_PATH):
            a_copy = dict(a)
            a_copy["source"] = "local"
            local_assets.append(a_copy)

        cloud_blocks: List[dict] = []
        cloud_assets: List[dict] = []
        allow_cloud = self.team_ctx.is_admin or self.team_ctx.allow_cloud_tab
        if allow_cloud and TG_CLOUD_INDEX_PATH.is_file():
            try:
                cdata = json.loads(TG_CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
                for cb in cdata.get("blocks", []):
                    if cb.get("downloaded_local_id") or cb.get("hidden"):
                        continue
                    c_copy = dict(cb)
                    c_copy["id"] = cb["cloud_id"]
                    c_copy["source"] = "cloud"
                    c_atype = cb.get("asset_type") or "block"
                    if c_atype in ("ies", "hdri", "material"):
                        c_copy["asset_type"] = c_atype
                        c_copy["subtype"] = "cloud_pack"
                        if c_atype == "material":
                            mcat = self._resolve_material_category(c_copy)
                            c_copy["category"] = mcat
                            c_copy["subcategory"] = mcat
                        else:
                            c_copy["subcategory"] = f"Cloud ({cb.get('channel_title') or 'Telegram'})"
                        cloud_assets.append(c_copy)
                    else:
                        c_copy["asset_type"] = ""
                        c_copy["entry_type"] = "cloud_archive"
                        cloud_blocks.append(c_copy)
            except Exception:
                pass

        self.all_blocks = local_blocks + cloud_blocks
        self.all_assets = local_assets + cloud_assets
        self._load_color_palette_cache()
        self._populate_categories()
        self._populate_collections()
        self._apply_filters()
        self.status_lbl.setText(
            f"Loaded {len(local_blocks)} local + {len(cloud_blocks)} cloud blocks | "
            f"{len(local_assets)} local + {len(cloud_assets)} cloud assets"
        )

    def _get_backfill_limit(self) -> int:
        if TG_CONFIG_PATH.is_file():
            try:
                val = int(json.loads(TG_CONFIG_PATH.read_text(encoding="utf-8")).get("backfill_fetch_limit") or 500)
                return max(10, val)
            except Exception:
                pass
        return 500

    def _open_telegram_settings(self) -> None:
        dlg = TelegramSettingsDialog(str(self.get_library_root()), self)
        if exec_dialog(dlg) == QtWidgets.QDialog.Accepted:
            self.act_tg_older.setText(f"Fetch Older Cloud Posts (+{self._get_backfill_limit()})")

    def _sync_telegram_both(self) -> None:
        self._enqueue_tg_task("sync-inbox")
        self._enqueue_tg_task("sync-cloud")

    def _on_tg_asset_search_clicked(self) -> None:
        if self.browse_mode in ("ies", "hdri", "material"):
            self._trigger_tg_asset_search(self.browse_mode, switch_tab=False)

    def _trigger_tg_asset_search(self, asset_type: str, switch_tab: bool = False) -> None:
        if switch_tab and self.browse_mode != asset_type:
            btn = self.mode_buttons.get(asset_type)
            if btn is not None:
                btn.setChecked(True)
            self._set_browse_mode(asset_type)
        q = self.search_edit.text().strip()
        self._enqueue_tg_task("search-assets", asset_type=asset_type, query=q)

    def _enqueue_tg_task(
        self,
        command: str,
        cloud_id: str = "",
        merge_after: bool = False,
        asset_type: str = "",
        query: str = "",
        replace_after: bool = False,
    ) -> None:
        if not TG_VENV_PYTHON.is_file() or not TG_WORKER_PATH.is_file():
            QtWidgets.QMessageBox.information(
                self,
                "Telegram Setup Required",
                "Telegram environment (_tg_venv) is not installed yet.\n\n"
                f"Please run setup_telegram.bat inside:\n{PLUGIN_DIR}\n\n"
                "Then configure your API credentials in Telegram Settings. "
                "Local blocks, IES, HDRI, and Materials work normally without Telegram.",
            )
            return

        # Deduplicate identical queued download/sync requests
        for t in self._tg_queue:
            if (
                t["command"] == command
                and t["cloud_id"] == cloud_id
                and t.get("asset_type", "") == asset_type
                and t.get("query", "") == query
            ):
                if replace_after:
                    t["replace_after"] = True
                    t["merge_after"] = False
                elif merge_after and not t.get("replace_after"):
                    t["merge_after"] = True
                return
        if (
            self._tg_active_task
            and self._tg_active_task["command"] == command
            and self._tg_active_task["cloud_id"] == cloud_id
            and self._tg_active_task.get("asset_type", "") == asset_type
            and self._tg_active_task.get("query", "") == query
        ):
            if replace_after:
                self._tg_active_task["replace_after"] = True
                self._tg_active_task["merge_after"] = False
            elif merge_after and not self._tg_active_task.get("replace_after"):
                self._tg_active_task["merge_after"] = True
            return

        self._tg_queue.append(
            {
                "command": command,
                "cloud_id": cloud_id,
                "merge_after": merge_after,
                "replace_after": replace_after,
                "asset_type": asset_type,
                "query": query,
            }
        )
        if self._tg_proc is None:
            self._run_next_tg_task()

    def _run_next_tg_task(self) -> None:
        if not self._tg_queue:
            self._tg_active_task = None
            self.tg_progress_bar.setVisible(False)
            self.tg_cancel_btn.setVisible(False)
            return

        task = self._tg_queue.pop(0)
        self._tg_active_task = task
        self._tg_stdout_buf = ""
        self._tg_stderr_buf = ""

        args = [str(TG_WORKER_PATH)]
        if task["command"] == "sync-inbox":
            args.append("--sync-inbox")
            label = "Syncing Telegram Inbox..."
        elif task["command"] == "sync-cloud":
            args.append("--sync-cloud")
            label = "Syncing Telegram Cloud Channels..."
        elif task["command"] == "fetch-older":
            lim = self._get_backfill_limit()
            args.extend(["--fetch-older", "--limit", str(lim)])
            label = f"Fetching older cloud posts (+{lim})..."
        elif task["command"] == "reclassify-cloud":
            args.append("--reclassify-cloud")
            label = "Reclassifying existing cloud posts..."
        elif task["command"] == "dedup-existing":
            args.append("--dedup-existing")
            label = "Deduplicating cloud library across channels..."
        elif task["command"] == "search-assets":
            atype = task.get("asset_type") or "hdri"
            q = task.get("query") or ""
            args.extend(["--search-assets", "--asset-type", atype, "--limit", "100"])
            if q:
                args.extend(["--query", q])
                label = f"Searching Telegram {atype.upper()} for '{q}'..."
            else:
                label = f"Searching Telegram cloud channels for {atype.upper()}..."
        else:
            args.extend(["--download-block", task["cloud_id"]])
            label = f"Downloading {task['cloud_id']}..."

        self.tg_progress_bar.setValue(0)
        self.tg_progress_bar.setVisible(True)
        self.tg_cancel_btn.setVisible(True)
        self.status_lbl.setText(label)

        proc = QtCore.QProcess(self)
        proc.readyReadStandardOutput.connect(self._on_tg_stdout)
        proc.readyReadStandardError.connect(self._on_tg_stderr)
        proc.finished.connect(self._on_tg_finished)
        self._tg_proc = proc
        proc.start(str(TG_VENV_PYTHON), args)

    def _on_tg_stdout(self) -> None:
        if self._tg_proc is None:
            return
        raw = bytes(self._tg_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._tg_stdout_buf += raw
        while "\n" in self._tg_stdout_buf:
            line, self._tg_stdout_buf = self._tg_stdout_buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            self._handle_tg_message(obj)

    def _on_tg_stderr(self) -> None:
        if self._tg_proc is None:
            return
        self._tg_stderr_buf += bytes(self._tg_proc.readAllStandardError()).decode("utf-8", errors="replace")

    def _handle_tg_message(self, obj: dict) -> None:
        mtype = obj.get("type")
        if mtype == "progress":
            pct = int(float(obj.get("percent", 0)))
            self.tg_progress_bar.setValue(max(0, min(100, pct)))
            msg = obj.get("message", "")
            if msg:
                self.status_lbl.setText(msg)
        elif mtype == "error":
            msg = obj.get("message", "Unknown Telegram worker error")
            self.status_lbl.setText(f"Telegram Error: {msg}")
            QtWidgets.QMessageBox.warning(self, "Telegram Error", msg)
        elif mtype == "result":
            cmd = obj.get("command")
            if cmd == "sync-cloud":
                added = obj.get("added", 0)
                merged = obj.get("merged_duplicates", 0)
                matched_loc = obj.get("matched_local", 0)
                self.reload_index()
                extra = f", auto-merged {merged} duplicate(s)" if (merged or matched_loc) else ""
                self.status_lbl.setText(f"Cloud sync complete: Added {added} new{extra}.")
            elif cmd == "fetch-older":
                added = obj.get("added", 0)
                merged = obj.get("merged_duplicates", 0)
                scanned = obj.get("messages_scanned", 0)
                total_cloud = obj.get("total_cloud_blocks", 0)
                self.reload_index()
                summary = (
                    f"Backfill Complete: Added {added} older cloud item(s), "
                    f"auto-merged {merged} duplicate(s) "
                    f"(scanned {scanned} older messages | total cloud: {total_cloud})."
                )
                self.status_lbl.setText(summary)
                QtWidgets.QMessageBox.information(self, "Fetch Older Cloud Posts", summary)
            elif cmd == "sync-inbox":
                added = obj.get("added", 0)
                skipped = obj.get("skipped_local_duplicates", 0)
                self.reload_index()
                if skipped:
                    self.status_lbl.setText(f"Inbox sync complete: Added {added} new, skipped {skipped} already in local library.")
                else:
                    self.status_lbl.setText(f"Inbox sync complete: +{added} new local item(s).")
            elif cmd == "dedup-existing":
                before_n = obj.get("before_count", 0)
                after_n = obj.get("after_count", 0)
                merged = obj.get("merged_duplicates", 0)
                linked_loc = obj.get("linked_local", 0)
                orphans = obj.get("orphans_deleted", 0)
                self.reload_index()
                summary = (
                    f"Cloud Deduplication Complete:\n"
                    f"- Merged duplicates across posts/channels: {merged}\n"
                    f"- Linked to existing local library items: {linked_loc}\n"
                    f"- Orphan previews cleaned: {orphans}\n"
                    f"- Active unique cloud cards: {after_n} (from {before_n} records)"
                )
                self.status_lbl.setText(f"Dedup complete: merged {merged} duplicate(s), linked {linked_loc} local, {after_n} unique cloud items.")
                QtWidgets.QMessageBox.information(self, "Cloud Deduplication Complete", summary)
            elif cmd == "reclassify-cloud":
                counts = obj.get("counts") or {}
                self.reload_index()
                summary = (
                    f"Reclassified {obj.get('total', 0)} cloud item(s) "
                    f"(changed {obj.get('changed', 0)}):\n"
                    f"- Blocks: {counts.get('block', 0)}\n"
                    f"- IES Lights: {counts.get('ies', 0)}\n"
                    f"- HDRI: {counts.get('hdri', 0)}\n"
                    f"- Materials: {counts.get('material', 0)}"
                )
                self.status_lbl.setText(summary.replace("\n", " | "))
                QtWidgets.QMessageBox.information(self, "Cloud Reclassification Complete", summary)
            elif cmd == "search-assets":
                added = obj.get("added", 0)
                merged = obj.get("merged_duplicates", 0)
                atype = str(obj.get("asset_type", "")).upper()
                total_t = obj.get("total_of_type", 0)
                self.reload_index()
                self.status_lbl.setText(
                    f"Telegram {atype} search complete: Added {added} new, auto-merged {merged} duplicate(s) (total cloud {atype}: {total_t})."
                )
            elif cmd == "download-block":
                local_entry = obj.get("local_entry")
                if local_entry:
                    scroll_val = self.grid_view.verticalScrollBar().value()
                    local_entry_copy = dict(local_entry)
                    local_entry_copy["source"] = "local"
                    local_entry_copy["downloaded_local"] = True
                    dl_cid = str(
                        (self._tg_active_task or {}).get("cloud_id")
                        or (self._tg_active_task or {}).get("target_id")
                        or local_entry_copy.get("cloud_id")
                        or local_entry_copy.get("id")
                        or ""
                    )
                    new_id = str(local_entry_copy.get("id") or dl_cid)

                    def _patch_in_place(items: List[dict]) -> bool:
                        patched = False
                        for it in items:
                            if dl_cid and (it.get("cloud_id") == dl_cid or it.get("id") == dl_cid):
                                prev_previews = it.get("preview_images")
                                orig_cat = it.get("category")
                                orig_subcat = it.get("subcategory")
                                orig_cloud_id = it.get("cloud_id") or dl_cid
                                orig_channel = it.get("channel_title")
                                orig_was_cloud = (it.get("source") == "cloud") or bool(it.get("was_cloud"))
                                it.update(local_entry_copy)
                                it["source"] = "local"
                                it["downloaded_local"] = True
                                it["downloaded_local_id"] = new_id
                                if orig_was_cloud:
                                    it["was_cloud"] = True
                                if orig_cloud_id:
                                    it["cloud_id"] = orig_cloud_id
                                if orig_channel:
                                    it["channel_title"] = orig_channel
                                if orig_cat:
                                    it["category"] = orig_cat
                                if orig_subcat:
                                    it["subcategory"] = orig_subcat
                                if not it.get("preview_images") and prev_previews:
                                    it["preview_images"] = prev_previews
                                patched = True
                        return patched

                    _patch_in_place(self.all_blocks)
                    _patch_in_place(self.all_assets)
                    in_grid = _patch_in_place(self.filtered_blocks)
                    if not in_grid:
                        if local_entry_copy.get("asset_type"):
                            self.all_assets.append(local_entry_copy)
                        else:
                            self.all_blocks.append(local_entry_copy)
                    self.model.notify_block_updated(dl_cid)
                    self.model.notify_block_updated(new_id)
                    self.grid_view.viewport().update()
                    self.grid_view.verticalScrollBar().setValue(scroll_val)

                    self.status_lbl.setText(f"Downloaded '{local_entry_copy.get('name', '')}' to local library ✓")
                    canon = self._find_canonical_block(local_entry_copy)
                    if self.current_block and (
                        self.current_block.get("cloud_id") == dl_cid or self.current_block.get("id") == dl_cid
                    ):
                        self.current_block = canon
                        self._refresh_inspector()
                    if self._tg_active_task and self._tg_active_task.get("replace_after"):
                        self.current_block = canon
                        self._refresh_inspector()
                        self.replace_selected_block()
                    elif self._tg_active_task and self._tg_active_task.get("merge_after"):
                        self.current_block = canon
                        self._refresh_inspector()
                        self.apply_or_merge_current()

    def _on_tg_finished(self, exit_code: int, _exit_status: object = None) -> None:
        if self._tg_stdout_buf.strip():
            try:
                self._handle_tg_message(json.loads(self._tg_stdout_buf.strip()))
            except Exception:
                pass
        if exit_code != 0 and self._tg_stderr_buf.strip():
            self.status_lbl.setText(f"Telegram process exited ({exit_code})")
        self._tg_proc = None
        self._run_next_tg_task()

    def _cancel_tg_task(self) -> None:
        self._tg_queue.clear()
        cancelled_any = False
        if self._tg_proc is not None:
            self._tg_proc.kill()
            self._tg_proc = None
            self._tg_active_task = None
            cancelled_any = True
        if self._ai_index_proc is not None:
            self._ai_index_proc.kill()
            self._ai_index_proc = None
            cancelled_any = True
        self.tg_progress_bar.setVisible(False)
        self.tg_cancel_btn.setVisible(False)
        if cancelled_any:
            self.status_lbl.setText("Background task cancelled.")

    # --- Offline CLIP AI Search & Indexing ---

    def _get_ai_score(self, block_id: str) -> Optional[int]:
        if not self.ai_active_mode:
            return None
        return self.ai_scores.get(block_id)

    def _ensure_ai_worker_ready(self) -> bool:
        if not AI_VENV_PYTHON.is_file() or not AI_WORKER_PATH.is_file():
            QtWidgets.QMessageBox.information(
                self,
                "AI Visual Search Setup Required",
                "Offline AI Search environment (_ai_venv) is not installed yet.\n\n"
                f"To enable CLIP Semantic Search & Image Search, run:\n{PLUGIN_DIR / 'setup_ai_search.bat'}\n\n"
                "Standard text search, Favorites, Collections, and Telegram continue to work normally without it.",
            )
            return False
        return True

    def _ensure_ai_index_exists(self) -> bool:
        if AI_EMBEDDINGS_PATH.is_file():
            return True
        yes_btn = getattr(QtWidgets.QMessageBox, "Yes", None) or QtWidgets.QMessageBox.StandardButton.Yes
        reply = QtWidgets.QMessageBox.question(
            self,
            "Build AI Visual Index",
            "Offline AI visual index (clip_embeddings.npz) has not been built yet.\n"
            "Build it now in the background?",
        )
        if reply == yes_btn:
            self.start_ai_index_build()
        return False

    def _on_ai_mode_toggled(self, checked: bool) -> None:
        self._ai_search_timer.stop()
        self.ai_search_btn.setIcon(
            make_vector_icon("sparkles", PALETTE["text_on_accent"] if checked else PALETTE["ai_light"], 13)
        )
        if not checked:
            if self.ai_active_mode == "text":
                self.ai_active_mode = ""
                self.ai_scores.clear()
                self.ai_order.clear()
            self._apply_filters()
            return

        if not self._ensure_ai_worker_ready() or not self._ensure_ai_index_exists():
            self.ai_search_btn.blockSignals(True)
            self.ai_search_btn.setChecked(False)
            self.ai_search_btn.setIcon(make_vector_icon("sparkles", PALETTE["ai_light"], 13))
            self.ai_search_btn.blockSignals(False)
            return

        self.clear_img_btn.setVisible(False)
        self.ai_query_image_path = ""
        if self.search_edit.text().strip():
            self._trigger_ai_text_search()
        else:
            self.status_lbl.setText("AI Semantic Search active — type any visual description and press Enter.")

    def _on_search_text_changed(self, _text: str) -> None:
        if self.ai_active_mode == "image":
            # User started typing; exit image mode cleanly
            self.clear_img_btn.setVisible(False)
            self.ai_query_image_path = ""
            if not self.ai_search_btn.isChecked():
                self.ai_active_mode = ""
                self.ai_scores.clear()
                self.ai_order.clear()

        if self.ai_search_btn.isChecked():
            q = self.search_edit.text().strip()
            if not q:
                self._ai_search_timer.stop()
                self.ai_active_mode = ""
                self.ai_scores.clear()
                self.ai_order.clear()
                self._apply_filters()
            else:
                self._ai_search_timer.start()
        else:
            self._apply_filters()

    def _on_search_return(self) -> None:
        if self.ai_search_btn.isChecked():
            self._ai_search_timer.stop()
            self._trigger_ai_text_search()

    def _clear_ai_search(self) -> None:
        self._ai_search_timer.stop()
        self.ai_active_mode = ""
        self.ai_scores.clear()
        self.ai_order.clear()
        self.ai_query_image_path = ""
        self.clear_img_btn.setVisible(False)
        if self.ai_search_btn.isChecked():
            self.ai_search_btn.blockSignals(True)
            self.ai_search_btn.setChecked(False)
            self.ai_search_btn.blockSignals(False)
        if "query_clipboard_" in self.search_edit.text():
            self.search_edit.blockSignals(True)
            self.search_edit.clear()
            self.search_edit.blockSignals(False)
        self._apply_filters()

    def _browse_search_image(self) -> None:
        chosen, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Reference Image for Visual Search",
            str(self.get_library_root()),
            "Images (*.jpg *.jpeg *.png *.webp *.bmp)",
        )
        if chosen:
            self._run_image_search(chosen)

    def _paste_search_image(self) -> None:
        cb = QtGui.QGuiApplication.clipboard()
        img_path = SearchLineEdit._extract_image_from_mime(cb.mimeData())
        if img_path:
            self._run_image_search(img_path)
        else:
            QtWidgets.QMessageBox.information(
                self,
                "Paste Image",
                "Clipboard does not currently contain an image or image file path.",
            )

    def _trigger_ai_text_search(self) -> None:
        if not self.ai_search_btn.isChecked():
            return
        q = self.search_edit.text().strip()
        if not q:
            return
        if not self._ensure_ai_worker_ready() or not self._ensure_ai_index_exists():
            return
        self._ai_req_counter += 1
        req = {
            "cmd": "search_text",
            "query": q,
            "top_k": 60,
            "req_id": str(self._ai_req_counter),
        }
        self.status_lbl.setText(f"AI searching: '{q}'...")
        self._dispatch_ai_request(req)

    def _run_image_search(self, image_path: str) -> None:
        p = Path(image_path)
        if not p.is_file():
            return
        if not self._ensure_ai_worker_ready() or not self._ensure_ai_index_exists():
            return
        self.ai_query_image_path = str(p)
        self.clear_img_btn.setText(f"\u2715 {p.name[:16]}")
        self.clear_img_btn.setVisible(True)
        self._ai_req_counter += 1
        req = {
            "cmd": "search_image",
            "image_path": str(p),
            "top_k": 60,
            "req_id": str(self._ai_req_counter),
        }
        self.status_lbl.setText(f"Searching visually similar blocks for '{p.name}'...")
        self._dispatch_ai_request(req)

    def _dispatch_ai_request(self, req: dict) -> None:
        self._ai_pending_req = req
        if self._ai_daemon_proc is None:
            self._start_ai_daemon()
            return
        if not self._ai_daemon_ready:
            # Will flush automatically when "ready" arrives
            return
        self._write_ai_daemon(req)
        self._ai_pending_req = None

    def _start_ai_daemon(self) -> None:
        if self._ai_daemon_proc is not None:
            return
        self._ai_daemon_ready = False
        self._ai_daemon_stdout_buf = ""
        self._ai_daemon_stderr_buf = ""
        self.status_lbl.setText("Loading offline CLIP model into memory...")

        proc = QtCore.QProcess(self)
        proc.readyReadStandardOutput.connect(self._on_ai_daemon_stdout)
        proc.readyReadStandardError.connect(self._on_ai_daemon_stderr)
        proc.finished.connect(self._on_ai_daemon_finished)
        self._ai_daemon_proc = proc
        proc.start(
            str(AI_VENV_PYTHON),
            [
                str(AI_WORKER_PATH),
                "--library-root",
                str(self.get_library_root()),
                "--embeddings",
                str(AI_EMBEDDINGS_PATH),
                "--daemon",
            ],
        )

    def _write_ai_daemon(self, payload: dict) -> None:
        if self._ai_daemon_proc is None:
            return
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        self._ai_daemon_proc.write(line.encode("utf-8"))

    def _on_ai_daemon_stdout(self) -> None:
        if self._ai_daemon_proc is None:
            return
        raw = bytes(self._ai_daemon_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._ai_daemon_stdout_buf += raw
        while "\n" in self._ai_daemon_stdout_buf:
            line, self._ai_daemon_stdout_buf = self._ai_daemon_stdout_buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            self._handle_ai_daemon_msg(obj)

    def _on_ai_daemon_stderr(self) -> None:
        if self._ai_daemon_proc is None:
            return
        self._ai_daemon_stderr_buf += bytes(self._ai_daemon_proc.readAllStandardError()).decode("utf-8", errors="replace")

    def _handle_ai_daemon_msg(self, obj: dict) -> None:
        mtype = obj.get("type")
        if mtype == "progress":
            msg = obj.get("message", "")
            if msg:
                self.status_lbl.setText(msg)
        elif mtype == "ready":
            self._ai_daemon_ready = True
            self.status_lbl.setText(
                f"CLIP ready on {obj.get('device', 'cpu')} ({obj.get('indexed_blocks', 0)} blocks indexed)"
            )
            if self._ai_pending_req is not None:
                req = self._ai_pending_req
                self._ai_pending_req = None
                self._write_ai_daemon(req)
        elif mtype == "results":
            req_id = obj.get("req_id")
            if req_id is not None and str(req_id) != str(self._ai_req_counter):
                return  # Ignore stale out-of-date search responses
            mode = obj.get("mode", "text")
            results = obj.get("results") or []
            self.ai_active_mode = mode
            self.ai_scores = {r["block_id"]: int(r.get("percent", 0)) for r in results}
            self.ai_order = {r["block_id"]: idx for idx, r in enumerate(results)}
            self._apply_filters()
            elapsed = obj.get("elapsed_ms", 0)
            self.status_lbl.setText(
                f"AI {mode} search: {len(self.filtered_blocks)} matches ({elapsed} ms)"
            )
        elif mtype == "error":
            err_msg = str(obj.get("message", "") or "Unknown AI error")
            self._clear_ai_search()
            if obj.get("code") == "missing_ai_deps" or "no module named 'numpy'" in err_msg.lower():
                self.status_lbl.setText(
                    "AI Search unavailable: run _max_plugin\\setup_ai_search.bat to install numpy & CLIP."
                )
            else:
                self.status_lbl.setText(f"AI Search error: {err_msg}")

    def _on_ai_daemon_finished(self, exit_code: int, _exit_status: object = None) -> None:
        self._ai_daemon_proc = None
        self._ai_daemon_ready = False
        if exit_code != 0:
            self._clear_ai_search()
            stderr_low = self._ai_daemon_stderr_buf.lower()
            if "no module named 'numpy'" in stderr_low or "modulenotfounderror" in stderr_low:
                self.status_lbl.setText(
                    "AI Search unavailable: run _max_plugin\\setup_ai_search.bat to install numpy & CLIP."
                )
            elif self._ai_daemon_stderr_buf.strip():
                self.status_lbl.setText(f"AI Search worker exited ({exit_code}).")

    def _load_color_palette_cache(self) -> None:
        self.color_palette_map = {}
        if COLOR_PALETTE_CACHE_PATH.is_file():
            try:
                raw = json.loads(COLOR_PALETTE_CACHE_PATH.read_text(encoding="utf-8"))
                items = raw.get("items") or {}
                for bid, info in items.items():
                    cols = info.get("colors") or []
                    if cols:
                        self.color_palette_map[str(bid)] = [str(c) for c in cols]
            except Exception:
                pass

    def _toggle_color_bar(self, checked: bool) -> None:
        self.color_bar_frame.setVisible(checked and self.browse_mode in ("blocks", "material"))
        if checked and not self.color_palette_map:
            if not self._ensure_ai_worker_ready():
                self.color_filter_btn.blockSignals(True)
                self.color_filter_btn.setChecked(False)
                self.color_filter_btn.blockSignals(False)
                self.color_bar_frame.setVisible(False)
                return
            yes_btn = getattr(QtWidgets.QMessageBox, "Yes", None) or QtWidgets.QMessageBox.StandardButton.Yes
            reply = QtWidgets.QMessageBox.question(
                self,
                "Color Palette Filter",
                "Architectural color index (color_palette_cache.json) has not been built yet.\n"
                "Extract dominant colors from all previews now in the background?",
            )
            if reply == yes_btn:
                self.start_color_extraction()

    def _on_color_swatch_toggled(self, color_name: str, checked: bool) -> None:
        if checked:
            self.selected_colors.add(color_name)
        else:
            self.selected_colors.discard(color_name)
        self.color_active_lbl.setText(", ".join(sorted(self.selected_colors)) if self.selected_colors else "")
        self._apply_filters()

    def _clear_color_filters(self) -> None:
        self.selected_colors.clear()
        for sw in self.color_swatch_buttons.values():
            sw.blockSignals(True)
            sw.setChecked(False)
            sw.blockSignals(False)
        self.color_active_lbl.setText("")
        self._apply_filters()

    def _open_auto_classify_dialog(self) -> None:
        if not self._ensure_ai_worker_ready():
            return
        dlg = AutoClassifyDialog(self)
        if exec_dialog(dlg) != QtWidgets.QDialog.Accepted:
            return
        opts = dlg.selected_options()
        args = [
            str(AI_WORKER_PATH),
            "--library-root",
            str(self.get_library_root()),
            "--embeddings",
            str(AI_EMBEDDINGS_PATH),
            "--auto-classify",
            "--mode",
            opts["mode"],
            "--scope",
            opts["scope"],
            "--asset-type",
            opts["asset_type"],
            "--min-confidence",
            str(opts["min_confidence"]),
        ]
        self._start_ai_worker_task(args, f"Starting AI Auto-Tag ({opts['mode']}, {opts['scope']})...")

    def _open_visual_duplicates_dialog(self) -> None:
        if not self._ensure_ai_worker_ready() or not self._ensure_ai_index_exists():
            return
        dlg = VisualDuplicatesDialog(self, self)
        exec_dialog(dlg)

    def start_color_extraction(self, rebuild_all: bool = False) -> None:
        if not self._ensure_ai_worker_ready():
            return
        args = [
            str(AI_WORKER_PATH),
            "--library-root",
            str(self.get_library_root()),
            "--extract-colors",
        ]
        if rebuild_all:
            args.append("--rebuild")
        self._start_ai_worker_task(args, "Extracting architectural color palettes...")

    def start_ai_index_build(self, rebuild_all: bool = False) -> None:
        if not self._ensure_ai_worker_ready():
            return
        args = [
            str(AI_WORKER_PATH),
            "--library-root",
            str(self.get_library_root()),
            "--embeddings",
            str(AI_EMBEDDINGS_PATH),
            "--build-index",
        ]
        if rebuild_all:
            args.append("--rebuild")
        self._start_ai_worker_task(args, "Starting offline AI Visual & Color Index build...")

    def _start_ai_worker_task(self, args: List[str], initial_status: str) -> None:
        if self._ai_index_proc is not None:
            QtWidgets.QMessageBox.information(self, "AI Worker Busy", "An offline AI task is already running.")
            return

        self._ai_index_stdout_buf = ""
        self._ai_index_stderr_buf = ""
        self.tg_progress_bar.setValue(0)
        self.tg_progress_bar.setVisible(True)
        self.tg_cancel_btn.setVisible(True)
        self.status_lbl.setText(initial_status)

        proc = QtCore.QProcess(self)
        proc.readyReadStandardOutput.connect(self._on_ai_index_stdout)
        proc.readyReadStandardError.connect(self._on_ai_index_stderr)
        proc.finished.connect(self._on_ai_index_finished)
        self._ai_index_proc = proc
        proc.start(str(AI_VENV_PYTHON), args)

    def _on_ai_index_stdout(self) -> None:
        if self._ai_index_proc is None:
            return
        raw = bytes(self._ai_index_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._ai_index_stdout_buf += raw
        while "\n" in self._ai_index_stdout_buf:
            line, self._ai_index_stdout_buf = self._ai_index_stdout_buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            self._handle_ai_index_msg(obj)

    def _on_ai_index_stderr(self) -> None:
        if self._ai_index_proc is None:
            return
        self._ai_index_stderr_buf += bytes(self._ai_index_proc.readAllStandardError()).decode("utf-8", errors="replace")

    def _handle_ai_index_msg(self, obj: dict) -> None:
        mtype = obj.get("type")
        if mtype == "progress":
            pct = int(float(obj.get("percent", 0)))
            self.tg_progress_bar.setValue(max(0, min(100, pct)))
            msg = obj.get("message", "")
            if msg:
                self.status_lbl.setText(msg)
        elif mtype == "index_done":
            blocks_n = obj.get("indexed_blocks", 0)
            imgs_n = obj.get("indexed_images", 0)
            new_n = obj.get("newly_encoded", 0)
            dev = obj.get("device", "cpu")
            self._load_color_palette_cache()
            summary = f"AI Visual & Color Index Ready ({dev}): {blocks_n} items / {imgs_n} previews (+{new_n} newly encoded)."
            self.status_lbl.setText(summary)
            if self._ai_daemon_proc is not None and self._ai_daemon_ready:
                self._write_ai_daemon({"cmd": "reload_index"})
            QtWidgets.QMessageBox.information(self, "AI Index Complete", summary)
        elif mtype == "colors_done":
            self._load_color_palette_cache()
            self._apply_filters()
            summary = f"Color Palette Index Ready: {obj.get('total_items', 0)} items (+{obj.get('newly_processed', 0)} extracted)."
            self.status_lbl.setText(summary)
            QtWidgets.QMessageBox.information(self, "Color Extraction Complete", summary)
        elif mtype == "classify_done":
            self.reload_index()
            summary = (
                f"AI Auto-Tag & Categorize Complete ({obj.get('mode', '')}):\n"
                f"- Scanned: {obj.get('scanned', 0)} items\n"
                f"- Updated tags: {obj.get('updated_tags', 0)}\n"
                f"- Updated categories: {obj.get('updated_categories', 0)}\n"
                f"- Local folders/files moved: {obj.get('moved_local', 0)}"
            )
            self.status_lbl.setText(
                f"AI classify done: {obj.get('updated_tags', 0)} tags updated, {obj.get('updated_categories', 0)} categories updated."
            )
            QtWidgets.QMessageBox.information(self, "AI Auto-Classify Complete", summary)
        elif mtype == "error":
            err_msg = str(obj.get("message", "") or "Unknown error")
            self._clear_ai_search()
            if obj.get("code") == "missing_ai_deps" or "no module named 'numpy'" in err_msg.lower():
                self.status_lbl.setText(
                    "AI Search unavailable: run _max_plugin\\setup_ai_search.bat to install numpy & CLIP."
                )
                QtWidgets.QMessageBox.information(
                    self,
                    "AI Dependencies Missing",
                    "AI Search requires numpy & CLIP inside _ai_venv.\n\n"
                    f"Run: {PLUGIN_DIR / 'setup_ai_search.bat'}\n\n"
                    "All other Atrium features continue to work normally without it.",
                )
            else:
                QtWidgets.QMessageBox.critical(self, "AI Worker Error", err_msg)

    def _on_ai_index_finished(self, exit_code: int, _exit_status: object = None) -> None:
        if self._ai_index_stdout_buf.strip():
            try:
                self._handle_ai_index_msg(json.loads(self._ai_index_stdout_buf.strip()))
            except Exception:
                pass
        if exit_code != 0:
            self._clear_ai_search()
            stderr_low = self._ai_index_stderr_buf.lower()
            if "no module named 'numpy'" in stderr_low or "modulenotfounderror" in stderr_low:
                self.status_lbl.setText(
                    "AI Search unavailable: run _max_plugin\\setup_ai_search.bat to install numpy & CLIP."
                )
            elif self._ai_index_stderr_buf.strip():
                self.status_lbl.setText(f"AI index build exited ({exit_code})")
        self._ai_index_proc = None
        if self._tg_proc is None:
            self.tg_progress_bar.setVisible(False)
            self.tg_cancel_btn.setVisible(False)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self._ai_daemon_proc is not None:
            try:
                if self._ai_daemon_ready:
                    self._write_ai_daemon({"cmd": "quit"})
                    self._ai_daemon_proc.waitForFinished(500)
                if self._ai_daemon_proc is not None:
                    self._ai_daemon_proc.kill()
            except Exception:
                pass
            self._ai_daemon_proc = None
        if self._ai_index_proc is not None:
            try:
                self._ai_index_proc.kill()
            except Exception:
                pass
            self._ai_index_proc = None
        super().closeEvent(event)

    def start_sync_folders(self) -> None:
        """Run incremental block + asset folder sync in background thread without freezing 3ds Max."""
        self.sync_btn.setEnabled(False)
        self.sync_btn.setText("Syncing...")
        self.status_lbl.setText("Syncing 01..10 Blocks + 11_IES / 12_HDRI / 13_Materials...")
        self._sync_signals = _SyncSignals(self)
        self._sync_signals.finished.connect(self._on_sync_finished)
        self._sync_signals.failed.connect(self._on_sync_failed)
        worker = _SyncWorker(self.get_library_root(), self._sync_signals)
        QtCore.QThreadPool.globalInstance().start(worker)

    @QtCore.Slot(object, object)
    def _on_sync_finished(self, report: SyncReport, asset_stats: dict) -> None:
        self.sync_btn.setEnabled(True)
        self.sync_btn.setText("Sync Folders")
        for rid in report.removed_ids:
            self.thumb_cache.invalidate_block(rid)
        self.reload_index()

        summary = (
            f"Sync Complete:\n"
            f"- Blocks: +{report.added_count} new, -{report.removed_count} removed ({report.total_blocks} total indexed).\n"
            f"- Scene Assets: {asset_stats.get('ies', 0)} IES, "
            f"{asset_stats.get('hdri', 0)} HDRI, {asset_stats.get('material', 0)} Materials."
        )
        no_prev_n = getattr(report, "no_preview_count", 0)
        if no_prev_n:
            summary += f"\n- {no_prev_n} block(s) indexed without preview images (placeholder shown)."
        if report.total_blocks == 0 and sum(int(asset_stats.get(k, 0)) for k in ("ies", "hdri", "material")) == 0:
            lib_root = self.get_library_root()
            summary += (
                f"\n\n0 assets found in:\n{lib_root}\n"
                "Place .max, .zip, .rar, or .7z files inside category folders (e.g. 01A_Sofas_Sectionals)."
            )
            self.status_lbl.setText(
                f"Sync Complete: 0 blocks found in {lib_root} — add .max/.zip/.rar/.7z inside category folders."
            )
        else:
            self.status_lbl.setText(
                f"Sync Complete: +{report.added_count} new, {report.total_blocks} total blocks | "
                f"{asset_stats.get('ies', 0)} IES, {asset_stats.get('hdri', 0)} HDRI, "
                f"{asset_stats.get('material', 0)} Materials."
            )
        QtWidgets.QMessageBox.information(self, "Sync Folders Complete", summary)

    @QtCore.Slot(str)
    def _on_sync_failed(self, err_msg: str) -> None:
        self.sync_btn.setEnabled(True)
        self.sync_btn.setText("Sync Folders")
        self.status_lbl.setText(f"Sync failed: {err_msg}")
        QtWidgets.QMessageBox.critical(self, "Sync Failed", err_msg)

    def _source_filtered_blocks(self) -> List[dict]:
        if self.source_filter == "LOCAL":
            return [b for b in self.all_blocks if b.get("source", "local") != "cloud"]
        if self.source_filter == "CLOUD":
            return [b for b in self.all_blocks if b.get("source") == "cloud" or b.get("was_cloud")]
        return self.all_blocks

    def _resolve_material_category(self, item: dict) -> str:
        cat = item.get("category") or ""
        if cat in MATERIAL_CATEGORIES:
            return cat
        sub = item.get("subcategory") or ""
        if sub in MATERIAL_CATEGORIES:
            return sub
        return classify_material_category(
            item.get("name", ""),
            item.get("caption", ""),
            item.get("tags") or [],
        )

    def _populate_categories(self) -> None:
        if self.browse_mode == "material":
            prev_cat = self._selected_category()
            scoped = self._source_filtered_assets("material")
            counts = Counter(self._resolve_material_category(a) for a in scoped)
            self.cat_list.blockSignals(True)
            self.cat_list.clear()
            all_item = QtWidgets.QListWidgetItem(f"All Materials  ({len(scoped)})")
            all_item.setData(ItemDataRole.UserRole, "ALL")
            self.cat_list.addItem(all_item)
            rec_count = self._count_recent_matches()
            rec_item = QtWidgets.QListWidgetItem(f"Recent  ({rec_count})")
            rec_item.setData(ItemDataRole.UserRole, "__RECENT__")
            self.cat_list.addItem(rec_item)
            select_row = 1 if prev_cat == "__RECENT__" else 0
            for mcat in MATERIAL_CATEGORIES:
                item = QtWidgets.QListWidgetItem(f"{mcat}  ({counts.get(mcat, 0)})")
                item.setData(ItemDataRole.UserRole, mcat)
                self.cat_list.addItem(item)
                if mcat == prev_cat:
                    select_row = self.cat_list.count() - 1
            self.cat_list.setCurrentRow(select_row)
            self.cat_list.blockSignals(False)
            return

        if self.browse_mode != "blocks":
            prev_cat = self._selected_category()
            scoped = self._source_filtered_assets(self.browse_mode)
            counts = Counter(a.get("subcategory", "General") for a in scoped)
            self.cat_list.blockSignals(True)
            self.cat_list.clear()
            all_item = QtWidgets.QListWidgetItem(f"All  ({len(scoped)})")
            all_item.setData(ItemDataRole.UserRole, "ALL")
            self.cat_list.addItem(all_item)
            rec_count = self._count_recent_matches()
            rec_item = QtWidgets.QListWidgetItem(f"Recent  ({rec_count})")
            rec_item.setData(ItemDataRole.UserRole, "__RECENT__")
            self.cat_list.addItem(rec_item)
            select_row = 1 if prev_cat == "__RECENT__" else 0
            for sub in sorted(counts.keys(), key=str.lower):
                item = QtWidgets.QListWidgetItem(f"{sub}  ({counts[sub]})")
                item.setData(ItemDataRole.UserRole, sub)
                self.cat_list.addItem(item)
                if sub == prev_cat:
                    select_row = self.cat_list.count() - 1
            self.cat_list.setCurrentRow(select_row)
            self.cat_list.blockSignals(False)
            return

        prev_cat = self._selected_category() if self.active_collection is None else None
        scoped = self._source_filtered_blocks()
        counts = Counter(b.get("category", "_99_Needs_Visual_Check") for b in scoped)
        fav_count = sum(1 for b in scoped if self.collections_mgr.is_favorite(b.get("id", "")))
        rec_count = self._count_recent_matches()

        self.cat_list.blockSignals(True)
        self.cat_list.clear()

        all_item = QtWidgets.QListWidgetItem(f"All  ({len(scoped)})")
        all_item.setData(ItemDataRole.UserRole, "ALL")
        self.cat_list.addItem(all_item)

        fav_item = QtWidgets.QListWidgetItem(f"\u2605 Favorites  ({fav_count})")
        fav_item.setData(ItemDataRole.UserRole, "FAVORITES")
        self.cat_list.addItem(fav_item)

        rec_item = QtWidgets.QListWidgetItem(f"Recent  ({rec_count})")
        rec_item.setData(ItemDataRole.UserRole, "__RECENT__")
        self.cat_list.addItem(rec_item)

        ordered_cats = list(CATEGORY_ORDER)
        for extra in sorted(counts.keys()):
            if extra not in ordered_cats:
                ordered_cats.append(extra)

        select_row = 1 if prev_cat == "FAVORITES" else (2 if prev_cat == "__RECENT__" else 0)
        for cat in ordered_cats:
            cnt = counts.get(cat, 0)
            if cnt == 0 and (cat in ("_98_Exact_Duplicates", "_99_Needs_Visual_Check") or cat not in BLOCK_CATEGORIES):
                continue
            item = QtWidgets.QListWidgetItem(f"{cat}  ({cnt})")
            item.setData(ItemDataRole.UserRole, cat)
            self.cat_list.addItem(item)
            if cat == prev_cat:
                select_row = self.cat_list.count() - 1

        if self.active_collection is None:
            self.cat_list.setCurrentRow(select_row)
        else:
            self.cat_list.setCurrentRow(-1)
        self.cat_list.blockSignals(False)

    def _populate_collections(self) -> None:
        scoped_ids = {b.get("id", "") for b in self._source_filtered_blocks()}
        self.collections_list.blockSignals(True)
        self.collections_list.clear()
        select_row = -1
        for name in self.collections_mgr.list_shared_collections():
            ids = self.collections_mgr.get_shared_collection_ids(name)
            cnt = sum(1 for bid in ids if bid in scoped_ids)
            item = QtWidgets.QListWidgetItem(f"{name} [TEAM]  ({cnt})")
            item.setData(ItemDataRole.UserRole, ("shared", name))
            self.collections_list.addItem(item)
            if self.active_collection_is_shared and name == self.active_collection:
                select_row = self.collections_list.count() - 1

        for name in self.collections_mgr.list_collections():
            ids = self.collections_mgr.get_collection_ids(name)
            cnt = sum(1 for bid in ids if bid in scoped_ids)
            item = QtWidgets.QListWidgetItem(f"{name}  ({cnt})")
            item.setData(ItemDataRole.UserRole, ("personal", name))
            self.collections_list.addItem(item)
            if (not self.active_collection_is_shared) and name == self.active_collection:
                select_row = self.collections_list.count() - 1
        self.collections_list.setCurrentRow(select_row)
        self.collections_list.blockSignals(False)
        self.export_moodboard_btn.setVisible(self.active_collection is not None)

    def _on_category_row_changed(self, row: int) -> None:
        if row < 0:
            return
        self.active_collection = None
        self.active_collection_is_shared = False
        self.collections_list.blockSignals(True)
        self.collections_list.setCurrentRow(-1)
        self.collections_list.blockSignals(False)
        self.export_moodboard_btn.setVisible(False)
        self.settings["last_category"] = self._selected_category()
        self._save_user_settings()
        self._apply_filters()

    def _on_collection_row_changed(self, row: int) -> None:
        if row < 0:
            return
        item = self.collections_list.item(row)
        if item is None:
            return
        raw_val = item.data(ItemDataRole.UserRole)
        if isinstance(raw_val, (tuple, list)) and len(raw_val) >= 2:
            scope, col_name = str(raw_val[0]), str(raw_val[1])
            self.active_collection = col_name
            self.active_collection_is_shared = (scope == "shared")
        else:
            self.active_collection = str(raw_val) if raw_val else None
            self.active_collection_is_shared = False
        self.cat_list.blockSignals(True)
        self.cat_list.setCurrentRow(-1)
        self.cat_list.blockSignals(False)
        self.export_moodboard_btn.setVisible(self.active_collection is not None)
        self._apply_filters()

    def _create_new_collection(self, block_to_add: Optional[dict] = None) -> None:
        name, ok = QtWidgets.QInputDialog.getText(self, "New Project Collection", "Project / Collection name:")
        if not ok or not name.strip():
            return
        col_name = name.strip()
        created = self.collections_mgr.create_collection(col_name)
        added = False
        if isinstance(block_to_add, dict) and block_to_add.get("id"):
            added = self.collections_mgr.add_to_collection(col_name, block_to_add["id"])
        self._populate_collections()
        if created or added:
            self.status_lbl.setText(f"Collection '{col_name}' saved.")

    def _create_new_shared_collection(self, block_to_add: Optional[dict] = None) -> None:
        if not self.team_ctx.is_admin:
            return
        name, ok = QtWidgets.QInputDialog.getText(
            self,
            "New Shared Office Collection",
            "Shared Office Collection name (visible to all Team PCs):",
        )
        if not ok or not name.strip():
            return
        col_name = name.strip()
        created = self.collections_mgr.create_shared_collection(col_name)
        added = False
        if isinstance(block_to_add, dict) and block_to_add.get("id"):
            added = self.collections_mgr.add_to_shared_collection(col_name, block_to_add["id"])
        self._populate_collections()
        if created or added:
            self.status_lbl.setText(f"Shared Office Collection '{col_name}' saved.")

    def _show_collection_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self.collections_list.itemAt(pos)
        if item is None:
            return
        raw_val = item.data(ItemDataRole.UserRole)
        if isinstance(raw_val, (tuple, list)) and len(raw_val) >= 2:
            is_shared = str(raw_val[0]) == "shared"
            col_name = str(raw_val[1])
        else:
            is_shared = False
            col_name = str(raw_val or "")
        if not col_name:
            return
        menu = QtWidgets.QMenu(self)
        act_export = QActionCompat("Export Moodboard (PNG / PDF)...", self)
        act_export.triggered.connect(lambda: self._export_collection_moodboard(col_name, is_shared=is_shared))
        menu.addAction(act_export)

        if (not is_shared) or self.team_ctx.is_admin:
            label = f"Delete Shared Collection '{col_name}'" if is_shared else f"Delete Collection '{col_name}'"
            act_del = QActionCompat(label, self)
            act_del.triggered.connect(lambda: self._delete_collection(col_name, is_shared=is_shared))
            menu.addSeparator()
            menu.addAction(act_del)
        exec_menu(menu, self.collections_list.viewport().mapToGlobal(pos))

    def _delete_collection(self, col_name: str, is_shared: bool = False) -> None:
        if is_shared and not self.team_ctx.is_admin:
            return
        kind_lbl = "shared office collection" if is_shared else "project collection"
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Delete Collection",
            f"Delete {kind_lbl} '{col_name}'?\n(Blocks on disk will NOT be affected.)",
        )
        yes_btn = getattr(QtWidgets.QMessageBox, "Yes", None) or QtWidgets.QMessageBox.StandardButton.Yes
        if confirm != yes_btn:
            return
        if is_shared:
            self.collections_mgr.delete_shared_collection(col_name)
        else:
            self.collections_mgr.delete_collection(col_name)
        if self.active_collection == col_name and self.active_collection_is_shared == is_shared:
            self.active_collection = None
            self.active_collection_is_shared = False
            self.cat_list.setCurrentRow(0)
        self._populate_collections()
        self._apply_filters()

    def _export_active_moodboard(self) -> None:
        if self.active_collection:
            self._export_collection_moodboard(self.active_collection, is_shared=self.active_collection_is_shared)

    def _export_collection_moodboard(self, col_name: str, is_shared: Optional[bool] = None) -> None:
        shared_flag = self.active_collection_is_shared if is_shared is None else bool(is_shared)
        ids = set(self.collections_mgr.get_collection_ids_any(col_name, is_shared=shared_flag))
        col_blocks = [b for b in self.all_blocks if b.get("id") in ids]
        if not col_blocks:
            QtWidgets.QMessageBox.information(self, "Empty Collection", f"Collection '{col_name}' has no blocks to export.")
            return
        safe = re.sub(r"[^\w\-]+", "_", col_name).strip("_") or "Moodboard"
        default_file = str(self.get_library_root() / f"{safe}_Moodboard.png")
        chosen, selected_filter = QtWidgets.QFileDialog.getSaveFileName(
            self,
            f"Export Moodboard - {col_name}",
            default_file,
            "PNG Image (*.png);;PDF Document (*.pdf)",
        )
        if not chosen:
            return
        out_path = Path(chosen)
        if not out_path.suffix:
            out_path = out_path.with_suffix(".pdf" if "PDF" in selected_filter else ".png")
        try:
            export_moodboard(col_name, col_blocks, self.get_library_root(), out_path)
            self.status_lbl.setText(f"Exported moodboard: {out_path}")
            QtWidgets.QMessageBox.information(self, "Moodboard Exported", f"Saved successfully to:\n{out_path}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Failed", str(exc))

    def _toggle_favorite(self, blk: dict) -> None:
        bid = blk.get("id", "")
        if not bid:
            return
        added = self.collections_mgr.toggle_favorite(bid)
        self.model.notify_block_updated(bid)
        self._populate_categories()
        if self._selected_category() == "FAVORITES" and self.active_collection is None:
            self._apply_filters()
        else:
            self.grid_view.viewport().update()
        self.status_lbl.setText(
            f"{'Added to' if added else 'Removed from'} Favorites: {blk.get('name', '')}"
        )

    def _add_to_collection(self, blk: dict, col_name: str) -> None:
        bid = blk.get("id", "")
        if not bid:
            return
        self.collections_mgr.add_to_collection(col_name, bid)
        self._populate_collections()
        if self.active_collection == col_name and not self.active_collection_is_shared:
            self._apply_filters()
        self.status_lbl.setText(f"Added '{blk.get('name', '')}' to '{col_name}'.")

    def _remove_from_collection(self, blk: dict, col_name: str) -> None:
        bid = blk.get("id", "")
        if not bid:
            return
        self.collections_mgr.remove_from_collection(col_name, bid)
        self._populate_collections()
        if self.active_collection == col_name and not self.active_collection_is_shared:
            self._apply_filters()
        self.status_lbl.setText(f"Removed '{blk.get('name', '')}' from '{col_name}'.")

    def _add_to_shared_collection(self, blk: dict, col_name: str) -> None:
        if not self.team_ctx.is_admin:
            return
        bid = blk.get("id", "")
        if not bid:
            return
        self.collections_mgr.add_to_shared_collection(col_name, bid)
        self._populate_collections()
        if self.active_collection == col_name and self.active_collection_is_shared:
            self._apply_filters()
        self.status_lbl.setText(f"Added '{blk.get('name', '')}' to shared '{col_name}'.")

    def _remove_from_shared_collection(self, blk: dict, col_name: str) -> None:
        if not self.team_ctx.is_admin:
            return
        bid = blk.get("id", "")
        if not bid:
            return
        self.collections_mgr.remove_from_shared_collection(col_name, bid)
        self._populate_collections()
        if self.active_collection == col_name and self.active_collection_is_shared:
            self._apply_filters()
        self.status_lbl.setText(f"Removed '{blk.get('name', '')}' from shared '{col_name}'.")

    def _selected_category(self) -> str:
        item = self.cat_list.currentItem()
        if item is None:
            return "ALL"
        return item.data(ItemDataRole.UserRole) or "ALL"

    def _apply_filters(self) -> None:
        cat = self._selected_category()
        if self.browse_mode != "blocks":
            if cat == "__RECENT__":
                full_assets = [a for a in self.all_assets if a.get("asset_type") == self.browse_mode]
                ranked: List[Tuple[int, dict]] = []
                for item in full_assets:
                    r = self.collections_mgr.match_recent_rank(item)
                    if r is not None:
                        ranked.append((r, item))
                ranked.sort(key=lambda pair: pair[0])
                matched = [pair[1] for pair in ranked[:30]]
                self.filtered_blocks = matched
                self.model.set_items(matched)
                self.grid_view.setGridSize(QtCore.QSize(self.size_slider.value() + 18, self.size_slider.value() + 46))
                if not matched:
                    self.empty_grid_lbl.setText(
                        f"No recent {self.browse_mode.upper()} items yet.\n"
                        "Apply or drag-and-drop an item into 3ds Max to see your last 30 used items here."
                    )
                    self.empty_grid_lbl.setVisible(True)
                    self.status_lbl.setText(f"[{self.browse_mode.upper()}] Recent: No recently used items yet.")
                else:
                    self.empty_grid_lbl.setVisible(False)
                    self.status_lbl.setText(f"[{self.browse_mode.upper()}] Recent: Showing {len(matched)} most recently used item(s)")
                return

            self.empty_grid_lbl.setVisible(False)
            query_words = [w.strip().lower() for w in self.search_edit.text().split() if w.strip()]
            scoped = self._source_filtered_assets(self.browse_mode)
            matched = []
            for item in scoped:
                if cat != "ALL":
                    if self.browse_mode == "material":
                        if self._resolve_material_category(item) != cat:
                            continue
                    elif item.get("subcategory") != cat:
                        continue
                if self.browse_mode == "material" and self.selected_colors:
                    item_cols = set(self.color_palette_map.get(item.get("id", ""), ()))
                    if not (item_cols & self.selected_colors):
                        continue
                if query_words:
                    haystack = " ".join(
                        [
                            item.get("name", ""),
                            item.get("category", ""),
                            item.get("subcategory", ""),
                            " ".join(item.get("tags", [])),
                            item.get("caption", ""),
                        ]
                    ).lower()
                    if not all(w in haystack for w in query_words):
                        continue
                matched.append(item)

            sort_idx = self.sort_combo.currentIndex()
            if sort_idx == 1:
                matched.sort(key=lambda b: safe_float(b.get("file_size_mb"), 0.0) or 0.0, reverse=True)
            elif sort_idx == 2:
                matched.sort(key=lambda b: safe_float(b.get("file_size_mb"), 0.0) or 0.0)
            else:
                matched.sort(key=lambda b: b.get("name", "").lower())

            self.filtered_blocks = matched
            self.model.set_items(matched)
            self.grid_view.setGridSize(QtCore.QSize(self.size_slider.value() + 18, self.size_slider.value() + 46))
            self.status_lbl.setText(f"[{self.browse_mode.upper()}] Showing {len(matched)} of {len(scoped)} asset(s)")
            return

        if cat == "__RECENT__" and self.active_collection is None:
            ranked_blks: List[Tuple[int, dict]] = []
            for it in self._recent_pool_for_active_tab():
                r = self.collections_mgr.match_recent_rank(it)
                if r is not None:
                    ranked_blks.append((r, it))
            ranked_blks.sort(key=lambda pair: pair[0])
            matched = [pair[1] for pair in ranked_blks[:30]]
            self.filtered_blocks = matched
            self.model.set_items(matched)
            self.grid_view.setGridSize(QtCore.QSize(self.size_slider.value() + 18, self.size_slider.value() + 46))
            if not matched:
                self.empty_grid_lbl.setText(
                    "No recent blocks yet.\n"
                    "Merge or replace a block to see your last 30 used blocks here."
                )
                self.empty_grid_lbl.setVisible(True)
                self.status_lbl.setText("Recent: No recently used blocks yet.")
            else:
                self.empty_grid_lbl.setVisible(False)
                self.status_lbl.setText(f"[Recent] Showing {len(matched)} most recently used block(s)")
            return

        self.empty_grid_lbl.setVisible(False)

        ai_ranking_active = self.ai_active_mode in ("text", "image") and bool(self.ai_order)
        query_words = (
            []
            if ai_ranking_active or self.ai_search_btn.isChecked()
            else [w.strip().lower() for w in self.search_edit.text().split() if w.strip()]
        )
        scoped = self._source_filtered_blocks()
        col_ids = (
            set(
                self.collections_mgr.get_collection_ids_any(
                    self.active_collection, is_shared=self.active_collection_is_shared
                )
            )
            if self.active_collection
            else None
        )

        recent_ids = self.collections_mgr.get_recent()
        recent_rank = {rid: idx for idx, rid in enumerate(recent_ids)}
        matched: List[dict] = []
        for blk in scoped:
            if col_ids is not None:
                if blk.get("id") not in col_ids:
                    continue
            elif cat == "FAVORITES":
                if not self.collections_mgr.is_favorite(blk.get("id", "")):
                    continue
            elif cat == "__RECENT__":
                if blk.get("id", "") not in recent_rank:
                    continue
            elif cat != "ALL" and blk.get("category") != cat:
                continue
            if self.selected_colors:
                blk_cols = set(self.color_palette_map.get(blk.get("id", ""), ()))
                if not (blk_cols & self.selected_colors):
                    continue
            if ai_ranking_active:
                if blk.get("id") not in self.ai_order:
                    continue
            elif query_words:
                haystack = " ".join([blk.get("name", ""), " ".join(blk.get("tags", [])), blk.get("caption", "")]).lower()
                if not all(w in haystack for w in query_words):
                    continue
            matched.append(blk)

        if ai_ranking_active:
            matched.sort(key=lambda b: self.ai_order.get(b.get("id", ""), 999999))
        else:
            sort_idx = self.sort_combo.currentIndex()
            if sort_idx == 0:
                matched.sort(key=lambda b: b.get("name", "").lower())
            elif sort_idx == 1:
                matched.sort(key=lambda b: safe_float(b.get("file_size_mb"), 0.0) or 0.0, reverse=True)
            elif sort_idx == 2:
                matched.sort(key=lambda b: safe_float(b.get("file_size_mb"), 0.0) or 0.0)
            elif sort_idx == 3:
                matched.sort(key=lambda b: (b.get("category", ""), b.get("name", "").lower()))

        self.filtered_blocks = matched
        self.model.set_items(matched)
        self.grid_view.setGridSize(QtCore.QSize(self.size_slider.value() + 18, self.size_slider.value() + 46))
        if self.active_collection:
            tag = "TEAM: " if self.active_collection_is_shared else ""
            prefix = f"[{tag}{self.active_collection}] "
        else:
            prefix = ""
        self.status_lbl.setText(f"{prefix}Showing {len(matched)} of {len(scoped)} blocks")

    def _on_selection_changed(self, current: QtCore.QModelIndex, _previous: QtCore.QModelIndex) -> None:
        blk = self.model.block_at(current.row()) if current.isValid() else None
        self.current_block = blk
        self.current_preview_idx = 0
        self._refresh_inspector()

    def _step_preview(self, delta: int) -> None:
        if not self.current_block:
            return
        previews = self.current_block.get("preview_images") or []
        if not previews:
            return
        self.current_preview_idx = (self.current_preview_idx + delta) % len(previews)
        self._update_preview_pixmap()

    @staticmethod
    def _format_tag_pills_html(tags: Sequence[str]) -> str:
        if not tags:
            return f"<span style='color:{PALETTE['text_muted']};'>No tags</span>"
        pills = []
        for t in tags[:18]:
            esc = (
                str(t)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            pills.append(
                f"<span style='background-color:{PALETTE['mauve']}; color:{PALETTE['text_primary']};'>"
                f"&nbsp;{esc}&nbsp;</span>"
            )
        return " &nbsp;".join(pills)

    def _refresh_inspector(self) -> None:
        blk = self.current_block
        if blk is None:
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText("Select an item to preview")
            self.preview_counter_lbl.setText("0 / 0")
            self.prev_img_btn.setEnabled(False)
            self.next_img_btn.setEnabled(False)
            self.meta_name_lbl.setText("-")
            self.meta_metrics_lbl.setVisible(False)
            self.meta_metrics_lbl.setText("")
            self.meta_info_lbl.setText("")
            self.meta_tags_lbl.setText("")
            self.merge_btn.setEnabled(False)
            self.replace_btn.setEnabled(False)
            if hasattr(self, "mat_channels_lbl"):
                self.mat_channels_lbl.setText("")
            return

        self.merge_btn.setEnabled(True)
        self.replace_btn.setEnabled(False)
        self.meta_metrics_lbl.setVisible(False)
        self.meta_metrics_lbl.setText("")
        atype = blk.get("asset_type", "")
        is_cloud = (blk.get("source") == "cloud")
        sources_line = self._format_cloud_sources_line(blk) if is_cloud else ""
        if atype == "ies":
            self.merge_btn.setText("Download && Apply IES Light" if is_cloud else "Apply IES Light")
            self.meta_name_lbl.setText(blk.get("name", ""))
            src_line = f"Source: Cloud ({blk.get('channel_title', 'Telegram')})\n{sources_line}" if is_cloud else f"Folder: {blk.get('subcategory', 'General')}\n"
            file_line = f"Size: {blk.get('file_size_mb', 0)} MB" if is_cloud else f"File: {Path(blk.get('file_path', '')).name}  ({blk.get('file_size_mb', 0)} MB)"
            self.meta_info_lbl.setText(f"Asset Type: IES Photometric Profile\n{src_line}{file_line}")
            self.meta_tags_lbl.setText(self._format_tag_pills_html(blk.get("tags") or []))
            self._update_preview_pixmap()
            return

        if atype == "hdri":
            self.merge_btn.setText("Download && Apply HDRI" if is_cloud else "Apply HDRI to Scene")
            self.meta_name_lbl.setText(blk.get("name", ""))
            src_line = f"Source: Cloud ({blk.get('channel_title', 'Telegram')})\n{sources_line}" if is_cloud else f"Folder: {blk.get('subcategory', 'General')}\n"
            file_line = f"Size: {blk.get('file_size_mb', 0)} MB" if is_cloud else f"File: {Path(blk.get('file_path', '')).name}  ({blk.get('file_size_mb', 0)} MB)"
            self.meta_info_lbl.setText(f"Asset Type: 360° HDRI ({str(blk.get('subtype', 'hdr')).upper()})\n{src_line}{file_line}")
            self.meta_tags_lbl.setText(self._format_tag_pills_html(blk.get("tags") or []))
            self._update_preview_pixmap()
            return

        if atype == "material":
            subtype = blk.get("subtype", "pbr_folder")
            mat_cat = self._resolve_material_category(blk)
            self.merge_btn.setText("Download && Apply Material" if is_cloud else "Apply Material")
            self.meta_name_lbl.setText(blk.get("name", ""))
            if is_cloud:
                self.meta_info_lbl.setText(
                    f"Asset Type: Cloud Material Pack\n"
                    f"Category: {mat_cat}\n"
                    f"{sources_line}"
                    f"Source: Cloud ({blk.get('channel_title', 'Telegram')})  |  Size: {blk.get('file_size_mb', 0)} MB"
                )
                self.mat_channels_lbl.setText(f"Click Download && Apply Material to extract into 13_Materials/{mat_cat}.")
                self.mat_lib_widget.setVisible(False)
            else:
                type_lbl = "Material Library (.mat/.max)" if subtype == "mat_lib" else ("Substance (.sbsar)" if subtype == "sbsar" else "PBR Texture Folder")
                self.meta_info_lbl.setText(
                    f"Asset Type: {type_lbl}\n"
                    f"Category: {mat_cat}  |  Size: {blk.get('file_size_mb', 0)} MB"
                )
                if subtype == "pbr_folder":
                    chans = blk.get("channels") or {}
                    self.mat_channels_lbl.setText("Channels: " + (", ".join(sorted(chans.keys())) or "none"))
                    self.mat_lib_widget.setVisible(False)
                elif subtype == "sbsar":
                    self.mat_channels_lbl.setText(f"File: {Path(blk.get('file_path', '')).name}")
                    self.mat_lib_widget.setVisible(False)
                else:
                    self.mat_channels_lbl.setText(f"File: {Path(blk.get('file_path', '')).name}")
                    self.mat_lib_combo.clear()
                    self.mat_lib_combo.addItem("(Load All / Slate Editor)")
                    self.mat_lib_widget.setVisible(True)
            self.meta_tags_lbl.setText(self._format_tag_pills_html(blk.get("tags") or []))
            self._update_preview_pixmap()
            return

        self.merge_btn.setText("Download && Merge into Scene" if is_cloud else "Merge into Scene")
        self.replace_btn.setEnabled(True)
        self.replace_btn.setText("Download && Replace" if is_cloud else "Replace")
        self.meta_name_lbl.setText(blk.get("name", ""))
        metrics_txt = self._format_metrics_badge(blk)
        self.meta_metrics_lbl.setText(metrics_txt)
        self.meta_metrics_lbl.setVisible(bool(metrics_txt))
        src_line = f"Source: Cloud ({blk.get('channel_title', 'Telegram')})\n{sources_line}" if is_cloud else "Source: Local Library\n"
        self.meta_info_lbl.setText(
            f"{src_line}"
            f"Category: {blk.get('category', '')}\n"
            f"Type: {blk.get('entry_type', '')}   |   Size: {blk.get('file_size_mb', 0)} MB\n"
            f"Engine: {blk.get('render_engine', 'Unknown')}"
        )
        self.meta_tags_lbl.setText(self._format_tag_pills_html(blk.get("tags") or []))
        self._update_preview_pixmap()

    @staticmethod
    def _format_metrics_badge(blk: dict) -> str:
        parts: List[str] = []
        dims = blk.get("dimensions_cm")
        if isinstance(dims, dict) and any(int(dims.get(k, 0) or 0) > 0 for k in ("w", "d", "h")):
            parts.append(f"{int(dims.get('w', 0))} × {int(dims.get('d', 0))} × {int(dims.get('h', 0))} cm")
        polys = int(blk.get("poly_count") or 0)
        if polys > 0:
            if polys >= 1000000:
                p_str = f"{polys / 1000000.0:.2f}M polys"
            elif polys >= 1000:
                p_str = f"{polys / 1000.0:.1f}k polys"
            else:
                p_str = f"{polys} polys"
            parts.append(p_str)
        return "  •  ".join(parts)

    @staticmethod
    def _format_cloud_sources_line(blk: dict) -> str:
        alt = blk.get("alt_sources") or []
        if not alt:
            return ""
        channels = {str(blk.get("channel_id") or "")}
        channels.update(str(a.get("channel_id") or "") for a in alt if a.get("channel_id"))
        channels.discard("")
        n_ch = max(1, len(channels))
        if n_ch >= 2:
            return f"Sources: {n_ch} channels ({1 + len(alt)} mirrors)\n"
        return f"Sources: 1 channel ({1 + len(alt)} posts)\n"

    def _update_preview_pixmap(self) -> None:
        blk = self.current_block
        if not blk:
            return
        previews = blk.get("preview_images") or []
        total = len(previews)
        self.prev_img_btn.setEnabled(total > 1)
        self.next_img_btn.setEnabled(total > 1)
        if total == 0:
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText("No preview image")
            self.preview_counter_lbl.setText("0 / 0")
            return

        idx = max(0, min(self.current_preview_idx, total - 1))
        self.preview_counter_lbl.setText(f"{idx + 1} / {total}")
        img_abs = resolve_asset_preview_path(self.get_library_root(), previews[idx])
        if not img_abs.is_file():
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText("Preview image missing")
            return

        reader = QtGui.QImageReader(str(img_abs))
        reader.setAutoTransform(True)
        im = reader.read()
        if im.isNull():
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText("Cannot decode image")
            return
        pm = QtGui.QPixmap.fromImage(im).scaled(
            self.preview_label.size(), AspectRatioMode.KeepAspectRatio, TransformationMode.SmoothTransformation
        )
        self.preview_label.setText("")
        self.preview_label.setPixmap(pm)

    def _on_double_click(self, index: QtCore.QModelIndex) -> None:
        blk = self.model.block_at(index.row())
        if blk:
            self.current_block = blk
            self.apply_or_merge_current()

    def apply_or_merge_current(self) -> None:
        blk = self.current_block
        if not blk:
            return
        if blk.get("source") == "cloud":
            cid = blk.get("cloud_id") or blk.get("id")
            self._enqueue_tg_task("download-block", cid, merge_after=True)
            return
        atype = blk.get("asset_type", "")
        if not atype:
            self.merge_selected_block()
            return

        lib_root = self.get_library_root()
        try:
            self._refresh_renderer_badge()
            if atype == "ies":
                msg = apply_ies_in_max(blk, lib_root)
            elif atype == "hdri":
                msg = apply_hdri_in_max(
                    blk,
                    lib_root,
                    rotation_deg=self.hdri_rot_spin.value(),
                    multiplier=self.hdri_mult_spin.value(),
                )
            elif atype == "material":
                chosen_name = self.mat_lib_combo.currentText()
                if chosen_name.startswith("("):
                    chosen_name = ""
                msg = apply_material_in_max(
                    blk,
                    lib_root,
                    mat_name_in_lib=chosen_name or None,
                    extracted_cache_root=self.get_extracted_cache_root(),
                    custom_extractor=self.settings.get("extractor_path", ""),
                )
            else:
                self.merge_selected_block()
                return
            self._record_recent_usage(blk)
            self.status_lbl.setText(msg)
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            QtWidgets.QMessageBox.critical(self, "Apply Asset Failed", str(exc))
            self.status_lbl.setText(f"Apply error: {exc}")

    def _update_live_hdri_clicked(self) -> None:
        try:
            msg = update_active_hdri_params(self.hdri_rot_spin.value(), self.hdri_mult_spin.value())
            self.status_lbl.setText(msg)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "HDRI Update Failed", str(exc))

    def _inspect_mat_lib_clicked(self) -> None:
        blk = self.current_block
        if not blk or blk.get("subtype") != "mat_lib":
            return
        mat_path = self.get_library_root() / blk["file_path"]
        try:
            names = list_mat_library_names(mat_path)
            self.mat_lib_combo.clear()
            self.mat_lib_combo.addItem("(Load All / Slate Editor)")
            for n in names:
                self.mat_lib_combo.addItem(n)
            self.status_lbl.setText(f"Found {len(names)} material(s) in {mat_path.name}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Inspect .mat Failed", str(exc))

    def _build_collection_menu_actions(self, menu: QtWidgets.QMenu, blk: dict) -> None:
        bid = blk.get("id", "")
        is_fav = self.collections_mgr.is_favorite(bid)
        act_fav = QActionCompat("\u2605 Toggle Favorite" if not is_fav else "\u2606 Remove Favorite (Toggle Favorite)", self)
        act_fav.triggered.connect(lambda _chk=False, b=blk: self._toggle_favorite(b))
        menu.addAction(act_fav)

        add_col_menu = menu.addMenu("Add to Collection...")
        for cname in self.collections_mgr.list_collections():
            in_col = bid in self.collections_mgr.get_collection_ids(cname)
            label = f"\u2713 {cname}" if in_col else cname
            act_c = QActionCompat(label, add_col_menu)
            act_c.setEnabled(not in_col)
            act_c.triggered.connect(lambda _chk=False, c=cname, b=blk: self._add_to_collection(b, c))
            add_col_menu.addAction(act_c)
        if self.collections_mgr.list_collections():
            add_col_menu.addSeparator()
        act_new_col = QActionCompat("+ New Collection...", add_col_menu)
        act_new_col.triggered.connect(lambda _chk=False, b=blk: self._create_new_collection(b))
        add_col_menu.addAction(act_new_col)

        member_cols = self.collections_mgr.collections_containing(bid)
        if self.active_collection and (not self.active_collection_is_shared) and self.active_collection in member_cols:
            act_rem_col = QActionCompat(f"Remove from Collection '{self.active_collection}'", self)
            act_rem_col.triggered.connect(lambda _chk=False, c=self.active_collection, b=blk: self._remove_from_collection(b, c))
            menu.addAction(act_rem_col)
        elif member_cols:
            rem_menu = menu.addMenu("Remove from Collection...")
            for cname in member_cols:
                act_rc = QActionCompat(cname, rem_menu)
                act_rc.triggered.connect(lambda _chk=False, c=cname, b=blk: self._remove_from_collection(b, c))
                rem_menu.addAction(act_rc)

        if self.team_ctx.is_admin:
            sh_menu = menu.addMenu("Add to Shared Office Collection...")
            for scname in self.collections_mgr.list_shared_collections():
                in_sc = bid in self.collections_mgr.get_shared_collection_ids(scname)
                label = f"\u2713 {scname}" if in_sc else scname
                act_sc = QActionCompat(label, sh_menu)
                act_sc.setEnabled(not in_sc)
                act_sc.triggered.connect(lambda _chk=False, c=scname, b=blk: self._add_to_shared_collection(b, c))
                sh_menu.addAction(act_sc)
            if self.collections_mgr.list_shared_collections():
                sh_menu.addSeparator()
            act_new_sc = QActionCompat("+ New Shared Office Collection...", sh_menu)
            act_new_sc.triggered.connect(lambda _chk=False, b=blk: self._create_new_shared_collection(b))
            sh_menu.addAction(act_new_sc)

            sh_members = self.collections_mgr.shared_collections_containing(bid)
            if self.active_collection and self.active_collection_is_shared and self.active_collection in sh_members:
                act_rem_sc = QActionCompat(f"Remove from Shared '{self.active_collection}'", self)
                act_rem_sc.triggered.connect(lambda _chk=False, c=self.active_collection, b=blk: self._remove_from_shared_collection(b, c))
                menu.addAction(act_rem_sc)
            elif sh_members:
                rem_sh_menu = menu.addMenu("Remove from Shared Collection...")
                for scname in sh_members:
                    act_rsc = QActionCompat(scname, rem_sh_menu)
                    act_rsc.triggered.connect(lambda _chk=False, c=scname, b=blk: self._remove_from_shared_collection(b, c))
                    rem_sh_menu.addAction(act_rsc)

    def _show_context_menu(self, pos: QtCore.QPoint) -> None:
        idx = self.grid_view.indexAt(pos)
        if not idx.isValid():
            return
        blk = self.model.block_at(idx.row())
        if not blk:
            return
        self.current_block = blk

        menu = QtWidgets.QMenu(self)
        is_ro = self.team_ctx.is_read_only
        if blk.get("source") == "cloud":
            cid = blk.get("cloud_id") or blk.get("id")
            atype = blk.get("asset_type") or ""
            is_asset = bool(atype)
            act_dl_merge = QActionCompat(
                "Download && Apply to Scene" if is_asset else "Download && Merge into Scene",
                self,
            )
            act_dl_local = QActionCompat("Download to Local Library (Background)", self)

            act_dl_merge.triggered.connect(lambda _chk=False, c=cid: self._enqueue_tg_task("download-block", c, merge_after=True))
            act_dl_local.triggered.connect(lambda _chk=False, c=cid: self._enqueue_tg_task("download-block", c, merge_after=False))

            menu.addAction(act_dl_merge)
            if not is_asset:
                act_dl_replace = QActionCompat("Download && Replace Selected in Scene", self)
                act_dl_replace.triggered.connect(lambda _chk=False, c=cid: self._enqueue_tg_task("download-block", c, replace_after=True))
                menu.addAction(act_dl_replace)
            if not is_ro:
                menu.addAction(act_dl_local)
            if not is_asset:
                menu.addSeparator()
                self._build_collection_menu_actions(menu, blk)
                if not is_ro:
                    move_cloud_menu = menu.addMenu("Move to Category...")
                    cur_cat = blk.get("category", "")
                    for cat in MAIN_CATEGORIES:
                        act_cat = QActionCompat(cat, move_cloud_menu)
                        act_cat.setEnabled(cat != cur_cat)
                        act_cat.triggered.connect(lambda _chk=False, c=cat, b=blk: self._move_cloud_item_category(b, c))
                        move_cloud_menu.addAction(act_cat)
            elif atype == "material" and not is_ro:
                menu.addSeparator()
                move_cloud_menu = menu.addMenu("Move to Category...")
                cur_cat = self._resolve_material_category(blk)
                for mcat in MATERIAL_CATEGORIES:
                    act_cat = QActionCompat(mcat, move_cloud_menu)
                    act_cat.setEnabled(mcat != cur_cat)
                    act_cat.triggered.connect(lambda _chk=False, c=mcat, b=blk: self._move_cloud_item_category(b, c))
                    move_cloud_menu.addAction(act_cat)
            if not is_ro:
                act_hide_cloud = QActionCompat("Hide from Cloud View", self)
                act_hide_cloud.triggered.connect(lambda _chk=False, b=blk: self._hide_cloud_block(b))
                menu.addSeparator()
                menu.addAction(act_hide_cloud)
            exec_menu(menu, self.grid_view.viewport().mapToGlobal(pos))
            return

        if blk.get("asset_type"):
            act_apply = QActionCompat("Apply to Scene", self)
            act_open_asset = QActionCompat("Open in Explorer", self)
            act_apply.triggered.connect(self.apply_or_merge_current)
            act_open_asset.triggered.connect(lambda _chk=False, a=blk: self._open_asset_in_explorer(a))
            menu.addAction(act_apply)
            menu.addAction(act_open_asset)
            if blk.get("asset_type") == "material" and not is_ro:
                menu.addSeparator()
                move_mat_menu = menu.addMenu("Move to Category...")
                cur_cat = self._resolve_material_category(blk)
                for mcat in MATERIAL_CATEGORIES:
                    act_cat = QActionCompat(mcat, move_mat_menu)
                    act_cat.setEnabled(mcat != cur_cat)
                    act_cat.triggered.connect(lambda _chk=False, c=mcat, a=blk: self._move_material_to_category(a, c))
                    move_mat_menu.addAction(act_cat)
            exec_menu(menu, self.grid_view.viewport().mapToGlobal(pos))
            return

        act_merge = QActionCompat("Merge into Scene", self)
        act_replace = QActionCompat("Replace Selected in Scene", self)
        act_open = QActionCompat("Open in Explorer", self)

        act_merge.triggered.connect(self.merge_selected_block)
        act_replace.triggered.connect(lambda _chk=False: self.replace_selected_block())
        act_open.triggered.connect(lambda: self._open_in_explorer(blk))

        menu.clear()
        menu.addAction(act_merge)
        menu.addAction(act_replace)
        menu.addAction(act_open)
        menu.addSeparator()
        self._build_collection_menu_actions(menu, blk)

        if not is_ro:
            act_next_prev = QActionCompat("Set Next Image as Main Preview", self)
            act_next_prev.setEnabled(len(blk.get("preview_images") or []) > 1)
            act_tags = QActionCompat("Edit Tags", self)
            move_menu = menu.addMenu("Move to Category...")
            cur_cat = blk.get("category", "")
            for cat in MAIN_CATEGORIES:
                act_cat = QActionCompat(cat, move_menu)
                act_cat.setEnabled(cat != cur_cat)
                act_cat.triggered.connect(lambda _chk=False, c=cat, b=blk: self._move_block_to_category(b, c))
                move_menu.addAction(act_cat)
            act_remove = QActionCompat("Remove Block (Move to Trash Folder)", self)
            act_next_prev.triggered.connect(lambda: self._set_next_main_preview(blk))
            act_tags.triggered.connect(lambda: self._edit_block_tags(blk))
            act_remove.triggered.connect(lambda: self._remove_block_to_trash(blk))

            menu.addSeparator()
            menu.addMenu(move_menu)
            menu.addAction(act_next_prev)
            menu.addAction(act_tags)
            menu.addSeparator()
            menu.addAction(act_remove)
        exec_menu(menu, self.grid_view.viewport().mapToGlobal(pos))

    def _save_assets_index_to_disk(self) -> None:
        """Persist local assets from self.all_assets into assets_index.json atomically."""
        from datetime import datetime, timezone

        local_assets = [
            {k: v for k, v in a.items() if k != "source"}
            for a in self.all_assets
            if a.get("source", "local") != "cloud"
        ]
        payload = {
            "version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "assets": local_assets,
        }
        ASSETS_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = ASSETS_INDEX_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, ASSETS_INDEX_PATH)

    def _move_cloud_item_category(self, blk: dict, target_cat: str) -> None:
        """Update category of a cloud block or cloud material in telegram_cloud_index.json."""
        blk = self._find_canonical_block(blk)
        cid = blk.get("cloud_id") or blk.get("id")
        if not cid:
            return
        if TG_CLOUD_INDEX_PATH.is_file():
            try:
                cdata = json.loads(TG_CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
                for cb in cdata.get("blocks", []):
                    if cb.get("cloud_id") == cid:
                        cb["category"] = target_cat
                        if blk.get("asset_type") == "material":
                            cb["subcategory"] = target_cat
                        break
                tmp = TG_CLOUD_INDEX_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(cdata, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, TG_CLOUD_INDEX_PATH)
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, "Save Error", f"Could not update telegram_cloud_index.json:\n{exc}")
                return
        blk["category"] = target_cat
        if blk.get("asset_type") == "material":
            blk["subcategory"] = target_cat
        self._populate_categories()
        self._apply_filters()
        self._refresh_inspector()
        self.status_lbl.setText(f"Updated cloud item '{blk.get('name', '')}' category to {target_cat}.")

    def _move_material_to_category(self, asset: dict, target_cat: str) -> None:
        """Safely move a local material (PBR folder, .max/.mat/.sbsar pack) into 13_Materials/<target_cat>."""
        asset = self._find_canonical_block(asset)
        if self._resolve_material_category(asset) == target_cat:
            return

        root = self.get_library_root()
        mat_root = root / "13_Materials"
        dest_dir = mat_root / target_cat
        dest_dir.mkdir(parents=True, exist_ok=True)
        used_names = {p.name.lower() for p in dest_dir.iterdir()}

        old_id = asset.get("id", "")
        old_folder_rel = asset.get("folder_path") or ""
        old_file_rel = asset.get("file_path") or ""
        subtype = asset.get("subtype") or ""

        try:
            src_folder = (root / old_folder_rel) if old_folder_rel else None
            src_file = (root / old_file_rel) if old_file_rel else None
            is_cat_container = (
                src_folder is None
                or src_folder == mat_root
                or (src_folder.parent == mat_root and src_folder.name in MATERIAL_CATEGORIES)
            )
            shared_folder = False
            if not is_cat_container:
                shared_folder = sum(
                    1
                    for a in self.all_assets
                    if a.get("source", "local") != "cloud"
                    and a.get("asset_type") == "material"
                    and a.get("folder_path") == old_folder_rel
                ) > 1

            if subtype == "pbr_folder" or (not is_cat_container and not shared_folder and src_folder and src_folder.is_dir()):
                if not src_folder or not src_folder.is_dir():
                    raise FileNotFoundError(f"Material folder not found: {src_folder}")
                orig_name = src_folder.name
                dup_i = 0
                while True:
                    cand_name = orig_name if dup_i == 0 else f"{orig_name}_dup{dup_i}"
                    if cand_name.lower() not in used_names:
                        break
                    dup_i += 1
                dst_folder = dest_dir / cand_name
                shutil.move(str(src_folder), str(dst_folder))
                new_folder_rel = str(dst_folder.relative_to(root)).replace("\\", "/")
                old_pref = f"{old_folder_rel.rstrip('/')}/"
                new_pref = f"{new_folder_rel}/"

                if old_file_rel == old_folder_rel:
                    new_file_rel = new_folder_rel
                elif old_file_rel.startswith(old_pref):
                    new_file_rel = new_pref + old_file_rel[len(old_pref):]
                else:
                    new_file_rel = str((dst_folder / src_file.name).relative_to(root)).replace("\\", "/") if src_file else new_folder_rel

                if isinstance(asset.get("channels"), dict):
                    asset["channels"] = {
                        ck: (new_pref + cv[len(old_pref):] if isinstance(cv, str) and cv.startswith(old_pref) else cv)
                        for ck, cv in asset["channels"].items()
                    }
                asset["preview_images"] = [
                    (new_pref + p[len(old_pref):]) if isinstance(p, str) and p.startswith(old_pref) else p
                    for p in (asset.get("preview_images") or [])
                ]
                asset["name"] = cand_name
                asset["folder_path"] = new_folder_rel
                asset["file_path"] = new_file_rel
            else:
                if not src_file or not src_file.is_file():
                    raise FileNotFoundError(f"Material file not found: {src_file}")
                base_stem = src_file.stem
                preview_pairs = []
                for prel in asset.get("preview_images") or []:
                    pabs = root / prel
                    if not pabs.is_file():
                        continue
                    suf = match_preview_suffix(pabs.stem, base_stem)
                    if suf is None:
                        suf = "" if not preview_pairs else f"_{len(preview_pairs)}"
                    preview_pairs.append((pabs, suf))

                dup_i = 0
                while True:
                    cand_stem = base_stem if dup_i == 0 else f"{base_stem}_dup{dup_i}"
                    cand_moves = [(src_file, dest_dir / f"{cand_stem}{src_file.suffix}", "main")]
                    proposed_l = [f"{cand_stem}{src_file.suffix}".lower()]
                    for img_p, img_suf in preview_pairs:
                        new_im = f"{cand_stem}{img_suf}{img_p.suffix}"
                        cand_moves.append((img_p, dest_dir / new_im, "img"))
                        proposed_l.append(new_im.lower())
                    if len(proposed_l) == len(set(proposed_l)) and not any(n in used_names for n in proposed_l):
                        break
                    dup_i += 1

                new_file_rel = ""
                new_previews_rel = []
                for sf, df, kind in cand_moves:
                    shutil.move(str(sf), str(df))
                    rel_d = str(df.relative_to(root)).replace("\\", "/")
                    if kind == "main":
                        new_file_rel = rel_d
                    else:
                        new_previews_rel.append(rel_d)
                asset["name"] = cand_stem
                asset["file_path"] = new_file_rel
                asset["folder_path"] = str(dest_dir.relative_to(root)).replace("\\", "/")
                asset["preview_images"] = new_previews_rel

            asset["category"] = target_cat
            asset["subcategory"] = target_cat
            new_rel_for_id = asset.get("folder_path") if subtype == "pbr_folder" else asset.get("file_path", "")
            if new_rel_for_id:
                asset["id"] = make_asset_id("material", new_rel_for_id)
            if old_id:
                self.thumb_cache.invalidate_block(old_id)
            self._save_assets_index_to_disk()
            self._populate_categories()
            self._apply_filters()
            self._refresh_inspector()
            self.status_lbl.setText(f"Moved material '{asset.get('name', '')}' to {target_cat}.")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Move Failed", f"Could not move material:\n{exc}")

    def _find_canonical_block(self, blk: dict) -> dict:
        bid = blk.get("id")
        for b in self.all_blocks:
            if b.get("id") == bid:
                return b
        for a in self.all_assets:
            if a.get("id") == bid:
                return a
        return blk

    def _move_block_to_category(self, blk: dict, target_cat: str) -> None:
        """Atomically move an archive (+ all paired previews) or max_folder to target_cat without overwrites."""
        blk = self._find_canonical_block(blk)
        if blk.get("category") == target_cat:
            return

        root = self.get_library_root()
        dest_dir = root / target_cat
        dest_dir.mkdir(parents=True, exist_ok=True)
        used_names = {p.name.lower() for p in dest_dir.iterdir()}

        try:
            if blk.get("entry_type") == "max_folder":
                old_rel = blk.get("folder_path") or ""
                src_dir = root / old_rel
                if not src_dir.is_dir():
                    raise FileNotFoundError(f"Folder not found: {src_dir}")

                orig_name = src_dir.name
                dup_i = 0
                while True:
                    cand_name = orig_name if dup_i == 0 else f"{orig_name}_dup{dup_i}"
                    if cand_name.lower() not in used_names:
                        break
                    dup_i += 1

                dst_dir = dest_dir / cand_name
                shutil.move(str(src_dir), str(dst_dir))
                new_folder_rel = str(dst_dir.relative_to(root)).replace("\\", "/")
                old_pref = f"{old_rel}/"
                new_pref = f"{new_folder_rel}/"

                blk["name"] = cand_name
                blk["category"] = target_cat
                blk["folder_path"] = new_folder_rel
                if isinstance(blk.get("archive_path"), str) and blk["archive_path"].startswith(old_pref):
                    blk["archive_path"] = new_pref + blk["archive_path"][len(old_pref):]
                blk["preview_images"] = [
                    (new_pref + p[len(old_pref):]) if p.startswith(old_pref) else p
                    for p in (blk.get("preview_images") or [])
                ]
            else:
                arc_src = root / (blk.get("archive_path") or "")
                if not arc_src.is_file():
                    raise FileNotFoundError(f"Archive not found: {arc_src}")

                parsed_primary = split_archive_filename(arc_src.name)
                if parsed_primary is None:
                    base_stem = arc_src.stem
                    arch_parts = [arc_src]
                else:
                    base_stem = parsed_primary[0]
                    arch_parts = [arc_src]
                    m_part = re.match(r"^(.+?)\.part\d+\.rar$", arc_src.name, re.IGNORECASE)
                    if m_part:
                        for sib in sorted(arc_src.parent.iterdir()):
                            if sib.is_file() and sib != arc_src and sib.name.lower().startswith(base_stem.lower() + ".part") and sib.suffix.lower() == ".rar":
                                arch_parts.append(sib)

                # Collect paired preview images and preserve their suffixes relative to base_stem
                preview_pairs = []
                for prel in blk.get("preview_images") or []:
                    pabs = root / prel
                    if not pabs.is_file():
                        continue
                    suf = match_preview_suffix(pabs.stem, base_stem)
                    if suf is None:
                        suf = "" if not preview_pairs else f"_{len(preview_pairs)}"
                    preview_pairs.append((pabs, suf))

                dup_i = 0
                while True:
                    cand_stem = base_stem if dup_i == 0 else f"{base_stem}_dup{dup_i}"
                    cand_moves = []
                    proposed_l = []
                    for part_p in arch_parts:
                        p_info = split_archive_filename(part_p.name)
                        part_suf = p_info[1] if p_info else part_p.suffix
                        new_fn = f"{cand_stem}{part_suf}"
                        cand_moves.append((part_p, dest_dir / new_fn, "arch"))
                        proposed_l.append(new_fn.lower())
                    for img_p, img_suf in preview_pairs:
                        new_im = f"{cand_stem}{img_suf}{img_p.suffix}"
                        cand_moves.append((img_p, dest_dir / new_im, "img"))
                        proposed_l.append(new_im.lower())
                    if len(proposed_l) == len(set(proposed_l)) and not any(n in used_names for n in proposed_l):
                        break
                    dup_i += 1

                new_primary_rel = ""
                new_previews_rel = []
                for src_f, dst_f, kind in cand_moves:
                    shutil.move(str(src_f), str(dst_f))
                    rel_d = str(dst_f.relative_to(root)).replace("\\", "/")
                    if kind == "arch" and not new_primary_rel:
                        new_primary_rel = rel_d
                    elif kind == "img":
                        new_previews_rel.append(rel_d)

                blk["name"] = cand_stem
                blk["category"] = target_cat
                blk["archive_path"] = new_primary_rel
                blk["preview_images"] = new_previews_rel

            self._save_index_to_disk()
            self._populate_categories()
            self._apply_filters()
            self._refresh_inspector()
            self.status_lbl.setText(f"Moved '{blk.get('name', '')}' to {target_cat}.")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Move Failed", f"Could not move block:\n{exc}")

    def _hide_cloud_block(self, blk: dict) -> None:
        """Persist hidden=True in telegram_cloud_index.json and hide from UI."""
        cid = blk.get("cloud_id") or blk.get("id")
        if TG_CLOUD_INDEX_PATH.is_file():
            try:
                cdata = json.loads(TG_CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
                for cb in cdata.get("blocks", []):
                    if cb.get("cloud_id") == cid:
                        cb["hidden"] = True
                        break
                TG_CLOUD_INDEX_PATH.write_text(json.dumps(cdata, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, "Save Error", f"Could not update telegram_cloud_index.json:\n{exc}")
                return
        self.all_blocks = [b for b in self.all_blocks if b.get("id") != cid]
        self.all_assets = [a for a in self.all_assets if a.get("id") != cid]
        if self.current_block and self.current_block.get("id") == cid:
            self.current_block = None
        self._populate_categories()
        self._apply_filters()
        self._refresh_inspector()
        self.status_lbl.setText(f"Hidden cloud block '{blk.get('name', '')}'.")

    def _save_index_to_disk(self) -> None:
        """Persist local blocks from self.all_blocks to library_index.json safely."""
        index_path = self.get_library_root() / "library_index.json"
        data = {}
        if index_path.is_file():
            with index_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        local_only = []
        for b in self.all_blocks:
            if b.get("source") == "cloud":
                continue
            clean_b = {k: v for k, v in b.items() if k != "source"}
            local_only.append(clean_b)
        data["blocks"] = local_only
        data["total_blocks"] = len(local_only)
        with index_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _set_next_main_preview(self, blk: dict) -> None:
        blk = self._find_canonical_block(blk)
        previews = list(blk.get("preview_images") or [])
        if len(previews) < 2:
            return
        rotated = previews[1:] + previews[:1]
        blk["preview_images"] = rotated
        self.thumb_cache.invalidate_block(blk["id"])
        try:
            self._save_index_to_disk()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Save Error", f"Could not update library_index.json:\n{exc}")
            return
        self.current_preview_idx = 0
        self.model.notify_block_updated(blk["id"])
        self._refresh_inspector()
        self.status_lbl.setText(f"Updated main preview for '{blk.get('name', '')}'.")

    def _remove_block_to_trash(self, blk: dict) -> None:
        name = blk.get("name", "")
        reply = QtWidgets.QMessageBox.question(
            self,
            "Remove Block",
            f"Move '{name}' to _97_No_Preview_To_Delete and remove it from the library index?",
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return
        self._move_local_block_to_trash_silent(blk)

    def _move_local_block_to_trash_silent(self, blk: dict) -> None:
        name = blk.get("name", "")
        root = self.get_library_root()
        trash_sub = root / "_97_No_Preview_To_Delete" / blk.get("category", "uncategorized")
        trash_sub.mkdir(parents=True, exist_ok=True)
        used = {p.name.lower() for p in trash_sub.iterdir()}

        targets: List[Path] = []
        if blk.get("entry_type") == "max_folder":
            fp = root / (blk.get("folder_path") or "")
            if fp.exists():
                targets.append(fp)
        else:
            arc = root / (blk.get("archive_path") or "")
            if arc.is_file():
                targets.append(arc)
                m = re.match(r"^(.+?)\.part\d+\.rar$", arc.name, re.IGNORECASE)
                if m:
                    base = m.group(1)
                    for sib in arc.parent.iterdir():
                        if sib.is_file() and sib != arc and sib.name.lower().startswith(base.lower() + ".part") and sib.suffix.lower() == ".rar":
                            targets.append(sib)
            for prel in blk.get("preview_images") or []:
                pabs = root / prel
                if pabs.is_file() and pabs not in targets:
                    targets.append(pabs)

        try:
            for src in targets:
                if not src.exists():
                    continue
                cand = src.name
                if cand.lower() in used:
                    stem, suf = (src.name, "") if src.is_dir() else (src.stem, src.suffix)
                    d_i = 1
                    while f"{stem}_dup{d_i}{suf}".lower() in used:
                        d_i += 1
                    cand = f"{stem}_dup{d_i}{suf}"
                used.add(cand.lower())
                shutil.move(str(src), str(trash_sub / cand))

            self.thumb_cache.invalidate_block(blk["id"])
            self.all_blocks = [b for b in self.all_blocks if b.get("id") != blk.get("id")]
            self._save_index_to_disk()
            if self.current_block and self.current_block.get("id") == blk.get("id"):
                self.current_block = None
            self._populate_categories()
            self._apply_filters()
            self._refresh_inspector()
            self.status_lbl.setText(f"Moved '{name}' to _97_No_Preview_To_Delete and updated index.")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Remove Failed", f"Failed to move block:\n{exc}")

    def _open_asset_in_explorer(self, asset: dict) -> None:
        target = self.get_library_root() / asset.get("file_path", "")
        if target.exists():
            subprocess.Popen(["explorer", "/select,", str(target)])
        else:
            folder = self.get_library_root() / asset.get("folder_path", "")
            if folder.is_dir():
                subprocess.Popen(["explorer", str(folder)])

    def _open_in_explorer(self, blk: dict) -> None:
        root = self.get_library_root()
        rel = blk.get("folder_path") if blk.get("entry_type") == "max_folder" else blk.get("archive_path")
        target = (root / rel) if rel else root
        if target.exists():
            subprocess.Popen(["explorer", "/select,", str(target)])
        elif target.parent.is_dir():
            subprocess.Popen(["explorer", str(target.parent)])

    def _edit_block_tags(self, blk: dict) -> None:
        blk = self._find_canonical_block(blk)
        dlg = EditTagsDialog(blk, self)
        if exec_dialog(dlg) != QtWidgets.QDialog.Accepted:
            return
        new_tags = dlg.get_tags()
        blk["tags"] = new_tags

        try:
            self._save_index_to_disk()
            self.status_lbl.setText(f"Updated tags for '{blk.get('name', '')}'.")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Save Error", f"Could not update library_index.json:\n{exc}")
        self._refresh_inspector()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(
            self.settings,
            self.thumb_cache,
            team_ctx=self.team_ctx,
            on_rebuild_ai=self.start_ai_index_build,
            on_index_repaired=self.reload_index,
            parent=self,
        )
        if exec_dialog(dlg) == QtWidgets.QDialog.Accepted:
            old_root = self.settings.get("library_root")
            self.settings = dlg.settings
            self._save_user_settings()
            need_reload = (old_root != self.settings.get("library_root"))
            if dlg.team_config_changed:
                self.team_ctx = resolve_team_context(PLUGIN_DIR, force_read_only=self._force_read_only)
                self.collections_mgr.can_edit_shared = self.team_ctx.is_admin
                self._apply_team_mode_ui()
                need_reload = True
            if need_reload:
                self.reload_index()
            self.grid_view.viewport().update()

    def _persist_block_metrics(
        self,
        blk: dict,
        dimensions_cm: Optional[dict],
        poly_count: int,
    ) -> None:
        """Save real dimensions_cm and poly_count into library_index.json and linked cloud index."""
        canon = self._find_canonical_block(blk)
        changed = False
        if isinstance(dimensions_cm, dict) and any(int(dimensions_cm.get(k, 0) or 0) > 0 for k in ("w", "d", "h")):
            if canon.get("dimensions_cm") != dimensions_cm:
                canon["dimensions_cm"] = dict(dimensions_cm)
                blk["dimensions_cm"] = dict(dimensions_cm)
                changed = True
        if int(poly_count or 0) > 0:
            if int(canon.get("poly_count") or 0) != int(poly_count):
                canon["poly_count"] = int(poly_count)
                blk["poly_count"] = int(poly_count)
                changed = True
        if not changed:
            return
        if self.team_ctx.is_read_only:
            self._refresh_inspector()
            return

        try:
            if canon.get("source", "local") != "cloud":
                self._save_index_to_disk()
        except Exception:
            pass

        bid = canon.get("id") or ""
        if bid and TG_CLOUD_INDEX_PATH.is_file():
            try:
                cdata = json.loads(TG_CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
                tg_changed = False
                for cb in cdata.get("blocks", []):
                    if cb.get("downloaded_local_id") == bid or cb.get("cloud_id") == bid:
                        if canon.get("dimensions_cm"):
                            cb["dimensions_cm"] = dict(canon["dimensions_cm"])
                        if canon.get("poly_count"):
                            cb["poly_count"] = int(canon["poly_count"])
                        tg_changed = True
                if tg_changed:
                    tmp = TG_CLOUD_INDEX_PATH.with_suffix(".tmp")
                    tmp.write_text(json.dumps(cdata, ensure_ascii=False, indent=2), encoding="utf-8")
                    os.replace(tmp, TG_CLOUD_INDEX_PATH)
            except Exception:
                pass
        self._refresh_inspector()

    def _pick_max_candidate_dialog(self, blk: dict, lib_root: Path, candidates: List[Path]) -> Optional[Path]:
        QtWidgets.QApplication.restoreOverrideCursor()
        asset_root_guess = (
            self.get_extracted_cache_root() / blk["id"]
            if blk.get("entry_type") == "archive"
            else lib_root / (blk.get("folder_path") or "")
        )
        picker = MaxFilePickerDialog(blk.get("name", ""), candidates, asset_root_guess, self)
        res = exec_dialog(picker)
        QtWidgets.QApplication.setOverrideCursor(CursorShape.WaitCursor)
        return picker.selected_path if res == QtWidgets.QDialog.Accepted else None

    def merge_selected_block(self) -> None:
        blk = self.current_block
        if not blk:
            return
        if blk.get("source") == "cloud":
            cid = blk.get("cloud_id") or blk.get("id")
            self._enqueue_tg_task("download-block", cid, merge_after=True)
            return

        lib_root = self.get_library_root()
        extracted_root = self.get_extracted_cache_root()
        proxy_cache_root = lib_root / "_proxy_cache"
        custom_ext = self.settings.get("extractor_path", "")
        b_cat = blk.get("category", "")

        QtWidgets.QApplication.setOverrideCursor(CursorShape.WaitCursor)
        self.status_lbl.setText(f"Preparing '{blk.get('name', '')}'...")
        QtWidgets.QApplication.processEvents()

        try:
            self._refresh_renderer_badge()
            active_renderer = detect_active_renderer()
            if self.chk_auto_proxy.isChecked():
                cached = find_cached_proxy(blk.get("id", ""), proxy_cache_root, active_renderer)
                if cached is not None:
                    proxy_file, mat_file, proxy_kind = cached
                    folder_rel = blk.get("folder_path") or ""
                    asset_dir = (lib_root / folder_rel) if folder_rel else (extracted_root / blk.get("id", ""))
                    result = merge_cached_proxy_in_max(
                        proxy_file=proxy_file,
                        mat_file=mat_file,
                        proxy_kind=proxy_kind,
                        block_name=blk.get("name", "Merged_Block"),
                        asset_root_dir=asset_dir if asset_dir.is_dir() else None,
                        auto_add_map_paths=self.chk_map_paths.isChecked(),
                        copy_textures_to_project=self.chk_copy_textures.isChecked(),
                        block_category=b_cat,
                        bottom_center_pivot=self.chk_bottom_pivot.isChecked(),
                        auto_assign_layer=self.chk_assign_layer.isChecked(),
                        smart_place_after_merge=self.chk_smart_place.isChecked(),
                    )
                    self._record_recent_usage(blk)
                    self.status_lbl.setText(
                        f"Loaded cached {proxy_kind.upper()} proxy '{proxy_file.name}' as '{result['grouped_name']}'"
                    )
                    return

            chosen_max, asset_root = resolve_block_max_candidates(
                block=blk,
                library_root=lib_root,
                extracted_cache_root=extracted_root,
                custom_extractor=custom_ext,
                choose_callback=lambda cands: self._pick_max_candidate_dialog(blk, lib_root, cands),
            )
            if chosen_max is None:
                self.status_lbl.setText("Merge cancelled.")
                return

            result = merge_into_3ds_max(
                max_file=chosen_max,
                block_name=blk.get("name", "Merged_Block"),
                asset_root_dir=asset_root,
                auto_group=self.chk_auto_group.isChecked(),
                auto_add_map_paths=self.chk_map_paths.isChecked(),
                copy_textures_to_project=self.chk_copy_textures.isChecked(),
                block_id=blk.get("id", ""),
                proxy_cache_root=proxy_cache_root,
                auto_convert_materials=self.chk_auto_convert.isChecked(),
                vantage_ready_check=self.chk_vantage_check.isChecked(),
                auto_proxy=self.chk_auto_proxy.isChecked(),
                proxy_face_threshold=self.spin_proxy_faces.value(),
                block_category=b_cat,
                clean_merged_block=self.chk_clean_block.isChecked(),
                bottom_center_pivot=self.chk_bottom_pivot.isChecked(),
                auto_assign_layer=self.chk_assign_layer.isChecked(),
                smart_place_after_merge=self.chk_smart_place.isChecked(),
                auto_check_unit_scale=self.chk_unit_scale.isChecked(),
            )
            self._persist_block_metrics(blk, result.get("dimensions_cm"), safe_int(result.get("poly_count"), 0))
            self._record_recent_usage(blk)

            msg = f"Merged '{blk.get('name', '')}' ({result['merged_count']} obj"
            if result.get("proxy_used"):
                msg += f", auto-proxy: {Path(result['proxy_used']).name}"
            elif result["grouped_name"]:
                msg += f", grouped as '{result['grouped_name']}'"
            if result.get("sanitized_removed"):
                msg += f", cleaned {result['sanitized_removed']} junk"
            if result.get("layer_name"):
                msg += f", layer {result['layer_name']}"
            if result["added_map_paths"]:
                msg += f", +{result['added_map_paths']} map path(s)"
            if result["copied_textures"]:
                msg += f", copied {result['copied_textures']} texture(s)"
            elif self.chk_copy_textures.isChecked() and not result["project_maps_dir"]:
                msg += " | Scene unsaved: skipped texture copy"
            if result.get("converted_msg"):
                msg += f" | {result['converted_msg']}"
            msg += ")"
            self.status_lbl.setText(msg)

            warnings = result.get("warnings") or []
            if warnings:
                QtWidgets.QApplication.restoreOverrideCursor()
                QtWidgets.QMessageBox.warning(self, "Chaos Vantage / Unit Check", "\n".join(warnings))
        except CorruptArchiveError as exc:
            traceback.print_exc(file=sys.stderr)
            QtWidgets.QApplication.restoreOverrideCursor()
            self._show_corrupt_archive_dialog(blk, exc)
            self.status_lbl.setText(f"Corrupt archive: {exc.archive_path.name}")
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            QtWidgets.QApplication.restoreOverrideCursor()
            QtWidgets.QMessageBox.critical(self, "Merge Failed", str(exc))
            self.status_lbl.setText(f"Merge error: {exc}")
        finally:
            while QtWidgets.QApplication.overrideCursor() is not None:
                QtWidgets.QApplication.restoreOverrideCursor()

    def replace_selected_block(self) -> None:
        blk = self.current_block
        if not blk or blk.get("asset_type"):
            return
        if blk.get("source") == "cloud":
            cid = blk.get("cloud_id") or blk.get("id")
            self._enqueue_tg_task("download-block", cid, replace_after=True)
            return

        lib_root = self.get_library_root()
        extracted_root = self.get_extracted_cache_root()
        proxy_cache_root = lib_root / "_proxy_cache"
        custom_ext = self.settings.get("extractor_path", "")
        b_cat = blk.get("category", "")

        QtWidgets.QApplication.setOverrideCursor(CursorShape.WaitCursor)
        self.status_lbl.setText(f"Replacing selection with '{blk.get('name', '')}'...")
        QtWidgets.QApplication.processEvents()

        try:
            self._refresh_renderer_badge()
            chosen_max, asset_root = resolve_block_max_candidates(
                block=blk,
                library_root=lib_root,
                extracted_cache_root=extracted_root,
                custom_extractor=custom_ext,
                choose_callback=lambda cands: self._pick_max_candidate_dialog(blk, lib_root, cands),
            )
            if chosen_max is None:
                self.status_lbl.setText("Replace cancelled.")
                return

            result = replace_selected_in_3ds_max(
                max_file=chosen_max,
                block_name=blk.get("name", "Merged_Block"),
                asset_root_dir=asset_root,
                block_category=b_cat,
                auto_group=self.chk_auto_group.isChecked(),
                auto_add_map_paths=self.chk_map_paths.isChecked(),
                copy_textures_to_project=self.chk_copy_textures.isChecked(),
                block_id=blk.get("id", ""),
                proxy_cache_root=proxy_cache_root,
                auto_convert_materials=self.chk_auto_convert.isChecked(),
                vantage_ready_check=self.chk_vantage_check.isChecked(),
                auto_proxy=self.chk_auto_proxy.isChecked(),
                proxy_face_threshold=self.spin_proxy_faces.value(),
                clean_merged_block=self.chk_clean_block.isChecked(),
                auto_assign_layer=self.chk_assign_layer.isChecked(),
                auto_check_unit_scale=self.chk_unit_scale.isChecked(),
            )
            self._persist_block_metrics(blk, result.get("dimensions_cm"), safe_int(result.get("poly_count"), 0))
            self._record_recent_usage(blk)
            n_rep = int(result.get("replaced_count") or 1)
            msg = f"Replaced {n_rep} target(s) with '{blk.get('name', '')}'"
            if result.get("layer_name"):
                msg += f" (layer {result['layer_name']})"
            if result.get("converted_msg"):
                msg += f" | {result['converted_msg']}"
            self.status_lbl.setText(msg)

            warnings = result.get("warnings") or []
            if warnings:
                QtWidgets.QApplication.restoreOverrideCursor()
                QtWidgets.QMessageBox.warning(self, "Chaos Vantage / Unit Check", "\n".join(warnings))
        except CorruptArchiveError as exc:
            traceback.print_exc(file=sys.stderr)
            QtWidgets.QApplication.restoreOverrideCursor()
            self._show_corrupt_archive_dialog(blk, exc)
            self.status_lbl.setText(f"Corrupt archive: {exc.archive_path.name}")
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            QtWidgets.QApplication.restoreOverrideCursor()
            QtWidgets.QMessageBox.warning(self, "Replace Selected", str(exc))
            self.status_lbl.setText(f"Replace error: {exc}")
        finally:
            while QtWidgets.QApplication.overrideCursor() is not None:
                QtWidgets.QApplication.restoreOverrideCursor()

    def _show_corrupt_archive_dialog(self, blk: dict, exc: CorruptArchiveError) -> None:
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle("Corrupt or Incomplete Archive")
        box.setText(
            f"The archive appears damaged or incomplete:\n{exc.archive_path.name}\n\n"
            "الملف معطوب أو التحميل غير مكتمل."
        )
        open_btn = box.addButton("Open Folder", QtWidgets.QMessageBox.ActionRole)
        cid = blk.get("cloud_id") or ""
        redl_btn = None
        if cid or blk.get("downloaded_local"):
            redl_btn = box.addButton("Re-download", QtWidgets.QMessageBox.ActionRole)
        box.addButton(QtWidgets.QMessageBox.Ok)
        box.exec_()
        clicked = box.clickedButton()
        if clicked == open_btn:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(exc.archive_path.parent)))
        elif redl_btn is not None and clicked == redl_btn:
            target_cid = cid or blk.get("id", "")
            if target_cid:
                self._enqueue_tg_task("download-block", target_cid, merge_after=True)


class LibraryBrowserDock(QtWidgets.QDockWidget):
    """Dockable Atrium container attached to 3ds Max Main Window."""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None, force_read_only: bool = False) -> None:
        super().__init__("Atrium", parent)
        self.setObjectName("BlockLibraryBrowserDock")
        self.setAllowedAreas(DockWidgetArea.AllDockWidgetAreas)
        self.browser = LibraryBrowserWidget(self, force_read_only=force_read_only)
        if self.browser.team_ctx.is_read_only:
            self.setWindowTitle("Atrium (Team Read-Only)")
        self.setWidget(self.browser)
        self.resize(1120, 720)


_DOCK_INSTANCE: Optional[LibraryBrowserDock] = None


def launch_in_max(force_read_only: bool = False) -> LibraryBrowserDock:
    """Launch or focus the dockable Atrium browser inside 3ds Max."""
    global _DOCK_INSTANCE
    import qtmax  # type: ignore

    main_win = qtmax.GetQMaxMainWindow()
    existing = main_win.findChild(QtWidgets.QDockWidget, "BlockLibraryBrowserDock")
    if existing is not None:
        existing.show()
        existing.raise_()
        existing.activateWindow()
        return existing  # type: ignore

    dock = LibraryBrowserDock(main_win, force_read_only=force_read_only)
    main_win.addDockWidget(DockWidgetArea.RightDockWidgetArea, dock)
    dock.setFloating(True)
    dock.show()
    dock.raise_()
    dock.activateWindow()
    _DOCK_INSTANCE = dock
    return dock


if __name__ == "__main__":
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    win = QtWidgets.QMainWindow()
    win.setWindowTitle("Atrium — Studio Asset Browser (Standalone Preview)")
    win.resize(1200, 760)
    win.setCentralWidget(LibraryBrowserWidget(win))
    win.show()
    sys.exit(app.exec() if hasattr(app, "exec") else app.exec_())
