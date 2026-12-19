"""Review the detected episode order, tracks and missing-subtitle decisions before queuing."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFileDialog, QFormLayout, QLineEdit,
                               QListWidget, QListWidgetItem, QSpinBox, QVBoxLayout)

from . import library as lib, media
from .ui import box, button, cell, combo, error, label, panel, table


def scan(paths):
    rows, errors = [], []
    for path in media.videos(paths):
        try:
            info = media.inspect(path)
            title, ep = media.identify(path)
            rows.append(dict(path=str(path), title=title, ep=ep, mode="standard", info=info,
                             track=info["track"], subs=info["subs"].copy()))
        except Exception as exc:
            errors.append(f"{path.name} · {exc}")
    return rows, errors


def editable(db, mid):
    row = lib.medium(db, mid)
    return {**row, "info": json.loads(row["info"]), "subs": json.loads(row["subs"])}


class ImportDialog(QDialog):
    def __init__(self, parent, rows, extra_subs=()):
        super().__init__(parent)
        self.rows = rows
        self.current = -1
        self.editing = "id" in rows[0]
        self.setWindowTitle("修改条目" if self.editing else "导入影片")
        self.setAcceptDrops(True)
        self.resize(990 if len(rows) > 1 else 620, 660)
        self.list = table(["作品", "集", "字幕"], [0, 54, 94])
        self.list.setMinimumWidth(320)
        self.list.setRowCount(len(rows))
        for i in range(len(rows)):
            self.draw_row(i)
        self.list.currentCellChanged.connect(self.select)
        self.list.setVisible(len(rows) > 1)
        self.file = label("", "muted", True)
        self.file.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.title = QLineEdit()
        self.ep = QSpinBox()
        self.ep.setRange(0, 999999)
        self.mode = combo([(lib.LABELS[m], m) for m in lib.MODES])
        self.track = combo()
        self.policy = combo([("使用下方字幕", "text"), ("标记缺失，继续分析", "missing"),
                             ("从原声听写", "asr"), ("暂不决定，等待补选", "wait")])
        self.policy.currentIndexChanged.connect(self.policy_changed)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.addRow("作品名", self.title)
        form.addRow("集数", box(self.ep, label("分析档位"), self.mode))
        form.addRow("音轨", self.track)
        form.addRow("字幕", self.policy)
        self.subs = QListWidget()
        self.subs.setSelectionMode(QAbstractItemView.NoSelection)
        self.subs.itemChanged.connect(self.checked)
        self.subs.setMinimumHeight(94)
        self.hint = label("", "muted", True)
        self.policy_note = label("", "muted", True)
        add = button("补选字幕…", self.attach, "link")
        self.batch = button("应用到本批…", self.apply_batch)
        self.batch.setVisible(len(rows) > 1)
        editor = panel(self.file, form, self.hint, box(label("选择字幕，可同时保留原文和译文", "small"), None, add),
                       self.subs, self.policy_note)
        editor.setMinimumWidth(470)
        self.notice = label("仅加入队列，点击开始后才处理。" if not self.editing else "修改轨道只重做受影响的层。", "muted")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(15)
        layout.addWidget(label("修改条目" if self.editing else f"核对影片 · {len(rows)} 项", "h2"))
        layout.addLayout(box(self.list, editor, gap=16), 1)
        layout.addLayout(box(self.notice, None, self.batch, button("取消", self.reject),
                             button("保存" if self.editing else "加入队列", self.accept, "primary")))
        self.list.setCurrentCell(0, 0)
        if extra_subs:
            self.add_subs(extra_subs)

    def draw_row(self, index):
        row = self.rows[index]
        sources = row["subs"]
        sub = "待选" if not sources else "听写" if sources == lib.ASR else "缺失" if sources == lib.SKIP else f"{len(sources)} 条"
        cell(self.list, index, 0, row["title"], tip=row["path"])
        cell(self.list, index, 1, row["ep"])
        cell(self.list, index, 2, sub, color="#a56517" if not sources else None)

    def checked(self, item):
        if item.checkState() == Qt.Checked:
            self.policy.setCurrentIndex(0)

    def policy_changed(self):
        mode = self.policy.currentData()
        self.subs.setEnabled(mode in ("text", "wait"))
        self.policy_note.setText({
            "text": "勾选所需的内嵌或外挂文本字幕，也可将字幕文件拖入这里。",
            "asr": "将根据原声生成单独的听写记录。可能听错，不会冒充原文字幕。",
            "wait": "这部影片会等待选择。可补选字幕、标记缺失继续，或明确选择原声听写。",
            "missing": "不生成听写。仍会分析可用的画面和声音，以后可以补字幕。"
        }.get(mode, ""))

    def save_current(self):
        if self.current < 0:
            return
        row = self.rows[self.current]
        selected = [self.subs.item(i).data(Qt.UserRole) for i in range(self.subs.count())
                    if self.subs.item(i).checkState() == Qt.Checked]
        subs = {"asr": lib.ASR, "missing": lib.SKIP, "wait": [], "text": selected}[self.policy.currentData()]
        row.update(title=self.title.text().strip(), ep=self.ep.value(), track=self.track.currentData(),
                   mode=self.mode.currentData(), subs=subs)
        self.draw_row(self.current)

    def select(self, index, *_):
        if index < 0 or index == self.current:
            return
        self.save_current()
        self.current = index
        row = self.rows[index]
        info = row["info"]
        self.title.setText(row["title"])
        self.ep.setValue(row["ep"])
        self.mode.setCurrentIndex(self.mode.findData(row["mode"]))
        self.file.setText(Path(row["path"]).name)
        self.file.setToolTip(row["path"])
        self.track.clear()
        for track, name in info["audio"].items():
            self.track.addItem(name, track)
        if not self.track.count():
            self.track.addItem("无音轨", None)
        else:
            self.track.setCurrentIndex(self.track.findData(row["track"]))
        self.policy.model().item(2).setEnabled(bool(info["audio"]))
        sources = row["subs"]
        self.subs.blockSignals(True)
        self.subs.clear()
        options = {**info["subtitles"]}
        if sources not in (lib.ASR, lib.SKIP):
            for source in sources:
                options.setdefault(source, Path(source).name)
        for source, name in options.items():
            self.add_option(source, name, source in sources)
        self.subs.blockSignals(False)
        self.policy.setCurrentIndex(1 if sources == lib.SKIP else 2 if sources == lib.ASR else 0 if sources else 3)
        self.policy_changed()
        self.hint.setText(f'{info["size"]}    {lib.stamp(info["duration"])}' +
                          (f'    {len(info["images"])} 条图形字幕，需另选文本或听写' if info["images"] else ""))

    def add_option(self, source, name, selected):
        item = QListWidgetItem(name)
        item.setData(Qt.UserRole, source)
        item.setToolTip(source)
        item.setCheckState(Qt.Checked if selected else Qt.Unchecked)
        self.subs.addItem(item)

    def attach(self):
        files, _ = QFileDialog.getOpenFileNames(self, "补选字幕", str(Path(self.rows[self.current]["path"]).parent),
                                                 "文本字幕 (*.srt *.ass *.ssa *.vtt)")
        self.add_subs(files)

    def add_subs(self, files):
        for file in files:
            source = str(Path(file).resolve())
            if Path(source).suffix.lower() not in media.TEXT:
                continue
            for i in range(self.subs.count()):
                item = self.subs.item(i)
                if item.data(Qt.UserRole) == source:
                    item.setCheckState(Qt.Checked)
                    break
            else:
                self.add_option(source, Path(source).name, True)
            self.policy.setCurrentIndex(0)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_subs([u.toLocalFile() for u in event.mimeData().urls()])
        event.acceptProposedAction()

    def apply_batch(self):
        from PySide6.QtWidgets import QCheckBox
        self.save_current()
        row = self.rows[self.current]
        dialog = QDialog(self)
        dialog.setWindowTitle("批量应用")
        choices = [QCheckBox(s) for s in ("统一作品名", f"从第 {row['ep']} 集起，按列表顺序连续编号",
                                            "统一分析档位", "选择相同编号的音轨（存在时）",
                                            "使用相同的内嵌字幕编号（存在时）",
                                            "将此缺字幕处理方式用于所有待选项")]
        internal = [s for s in row["subs"] if s.startswith("#")]
        choices[3].setEnabled(row["track"] is not None)
        choices[4].setEnabled(bool(internal))
        choices[5].setEnabled(row["subs"] in (lib.ASR, lib.SKIP))
        layout = QVBoxLayout(dialog)
        for choice in choices:
            layout.addWidget(choice)
        layout.addLayout(box(None, button("取消", dialog.reject), button("应用", dialog.accept, "primary")))
        if not dialog.exec():
            return
        title, ep, mode, track, subs, missing = [c.isChecked() for c in choices]
        template = row.copy()
        for i, target in enumerate(self.rows):
            if title:
                target["title"] = template["title"]
            if ep:
                target["ep"] = template["ep"] + i
            if mode:
                target["mode"] = template["mode"]
            if track and template["track"] in target["info"]["audio"]:
                target["track"] = template["track"]
            if subs and target is not row and all(s in target["info"]["subtitles"] for s in internal):
                target["subs"] = internal.copy()
            if missing and not target["subs"] and (target["track"] is not None or template["subs"] == lib.SKIP):
                target["subs"] = template["subs"].copy()
            self.draw_row(i)
        index, self.current = self.current, -1
        self.select(index)

    def accept(self):
        self.save_current()
        for i, row in enumerate(self.rows):
            if not row["title"]:
                self.list.setCurrentCell(i, 0)
                error(self, "请填写作品名")
                return
        super().accept()
