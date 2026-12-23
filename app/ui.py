"""What every page shares : paths, the house style, small widgets."""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHeaderView, QLabel, QMessageBox,
                               QTreeWidget)

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
# python.exe rather than pythonw.exe : Qt hides its console, and ffmpeg inherits it. From
# pythonw, ffmpeg would flash a black window for every clip.
PYTHON = Path(sys.executable).with_name("python.exe" if sys.platform == "win32"
                                        else Path(sys.executable).name)
GREY, WARN, BAD, GOOD = "#8e8e93", "#ffd60a", "#ff453a", "#32d74b"
# small dots that name Resolve's colors, muted : these pages sit next to a picture
DOTS = {"Blue": "#6f8fb5", "Cyan": "#6fa9ad", "Green": "#7a9f7a", "Yellow": "#b8a560",
        "Red": "#b06a66", "Pink": "#b5839b", "Purple": "#8f7fab", "Fuchsia": "#a8709b",
        "Rose": "#b58a8a", "Lavender": "#9a92b5", "Sky": "#8aa9bd", "Mint": "#8ab3a0",
        "Lemon": "#b5b07a", "Sand": "#a8987c", "Cocoa": "#86705f", "Cream": "#bdb7a5",
        "Orange": "#b8825a", "Apricot": "#bd9a70", "Lime": "#9aad68", "Olive": "#80804f",
        "Teal": "#5f9490", "Navy": "#5a6d94", "Violet": "#8a76a8", "Tan": "#ab9674",
        "Beige": "#b8ad98", "Brown": "#80654f", "Chocolate": "#6e5546"}


def caption(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "label")
    label.setWordWrap(True)
    return label


def row_name(text: str) -> QLabel:
    """A form label on the same line as its field."""
    label = caption(text)
    label.setWordWrap(False)
    label.setMinimumHeight(28)
    return label


def say(label: QLabel, text: str, color: str = GREY):
    label.setTextFormat(Qt.PlainText)            # clip and group names are not HTML
    label.setText(text)
    label.setStyleSheet(f"color: {color}; font-weight: 500;")


def confirm(parent, text: str) -> bool:
    box = question(parent, text)
    box.exec()
    return box.buttonRole(box.clickedButton()) == QMessageBox.AcceptRole


def question(parent, text: str) -> QMessageBox:
    box = QMessageBox(parent)
    box.setWindowTitle("Color Assistant")
    box.setTextFormat(Qt.PlainText)
    box.setText(text)
    yes = box.addButton("Oui", QMessageBox.AcceptRole)
    yes.setProperty("primary", True)
    box.setEscapeButton(box.addButton("Annuler", QMessageBox.RejectRole))
    box.setDefaultButton(yes)
    return box


def tell(text: str):
    box = QMessageBox()
    box.setWindowTitle("Color Assistant")
    box.setText(text)
    box.exec()


def plain_icon(pix: QPixmap) -> QIcon:
    """An icon Qt leaves alone : by default it tints the picture of a selected row blue."""
    icon = QIcon()
    for mode in (QIcon.Normal, QIcon.Selected, QIcon.Active, QIcon.Disabled):
        icon.addPixmap(pix, mode)
    return icon


def dot(color: str) -> QIcon:
    pix = QPixmap(16, 16)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(DOTS.get(color, GREY)))
    p.drawEllipse(4, 4, 8, 8)
    p.end()
    return plain_icon(pix)


def table(headers: list[str], widths: list[int], many: bool = False) -> QTreeWidget:
    t = QTreeWidget()
    t.setHeaderLabels(headers)
    t.setRootIsDecorated(False)
    t.setAllColumnsShowFocus(True)
    t.setSelectionMode(QAbstractItemView.ExtendedSelection if many
                       else QAbstractItemView.SingleSelection)
    t.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.header().setMinimumSectionSize(24)
    t.header().setSectionsMovable(False)
    t.header().setSectionResizeMode(QHeaderView.Interactive)
    t.header().setStretchLastSection(True)
    for n, w in enumerate(widths):
        t.setColumnWidth(n, w)
    return t


def mac_chrome(hwnd: int):
    for attr, value in ((20, 1), (33, 2), (35, 0x001E1C1C), (36, 0x00E7E5E5)):
        v = ctypes.c_int(value)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))


def make_app() -> QApplication:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    # Inter is not shipped here : use a sibling tool's copy, else the stylesheet's fallback
    for place in (HERE / "fonts", REPO.parent / "camdesk" / "fonts"):
        for f in place.glob("Inter-*.ttf"):
            QFontDatabase.addApplicationFont(str(f))
    font = QFont("Inter", 10)
    font.setFeature(QFont.Tag("tnum"), 1)
    app.setFont(font)
    app.setStyleSheet((HERE / "pro-mac.qss").read_text(encoding="utf-8")
                      + "\nQListWidget { background: transparent; border: 0; }"
                        "\nQTextBrowser { background: #2c2c2e; }"
                        "\nQListView::item { border-radius: 6px; }"
                        "\nQPushButton[tab=\"true\"] { border-color: transparent; }"
                        "\nQPushButton:checked { background: #3a3a3c; border-color: #636366; }"
                        "\nQPushButton:checkable:!checked { background: transparent; color: #8e8e93; }"
                        "\nQComboBox::down-arrow { width: 10px; height: 10px; image: url(%s); }"
                      % (HERE / "branding" / "chevron.svg").as_posix())
    app.setWindowIcon(QIcon(str(HERE / "branding" / "color-assistant-icon.ico")))
    return app
