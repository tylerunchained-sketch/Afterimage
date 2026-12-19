"""A removal always goes through a scoped preview. Enter and Escape both default to cancel."""
from contextlib import closing

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QMessageBox, QPlainTextEdit, QRadioButton,
                               QVBoxLayout)

from . import library as lib, storage
from .ui import background, box, button, combo, label, panel


def size(value):
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{value} B"
        value /= 1024


def report(parent, result):
    rows = []
    if "removed" in result:
        rows.append(f"已删除 {len(result['removed'])} 项的资料，原片和外部字幕保留。")
    if "removed_frame_bytes" in result:
        rows.append(f"已清理关键帧 {size(result['removed_frame_bytes'])}。")
    kept = result.get("protected", 0) + result.get("kept", 0)
    if kept:
        rows.append(f"有 {kept} 个文件仍在使用或无法确认归属，已保留。")
    if result.get("retry"):
        rows.append(f"有 {result['retry']} 张图暂时无法移除。关闭占用它们的程序后，可在影视资料中重试。")
    if result.get("warning"):
        rows.append(result["warning"])
    if result.get("backup"):
        rows.append("备份已校验，可作为独立资料库打开。\n" + result["backup"])
    info = QMessageBox(QMessageBox.Information, "影视资料", "", QMessageBox.Ok, parent)
    info.setTextFormat(Qt.PlainText)
    info.setTextInteractionFlags(Qt.TextSelectableByMouse)
    info.setText("\n\n".join(rows))
    info.exec()


class RemoveDialog(QDialog):
    def __init__(self, page, title, selected=None):
        super().__init__(page)
        self.home, self.title = page.window.home, title
        self.plan = self.backup = self.outcome = None
        self.removing = False
        self.generation = 0
        self.setWindowTitle("删除资料")
        self.setMinimumWidth(530)
        items = storage.choices(page.db, title)
        self.target = combo([(f"整部作品 · 共 {len(items)} 项", None)])
        for row in items:
            self.target.addItem(f"仅第 {row['ep']} 集  ·  #{row['id']}", [row["id"]])
        if selected is not None:
            if not selected or not set(selected).issubset({r["id"] for r in items}):
                raise ValueError("所选记录已变化，请刷新资料库后再试")
            if len(selected) > 1:
                self.target.addItem(f"所选的 {len(selected)} 项", selected)
            self.target.setCurrentIndex(next(i for i in range(self.target.count())
                                             if self.target.itemData(i) == selected))
        self.target.currentIndexChanged.connect(self.refresh)
        self.episodes = QPlainTextEdit()
        self.episodes.setReadOnly(True)
        self.episodes.setMaximumHeight(66)
        self.summary = label("", wrap=True)
        self.summary.setMinimumHeight(44)
        self.details = label("删除画面、声音、字幕记录、历史版本、复核、用户补充与角色标记、对应任务和独占关键帧。\n"
                             "保留原片、外挂字幕、其他条目共用的图片和外部 Agent 笔记。", "muted", True)
        self.copy = QRadioButton("先另存备份")
        self.permanent = QRadioButton("不留备份，永久删除")
        self.copy.setChecked(True)
        self.destination = button("选择文件夹…", self.pick_backup)
        self.help = label("", "muted", True)
        self.help.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.copy.toggled.connect(self.update_action)
        self.cancel = button("取消", self.reject)
        self.cancel.setDefault(True)
        self.apply = button("备份后删除", self.submit)
        self.apply.setStyleSheet("QPushButton:enabled {background:#b44035; color:white; border-color:#b44035;}"
                                 "QPushButton:hover:enabled {background:#972f26;}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        layout.addWidget(label(f"删除《{title}》的资料", "h2", True))
        layout.addLayout(box(label("删除范围"), self.target))
        layout.addWidget(panel(self.episodes, self.summary, self.details, margin=14, gap=8))
        layout.addLayout(box(self.copy, self.permanent, None, self.destination))
        layout.addWidget(self.help)
        layout.addLayout(box(None, self.cancel, self.apply))
        self.refresh()

    def refresh(self):
        self.plan = None
        self.generation += 1
        n, ids, home, title = self.generation, self.target.currentData(), self.home, self.title
        self.episodes.clear()
        self.summary.setText("正在核对资料和共用图片…")
        self.update_action()

        def read():
            with closing(lib.connect(home, readonly=True)) as db:
                return storage.preview(db, title, ids)

        def ready(plan):
            if n == self.generation:
                self.plan = plan
                self.episodes.setPlainText("　".join(f"第{r['ep']}集 (#{r['id']})" for r in plan["entries"]))
                counts = plan["counts"]
                details = (f"{counts['media']} 项  ·  {counts['runs']} 个版本  ·  {counts['notes']} 条记录\n"
                           f"独占图片 {plan['unique_frames']} 张，预计清理 {size(plan['estimated_frame_bytes'])}。"
                           f"共用 {plan['shared']} 张，保留。")
                if counts.get("user_checks") or counts.get("character_marks"):
                    details += (f"\n含核对和补充 {counts['user_checks']} 条、角色标记 {counts['character_marks']} 条"
                                "（含历史操作）。")
                if plan["missing"] or plan["protected"]:
                    details += f"\n另有 {plan['missing']} 张已缺失，{plan['protected']} 个异常或受保护的文件不会删除。"
                self.summary.setText(details)
                self.update_action()
        background(self, read, ready)

    def update_action(self):
        keep = self.copy.isChecked()
        self.destination.setVisible(bool(keep and self.backup))
        self.destination.setText("更改位置…")
        self.apply.setEnabled(bool(self.plan) and not self.removing)
        self.apply.setText(("备份后删除" if self.backup else "选择备份位置…") if keep else "永久删除")
        if keep:
            self.help.setText(("将在此处新建独立资料库并校验，备份也会占用空间。\n" + self.backup)
                              if self.backup else "备份校验通过才会删除。需要腾出当前磁盘空间时，建议备份到另一块盘。")
        else:
            self.help.setText("删除后无法撤销。要重新生成资料，需要原片和重新分析，原有版本无法找回。")

    def pick_backup(self):
        folder = QFileDialog.getExistingDirectory(self, "选择备份位置，程序会在里面新建文件夹")
        if folder:
            self.backup = folder
            self.update_action()

    def submit(self):
        if not self.plan or self.removing:
            return
        if self.copy.isChecked() and not self.backup:
            self.pick_backup()
            return
        home, title, ids = self.home, self.title, self.target.currentData()
        preview_id = self.plan["preview_id"]
        backup = self.backup if self.copy.isChecked() else None
        self.removing = True
        self.setEnabled(False)
        self.summary.setText("正在保存并核对备份，然后删除…" if backup else "正在删除资料并清理图片…")

        def execute():
            with closing(lib.connect(home)) as db:
                return storage.remove(db, title, ids, preview_id, backup=backup, no_backup=not backup)

        def done(outcome):
            self.outcome = outcome
            self.accept()

        def unlock():
            self.removing = False
            self.setEnabled(True)
            self.plan = None
            self.summary.setText("范围需要重新核对。请重新选择范围或关闭后重试。")
            self.update_action()

        background(self, execute, done, unlock)

    def reject(self):
        if not self.removing:
            super().reject()


def retry(page):
    plan = storage.retry(page.db)
    answer = QMessageBox.question(page, "继续清理",
                                  f"重试上次已确认删除的 {plan['pending']} 张图片？仍被资料库使用或有变化的文件会保留。",
                                  QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
    if answer != QMessageBox.Yes:
        return
    home = page.window.home
    page.retry.setEnabled(False)

    def run():
        with closing(lib.connect(home)) as db:
            return storage.retry(db, confirm=plan["preview_id"])

    def unlock():
        page.retry.setEnabled(True)
        page.refresh_pending()
    background(page, run, lambda outcome: report(page, outcome), unlock)
