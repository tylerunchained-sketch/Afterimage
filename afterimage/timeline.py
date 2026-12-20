"""Seek by page. Moving along the rail previews only times already inside the current scope."""
from PySide6.QtCore import QPoint, QSignalBlocker, Qt
from PySide6.QtWidgets import QSlider, QStyle, QStyleOptionSlider, QToolTip

from .library import stamp


def clock_range(page, *, compact=False):
    first, start, last, end = page
    a, b = (stamp(t).removeprefix("00:") for t in (start, end))
    if a[:-4] != b[:-4]:
        a, b = a[:-4], b[:-4]
    if first != last:
        return f"第 {first} 集 {a} → 第 {last} 集 {b}"
    return ("" if compact else f"第 {first} 集  ") + f"{a} – {b}"


class Timeline(QSlider):
    def __init__(self, seek):
        super().__init__(Qt.Horizontal)
        self.pages = []
        self.setTracking(False)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("按播放时间翻页")
        self.setPageStep(1)
        self.setFixedHeight(24)
        self.setStyleSheet("""
            QSlider::groove:horizontal {height:5px; background:#dce6eb; border-radius:2px;}
            QSlider::sub-page:horizontal {background:#178875; border-radius:2px;}
            QSlider::handle:horizontal {width:10px; margin:-5px 0; background:white;
                border:3px solid #087864; border-radius:7px;}
            QSlider::handle:horizontal:hover, QSlider::handle:horizontal:pressed,
            QSlider::handle:horizontal:focus {background:#a1f0d8; border-color:#04574a;}
        """)
        self.valueChanged.connect(seek)

    def display(self, pages, index=0):
        with QSignalBlocker(self):
            self.setSliderDown(False)
            self.pages = pages
            self.setRange(0, max(0, len(pages) - 1))
            self.setValue(index)
            self.setVisible(len(pages) > 1)
            self.setAccessibleDescription(clock_range(pages[index]) if pages else "")
        QToolTip.hideText()

    def _at(self, x):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        span = max(1, self.width() - handle.width())
        return QStyle.sliderValueFromPosition(0, self.maximum(), round(x - handle.width()/2), span)

    def _preview(self, event):
        if not self.pages:
            return
        index = self._at(event.position().x())
        if self.isSliderDown():
            self.setSliderPosition(index)
        pos = self.mapToGlobal(QPoint(round(event.position().x()), -50))
        QToolTip.showText(pos, f"{clock_range(self.pages[index])}    {index+1} / {len(self.pages)} 页", self)

    def mouseMoveEvent(self, event):
        self._preview(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.pages:
            self.setSliderDown(True)
            self._preview(event)
        else:
            event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            self.setSliderPosition(self._at(event.position().x()))
            self.setSliderDown(False)
            QToolTip.hideText()

    def leaveEvent(self, event):
        QToolTip.hideText()
        super().leaveEvent(event)
