"""Small shared widgets for the Windows desktop."""
from contextlib import suppress

from PySide6.QtCore import Qt, QObject, QRunnable, QThreadPool, Signal, Slot, QRectF, QPointF
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QLayout,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
                               QAbstractItemView, QVBoxLayout)

STYLE = """
* {font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size: 14px; color:#19283c;}
QMainWindow, QDialog, QWidget#page {background:#f4f6f8;}
QLabel {background:transparent;}
QLabel#title {font-size:26px; font-weight:700; letter-spacing:1px;}
QLabel#h2 {font-size:17px; font-weight:600;}
QLabel#muted {color:#617084;font-size:13px;}
QLabel#small {font-size:12px; color:#637287;}
QLabel#number {font-family:'Segoe UI';font-size:30px;font-weight:600;color:#087663;}
QFrame#panel {background:white; border:1px solid #e0e5eb; border-radius:12px;}
QFrame#rail {background:#17283a;}
#rail QLabel {color:#e7eef3;}
#rail QLabel#brand {font-family:'Segoe UI';font-size:21px;font-weight:600;letter-spacing:0.1px;}
#rail QLabel#small {font-size:12px;color:#a6b9c8;}
#rail QPushButton {text-align:left;background:transparent;border:0;color:#c3d3df;font-size:15px;
                   padding:11px 14px;border-radius:8px;}
#rail QPushButton:hover {background:#20384a;color:white;}
#rail QPushButton:checked {background:#244c52;color:#a1f0d8;font-weight:600;}
#rail QPushButton#hint {color:#ffdb96;background:#373a3c;border-left:3px solid #d4a962;font-size:14px;}
#rail QPushButton#hint:hover {color:#ffebc3;background:#474646;}
#rail QCheckBox {color:#bfd0dd;font-size:13px;}
#rail QFrame#line {background:#314455;max-height:1px;}
QPushButton {border:1px solid #d6dee6;background:#fff;border-radius:7px;
             padding:7px 14px;font-weight:500;min-height:19px;}
QPushButton:hover {background:#f2f7f7;border-color:#99b9b4;}
QPushButton:pressed {background:#ddeeea;}
QPushButton:focus {border-color:#248677;}
QPushButton#primary {color:#fff;background:#087864;border:1px solid #087864;font-weight:600;}
QPushButton#primary:hover {background:#056653;}
QPushButton#link {border:1px solid transparent;color:#087864;background:transparent;padding:6px 9px;}
QPushButton#link:hover {background:#e2f2ee;}
QPushButton#suggestion {background:#fff3d8;color:#814b0b;border-color:#f1d49b;font-size:13px;font-weight:600;padding:5px 11px;}
QPushButton#suggestion:hover {background:#ffe6ac;border-color:#d6a249;}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#link:disabled {background:#edf1f3;color:#8997a7;border-color:#e1e7eb;}
QLineEdit,QSpinBox,QComboBox,QPlainTextEdit,QListWidget,QTextBrowser,QTextEdit {
    padding:7px 10px; border:1px solid #d6dee6; background:white; border-radius:6px; selection-background-color:#126d62;}
QLineEdit#clipTime {padding:7px 2px;font-family:'Segoe UI';font-size:12px;min-width:90px;}
QListWidget#sourceFrames {background:#15232f;color:#eef6fa;padding:7px;border:0;border-radius:0;}
QListWidget#sourceFrames::item:hover {background:#25394a;}
QListWidget#sourceFrames::item:selected {color:white;background:#126d62;}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus,QPlainTextEdit:focus {border:1px solid #329781;}
QComboBox {min-height:20px;padding-right:18px;}
QComboBox QAbstractItemView,QMenu {padding:5px; background:white;border:1px solid #d4dfe5;selection-background-color:#deefec;selection-color:#075f52;}
QMenu::item {padding:7px 21px 7px 12px;border-radius:4px;}
QMenu::item:selected {background:#deefec;}
QMenu::separator {background:#e3e8eb;height:1px;margin:4px;}
QTableWidget {background:white;gridline-color:#edf0f4;border:0;selection-background-color:#ddf3ed;
              selection-color:#0f4f47;outline:0;}
QTableWidget::item {border:0;border-bottom:1px solid #edf0f4;padding:3px 7px;}
QTableWidget::item:hover {background:#edf8f5;}
QTableWidget::item:selected {background:#ddf3ed;color:#114d46;}
QHeaderView::section {background:#f6f8fa;color:#58687a;font-size:13px;font-weight:500;
                     padding:8px 7px;border:0;border-bottom:1px solid #e2e8ed;}
QHeaderView {border:0;background:#f6f8fa;}
QProgressBar {background:#e7edee;border:0;border-radius:4px;height:8px;max-height:8px;min-height:8px;}
QProgressBar::chunk {background:#12927a;border-radius:4px;}
QTabWidget::pane {background:white;border:1px solid #e0e5eb;border-radius:7px;}
QTabBar::tab {background:#edf1f4;color:#647084;padding:10px 18px;}
QTabBar::tab:selected {background:white;color:#087864;border-bottom:2px solid #087864;}
QCheckBox {spacing:7px;}
QSplitter::handle {background:transparent;}
QScrollArea {background:transparent;border:0;}
QToolTip {background:#18283b;color:white;border:0;padding:5px;}
"""


def icon(name, color="#cbdae7", size=22):
    """Vector line icons drawn at 2x for high-DPI displays."""
    pix = QPixmap(size * 2, size * 2)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 24, size / 24)
    pen = QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)

    def line(x, y, a, b):
        p.drawLine(QPointF(x, y), QPointF(a, b))

    def rect(x, y, w, h, r=2):
        p.drawRoundedRect(QRectF(x, y, w, h), r, r)

    if name == "brand":
        p.setPen(Qt.NoPen)
        for x, y, fill in ((1, 6, "#409b91"), (4, 4, "#67cebb"), (7, 2, "#a4f4d8")):
            p.setBrush(QColor(fill))
            rect(x, y, 16, 16, 4)
        p.setPen(QPen(QColor("#174e4e"), 2.1, Qt.SolidLine, Qt.RoundCap))
        line(11.7, 13, 15, 6.8)
        line(15, 6.8, 18.4, 13)
        line(13.4, 11.4, 16.6, 11.4)
    elif name == "queue":
        for y in (5, 12, 19):
            line(3, y, 5, y)
            line(9, y, 21, y)
    elif name == "library":
        rect(3, 4, 18, 16)
        line(8, 4, 8, 20)
        line(3, 9, 8, 9)
        line(3, 15, 8, 15)
        line(12, 10, 12, 14)
        line(12, 14, 16, 12)
        line(16, 12, 12, 10)
    elif name == "models":
        for y, x in ((5, 9), (12, 16), (19, 7)):
            line(3, y, x - 2, y)
            line(x + 2, y, 21, y)
            p.drawEllipse(QPointF(x, y), 2, 2)
    elif name == "plus":
        line(4, 12, 20, 12)
        line(12, 4, 12, 20)
    elif name == "play":
        line(6, 4, 6, 20)
        line(6, 4, 19, 12)
        line(6, 20, 19, 12)
    elif name == "pause":
        line(8, 5, 8, 19)
        line(16, 5, 16, 19)
    elif name == "quit":
        line(12, 2, 12, 11)
        p.drawArc(QRectF(3, 4, 18, 18), 130 * 16, 280 * 16)
    elif name == "folder":
        rect(2, 6, 20, 15)
        line(3, 6, 3, 3)
        line(3, 3, 9, 3)
        line(9, 3, 12, 6)
        line(8, 13, 16, 13)
        line(12, 9, 12, 17)
    p.end()
    return QIcon(pix)


def label(text="", role="", wrap=False):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(role)
    w.setWordWrap(wrap)
    return w


def button(text, click=None, role="", symbol=None):
    w = QPushButton(text)
    w.setObjectName(role)
    w.setCursor(Qt.PointingHandCursor)
    w.setAutoDefault(False)
    if symbol:
        w.setIcon(icon(symbol, "white" if role == "primary" else "#36546a"))
    if click:
        w.clicked.connect(lambda checked=False: click())
    return w


def combo(items=()):
    w = QComboBox()
    for name, value in items:
        w.addItem(name, value)
    return w


def box(*items, vertical=False, gap=10):
    layout = QVBoxLayout() if vertical else QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, QLayout):
            layout.addLayout(item)
        else:
            layout.addWidget(item)
    return layout


def panel(*items, margin=18, gap=12):
    frame = QFrame()
    frame.setObjectName("panel")
    layout = box(*items, vertical=True, gap=gap)
    layout.setContentsMargins(margin, margin, margin, margin)
    frame.setLayout(layout)
    return frame


def table(headers, widths, height=46):
    view = QTableWidget(0, len(headers))
    view.setHorizontalHeaderLabels(headers)
    view.setShowGrid(False)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(height)
    view.setSelectionBehavior(QAbstractItemView.SelectRows)
    view.setSelectionMode(QAbstractItemView.SingleSelection)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    header = view.horizontalHeader()
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    for col, width in enumerate(widths):
        if width:
            view.setColumnWidth(col, width)
        else:
            header.setSectionResizeMode(col, QHeaderView.Stretch)
    return view


def cell(view, row, col, text, *, data=None, tip="", color=None):
    w = QTableWidgetItem(str(text))
    w.setData(Qt.UserRole, data)
    w.setToolTip(tip or str(text))
    if color:
        w.setForeground(QColor(color))
    view.setItem(row, col, w)
    return w


def format_time(seconds):
    if seconds is None:
        return "估算中"
    h, rest = divmod(round(seconds), 3600)
    m, s = divmod(rest, 60)
    if h:
        return f"{h} 小时 {m} 分"
    return f"{m} 分 {s} 秒" if m else f"{s} 秒"


def error(parent, exc):
    dialog = QMessageBox(QMessageBox.Warning, "Afterimage", "", QMessageBox.Ok, parent)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setText(str(exc) or type(exc).__name__)
    dialog.exec()


class _Signals(QObject):
    complete = Signal(object, object)

    def __init__(self, parent, success, finished):
        super().__init__(parent)
        self.success = success
        self.finished = finished
        self.complete.connect(self.receive, Qt.QueuedConnection)

    @Slot(object, object)
    def receive(self, value, failure):
        try:
            if self.finished:
                self.finished()
            if failure is not None:
                error(self.parent(), failure)
            else:
                self.success(value)
        except Exception as exc:
            error(self.parent(), exc)
        finally:
            self.deleteLater()


class _Task(QRunnable):
    def __init__(self, work, signals):
        super().__init__()
        self.work, self.signals = work, signals

    def run(self):
        try:
            result, failure = self.work(), None
        except Exception as exc:
            result, failure = None, exc
        # The receiving window may have closed while the task was running.
        with suppress(RuntimeError):
            self.signals.complete.emit(result, failure)


def background(parent, work, success, finished=None):
    QThreadPool.globalInstance().start(_Task(work, _Signals(parent, success, finished)))


def app_style(app):
    app.setApplicationName("Afterimage")
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    palette = app.style().standardPalette()
    for role, color in ((QPalette.Window, "#f4f6f8"), (QPalette.Base, "#ffffff"),
                        (QPalette.Button, "#f6f8fa"), (QPalette.Text, "#19283c"),
                        (QPalette.ButtonText, "#19283c"), (QPalette.WindowText, "#19283c"),
                        (QPalette.Highlight, "#087864"), (QPalette.HighlightedText, "#ffffff"),
                        (QPalette.PlaceholderText, "#788596")):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon("brand", size=64))
