"""Optional portrait browser. Checking a picture is separate from looking at it."""
import sqlite3
from contextlib import closing
from io import BytesIO

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
)

from . import annotations as user
from . import library as lib
from . import portraits
from .characters import Frame, tagged, visibility_field
from .ui import background, box, button, combo, error, label, panel

PAGE = 12


def _page(home, scope, params):
    with closing(lib.connect(home, readonly=True)) as db:
        result = portraits.find(db, scope, limit=PAGE, **params)
        pictures = []
        for item in result["items"]:
            try:
                pic = portraits.picture(db, scope, item)
                w, h = pic.size
                a, b, c, d = item["box"]
                pad = max((c-a)*w, (d-b)*h)*.15
                icon = pic.crop((max(0, a*w-pad), max(0, b*h-pad), min(w, c*w+pad), min(h, d*h+pad)))
                icon.thumbnail((112, 84))
                buf, thumb = BytesIO(), BytesIO()
                pic.save(buf, "PNG")
                icon.save(thumb, "PNG")
                pictures.append((buf.getvalue(), thumb.getvalue()))
            except (OSError, ValueError):
                pictures.append(None)
        return result, pictures


class PortraitBrowser(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.setWindowTitle("认识角色")
        self.page, self.scope = page, page.scope
        self.home = lib.home_of(page.db)
        self.offset, self.changed, self.jump = 0, False, None
        self.items, self.pictures = [], []
        self.gallery = combo([("浏览未标记画面", None)])
        self.name = combo()
        self.name.setEditable(True)
        self.name.setInsertPolicy(QComboBox.NoInsert)
        self.name.lineEdit().setPlaceholderText("输入名字或选已有名字")
        for name in user.gallery(page.db, self.scope):
            self.gallery.addItem("找相似图 · " + name, name)
            self.name.addItem(name)
        self.name.setCurrentIndex(-1)
        self.gallery.setMaximumWidth(235)
        self.name.setMinimumWidth(155)
        self.name.setMaximumWidth(230)
        self.cue = QLineEdit()
        self.cue.setPlaceholderText("字幕中的称呼")
        self.words = QLineEdit()
        self.words.setPlaceholderText("动作或画面特征")
        for control in (self.cue, self.words):
            control.setClearButtonEnabled(True)
            control.returnPressed.connect(self.search)
        self.wider = QCheckBox("扩大范围")
        self.wider.setToolTip("按参考图查找时，额外列出相似依据较弱的图片")
        self.wider.setEnabled(False)
        self.gallery.activated.connect(self.mode)
        self.go = button("查找", self.search, "primary")
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setMovement(QListView.Static)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setIconSize(QSize(112, 84))
        self.grid.setGridSize(QSize(146, 118))
        self.grid.setMinimumWidth(362)
        self.grid.currentRowChanged.connect(self.preview)
        self.grid.itemChanged.connect(self.update_count)
        self.back = button("上一页", lambda: self.load(self.offset-PAGE), "link")
        self.next = button("下一页", lambda: self.load(self.offset+PAGE), "link")
        self.status = label("", "muted", True)
        self.photo = Frame(True)
        self.photo.picked.connect(self.reposition)
        self.photo.setToolTip("点击图中其他位置可调整金圈并勾选本图。确认后才会记住。")
        self.caption = label("", "muted", True)
        self.caption.setMinimumHeight(45)
        self.visible_from = visibility_field(self.scope)
        self.save = button("确认勾选", self.confirm, "primary")
        self.open = button("回看这一刻", self.locate)
        self.note = label("只勾选同一个角色。点击大图可调整位置并勾选，换页前确认名字。", "small", True)
        filters = box(self.gallery, self.cue, self.words, self.wider, self.go)
        left = panel(box(label("候选画面", "h2"), None, self.back, self.next), self.grid, self.status, margin=12)
        right = panel(box(label("核对位置", "h2"), None, self.open), self.photo, self.caption,
                      box(label("角色名"), self.name, None, self.save),
                      box(label("名字最早可见"), self.visible_from, None), self.note, margin=14)
        body = box(left, right)
        body.setStretch(0, 5)
        body.setStretch(1, 4)
        layout = box(filters, body, vertical=True)
        layout.setContentsMargins(16, 16, 16, 16)
        self.setLayout(layout)
        self.resize(1080, 670)
        self.search()

    def mode(self):
        name = self.gallery.currentData()
        self.wider.setEnabled(bool(name))
        if not name:
            self.wider.setChecked(False)
        self.name.setCurrentText(name or "")
        self.search()

    def search(self):
        self.load(0)

    def load(self, offset):
        if not self.go.isEnabled():
            return
        try:
            filters = self.page.time_filters()
        except ValueError as exc:
            error(self, exc)
            return
        params = {**filters, "offset": offset, "name": self.gallery.currentData(),
                  "wider": self.wider.isChecked(), "cue": self.cue.text().strip() or None,
                  "words": self.words.text().strip() or None}
        self.offset = offset
        self.grid.clear()
        self.items, self.pictures = [], []
        self.preview(-1)
        self.status.setText("正在查找已保存的图片…")
        for control in (self.go, self.back, self.next, self.gallery, self.save):
            control.setEnabled(False)
        home, scope = self.home, self.scope

        def ready():
            self.go.setEnabled(True)
            self.gallery.setEnabled(True)
            self.status.clear()

        background(self, lambda: _page(home, scope, params), self.show_results, ready)

    def show_results(self, data):
        if self.page.scope != self.scope:
            self.reject()
            return
        result, self.pictures = data
        self.items = result["items"]
        for row, pictures in zip(self.items, self.pictures, strict=True):
            pix = QPixmap()
            if pictures:
                pix.loadFromData(pictures[1])
            icon = QIcon(pix)
            if pictures:
                icon.addPixmap(pix, QIcon.Selected)
            entry = QListWidgetItem(icon, f'{row["episode"]} · {lib.stamp(row["at"])[:-4]}')
            if pictures:
                entry.setCheckState(Qt.Unchecked)
            else:
                entry.setFlags(Qt.NoItemFlags)
                entry.setText("图片离线")
            self.grid.addItem(entry)
        self.back.setEnabled(self.offset > 0)
        self.next.setEnabled(result["next_offset"] is not None)
        self.grid.setCurrentRow(next((i for i, p in enumerate(self.pictures) if p), -1))
        text = f'索引覆盖 {result["indexed"]} / {result["frames"]} 张取样图'
        if not result["frames"]:
            text = "所选范围内没有可用取样图。"
        elif result["damaged"]:
            text += "。有外观数据损坏，请让本地 Agent 重新运行 index-portraits 修复。"
        elif not result["indexed"]:
            text = "还没有外观索引。请让本地 Agent 为这部作品运行 index-portraits。手动标角色仍可用。"
        elif result.get("references") == 0:
            text = "没有可用参考。请在清晰的头部内标记，并检查参考图是否已建立索引。"
        elif not self.items:
            text += "。没有匹配，可去掉检索词或换一张参考图。"
        elif not all(self.pictures):
            text += "。部分图片不可读，请检查资料盘。"
        else:
            text += "。这是相似或邻近画面，身份待确认。"
        self.status.setText(text)
        self.update_count()

    def preview(self, i):
        self.photo.image = QPixmap()
        self.photo.point = None
        self.caption.clear()
        self.caption.setToolTip("")
        valid = 0 <= i < len(self.items) and bool(self.pictures[i])
        self.open.setEnabled(valid)
        if valid:
            row = self.items[i]
            self.photo.image.loadFromData(self.pictures[i][0])
            self.photo.point = row["point"]
            hint = "相似依据较弱" if row["status"] == "weak" else "待确认"
            guide = "金圈没对准？点击图中想记住的位置，确认后才会保存。"
            if row.get("adjusted"):
                hint = "已调整位置"
            if subtitle := row.get("subtitle"):
                source = "听写" if subtitle.get("source") == "asr" else "字幕"
                text = subtitle["text"]
                guide = f"附近{source}可能指向画外  ·  " + (text[:40] + "…" if len(text) > 40 else text)
                self.caption.setToolTip(f'{lib.stamp(subtitle["start"])}  {text}')
            self.caption.setText(f'第 {row["episode"]} 集  ·  {lib.stamp(row["at"])}  ·  {hint}\n{guide}')
        self.photo.redraw()

    def reposition(self, point):
        i = self.grid.currentRow()
        if not 0 <= i < len(self.items) or not self.pictures[i]:
            return
        self.items[i] = {**self.items[i], "point": point, "adjusted": True}
        entry = self.grid.item(i)
        # The original face crop may belong to someone else after a new click.
        thumb = self.photo.image.scaled(self.grid.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        icon = QIcon(tagged(thumb, point))
        entry.setIcon(icon)
        entry.setCheckState(Qt.Checked)
        self.preview(i)

    def checked(self):
        return [i for i in range(self.grid.count()) if self.grid.item(i).checkState() == Qt.Checked]

    def update_count(self):
        n = len(self.checked())
        self.save.setEnabled(n > 0)
        self.save.setText(f"确认 {n} 张" if n else "确认勾选")

    def confirm(self):
        name = self.name.currentText().strip()
        if not name:
            self.name.setFocus()
            self.note.setText("请先填写角色名。")
            return
        saved = 0
        try:
            for i in self.checked():
                if self.page.scope != self.scope:
                    raise ValueError("观看范围已变化，请重新打开。")
                row = self.items[i]
                portraits.picture(self.page.db, self.scope, row)
                user.mark(self.page.db, self.scope, row["ref"], name, row["at"], *row["point"],
                          visible_from=self.visible_from.text().strip())
                self.changed = True
                saved += 1
                self.grid.item(i).setCheckState(Qt.Unchecked)
                if self.gallery.findData(name) < 0:
                    self.gallery.addItem("找相似图 · " + name, name)
                    self.name.addItem(name)
        except (OSError, ValueError, sqlite3.Error) as exc:
            error(self, f"已保存 {saved} 张，其余未保存。{exc}")
            return
        self.note.setText(f"已确认 {saved} 张。可在「角色参考」逐条撤回。")
        self.name.setCurrentIndex(-1)
        if self.gallery.currentData():
            self.name.setCurrentText(self.gallery.currentData())
        self.search()

    def locate(self):
        if self.page.scope == self.scope and self.grid.currentRow() >= 0:
            self.jump = self.items[self.grid.currentRow()]
            self.accept()
