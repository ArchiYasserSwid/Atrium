"""
ui_theme.py
Atrium — Architectural Dark Slate & Warm Sand studio theme
for the 3ds Max Atrium Asset Browser plugin.
Strictly Qt 5.15 / PySide2 & PySide6 compatible (no unsupported web CSS properties).
Generates crisp QPainter vector icons & QSS indicator PNGs with zero external assets.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Dict, Tuple

from thumb_cache import AlignmentFlag, QtCore, QtGui, QtWidgets

PLUGIN_DIR = Path(__file__).resolve().parent
UI_CACHE_DIR = PLUGIN_DIR / "_ui_cache"

PALETTE: Dict[str, str] = {
    "bg_app": "#162127",
    "bg_canvas": "#11191E",
    "bg_surface": "#22333B",
    "bg_card": "#22333B",
    "bg_card_hover": "#2B3F49",
    "bg_card_selected": "#2B3F49",
    "bg_input": "#11191E",
    "border": "#2E424C",
    "border_strong": "#5E503F",
    "walnut": "#5E503F",
    "mauve": "#5E503F",
    "accent": "#C6AC8F",
    "accent_hover": "#EAE0D5",
    "accent_soft": "#2B3F49",
    "accent_text": "#EAE0D5",
    "text_on_accent": "#0A0908",
    "cloud": "#C6AC8F",
    "ai": "#C6AC8F",
    "ai_light": "#EAE0D5",
    "gold": "#C6AC8F",
    "text_primary": "#EAE0D5",
    "text_secondary": "#B7ADA0",
    "text_muted": "#857E75",
}


def _aa_hint():
    return getattr(QtGui.QPainter, "Antialiasing", None) or QtGui.QPainter.RenderHint.Antialiasing


def _qimg_argb32():
    return getattr(QtGui.QImage, "Format_ARGB32", None) or QtGui.QImage.Format.Format_ARGB32


def _cap_round():
    return getattr(QtCore.Qt, "RoundCap", None) or QtCore.Qt.PenCapStyle.RoundCap


def _join_round():
    return getattr(QtCore.Qt, "RoundJoin", None) or QtCore.Qt.PenJoinStyle.RoundJoin


def _no_pen():
    return getattr(QtCore.Qt, "NoPen", None) or QtCore.Qt.PenStyle.NoPen


def _no_brush():
    return getattr(QtCore.Qt, "NoBrush", None) or QtCore.Qt.BrushStyle.NoBrush


def _transparent():
    return getattr(QtCore.Qt, "transparent", None) or QtCore.Qt.GlobalColor.transparent


def ensure_qss_icons() -> Tuple[str, str]:
    """
    Generate tiny crisp checkmark & chevron-down PNGs on QImage (safe without QApplication)
    for Qt 5.15 QSS QCheckBox and QComboBox styling. Returns forward-slash path strings.
    """
    UI_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    check_path = UI_CACHE_DIR / "atrium_slate_check_14.png"
    arrow_path = UI_CACHE_DIR / "atrium_slate_chevron_12.png"

    if not check_path.is_file():
        img = QtGui.QImage(14, 14, _qimg_argb32())
        img.fill(_transparent())
        p = QtGui.QPainter(img)
        p.setRenderHint(_aa_hint(), True)
        pen = QtGui.QPen(QtGui.QColor("#0A0908"), 2.0)
        pen.setCapStyle(_cap_round())
        pen.setJoinStyle(_join_round())
        p.setPen(pen)
        p.drawPolyline([QtCore.QPointF(3.0, 7.2), QtCore.QPointF(5.8, 10.0), QtCore.QPointF(11.0, 4.0)])
        p.end()
        img.save(str(check_path), "PNG")

    if not arrow_path.is_file():
        img = QtGui.QImage(12, 12, _qimg_argb32())
        img.fill(_transparent())
        p = QtGui.QPainter(img)
        p.setRenderHint(_aa_hint(), True)
        pen = QtGui.QPen(QtGui.QColor("#B7ADA0"), 1.6)
        pen.setCapStyle(_cap_round())
        pen.setJoinStyle(_join_round())
        p.setPen(pen)
        p.drawPolyline([QtCore.QPointF(2.5, 4.2), QtCore.QPointF(6.0, 7.8), QtCore.QPointF(9.5, 4.2)])
        p.end()
        img.save(str(arrow_path), "PNG")

    return str(check_path).replace("\\", "/"), str(arrow_path).replace("\\", "/")


def paint_vector_glyph(painter: QtGui.QPainter, name: str, rect: QtCore.QRectF, color: QtGui.QColor) -> None:
    """Paint a crisp vector icon inside rect using QPainter."""
    painter.save()
    painter.setRenderHint(_aa_hint(), True)
    s = min(rect.width(), rect.height())
    ox = rect.left() + (rect.width() - s) * 0.5
    oy = rect.top() + (rect.height() - s) * 0.5
    k = s / 16.0

    def pt(x: float, y: float) -> QtCore.QPointF:
        return QtCore.QPointF(ox + x * k, oy + y * k)

    pen = QtGui.QPen(color, max(1.2, 1.5 * k))
    pen.setCapStyle(_cap_round())
    pen.setJoinStyle(_join_round())
    painter.setPen(pen)
    painter.setBrush(_no_brush())

    if name == "atrium":
        # Architectural atrium portal arch & colonnade geometry
        arch_path = QtGui.QPainterPath()
        arch_path.moveTo(pt(2.6, 13.8))
        arch_path.lineTo(pt(2.6, 7.4))
        arch_path.cubicTo(pt(2.6, 2.2), pt(13.4, 2.2), pt(13.4, 7.4))
        arch_path.lineTo(pt(13.4, 13.8))
        painter.drawPath(arch_path)
        inner_arch = QtGui.QPainterPath()
        inner_arch.moveTo(pt(5.2, 13.8))
        inner_arch.lineTo(pt(5.2, 8.2))
        inner_arch.cubicTo(pt(5.2, 5.2), pt(10.8, 5.2), pt(10.8, 8.2))
        inner_arch.lineTo(pt(10.8, 13.8))
        painter.drawPath(inner_arch)
        painter.drawLine(pt(1.6, 13.8), pt(14.4, 13.8))

    elif name == "search":
        painter.drawEllipse(pt(6.8, 6.8), 4.3 * k, 4.3 * k)
        painter.drawLine(pt(10.1, 10.1), pt(13.8, 13.8))

    elif name == "sparkles":
        path = QtGui.QPainterPath()
        path.moveTo(pt(7.0, 1.5))
        path.quadTo(pt(7.2, 6.8), pt(12.5, 7.0))
        path.quadTo(pt(7.2, 7.2), pt(7.0, 12.5))
        path.quadTo(pt(6.8, 7.2), pt(1.5, 7.0))
        path.quadTo(pt(6.8, 6.8), pt(7.0, 1.5))
        painter.setPen(_no_pen())
        painter.setBrush(color)
        painter.drawPath(path)
        # Small companion dot/star
        painter.drawEllipse(pt(12.8, 12.4), 1.3 * k, 1.3 * k)

    elif name == "image":
        painter.drawRoundedRect(QtCore.QRectF(ox + 1.8 * k, oy + 2.5 * k, 12.4 * k, 11.0 * k), 2.0 * k, 2.0 * k)
        painter.drawPolyline([pt(2.6, 12.0), pt(6.2, 8.2), pt(9.0, 10.8), pt(11.3, 8.8), pt(13.6, 11.8)])
        painter.setBrush(color)
        painter.setPen(_no_pen())
        painter.drawEllipse(pt(10.8, 5.6), 1.15 * k, 1.15 * k)

    elif name == "refresh":
        arc_rect = QtCore.QRectF(ox + 2.5 * k, oy + 2.5 * k, 11.0 * k, 11.0 * k)
        painter.drawArc(arc_rect, 35 * 16, 285 * 16)
        painter.drawPolyline([pt(11.2, 2.4), pt(13.4, 4.6), pt(10.4, 5.6)])

    elif name == "sync":
        painter.drawRoundedRect(QtCore.QRectF(ox + 1.8 * k, oy + 3.5 * k, 12.4 * k, 9.5 * k), 1.8 * k, 1.8 * k)
        painter.drawPolyline([pt(2.0, 4.8), pt(6.2, 4.8), pt(7.4, 6.2), pt(14.0, 6.2)])
        painter.drawLine(pt(8.0, 8.2), pt(8.0, 11.4))
        painter.drawPolyline([pt(6.3, 9.9), pt(8.0, 11.6), pt(9.7, 9.9)])

    elif name == "cloud":
        path = QtGui.QPainterPath()
        path.moveTo(pt(4.5, 12.2))
        path.lineTo(pt(11.6, 12.2))
        path.cubicTo(pt(14.0, 12.2), pt(14.5, 9.0), pt(12.2, 8.2))
        path.cubicTo(pt(12.2, 4.6), pt(7.5, 3.6), pt(6.2, 6.4))
        path.cubicTo(pt(3.5, 6.0), pt(2.0, 9.0), pt(3.2, 11.2))
        path.quadTo(pt(3.6, 12.2), pt(4.5, 12.2))
        painter.drawPath(path)

    elif name == "settings":
        painter.drawEllipse(pt(8.0, 8.0), 2.3 * k, 2.3 * k)
        painter.drawEllipse(pt(8.0, 8.0), 4.7 * k, 4.7 * k)
        for i in range(6):
            ang = math.radians(i * 60)
            x1 = 8.0 + 4.8 * math.cos(ang)
            y1 = 8.0 + 4.8 * math.sin(ang)
            x2 = 8.0 + 6.4 * math.cos(ang)
            y2 = 8.0 + 6.4 * math.sin(ang)
            painter.drawLine(pt(x1, y1), pt(x2, y2))

    elif name == "panel":
        painter.drawRoundedRect(QtCore.QRectF(ox + 2.0 * k, oy + 2.5 * k, 12.0 * k, 11.0 * k), 1.8 * k, 1.8 * k)
        painter.drawLine(pt(10.0, 2.8), pt(10.0, 13.2))

    elif name == "plus":
        painter.drawLine(pt(8.0, 3.2), pt(8.0, 12.8))
        painter.drawLine(pt(3.2, 8.0), pt(12.8, 8.0))

    elif name == "close":
        painter.drawLine(pt(4.2, 4.2), pt(11.8, 11.8))
        painter.drawLine(pt(11.8, 4.2), pt(4.2, 11.8))

    elif name == "chevron_left":
        painter.drawPolyline([pt(10.0, 3.5), pt(5.5, 8.0), pt(10.0, 12.5)])

    elif name == "chevron_right":
        painter.drawPolyline([pt(6.0, 3.5), pt(10.5, 8.0), pt(6.0, 12.5)])

    elif name == "cube":
        painter.drawPolygon(QtGui.QPolygonF([pt(8.0, 2.0), pt(13.5, 5.0), pt(8.0, 8.0), pt(2.5, 5.0)]))
        painter.drawPolyline([pt(2.5, 5.0), pt(2.5, 11.0), pt(8.0, 14.0), pt(13.5, 11.0), pt(13.5, 5.0)])
        painter.drawLine(pt(8.0, 8.0), pt(8.0, 14.0))

    elif name == "light":
        painter.drawPolyline([pt(4.2, 3.0), pt(11.8, 3.0), pt(13.5, 13.2), pt(2.5, 13.2), pt(4.2, 3.0)])
        painter.drawEllipse(pt(8.0, 3.0), 1.4 * k, 1.4 * k)

    elif name == "sun":
        painter.drawEllipse(pt(8.0, 8.0), 3.0 * k, 3.0 * k)
        for i in range(8):
            ang = math.radians(i * 45)
            painter.drawLine(
                pt(8.0 + 4.5 * math.cos(ang), 8.0 + 4.5 * math.sin(ang)),
                pt(8.0 + 6.3 * math.cos(ang), 8.0 + 6.3 * math.sin(ang)),
            )

    elif name == "sphere":
        painter.drawEllipse(pt(8.0, 8.0), 5.6 * k, 5.6 * k)
        painter.drawEllipse(pt(8.0, 8.0), 2.6 * k, 5.6 * k)
        painter.drawLine(pt(2.6, 8.0), pt(13.4, 8.0))

    elif name == "star_filled":
        pts = []
        for i in range(10):
            r = 6.2 if i % 2 == 0 else 2.7
            ang = math.radians(-90 + i * 36)
            pts.append(pt(8.0 + r * math.cos(ang), 8.2 + r * math.sin(ang)))
        painter.setPen(_no_pen())
        painter.setBrush(color)
        painter.drawPolygon(QtGui.QPolygonF(pts))

    elif name == "star_outline":
        pts = []
        for i in range(10):
            r = 5.8 if i % 2 == 0 else 2.5
            ang = math.radians(-90 + i * 36)
            pts.append(pt(8.0 + r * math.cos(ang), 8.2 + r * math.sin(ang)))
        painter.drawPolygon(QtGui.QPolygonF(pts))

    elif name == "palette":
        painter.drawEllipse(pt(8.0, 8.0), 5.6 * k, 5.6 * k)
        painter.setPen(_no_pen())
        for cx, cy, hx in ((6.0, 5.6, "#DCCCB4"), (10.0, 5.8, "#B85D3B"), (5.8, 9.8, "#4E7D8C"), (9.8, 10.2, "#6E8264")):
            painter.setBrush(QtGui.QColor(hx))
            painter.drawEllipse(pt(cx, cy), 1.35 * k, 1.35 * k)

    elif name == "duplicates":
        painter.drawRoundedRect(QtCore.QRectF(ox + 2.2 * k, oy + 2.2 * k, 8.2 * k, 8.2 * k), 1.5 * k, 1.5 * k)
        painter.drawRoundedRect(QtCore.QRectF(ox + 5.6 * k, oy + 5.6 * k, 8.2 * k, 8.2 * k), 1.5 * k, 1.5 * k)

    painter.restore()


def make_vector_icon(name: str, color_hex: str = "#EAE0D5", size: int = 16) -> QtGui.QIcon:
    """Create a crisp QIcon by painting vector geometry onto QImage -> QPixmap (call after QApplication)."""
    img = QtGui.QImage(size, size, _qimg_argb32())
    img.fill(_transparent())
    p = QtGui.QPainter(img)
    paint_vector_glyph(p, name, QtCore.QRectF(0, 0, size, size), QtGui.QColor(color_hex))
    p.end()
    return QtGui.QIcon(QtGui.QPixmap.fromImage(img))


def build_studio_stylesheet() -> str:
    """Return strict Qt 5.15 / Qt 6 compliant QSS for the Atrium Dark Slate & Warm Sand theme."""
    check_url, arrow_url = ensure_qss_icons()
    return f"""
QWidget {{
    background-color: {PALETTE['bg_app']};
    color: {PALETTE['text_primary']};
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 12px;
}}
QDialog, QMainWindow {{
    background-color: {PALETTE['bg_surface']};
}}
QDockWidget {{
    background-color: {PALETTE['bg_app']};
    border: 1px solid {PALETTE['border']};
}}
QDockWidget::title {{
    background-color: {PALETTE['bg_surface']};
    padding: 7px 12px;
    font-weight: bold;
    color: {PALETTE['text_primary']};
    border-bottom: 1px solid {PALETTE['border']};
}}
QFrame#SurfacePanel, QFrame#InspectorPanel {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
}}
QFrame#HeaderSurface {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
}}
QLabel#AtriumBrandText {{
    color: {PALETTE['text_primary']};
    font-size: 13px;
    font-weight: bold;
    letter-spacing: 2px;
    background-color: transparent;
    border: none;
}}
QFrame#SearchBarFrame {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
}}
QFrame#SearchBarFrame:hover {{
    border-color: {PALETTE['border_strong']};
}}
QFrame#SegmentedFrame {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
}}
QLineEdit, QPlainTextEdit {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    padding: 6px 10px;
    color: {PALETTE['text_primary']};
    selection-background-color: {PALETTE['accent']};
    selection-color: {PALETTE['text_on_accent']};
}}
QLineEdit:focus, QPlainTextEdit:focus {{
    border: 1px solid {PALETTE['accent']};
}}
QLineEdit#InlineSearchInput {{
    background-color: transparent;
    border: none;
    padding: 5px 6px;
    color: {PALETTE['text_primary']};
}}
QLineEdit#InlineSearchInput:focus {{
    border: none;
}}
QPushButton {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    padding: 5px 11px;
    color: {PALETTE['text_primary']};
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {PALETTE['bg_card_hover']};
    border-color: {PALETTE['border_strong']};
}}
QPushButton:pressed {{
    background-color: {PALETTE['walnut']};
}}
QPushButton:disabled {{
    background-color: {PALETTE['bg_app']};
    border-color: {PALETTE['border']};
    color: {PALETTE['text_muted']};
}}
QPushButton#PrimaryBtn {{
    background-color: {PALETTE['accent']};
    border: 1px solid {PALETTE['accent']};
    color: {PALETTE['text_on_accent']};
    font-weight: bold;
    padding: 8px 14px;
    border-radius: 7px;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: {PALETTE['accent_hover']};
    border-color: {PALETTE['accent_hover']};
    color: {PALETTE['text_on_accent']};
}}
QPushButton#PrimaryBtn:disabled {{
    background-color: {PALETTE['bg_surface']};
    border-color: {PALETTE['border']};
    color: {PALETTE['text_muted']};
}}
QPushButton#SecondaryActionBtn {{
    background-color: {PALETTE['bg_card_hover']};
    border: 1px solid {PALETTE['border_strong']};
    color: {PALETTE['text_primary']};
    font-weight: 600;
    padding: 8px 12px;
    border-radius: 7px;
}}
QPushButton#SecondaryActionBtn:hover {{
    background-color: {PALETTE['walnut']};
    border-color: {PALETTE['accent']};
    color: {PALETTE['text_primary']};
}}
QPushButton#SecondaryActionBtn:disabled {{
    background-color: {PALETTE['bg_surface']};
    border-color: {PALETTE['border']};
    color: {PALETTE['text_muted']};
}}
QLabel#MetricsBadge {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border_strong']};
    border-radius: 5px;
    padding: 4px 8px;
    color: {PALETTE['accent']};
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#ModeTabBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px 13px;
    color: {PALETTE['text_secondary']};
    font-weight: 600;
}}
QPushButton#ModeTabBtn:hover {{
    background-color: {PALETTE['bg_card_hover']};
    color: {PALETTE['text_primary']};
}}
QPushButton#ModeTabBtn:checked {{
    background-color: {PALETTE['accent']};
    border: 1px solid {PALETTE['accent']};
    color: {PALETTE['text_on_accent']};
    font-weight: bold;
}}
QPushButton#SegPillBtn {{
    background-color: transparent;
    border: none;
    border-radius: 5px;
    padding: 4px 10px;
    color: {PALETTE['text_secondary']};
    font-weight: 600;
}}
QPushButton#SegPillBtn:hover {{
    color: {PALETTE['text_primary']};
    background-color: {PALETTE['bg_card_hover']};
}}
QPushButton#SegPillBtn:checked {{
    background-color: {PALETTE['accent']};
    color: {PALETTE['text_on_accent']};
    font-weight: bold;
}}
QPushButton#InlineAiBtn {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 5px;
    padding: 3px 9px;
    color: {PALETTE['text_secondary']};
    font-weight: 600;
}}
QPushButton#InlineAiBtn:hover {{
    color: {PALETTE['text_primary']};
    background-color: {PALETTE['bg_card_hover']};
    border-color: {PALETTE['border_strong']};
}}
QPushButton#InlineAiBtn:checked {{
    background-color: {PALETTE['accent']};
    border-color: {PALETTE['accent_hover']};
    color: {PALETTE['text_on_accent']};
    font-weight: bold;
}}
QToolButton {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    padding: 5px 10px;
    color: {PALETTE['text_primary']};
    font-weight: 500;
}}
QToolButton:hover {{
    background-color: {PALETTE['bg_card_hover']};
    border-color: {PALETTE['border_strong']};
}}
QToolButton::menu-indicator {{
    image: none;
    width: 0px;
}}
QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    padding: 4px 10px;
    color: {PALETTE['text_primary']};
    min-height: 20px;
}}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {PALETTE['border_strong']};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
}}
QComboBox::down-arrow {{
    image: url("{arrow_url}");
    width: 10px;
    height: 10px;
}}
QComboBox QAbstractItemView {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border_strong']};
    selection-background-color: {PALETTE['walnut']};
    selection-color: {PALETTE['text_primary']};
    padding: 4px;
    outline: 0;
}}
QListWidget#CategorySidebar {{
    background-color: {PALETTE['bg_surface']};
    color: #E6E6E6;
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    padding: 4px;
    outline: 0;
}}
QListWidget#CategorySidebar::item {{
    color: #E6E6E6;
    background-color: transparent;
    padding: 6px 8px;
    border-radius: 6px;
}}
QListWidget#CategorySidebar::item:hover {{
    color: {PALETTE['text_primary']};
    background-color: {PALETTE['bg_card_hover']};
}}
QListWidget#CategorySidebar::item:selected {{
    color: {PALETTE['text_primary']};
    background-color: {PALETTE['bg_card_hover']};
}}
QListView#BlockGrid {{
    background-color: {PALETTE['bg_canvas']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    padding: 6px;
    outline: 0;
}}
QGroupBox#StudioSection {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    margin-top: 12px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
}}
QGroupBox#StudioSection::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: {PALETTE['text_secondary']};
    background-color: {PALETTE['bg_surface']};
}}
QCheckBox {{
    spacing: 8px;
    color: {PALETTE['text_primary']};
    background-color: transparent;
}}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid {PALETTE['border_strong']};
    background-color: {PALETTE['bg_input']};
}}
QCheckBox::indicator:hover {{
    border-color: {PALETTE['accent']};
}}
QCheckBox::indicator:checked {{
    background-color: {PALETTE['accent']};
    border-color: {PALETTE['accent']};
    image: url("{check_url}");
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: {PALETTE['border']};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {PALETTE['accent']};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {PALETTE['accent']};
    border: 2px solid {PALETTE['accent_hover']};
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 7px;
}}
QSplitter::handle {{
    background-color: transparent;
    width: 5px;
}}
QSplitter::handle:hover {{
    background-color: {PALETTE['border']};
}}
QScrollArea {{
    background-color: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {PALETTE['walnut']};
    min-height: 28px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{
    background: {PALETTE['accent']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 0 2px;
}}
QScrollBar::handle:horizontal {{
    background: {PALETTE['walnut']};
    min-width: 28px;
    border-radius: 3px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {PALETTE['accent']};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}
QMenu {{
    background-color: {PALETTE['bg_input']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 24px 6px 12px;
    border-radius: 4px;
    color: {PALETTE['text_primary']};
}}
QMenu::item:selected {{
    background-color: {PALETTE['bg_card_hover']};
    color: {PALETTE['text_primary']};
}}
QMenu::separator {{
    height: 1px;
    background: {PALETTE['border']};
    margin: 4px 8px;
}}
QToolTip {{
    background-color: {PALETTE['bg_surface']};
    color: {PALETTE['text_primary']};
    border: 1px solid {PALETTE['border_strong']};
    padding: 5px 8px;
    border-radius: 5px;
}}
QProgressBar {{
    border: 1px solid {PALETTE['border']};
    border-radius: 5px;
    background-color: {PALETTE['bg_input']};
    text-align: center;
    color: {PALETTE['text_primary']};
    font-size: 11px;
    height: 16px;
}}
QProgressBar::chunk {{
    background-color: {PALETTE['accent']};
    border-radius: 4px;
}}
QFrame#ColorFilterBar {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
}}
QFrame#DupGroupCard {{
    background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
}}
QLabel#TeamReadOnlyBadge {{
    background-color: {PALETTE['walnut']};
    color: {PALETTE['text_primary']};
    border: 1px solid {PALETTE['accent']};
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 10px;
    font-weight: bold;
}}
QPushButton#DangerBtn {{
    background-color: #3B201C;
    border: 1px solid {PALETTE['border_strong']};
    color: {PALETTE['text_primary']};
    font-weight: 600;
}}
QPushButton#DangerBtn:hover {{
    background-color: {PALETTE['border_strong']};
    border-color: {PALETTE['accent']};
    color: {PALETTE['text_primary']};
}}
QTabWidget#SettingsTabs::pane {{
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    background-color: {PALETTE['bg_surface']};
    top: -1px;
}}
QTabWidget#SettingsTabs QTabBar::tab {{
    background-color: {PALETTE['bg_input']};
    color: {PALETTE['text_secondary']};
    border: 1px solid {PALETTE['border']};
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    margin-right: 4px;
    font-weight: 600;
}}
QTabWidget#SettingsTabs QTabBar::tab:hover {{
    color: {PALETTE['text_primary']};
    background-color: {PALETTE['border']};
}}
QTabWidget#SettingsTabs QTabBar::tab:selected {{
    background-color: {PALETTE['bg_surface']};
    color: {PALETTE['accent']};
    border-color: {PALETTE['border_strong']};
}}
QTableWidget {{
    background-color: {PALETTE['bg_input']};
    alternate-background-color: {PALETTE['bg_surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    gridline-color: {PALETTE['border']};
    color: {PALETTE['text_primary']};
    selection-background-color: {PALETTE['border']};
    selection-color: {PALETTE['text_primary']};
}}
QHeaderView::section {{
    background-color: {PALETTE['bg_surface']};
    color: {PALETTE['text_secondary']};
    border: none;
    border-bottom: 1px solid {PALETTE['border']};
    border-right: 1px solid {PALETTE['border']};
    padding: 6px 8px;
    font-weight: 600;
}}
QListWidget#SimpleList {{
    background-color: {PALETTE['bg_input']};
    color: #E6E6E6;
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    padding: 4px;
    outline: 0;
}}
QListWidget#SimpleList::item {{
    color: #E6E6E6;
}}
QListWidget#SimpleList::item:selected {{
    color: {PALETTE['text_primary']};
    background-color: {PALETTE['walnut']};
}}
"""


class SidebarItemDelegate(QtWidgets.QStyledItemDelegate):
    """Atrium sidebar delegate drawing clean active indicator bar, optional TEAM pill & soft pill counters."""

    _COUNT_RE = re.compile(r"^(.*?)\s+\((\d+)\)\s*$")

    def sizeHint(self, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> QtCore.QSize:
        return QtCore.QSize(option.rect.width() or 180, 26)

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex,
    ) -> None:
        display_role = getattr(QtCore.Qt, "DisplayRole", None)
        if display_role is None:
            display_role = QtCore.Qt.ItemDataRole.DisplayRole
        user_role = getattr(QtCore.Qt, "UserRole", None)
        if user_role is None:
            user_role = QtCore.Qt.ItemDataRole.UserRole
        raw_text = str(index.data(display_role) or "")
        user_data = index.data(user_role)
        is_team_item = (
            isinstance(user_data, (tuple, list))
            and len(user_data) >= 2
            and user_data[0] == "shared"
        )
        m = self._COUNT_RE.match(raw_text)
        label = m.group(1) if m else raw_text
        count_txt = m.group(2) if m else ""
        if label.endswith(" [TEAM]"):
            label = label[:-7].rstrip()
            is_team_item = True

        is_sel = bool(option.state & QtWidgets.QStyle.State_Selected)
        is_hov = bool(option.state & QtWidgets.QStyle.State_MouseOver)

        painter.save()
        painter.setRenderHint(_aa_hint(), True)
        rect = option.rect.adjusted(2, 2, -2, -2)

        if is_sel:
            painter.setBrush(QtGui.QColor(PALETTE["bg_card_hover"]))
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["border_strong"]), 1))
            painter.drawRoundedRect(rect, 6, 6)
            # Left active indicator bar
            bar = QtCore.QRectF(rect.left() + 1.5, rect.top() + 5, 3.0, rect.height() - 10)
            painter.setBrush(QtGui.QColor(PALETTE["accent"]))
            painter.setPen(_no_pen())
            painter.drawRoundedRect(bar, 1.5, 1.5)
        elif is_hov:
            painter.setBrush(QtGui.QColor(PALETTE["bg_card_hover"]))
            painter.setPen(_no_pen())
            painter.drawRoundedRect(rect, 6, 6)

        left_pad = 12
        # Clean vector star if Favorites item
        clean_label = label.lstrip("\u2605 ").strip() if label.startswith("\u2605") else label
        if label.startswith("\u2605"):
            star_rect = QtCore.QRectF(rect.left() + 10, rect.top() + (rect.height() - 13) * 0.5, 13, 13)
            paint_vector_glyph(painter, "star_filled", star_rect, QtGui.QColor(PALETTE["accent"]))
            left_pad = 28

        right_reserve = 10
        if count_txt:
            c_font = QtGui.QFont(option.font)
            c_font.setPointSize(8)
            c_font.setBold(True)
            fm_c = QtGui.QFontMetrics(c_font)
            text_w_fn = getattr(fm_c, "horizontalAdvance", fm_c.width)
            pill_w = max(24, text_w_fn(count_txt) + 12)
            pill_rect = QtCore.QRect(rect.right() - pill_w - 6, rect.top() + (rect.height() - 18) // 2, pill_w, 18)
            painter.setBrush(QtGui.QColor(PALETTE["accent"]) if is_sel else QtGui.QColor(PALETTE["walnut"]))
            painter.setPen(_no_pen())
            painter.drawRoundedRect(pill_rect, 9, 9)
            painter.setFont(c_font)
            painter.setPen(QtGui.QColor(PALETTE["text_on_accent"]) if is_sel else QtGui.QColor(PALETTE["text_primary"]))
            painter.drawText(pill_rect, AlignmentFlag.AlignCenter, count_txt)
            right_reserve = pill_w + 14

        if is_team_item:
            t_badge_font = QtGui.QFont(option.font)
            t_badge_font.setPointSize(7)
            t_badge_font.setBold(True)
            team_w = 34
            team_rect = QtCore.QRect(rect.right() - right_reserve - team_w - 4, rect.top() + (rect.height() - 16) // 2, team_w, 16)
            painter.setBrush(QtGui.QColor(PALETTE["mauve"]))
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["accent"]), 1))
            painter.drawRoundedRect(team_rect, 5, 5)
            painter.setFont(t_badge_font)
            painter.setPen(QtGui.QColor(PALETTE["text_primary"]))
            painter.drawText(team_rect, AlignmentFlag.AlignCenter, "TEAM")
            right_reserve += team_w + 8

        t_font = QtGui.QFont(option.font)
        t_font.setPointSize(9)
        t_font.setBold(is_sel)
        painter.setFont(t_font)
        normal_color = QtGui.QColor("#E6E6E6")
        active_color = QtGui.QColor(PALETTE["text_primary"])
        painter.setPen(active_color if (is_sel or is_hov) else normal_color)
        avail_w = max(24, rect.width() - left_pad - right_reserve)
        text_rect = QtCore.QRect(rect.left() + left_pad, rect.top(), avail_w, rect.height())
        elide_r = getattr(QtCore.Qt, "ElideRight", None)
        if elide_r is None:
            elide_r = QtCore.Qt.TextElideMode.ElideRight
        elided = QtGui.QFontMetrics(t_font).elidedText(clean_label, elide_r, avail_w)
        painter.drawText(text_rect, AlignmentFlag.AlignLeft | AlignmentFlag.AlignVCenter, elided)

        painter.restore()
