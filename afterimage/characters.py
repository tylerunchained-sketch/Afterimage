"""Optional, user-confirmed reference pictures. The dot belongs to one frame."""
from PySide6.QtCore import QPointF, Qt, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy

from . import annotations as user, library as lib
from .ui import box, button, combo, error, label, panel


def visibility_field(scope):
    field = QLineEdit()
    field.setPlaceholderText(scope.description())
    field.setToolTip("留空沿用本次观看范围。可填写更早的进度，如 3 表示看完第 3 集，3@12:30 表示第 3 集看到 12 分 30 秒。")
    field.setMaximumWidth(205)
    return field


def tagged(pixmap, point):
    pix = pixmap.copy()
    if point and not pix.isNull():
        at = QPointF(point[0]*pix.width(), point[1]*pix.height())
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        radius = max(5., pix.width()*.018)
        for width, color in ((5, "#122434"), (3, "#ffda75")):
            painter.setPen(QPen(QColor(color), width))
            painter.drawEllipse(at, radius, radius)
        painter.end()
    return pix


class Frame(QLabel):
    picked = Signal(object)

    def __init__(self, picking):
        super().__init__()
        self.image = QPixmap()
        self.point = None
        self.picking = picking
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.setMinimumSize(340, 200)
        self.setStyleSheet("background:#142231;color:white;border-radius:7px;")
        if picking:
            self.setCursor(Qt.CrossCursor)

    def display(self, path, point=None):
        self.image, self.point = QPixmap(path), point
        self.redraw()

    def redraw(self):
        if self.image.isNull():
            self.setText("暂无可用图片")
        else:
            pix = self.image.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.setPixmap(tagged(pix, self.point))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.redraw()

    def mousePressEvent(self, event):
        if not self.picking or self.image.isNull() or event.button() != Qt.LeftButton:
            return
        pix = self.pixmap()
        pos = event.position()
        x = .5 + (pos.x() - self.width()/2) / pix.width()
        y = .5 + (pos.y() - self.height()/2) / pix.height()
        if 0 <= x <= 1 and 0 <= y <= 1:
            self.point = round(x, 6), round(y, 6)
            self.redraw()
            self.picked.emit(self.point)


class Characters(QDialog):
    def __init__(self, page, frame=None):
        super().__init__(page)
        self.db, self.scope, self.frame = page.db, page.scope, frame
        self.ref = page.selected["ref"] if frame else None
        self.setWindowTitle("标记这一帧的角色" if frame else "角色参考图")
        self.photo = Frame(bool(frame))
        self.caption = label("", "small", True)
        self.gallery = QListWidget()
        self.gallery.setFixedWidth(238)
        self.gallery.setIconSize(QSize(94, 58))
        self.gallery.currentRowChanged.connect(self.select)
        self.refs = []
        groups = user.gallery(self.db, self.scope)
        self.name = combo()
        self.name.setEditable(True)
        self.name.addItems(list(groups))
        self.name.setCurrentIndex(-1)
        self.name.lineEdit().setPlaceholderText("输入名字或从右侧选取")
        for name, examples in groups.items():
            for entry in examples:
                self.refs.append(entry)
                pic = QPixmap(entry["path"])
                if not pic.isNull():
                    pic = pic.scaled(self.gallery.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                icon = QIcon(tagged(pic, (entry["x"], entry["y"])))
                stamp = lib.stamp(entry["at"])[:-4]
                row = QListWidgetItem(icon, f'{name}\n第 {entry["episode"]} 集 · {stamp}')
                row.setToolTip(row.text())
                self.gallery.addItem(row)
        if not self.refs:
            self.gallery.addItem("还没有参考图")
            self.gallery.setEnabled(False)
        self.revoke = button("撤回这条标记", self.withdraw)
        if frame:
            self.photo.display(frame["path"])
            self.caption.setText("只标记图上这一处。可以为同一角色补充不同角度，不会给其他画面自动命名。")
            self.visible_from = visibility_field(self.scope)
            controls = box(box(label("角色名"), self.name, button("保存标记", self.save, "primary")),
                           box(label("名字最早可见"), self.visible_from,
                               label("可填写更早的集数或集数@时间", "small"), None), vertical=True)
            title = "点击图中的人物、动物或其他角色"
        else:
            title = "当前范围内的角色参考图"
            self.revoke.setEnabled(bool(self.refs))
            self.gallery.setCurrentRow(0)
            if not self.refs:
                self.caption.setText("选择一条画面记录，点击关键帧旁的「标角色」添加参考图。")
            controls = box(self.revoke, None, button("关闭", self.accept))
        body = panel(label(title, "h2"), self.photo, self.caption, controls)
        right = box(label("已确认的参考图", "h2"), self.gallery, vertical=True)
        layout = box(body, right, gap=14)
        layout.setContentsMargins(18, 18, 18, 18)
        self.setLayout(layout)
        self.resize(930, 570)

    def select(self, index):
        if not 0 <= index < len(self.refs):
            return
        row = self.refs[index]
        if self.frame:
            self.name.setCurrentText(row["name"])
        else:
            self.photo.display(row["path"], (row["x"], row["y"]))
            self.caption.setText(f'{row["name"]}   ·   第 {row["episode"]} 集   ·   {lib.stamp(row["at"])}')

    def save(self):
        if self.photo.point is None:
            self.caption.setText("请点一下要标记的角色，金色圆圈会标出所选位置。")
            return
        try:
            user.mark(self.db, self.scope, self.ref, self.name.currentText(),
                      self.frame["at"], *self.photo.point, visible_from=self.visible_from.text().strip())
            self.accept()
        except ValueError as exc:
            error(self, exc)

    def withdraw(self):
        row = self.refs[self.gallery.currentRow()]
        try:
            user.withdraw(self.db, self.scope, row["ref"], row["key"])
            self.accept()
        except ValueError as exc:
            error(self, exc)
