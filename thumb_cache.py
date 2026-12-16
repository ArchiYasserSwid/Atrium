"""
thumb_cache.py
PySide6 / PySide2 compatibility layer + asynchronous 256x256 JPEG thumbnail cache.
Uses QtGui.QImage / QImageReader directly so zero third-party packages (e.g. Pillow)
are required inside 3ds Max's embedded Python.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional, Set

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    PYSIDE_VERSION = 6
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets  # type: ignore
    PYSIDE_VERSION = 2

# Unified Qt enum compatibility helpers (PySide6 uses scoped enums; PySide2 uses flat enums)
AlignmentFlag = getattr(QtCore.Qt, "AlignmentFlag", QtCore.Qt)
AspectRatioMode = getattr(QtCore.Qt, "AspectRatioMode", QtCore.Qt)
TransformationMode = getattr(QtCore.Qt, "TransformationMode", QtCore.Qt)
ItemDataRole = getattr(QtCore.Qt, "ItemDataRole", QtCore.Qt)
ItemFlag = getattr(QtCore.Qt, "ItemFlag", QtCore.Qt)
Orientation = getattr(QtCore.Qt, "Orientation", QtCore.Qt)
DockWidgetArea = getattr(QtCore.Qt, "DockWidgetArea", QtCore.Qt)
ContextMenuPolicy = getattr(QtCore.Qt, "ContextMenuPolicy", QtCore.Qt)
CursorShape = getattr(QtCore.Qt, "CursorShape", QtCore.Qt)
PenStyle = getattr(QtCore.Qt, "PenStyle", QtCore.Qt)
BrushStyle = getattr(QtCore.Qt, "BrushStyle", QtCore.Qt)
CheckState = getattr(QtCore.Qt, "CheckState", QtCore.Qt)

QActionCompat = getattr(QtGui, "QAction", None) or getattr(QtWidgets, "QAction")


def exec_dialog(dlg: QtWidgets.QDialog) -> int:
    if hasattr(dlg, "exec"):
        return dlg.exec()
    return dlg.exec_()


def exec_menu(menu: QtWidgets.QMenu, global_pos: QtCore.QPoint) -> Optional[object]:
    if hasattr(menu, "exec"):
        return menu.exec(global_pos)
    return menu.exec_(global_pos)


THUMB_SIZE = 256
THUMB_JPEG_QUALITY = 88


def build_thumbnail_file(src_image_path: str | Path, dst_cache_path: str | Path, size: int = THUMB_SIZE) -> bool:
    """
    Decode src_image_path with auto EXIF rotation and save a proportional <=256x256 JPEG
    to dst_cache_path. Safe to call from worker threads or headless scripts.
    """
    src = Path(src_image_path)
    dst = Path(dst_cache_path)
    if not src.is_file():
        return False

    try:
        reader = QtGui.QImageReader(str(src))
        reader.setAutoTransform(True)
        orig_size = reader.size()
        if orig_size.isValid() and (orig_size.width() > size or orig_size.height() > size):
            scaled_sz = orig_size.scaled(size, size, AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(scaled_sz)
        img = reader.read()
        if img.isNull():
            img = QtGui.QImage(str(src))
            if img.isNull():
                return False
            img = img.scaled(size, size, AspectRatioMode.KeepAspectRatio, TransformationMode.SmoothTransformation)
        elif img.width() > size or img.height() > size:
            img = img.scaled(size, size, AspectRatioMode.KeepAspectRatio, TransformationMode.SmoothTransformation)

        # Flatten alpha onto dark card background before JPEG save
        if img.hasAlphaChannel():
            flat = QtGui.QImage(img.size(), QtGui.QImage.Format_RGB32)
            flat.fill(QtGui.QColor(38, 40, 44))
            painter = QtGui.QPainter(flat)
            painter.drawImage(0, 0, img)
            painter.end()
            img = flat

        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.with_suffix(".tmp.jpg")
        ok = img.save(str(tmp_dst), "JPEG", THUMB_JPEG_QUALITY)
        if ok and tmp_dst.exists():
            os.replace(str(tmp_dst), str(dst))
            return True
        if tmp_dst.exists():
            tmp_dst.unlink()
        return False
    except Exception:
        return False


class _ThumbSignals(QtCore.QObject):
    thumb_ready = QtCore.Signal(str, str)
    thumb_failed = QtCore.Signal(str)


class _ThumbWorker(QtCore.QRunnable):
    def __init__(self, block_id: str, src_path: Path, cache_path: Path, signals: _ThumbSignals) -> None:
        super().__init__()
        self.block_id = block_id
        self.src_path = src_path
        self.cache_path = cache_path
        self.signals = signals

    def run(self) -> None:
        if self.cache_path.is_file():
            self.signals.thumb_ready.emit(self.block_id, str(self.cache_path))
            return
        if build_thumbnail_file(self.src_path, self.cache_path, THUMB_SIZE):
            self.signals.thumb_ready.emit(self.block_id, str(self.cache_path))
        else:
            self.signals.thumb_failed.emit(self.block_id)


class ThumbnailCache(QtCore.QObject):
    """Non-blocking disk + memory thumbnail manager."""

    thumbnail_loaded = QtCore.Signal(str)

    def __init__(self, cache_dir: Path, parent: Optional[QtCore.QObject] = None) -> None:
        super().__init__(parent)
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self._mem_cache: Dict[str, QtGui.QPixmap] = {}
        self._pending: Set[str] = set()
        self._failed: Set[str] = set()

        self._signals = _ThumbSignals()
        self._signals.thumb_ready.connect(self._on_worker_ready)
        self._signals.thumb_failed.connect(self._on_worker_failed)

        self._pool = QtCore.QThreadPool(self)
        self._pool.setMaxThreadCount(min(4, max(2, os.cpu_count() or 2)))

    def cache_file_for(self, block_id: str) -> Path:
        return self.cache_dir / f"{block_id}.jpg"

    def get_pixmap(self, block_id: str, src_preview_path: Optional[Path]) -> Optional[QtGui.QPixmap]:
        """Return cached QPixmap immediately if ready, or queue background generation."""
        if block_id in self._mem_cache:
            return self._mem_cache[block_id]
        if block_id in self._failed:
            return None

        cache_file = self.cache_file_for(block_id)
        if cache_file.is_file():
            pm = QtGui.QPixmap(str(cache_file))
            if not pm.isNull():
                self._mem_cache[block_id] = pm
                return pm

        if src_preview_path is None or not src_preview_path.is_file():
            self._failed.add(block_id)
            return None

        if block_id not in self._pending:
            self._pending.add(block_id)
            worker = _ThumbWorker(block_id, src_preview_path, cache_file, self._signals)
            self._pool.start(worker)

        return None

    @QtCore.Slot(str, str)
    def _on_worker_ready(self, block_id: str, cache_path: str) -> None:
        self._pending.discard(block_id)
        pm = QtGui.QPixmap(cache_path)
        if not pm.isNull():
            self._mem_cache[block_id] = pm
            self.thumbnail_loaded.emit(block_id)
        else:
            self._failed.add(block_id)

    @QtCore.Slot(str)
    def _on_worker_failed(self, block_id: str) -> None:
        self._pending.discard(block_id)
        self._failed.add(block_id)

    def invalidate_block(self, block_id: str) -> None:
        """Invalidate memory and disk thumbnail for a single block so it regenerates."""
        self._mem_cache.pop(block_id, None)
        self._pending.discard(block_id)
        self._failed.discard(block_id)
        cache_file = self.cache_file_for(block_id)
        if cache_file.is_file():
            try:
                cache_file.unlink()
            except OSError:
                pass

    def clear_cache(self) -> int:
        """Clear memory cache and delete cached JPEG files from disk."""
        self._mem_cache.clear()
        self._pending.clear()
        self._failed.clear()
        removed = 0
        if self.cache_dir.is_dir():
            for p in self.cache_dir.glob("*.jpg"):
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
