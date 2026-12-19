"""A scoped timeline, original records and on-demand source playback."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import os
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (QDialog, QLineEdit, QMenu, QPlainTextEdit, QSizePolicy, QSplitter,
                               QVBoxLayout, QWidget)

from . import library as lib, manage, reader, storage
from .ui import background, box, button, cell, combo, error, label, panel, table


class LibraryPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.scope = self.selected = self.version = None
        self.entries = []
        self.frames = []
        self.index = self.offset = 0
        self.next = None
        self.anchor = None
        self.playing = False
        self.work = combo()
        self.work.setMinimumWidth(130)
        self.work.setMaximumWidth(310)
        self.work.currentIndexChanged.connect(self.changed_title)
        self.folder = button("打开文件夹", self.folder_menu)
        self.folder.setToolTip("查看资料库位置，或在文件夹中选中当前关键帧、原片")
        self.remove = button("删除资料…", self.remove_data)
        self.remove.setStyleSheet("QPushButton:enabled {color:#b34236;} QPushButton:hover:enabled {background:#fff3ef;}")
        self.retry = button("", lambda: manage.retry(self), "link")
        self.retry.hide()
        self.removal = lib.get(self.db, "last_removal")
        self.through = QLineEdit()
        self.through.setFixedWidth(136)
        self.through.setPlaceholderText("集数或集@时间")
        self.through.setToolTip("看完第 2 集填 2，第三集看到 12 分 30 秒填 3@12:30。电影通常为第 1 集。全部看完填 end。")
        self.through.textChanged.connect(self.clear_scope)
        self.through.returnPressed.connect(self.confirm)
        self.episode = combo([("全部可见集", None)])
        self.episode.setMaximumWidth(185)
        self.episode.activated.connect(self.episode_changed)
        self.selected_episodes = []
        self.layer = combo([("全部来源", None), ("画面", "visual"), ("声音", "audio"), ("字幕", "subtitles")])
        self.filter = QLineEdit()
        self.filter.setClearButtonEnabled(True)
        self.filter.setPlaceholderText("输入原文、动作或物件，也可直接浏览")
        self.filter.returnPressed.connect(self.search)
        self.low = QLineEdit()
        self.high = QLineEdit()
        for field, hint in ((self.low, "从"), (self.high, "至")):
            field.setPlaceholderText(hint)
            field.setMaximumWidth(90)
            field.returnPressed.connect(self.search)
        self.results = table(["集", "起点", "来源", "观察与原文"], [48, 85, 86, 0], 48)
        self.results.currentCellChanged.connect(self.choose)
        self.page = label("", "small", True)
        self.back = button("上一页", lambda: self.load(max(0, self.offset - 40)), "link")
        self.forward = button("下一页", lambda: self.load(self.next), "link")
        self.note = label("请先设置本次观看范围。", "muted", True)
        self.heading = label("选择一条记录", "h2")
        self.source = label("", "small", True)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setPlaceholderText("选择记录后，可对照独立的画面、声音和字幕。")
        self.raw.setMinimumHeight(84)
        self.preview = label()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(110)
        self.preview.setMaximumHeight(212)
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.preview.setStyleSheet("background:#16222d;border-radius:6px;color:#b9c9d1;")
        self.preview.mousePressEvent = lambda _: self.enlarge()
        self.preview.setCursor(Qt.PointingHandCursor)
        self.frametime = label("", "small")
        self.prev_image = button("‹", lambda: self.show_frame(self.index - 1))
        self.next_image = button("›", lambda: self.show_frame(self.index + 1))
        self.begin = QLineEdit()
        self.end = QLineEdit()
        self.begin.setToolTip("原片起点或高清取帧时间")
        self.end.setToolTip("原声和复核终点")
        self.audio = button("听原声", self.listen)
        self.hd = button("高清帧", self.high_res)
        self.review = button("复核…", self.review_menu)
        self.revisions = button("历史", self.history, "link")
        self.original = button("模型原文", self.show_original, "link")
        self.context = button("看前后", self.around, "link")
        scope_bar = panel(box(label("作品"), self.work, label("本次看到"), self.through,
                              button("确认范围", self.confirm, "primary"), None, self.folder, self.remove, gap=8),
                          box(self.note, self.retry), margin=15, gap=7)
        filters = box(self.episode, self.layer, self.low, self.high, self.filter,
                      button("查找", self.search), button("概览", lambda: self.search(True)))
        left = panel(self.results, box(self.page, None, self.back, self.forward), margin=10, gap=4)
        right = panel(box(self.heading, None, self.original, self.context, self.revisions, gap=2),
                      self.source, self.raw, self.preview,
                      box(self.prev_image, None, self.frametime, None, self.next_image, gap=5),
                      box(self.begin, label("至"), self.end),
                      box(self.hd, self.audio, self.review, gap=6), margin=14, gap=8)
        right.setMinimumWidth(338)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(14)
        split.setSizes([600, 380])
        self.split = split
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(13)
        layout.addWidget(scope_bar)
        layout.addLayout(filters)
        layout.addWidget(split, 1)
        self.clear_scope()

    def refresh(self):
        current = self.work.currentText()
        names = [v["title"] for v in reader.works(self.db)]
        self.remove.setEnabled(bool(names))
        self.refresh_pending()
        if names != [self.work.itemText(i) for i in range(self.work.count())]:
            self.work.blockSignals(True)
            self.work.clear()
            self.work.addItems(names)
            if current in names:
                self.work.setCurrentText(current)
            self.work.blockSignals(False)
            if self.work.currentText() != current:
                self.changed_title()
        if not names:
            self.note.setText("还没有影片。可以先在任务队列中添加文件或文件夹。")
        change = lib.get(self.db, "last_removal")
        if self.removal != change:
            self.removal = change
            if self.scope:
                self.confirm()

    def refresh_pending(self):
        pending = storage.pending(self.db)
        self.retry.setVisible(bool(pending))
        self.retry.setText(f"继续清理 {pending} 张图片…")

    def remove_data(self):
        title = self.work.currentText()
        mid = self.episode.currentData()
        ids = None
        if mid == -1:
            ids = [r["id"] for r in reader.coverage(self.db, self.scope) if r["episode"] in self.selected_episodes]
        elif mid is not None:
            ids = [mid]
        try:
            dlg = manage.RemoveDialog(self, title, ids)
            if dlg.exec() and dlg.outcome:
                self.refresh()
                self.window.refresh()
                manage.report(self, dlg.outcome)
        except (OSError, ValueError) as exc:
            error(self, exc)

    def changed_title(self):
        self.through.clear()
        self.filter.clear()
        self.clear_scope()

    def folder_menu(self):
        menu = QMenu(self)
        menu.addAction("打开资料库文件夹（全部作品共用）").setData(self.window.home)
        menu.addSeparator()
        frame = Path(self.frames[self.index]["path"]) if self.frames else None
        source = None
        if self.selected and self.scope:
            row = self.db.execute("SELECT path FROM media WHERE id=? AND title=? AND ep=?",
                                  (self.selected["id"], self.scope.title, self.selected["episode"])).fetchone()
            if row:
                source = Path(row["path"])
        for name, path in (("定位当前关键帧", frame), ("定位本集原片", source)):
            action = menu.addAction(name if path else name + "（请先选记录）")
            action.setEnabled(bool(path))
            action.setData(path)
        chosen = menu.exec(self.folder.mapToGlobal(self.folder.rect().bottomLeft()))
        if chosen:
            try:
                self.reveal(chosen.data())
            except (OSError, ValueError) as exc:
                error(self, exc)

    def reveal(self, path):
        if path == self.window.home:
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        elif not path.is_file():
            raise ValueError("文件已离线或移动。可以重连原片，也可以打开资料库文件夹。")
        elif os.name == "nt":
            explorer = str(Path(os.environ["WINDIR"]) / "explorer.exe")
            opened, _ = QProcess.startDetached(explorer, ["/select,", str(path)])
        else:
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        if not opened:
            raise OSError("无法打开文件位置，请检查文件管理器")

    def clear_scope(self):
        self.stop_audio()
        self.scope = self.anchor = self.version = None
        self.selected_episodes = []
        self.note.setText("看完第 2 集填 2，看到第 3 集 12 分 30 秒填 3@12:30。电影按第 1 集填写，全部看完填 end。")
        self.episode.clear()
        self.episode.addItem("全部可见集", None)
        self.entries = []
        self.results.setRowCount(0)
        self.choose(-1)
        self.page.clear()
        self.back.setEnabled(False)
        self.forward.setEnabled(False)

    def confirm(self):
        try:
            self.scope = reader.Scope.parse(self.work.currentText(), self.through.text().strip())
            items = reader.coverage(self.db, self.scope)
            self.episode.clear()
            self.episode.addItem("全部可见集", None)
            for row in items:
                name = f'第 {row["episode"]} 集 · #{row["id"]}'
                self.episode.addItem(name + ("" if row["original"] else " · 离线"), row["id"])
            self.selected_episodes = []
            if len(items) > 1:
                self.episode.addItem("多集对照…", -1)
            self.episode.setToolTip("原片离线时仍可查阅已保存的图文。")
            self.note.setText(f"当前可查 {len(items)} 项。跨过观看进度的记录将整条隐藏。")
            self.search()
        except Exception as exc:
            error(self, exc)

    def episode_changed(self):
        if self.episode.currentData() == -1:
            from PySide6.QtWidgets import QInputDialog
            text, ok = QInputDialog.getText(self, "多集对照", "用逗号分隔集数，例如 1, 3, 5",
                                            text=", ".join(map(str, self.selected_episodes)))
            if not ok:
                self.episode.setCurrentIndex(0)
                return
            try:
                numbers = [int(x.strip()) for x in text.replace("，", ",").split(",")]
                available = {r["episode"] for r in reader.coverage(self.db, self.scope)}
                if not set(numbers).issubset(available):
                    raise ValueError
            except ValueError:
                self.episode.setCurrentIndex(0)
                return error(self, "请填写本次观看范围内的集数")
            self.selected_episodes = list(dict.fromkeys(numbers))
            self.episode.setItemText(self.episode.currentIndex(), "第 " + "、".join(map(str, self.selected_episodes)) + " 集…")
        self.search()

    def search(self, overview=False):
        self.overview, self.anchor, self.version = overview, None, None
        self.load(0)

    def load(self, offset):
        if not self.scope:
            self.through.setFocus()
            self.note.setText("请先填写并确认本次观看范围。")
            return
        try:
            if self.anchor:
                data = reader.context(self.db, self.scope, self.anchor, 6., limit=40, offset=offset)
            else:
                mid = self.episode.currentData()
                data = reader.query(self.db, self.scope, mid=None if mid == -1 else mid,
                                    episodes=self.selected_episodes if mid == -1 else (),
                                    layer=self.layer.currentData(), start=lib.seconds(self.low.text() or 0),
                                    end=lib.seconds(self.high.text()) if self.high.text() else None,
                                    search=self.filter.text().strip(), limit=40, offset=offset,
                                    overview=self.overview, version=self.version)
        except Exception as exc:
            error(self, exc)
            return
        self.entries = data["items"]
        self.offset, self.next = offset, data["next_offset"]
        self.back.setEnabled(offset > 0)
        self.forward.setEnabled(self.next is not None)
        message = "前后 6 秒" if self.anchor else "历史版本" if self.version else "时间概览" if data["sampled"] else "时间线"
        self.page.setText(f"{message}  ·  {offset + 1}–{offset + len(self.entries)}" if self.entries else "范围内尚无匹配记录")
        view = self.results
        view.blockSignals(True)
        view.setRowCount(0)
        view.setRowCount(len(self.entries))
        for n, row in enumerate(self.entries):
            source = "听写" if row.get("source") == "asr" else lib.LABELS[row["layer"]]
            text = row["text"].replace("\n", " ")
            cell(view, n, 0, row["episode"])
            cell(view, n, 1, lib.stamp(row["start"]).split(".")[0])
            cell(view, n, 2, source + ("复核" if row.get("review") else ""),
                 color={"visual": "#157a66", "audio": "#614d99", "subtitles": "#42668f"}[row["layer"]])
            cell(view, n, 3, text, tip=text)
        view.blockSignals(False)
        if self.entries:
            view.setCurrentCell(0, 0)
            view.scrollToTop()
        else:
            self.choose(-1)

    def choose(self, n, *_):
        valid = 0 <= n < len(self.entries)
        self.stop_audio()
        self.selected = None
        self.original.hide()
        self.frames = []
        for w in (self.begin, self.end, self.revisions, self.hd, self.review, self.context, self.audio):
            w.setEnabled(valid)
        for w in (self.source, self.raw, self.begin, self.end):
            w.clear()
        self.heading.setText("选择一条记录")
        if valid:
            row = self.entries[n]
            result = reader.query(self.db, self.scope, ref=row["ref"])["items"]
            if result:
                record = self.selected = result[0]
                kind = record["layer"]
                name = "机器听写" if record.get("source") == "asr" else lib.LABELS[kind]
                self.heading.setText(f"第 {row['episode']} 集 · {name}" + ("复核" if record.get("review") else ""))
                evidence = record["evidence"]
                self.raw.setPlainText(evidence.get("visible", evidence.get("raw", record["text"])))
                self.original.setVisible(kind == "visual" and "raw" in evidence)
                tags = [record["origin"].get("model", ""), record.get("style", ""), record.get("reason", ""),
                        *record.get("flags", []), "跨查询边界" if row.get("overlaps_edge") else ""]
                tooltip = record["ref"]
                if kind == "visual":
                    tags.append("模型观察，细节请对照取样帧")
                if kind == "audio":
                    tags.append("听感记录，台词未核实" if evidence.get("method") == "model" else "信号检测")
                    changes = evidence.get("level_rises_relative", [])
                    if changes:
                        tags.append(f"{len(changes)} 处音量突升")
                        tooltip += "\n音量突升位置\n" + "、".join(lib.stamp(row["start"] + t) for t in changes)
                self.source.setText(" · ".join(filter(None, tags)) or "原文记录")
                self.source.setToolTip(tooltip)
                self.frames = record.get("frames", [])
                if not self.frames:
                    try:
                        at, path = reader.frame(self.db, self.scope, row["id"], row["start"])
                        self.frames.append({"at": at, "path": str(path), "near": True})
                    except ValueError:
                        pass
                self.begin.setText(lib.stamp(max(0., row["start"])))
                self.end.setText(lib.stamp(row["end"]))
        self.show_frame(0)

    def show_original(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("模型原文 · 包含未核实的推断和标签")
        raw = QPlainTextEdit(dlg)
        raw.setReadOnly(True)
        raw.setPlainText(self.selected["evidence"]["raw"])
        layout = QVBoxLayout(dlg)
        layout.addWidget(raw)
        dlg.resize(620, 460)
        dlg.exec()

    def show_frame(self, index):
        self.index = max(0, min(len(self.frames) - 1, index))
        self.prev_image.setEnabled(self.index > 0)
        self.next_image.setEnabled(self.index + 1 < len(self.frames))
        self.preview.setText("暂无可见关键帧")
        self.frametime.clear()
        if self.frames:
            frame = self.frames[self.index]
            pix = QPixmap(frame["path"])
            if not pix.isNull():
                self.preview.setPixmap(pix.scaled(self.preview.width(), max(110, self.preview.height()),
                                                  Qt.KeepAspectRatio, Qt.SmoothTransformation))
            title = "邻近帧" if frame.get("near") else f"{self.index+1} / {len(self.frames)}"
            self.frametime.setText(f'{title}    {lib.stamp(frame["at"])}')

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.show_frame(self.index)

    def enlarge(self, image=None, caption=None):
        if image is None:
            if not self.frames:
                return
            image = QPixmap(self.frames[self.index]["path"])
            caption = self.frametime.text()
        if image.isNull():
            raise ValueError("未找到关键帧")
        dlg = QDialog(self)
        dlg.setWindowTitle(caption)
        view = label()
        size = self.screen().availableGeometry().size() * .87
        view.setPixmap(image.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        dlg.setLayout(box(view))
        dlg.exec()

    def high_res(self):
        try:
            at = lib.seconds(self.begin.text())
        except ValueError as exc:
            return error(self, exc)
        scope, mid, home = self.scope, self.selected["id"], self.window.home

        def decode():
            with closing(lib.connect(home, readonly=True)) as db:
                return reader.frame(db, scope, mid, at, hd=True)

        def show(result):
            if self.scope == scope:
                image = QPixmap()
                image.loadFromData(result[1])
                self.enlarge(image, "原片 · " + lib.stamp(result[0]))
        background(self, decode, show)

    def stop_audio(self):
        if self.playing:
            import winsound
            winsound.PlaySound(None, 0)
            self.playing = False
            self.audio.setText("听原声")

    def listen(self):
        if self.playing:
            self.stop_audio()
            return
        try:
            lo, hi = lib.seconds(self.begin.text()), lib.seconds(self.end.text())
        except ValueError as exc:
            return error(self, exc)
        record, scope, home = self.selected, self.scope, self.window.home
        version = record["ref"].split("/")[0] if record["layer"] == "audio" else None

        def decode():
            with closing(lib.connect(home, readonly=True)) as db:
                return reader.listen(db, scope, record["id"], lo, hi, version=version)

        def play(data):
            import winsound
            if self.scope != scope or self.selected is not record:
                return
            self.playing = True
            self.audio.setText("停止")
            background(self, lambda: winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_NODEFAULT),
                       lambda _: None, self.stop_audio)
        background(self, decode, play)

    def around(self):
        self.anchor = self.selected["ref"]
        self.load(0)

    def history(self):
        versions = reader.versions(self.db, self.scope, self.selected["id"])
        menu = QMenu(self)
        first = self.selected.get("first_version")
        jump = None
        if first and reader.query(self.db, self.scope, version=first, start=self.selected["start"],
                                  end=self.selected["end"], limit=1)["items"]:
            jump = menu.addAction("查看本段首次观察")
            jump.setData(first)
            menu.addSeparator()
        for row in versions:
            name = lib.LABELS[row["layer"]] + ("复核" if row["parent"] else "首次")
            stamp = datetime.fromtimestamp(row["created"]).strftime("%m-%d %H:%M")
            action = menu.addAction(f'{stamp}   ·   {name}   ·   {row["version"][:8]}   ·   {row["visible"]} 条')
            action.setData(row["version"])
        chosen = menu.exec(self.revisions.mapToGlobal(self.revisions.rect().bottomLeft()))
        if chosen:
            self.episode.setCurrentIndex(self.episode.findData(self.selected["id"]))
            self.layer.setCurrentIndex(0)
            self.filter.clear()
            self.low.setText(lib.stamp(self.selected["start"]) if chosen == jump else "")
            self.high.setText(lib.stamp(self.selected["end"]) if chosen == jump else "")
            self.anchor, self.version, self.overview = None, chosen.data(), False
            self.load(0)

    def review_menu(self):
        menu = QMenu(self)
        for title, layer in (("加密画面取样", "visual"), ("重新听音", "audio")):
            menu.addAction(title).setData(layer)
        action = menu.exec(self.review.mapToGlobal(self.review.rect().bottomLeft()))
        if action:
            try:
                reader.review(self.db, self.scope, self.selected["id"], action.data(),
                              lib.seconds(self.begin.text()), lib.seconds(self.end.text()))
                self.note.setText("复核已单独入队。可在任务队列开始处理，首次记录仍可查看。")
                self.window.refresh()
            except Exception as exc:
                error(self, exc)
