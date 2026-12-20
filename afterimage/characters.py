"""User-confirmed references and exclusions. The dot belongs to one frame."""
import sqlite3

from PySide6.QtCore import QPointF, Qt, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QSizePolicy,
)

from . import annotations as user, library as lib
from .ui import box, button, combo, error, label, panel


def visibility_field(scope):
    field = QLineEdit()
    field.setPlaceholderText(scope.description())
    field.setToolTip("留空沿用本次观看范围。可填写更早的进度，如 3 表示看完第 3 集，3@12:30 表示第 3 集看到 12 分 30 秒。")
    field.setMaximumWidth(205)
    return field


def confirm_exclusion(parent, name, count, *, accepted=0):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("核对排除标记")
    dialog.setTextFormat(Qt.PlainText)
    if accepted:
        dialog.setText(f"确认 {accepted} 张是「{name}」，另将 {count} 张标为「不是 {name}」？")
    else:
        dialog.setText(f"将 {count} 张图中金圈所指的位置标为「不是 {name}」？")
    dialog.setInformativeText("只记录金圈所指的位置，其他图片保持原样。可在「角色参考 → 已排除」中逐条撤回。")
    save = dialog.addButton("确认保存" if accepted else "确认排除", QMessageBox.AcceptRole)
    dialog.setDefaultButton(dialog.addButton("取消", QMessageBox.RejectRole))
    dialog.exec()
    return dialog.clickedButton() == save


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
        self.page = page
        self.db, self.scope, self.frame = page.db, page.scope, frame
        self.ref = page.selected["ref"] if frame else None
        self.setWindowTitle("标记这一帧的角色" if frame else "角色参考图")
        self.photo = Frame(bool(frame))
        self.caption = label("", "small", True)
        self.gallery = QListWidget()
        self.gallery.setFixedWidth(238)
        self.gallery.setIconSize(QSize(94, 58))
        self.gallery.currentRowChanged.connect(self.select)
        self.name = combo()
        self.name.setEditable(True)
        self.name.setInsertPolicy(QComboBox.NoInsert)
        self.name.setMaximumWidth(215)
        self.name.lineEdit().setPlaceholderText("输入名字或从右侧选取")
        self.revoke = button("撤回这条标记", self.withdraw)
        if frame:
            self.photo.display(frame["path"])
            self.caption.setText("只标记金圈内的位置。可以为同一角色补充不同角度，其他画面不会自动命名。")
            self.visible_from = visibility_field(self.scope)
            self.exclude = button("不是此人…", lambda: self.save(exclude=True))
            controls = box(box(label("角色名"), self.name, button("保存标记", self.save, "primary"), self.exclude),
                           box(label("名字最早可见"), self.visible_from, None), vertical=True)
            title = "点击图中的人物、动物或其他角色"
            heading = label("已确认的参考图", "h2")
        else:
            title = "当前范围内的角色标记"
            controls = box(self.revoke, None, button("关闭", self.accept))
            heading = self.kind = combo([("已确认的参考图", False), ("已排除", True)])
            self.kind.currentIndexChanged.connect(self.populate)
        self.populate()
        body = panel(label(title, "h2"), self.photo, self.caption, controls)
        right = box(heading, self.gallery, vertical=True)
        layout = box(body, right, gap=14)
        layout.setContentsMargins(18, 18, 18, 18)
        self.setLayout(layout)
        self.resize(QSize(930, 570).boundedTo(self.screen().availableSize()))

    def populate(self):
        if self.page.scope != self.scope:
            self.reject()
            return
        excluded = self.frame is None and self.kind.currentData()
        self.gallery.clear()
        self.refs = []
        groups = user.gallery(self.db, self.scope, excluded=excluded)
        if self.frame:
            self.name.addItems(list(groups))
            self.name.setCurrentIndex(-1)
        for name, examples in groups.items():
            for entry in examples:
                self.refs.append(entry)
                pic = QPixmap(entry["path"])
                if not pic.isNull():
                    pic = pic.scaled(self.gallery.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                icon = QIcon(tagged(pic, (entry["x"], entry["y"])))
                stamp = lib.stamp(entry["at"])[:-4]
                title = f"不是 {name}" if excluded else name
                row = QListWidgetItem(icon, f'{title}\n第 {entry["episode"]} 集 · {stamp}')
                row.setToolTip(row.text())
                self.gallery.addItem(row)
        self.gallery.setEnabled(bool(self.refs))
        if not self.refs:
            self.gallery.addItem("还没有排除标记" if excluded else "还没有参考图")
        if not self.frame:
            self.revoke.setEnabled(bool(self.refs))
            if self.refs:
                self.gallery.setCurrentRow(0)
            else:
                self.photo.display("")
                self.caption.setText("排除只记录明确指出的角色和位置。" if excluded else
                                     "选择一条画面记录，点击关键帧旁的「标角色」添加参考图。")

    def select(self, index):
        if not 0 <= index < len(self.refs):
            return
        row = self.refs[index]
        if self.frame:
            self.name.setCurrentText(row["name"])
        else:
            self.photo.display(row["path"], (row["x"], row["y"]))
            title = f'不是 {row["name"]}' if row.get("excluded") else row["name"]
            boundary = type(self.scope)(self.scope.title, *row["requires"]).description()
            self.caption.setText(f'{title}   ·   第 {row["episode"]} 集   ·   {lib.stamp(row["at"])}\n'
                                 f'最早可见 · {boundary}')

    def save(self, *, exclude=False):
        from . import portraits
        if self.photo.point is None:
            self.caption.setText("请点一下要标记的角色，金色圆圈会标出所选位置。")
            return
        name = self.name.currentText().strip()
        if not name:
            self.caption.setText("请先填写角色名。")
            self.name.setFocus()
            return
        try:
            visible = self.visible_from.text().strip()
            user.visibility(self.scope, visible)
            if exclude and not confirm_exclusion(self, name, 1):
                return
            selected = self.page.selected
            if self.page.scope != self.scope or not selected or selected["ref"] != self.ref:
                raise ValueError("观看范围或画面已变化，请重新打开。")
            portraits.picture(self.db, self.scope, {**selected, "at": self.frame["at"]})
            user.mark(self.db, self.scope, self.ref, name, self.frame["at"], *self.photo.point,
                      visible_from=visible, exclude=exclude)
            self.accept()
        except (OSError, ValueError, sqlite3.Error) as exc:
            error(self, exc)

    def withdraw(self):
        index = self.gallery.currentRow()
        if not 0 <= index < len(self.refs):
            return
        row = self.refs[index]
        try:
            if self.page.scope != self.scope:
                raise ValueError("观看范围已变化，请重新打开。")
            user.withdraw(self.db, self.scope, row["ref"], row["key"])
            self.accept()
        except (OSError, ValueError, sqlite3.Error) as exc:
            error(self, exc)
