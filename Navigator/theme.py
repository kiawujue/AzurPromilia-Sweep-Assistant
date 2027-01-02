"""Shared palette, line icons and artwork for the four workspaces."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QComboBox


HOME_PAGE = 5
TRICK_PAGE = 6
LOG_PAGE = 7


class ComboBox(QComboBox):
    """Keep the field in the scaled page but open its list in screen coordinates."""

    def __init__(self):
        super().__init__()
        # Set this on the owner before Qt creates or embeds the popup.
        self.setWindowFlag(Qt.BypassGraphicsProxyWidget, True)


def sync_scroll_widgets(view):
    """Keep cell and item widgets aligned inside the scaled graphics proxy."""
    for bar in (view.verticalScrollBar(), view.horizontalScrollBar()):
        bar.valueChanged.connect(view.updateEditorGeometries)


PATHS = {
    "home": "M2 11 12 3l10 8M5 10v11h5v-7h4v7h5V10",
    "egg": "M20 14a8 8 0 1 1-16 0C4 9 8 2 12 2s8 7 8 12M8 14q0-2 1-3",
    "leaf": "M4 19Q0 5 20 3Q23 22 6 19M3 22 15 10",
    "pot": "M4 10h16l-2 10H6zM2 10h20M5 7h14M10 4h4",
    "fire": "M12 2q9 8 8 13a8 8 0 0 1-16 0q0-3 4-7l1 5q4-5 3-11z",
    "tools": "m3 20 11-11 2 2L5 22zM9 6l4-4 8 8-4 4z",
    "search": "M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0M15.6 15.6 21 21",
    "plus": "M5 12h14M12 5v14",
    "edit": "M4 16 16 4q1.8-1.8 3.5 0l.5.5q1.8 1.8 0 3.5L8 20l-5 1zM14 6l4 4M12 21h9",
    "trash": "M3.5 6h17M9 5.8V3h6v2.8M6 6l1 14q0 1 1 1h8q1 0 1-1l1-14M10 10v7m4-7v7",
    "chevron": "m6 9 6 6 6-6",
    "up": "m6 15 6-6 6 6",
    "down": "m6 9 6 6 6-6",
    "play": "M6 4.8q0-1.7 1.5-.9l12.1 7.2q1.4.9 0 1.8L7.5 20.1Q6 21 6 19.2z",
    "stop": "M6 5h12q1 0 1 1v12q0 1-1 1H6q-1 0-1-1V6q0-1 1-1z",
    "save": "M4 3h12l5 5v12q0 1-1 1H4q-1 0-1-1V4q0-1 1-1M7 3v6h9V4m-9 17v-8h10v8",
    "clock": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 6.5V12l4 2.5",
    "pin": "M12 22C9 18 4.6 14 4.6 9a7.4 7.4 0 0 1 14.8 0C19.4 14 15 18 12 22zM14.5 9a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0",
    "route": "M8 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M21 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M16 6H8a3 3 0 1 0 0 6h8a3 3 0 1 1 0 6H8",
    "map": "m3 5 6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16M15 5v16",
    "check": "m4 12.5 5 5L20 6.5",
    "close": "m5 5 14 14m0-14L5 19",
    "copy": "M10 9h9q2 0 2 2v8q0 2-2 2h-9q-2 0-2-2v-8q0-2 2-2zM15 5V4q0-1-1-1H4q-1 0-1 1v10q0 1 1 1h1",
    "refresh": "M20 4v6h-6M4 20v-6h6M20 10A8.3 8.3 0 0 0 5 7M4 14a8.3 8.3 0 0 0 15 3",
    "list": "M4 5h1m4 0h11M4 12h1m4 0h11M4 19h1m4 0h11",
    "star": "M12 2 15.2 9 22 12l-6.8 3L12 22l-3.2-7L2 12l6.8-3z",
    "repeat": "M4 10V8q0-2 2-2h14l-3-3m3 3-3 3M20 14v2q0 2-2 2H4l3 3m-3-3 3-3",
    "arrow": "M3 12h17m-6-6 6 6-6 6",
    "grip": "M9 5h.5m5 0h.5M9 12h.5m5 0h.5M9 19h.5m5 0h.5",
    "book": "M12 6Q7 2 2.5 4v15Q7 17 12 21q5-4 9.5-2V4Q17 2 12 6v15",
    "monster": "M5 10Q1.5 8 2 2Q5 6 9 6Q12 5 15 6Q19 6 22 2Q22.5 8 19 10L20 15L16 20L12 22L8 20L4 15Z M7.5 11.5L10 13M16.5 11.5L14 13M9 17L10 15.8H14L15 17",
    "shield": "M12 2 20 5v6q0 6-8 11-8-5-8-11V5zM8 11.5l3 3 5-6",
    "target": "M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0M2 12h5m10 0h5M12 2v5m0 10v5M10.5 12h3m-1.5-1.5v3",
    "record": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0",
    "team": "M13 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M2 20q.3-5 7-5t7 5M16 4q6 3 0 8m2 3q4 1 4 5",
    "swords": "m3 3 4 1 12 12-3 3L4 7zM14 20l6-6m-2.5 3.5L21 21M14 8l4-4 3-1-1 4-4 4M8 14l-3 3 2 2 4-4m-7-1 6 6m-3.5-2.5L3 21",
    "expand": "M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6",
    "mountain": "m2 19 8-15 5 9 3-5 5 11zM7 10l2 1 2-1 2 1",
    "link": "M9 15l6-6M10 6l2-2a5.6 5.6 0 0 1 8 8l-2 2m-4 4-2 2a5.6 5.6 0 0 1-8-8l2-2",
    "compass": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M16 8l-2 6-6 2 2-6z",
    "chest": "M3 11V9a5 5 0 0 1 5-5h8a5 5 0 0 1 5 5v2M3 11h7m4 0h7v8H3v-8M10 10h4v4h-4zM7 5v6m10-6v6M7 12v7m10-7v7",
}


@lru_cache(maxsize=256)
def icon(name, color="#315b88", size=18):
    width = 3 if name == "grip" else 1.85
    source = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{PATHS[name]}" stroke="{color}" stroke-width="{width}" '
        'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>'
    )
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(source.encode()).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


@lru_cache(maxsize=4)
def spawn_icon(mode):
    """A slash separates different schedules. Two arcs mark all-day spawns."""
    sun = ('<circle cx="12" cy="12" r="5.6" fill="#ffb72f"/>'
           '<path d="M12 1v3m0 16v3M1 12h3m16 0h3M4.2 4.2l2.1 2.1m11.4 11.4 2.1 2.1'
           'M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1" stroke="#e88b0a" stroke-width="2" stroke-linecap="round"/>')
    moon = ('<path fill="#5965cb" d="M13 2A10 10 0 1 0 22 15A9 9 0 0 1 13 2Z"/>'
            '<path fill="#5596fc" d="M18 1l1.4 4.6L24 7l-4.6 1.4L18 13l-1.4-4.6L12 7l4.6-1.4Z"/>')
    if mode in (3, "mixed"):
        orbit = ('<path d="M10 3Q20 1 22 12M14 21Q4 23 2 12" stroke-width="1.8" '
                 'stroke="#6b92c7" stroke-linecap="round" fill="none"/>' if mode == 3 else
                 '<path d="M3 21L21 3" stroke="#829cbd" stroke-width="1.6" stroke-linecap="round"/>')
        art = (orbit + '<g transform="scale(.56)">' + sun + '</g>'
               '<g transform="translate(10 10) scale(.58)">' + moon + '</g>')
    else:
        art = {1: sun, 2: moon}[mode]
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">' + art + '</svg>'
    pix = QPixmap(44, 44)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


ASSETS = Path(__file__).resolve().parent / "assets" / "theme"


def nav_icon(name):
    badge = QIcon()
    for state, color in ((QIcon.Off, "#34577d"), (QIcon.On, "#ffffff")):
        badge.addPixmap(icon(name, color, 20).pixmap(40, 40), QIcon.Normal, state)
    return badge


@lru_cache(maxsize=1)
def scenery():
    return QPixmap(str(ASSETS / "islands.webp"))


def paint_sky(widget):
    """Frame the skyline above the cards and fade into the work area."""
    width = widget.width()
    height = min(400, max(230, int(width * 0.225)))
    p = QPainter(widget)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.fillRect(widget.rect(), QColor("#e8f1fc"))
    sky = scenery()
    if not sky.isNull():
        p.drawPixmap(QRectF(0, 0, width, height), sky, QRectF(33, 255, 1534, 430))
    glaze = QLinearGradient(0, 0, 0, height)
    for pos, alpha in ((0, 45), (0.28, 40), (0.63, 165), (1, 255)):
        glaze.setColorAt(pos, QColor(232, 241, 252, alpha))
    p.fillRect(0, 0, width, height, glaze)
    p.end()


STYLE = """
QWidget {color:#183453;font:13px 'Microsoft YaHei UI';}
QWidget#root {background:#e8f1fc;}
QFrame#card {background:#ffffff;border:1px solid #cddff1;border-radius:14px;}
QLabel#title {font:bold 23px 'Microsoft YaHei UI';}
QLabel#sub {font:bold 17px 'Microsoft YaHei UI';}
QLabel#hint {color:#58728e;font-size:13px;}
QLabel#brandTitle {font:bold 18px 'Microsoft YaHei UI';color:#143664;letter-spacing:0px;}
QLabel#brandNote {color:#336497;font:600 10px 'Segoe UI';letter-spacing:1.45px;}
QLabel#summary {background:rgba(255,255,255,205);color:#325779;border-radius:9px;padding:6px 12px;}
QFrame#nav, QFrame#session {background:rgba(255,255,255,226);border-radius:14px;border:1px solid #ffffff;}
QLabel#connection {font-weight:600;color:#087963;}
QLabel#activePlan {color:#435f83;font-size:12px;}
QPushButton {border:1px solid transparent;padding:7px 12px;border-radius:8px;background:#e9f2ff;color:#224e88;font-weight:600;}
QPushButton:hover {background:#d8e9ff;color:#144a99;}
QPushButton:pressed {background:#c7dfff;}
QPushButton:focus {border:1px solid #89b9ed;}
QPushButton:checked, QPushButton#sweep, QPushButton#primary {
 background:#2462ce;color:white;border-color:#2462ce;}
QPushButton:checked:hover, QPushButton#sweep:hover, QPushButton#primary:hover {background:#184faa;color:white;}
QPushButton#navTab {padding:8px 6px;border:0;border-radius:10px;font-size:15px;background:transparent;color:#355577;}
QPushButton#navTab:hover {background:#dfedff;color:#134989;}
QPushButton#navTab:checked {background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #307de5,stop:1 #2050b8);color:white;}
QPushButton#region {background:rgba(255,255,255,218);padding:6px 12px;}
QPushButton#region:hover {background:white;}
QPushButton#region:checked {background:#224d83;color:white;border-color:#224d83;}
QPushButton#sweep {padding:7px 12px;font-size:14px;}
QPushButton#stop {background:#b54139;color:white;padding:7px 15px;}
QPushButton#stop:hover {background:#932b2b;}
QPushButton:disabled, QPushButton#sweep:disabled, QPushButton#primary:disabled {color:#8296ad;background:#edf2fa;border-color:transparent;}
QComboBox,QLineEdit,QSpinBox,QDoubleSpinBox {border:1px solid #cbdced;border-radius:8px;background:#f7faff;
 padding:7px 9px;selection-background-color:#2462ce;selection-color:white;}
QComboBox,QSpinBox,QDoubleSpinBox {padding:6px 24px 6px 9px;}
QComboBox::drop-down {border:0;width:23px;}
QComboBox::down-arrow {image:url("@assets/down.svg");width:15px;height:15px;}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {border-color:#8db8ec;}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {border-color:#437fd9;background:white;}
QLineEdit:disabled,QComboBox:disabled,QSpinBox:disabled,QDoubleSpinBox:disabled {background:#e8eef5;color:#7589a0;}
QAbstractSpinBox QLineEdit,QComboBox QLineEdit {border:0;padding:0;background:transparent;}
QAbstractSpinBox::up-button,QAbstractSpinBox::down-button {width:19px;border:none;background:transparent;}
QAbstractSpinBox::up-arrow {image:url("@assets/up.svg");width:13px;height:13px;}
QAbstractSpinBox::down-arrow {image:url("@assets/down.svg");width:13px;height:13px;}
QComboBox QAbstractItemView {border:1px solid #cddff1;background:white;color:#183453;selection-background-color:#dfedff;selection-color:#174fa9;outline:none;}
QComboBox QAbstractItemView::item {min-height:30px;}
QRadioButton,QCheckBox {spacing:6px;}
QRadioButton:checked {color:#174fa9;font-weight:600;}
QRadioButton:disabled,QCheckBox:disabled {color:#8194a8;}
QRadioButton::indicator {width:10px;height:10px;background:white;border:2px solid #96aec6;border-radius:7px;}
QRadioButton::indicator:checked {background:#2462ce;border:2px solid #9dc9ff;}
QRadioButton::indicator:disabled {border-color:#cbd8e7;background:#edf2fa;}
QCheckBox::indicator {width:15px;height:15px;border:1px solid #9db6d2;border-radius:4px;background:white;}
QCheckBox::indicator:hover {background:#e1edff;border-color:#2462ce;}
QCheckBox::indicator:checked {background:#2462ce;border-color:#2462ce;image:url("@assets/check.svg");}
QCheckBox::indicator:indeterminate {background:#588de0;border-color:#588de0;image:url("@assets/minus.svg");}
QCheckBox::indicator:disabled {background:#e7eef7;border-color:#cad8e6;}
QCheckBox::indicator:checked:disabled {background:#96adc9;}
QTableWidget {border:none;background:white;outline:none;selection-color:#174fa9;selection-background-color:#dfedff;gridline-color:transparent;}
QHeaderView::section {background:#f2f7fe;color:#4c6686;border:none;padding:8px 0;font-size:12px;font-weight:bold;}
QHeaderView::up-arrow {image:url("@assets/up.svg");width:14px;height:14px;}
QHeaderView::down-arrow {image:url("@assets/down.svg");width:14px;height:14px;}
QTableWidget#places::item {background:transparent;border:none;}
QLabel#guideAvatar {background:#ebf3ff;border:1px solid #d4e4fb;border-radius:13px;}
QLabel#guideAvatar[rare="true"] {background:#ffe19a;border:1px solid #e9bd55;}
QTableWidget#pets {selection-background-color:transparent;}
QTableWidget#pets::item {border:none;background:transparent;}
QTableWidget#pets::item:hover {background:#ccdef7;border-radius:12px;}
QScrollBar:vertical {width:8px;background:transparent;}
QScrollBar:horizontal {height:8px;background:transparent;}
QScrollBar::handle {background:#bdcfe5;border-radius:4px;min-height:24px;min-width:24px;}
QScrollBar::handle:hover {background:#87addb;}
QScrollBar::add-line, QScrollBar::sub-line {height:0px;width:0px;}
QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
QToolTip {color:white;background:#213d61;padding:5px;border:none;}
""".replace("@assets", ASSETS.as_posix())
