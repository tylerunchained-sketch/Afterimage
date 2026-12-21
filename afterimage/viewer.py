"""A scoped timeline, original records and on-demand source playback."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import sqlite3

from PySide6.QtCore import QProcess, QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QDialog, QInputDialog, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPlainTextEdit,
                               QSizePolicy, QSplitter, QVBoxLayout, QWidget)

from . import annotations as user, attention, library as lib, locations, manage, reader, recheck, storage
from .characters import Characters, tagged, visibility_field
from .timeline import Timeline, clock_range
from .ui import background, box, button, cell, combo, error, label, panel, table

PAGE_SIZE = 40


class LibraryPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.scope = self.selected = self.version = None
        self.entries = []
        self.suggestions = []
        self.checking = False
        self.frames = []
        self.hd_request = None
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
        self.migrate = button("迁移资料…", self.move_data)
        self.migrate.setToolTip("更改这部作品及后续新集的资料保存位置，原片不动")
        self.remove = button("删除资料…", self.remove_data)
        self.remove.setStyleSheet("QPushButton:enabled {color:#b34236;} QPushButton:hover:enabled {background:#fff3ef;}")
        self.retry = button("", lambda: manage.retry(self), "link")
        self.retry.hide()
        self.removal = lib.get(self.db, "last_removal")
        self.through = QLineEdit()
        self.through_title = self.saved_through = ""
        self.through.setFixedWidth(114)
        self.through.setPlaceholderText("集数或“看完”")
        self.through.setToolTip("看完第 2 集填 2，第三集看到 12 分 30 秒填 3@12:30。整部看完可填“看完”。\n"
                                "按作品记住填写的进度，清空可取消记忆。确认范围后才显示资料。")
        self.through.textChanged.connect(self.clear_scope)
        self.through.returnPressed.connect(self.confirm)
        self.episode = combo([("全部可见集", None)])
        self.episode.setMaximumWidth(185)
        self.episode.activated.connect(self.episode_changed)
        self.selected_episodes = []
        self.layer = combo([("全部来源", None), ("画面", "visual"), ("声音", "audio"), ("字幕", "subtitles")])
        self.filter = QLineEdit()
        self.filter.setClearButtonEnabled(True)
        self.filter.setPlaceholderText("关键词或画面描述")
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
        self.page.setAlignment(Qt.AlignCenter)
        self.page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.timeline = Timeline(lambda i: self.load(i * PAGE_SIZE, navigating=True))
        self.back = button("上一页", lambda: self.load(max(0, self.offset - PAGE_SIZE), navigating=True), "link")
        self.forward = button("下一页", lambda: self.load(self.next, navigating=True), "link")
        self.note = label("请先设置本次观看范围。", "muted", True)
        self.note.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.checks = button("", self.open_checks, "suggestion")
        self.cast = button("角色参考", self.gallery, "link")
        self.meet = button("认识角色", self.browse_portraits, "link")
        self.meet.setToolTip("在当前集数和时间内看候选图、匹配已确认的角色，或按字幕中的称呼查找")
        self.mark = button("标角色", lambda: self.gallery(self.frames[self.index]), "link")
        self.mark.setToolTip("在这一帧点选人物或动物并填写名字，其他画面不会自动套用")
        self.answer = button("回答问题…", lambda: self.feedback("answer"), "primary")
        self.answer.setToolTip("直接写下你看到或听到的内容，回答会和问题一起保存")
        self.checked = button("已看过", lambda: self.feedback("seen"))
        self.unclear = button("看不清", lambda: self.feedback("unclear"))
        self.correct = button("纠错…", lambda: self.feedback("correction"), "link")
        self.decisions = QWidget()
        self.decisions.setLayout(box(self.answer, self.checked, self.unclear, self.correct, gap=4))
        self.heading = label("选择一条记录", "h2")
        self.source = label("", "small", True)
        self.heading.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.source.setMaximumHeight(34)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setPlaceholderText("选择记录后，可对照独立的画面、声音和字幕。")
        self.raw.setMinimumHeight(84)
        self.preview = label()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(72)
        self.preview.setMaximumHeight(212)
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.preview.resizeEvent = lambda _: self.show_frame(self.index)
        self.preview.setStyleSheet("background:#16222d;border-radius:6px;color:#b9c9d1;")
        self.preview.mousePressEvent = lambda _: self.enlarge()
        self.preview.setCursor(Qt.PointingHandCursor)
        self.frametime = label("", "small")
        self.frametime.setStyleSheet("font-family:'Segoe UI';")
        self.prev_image = button("‹", lambda: self.show_frame(self.index - 1))
        self.next_image = button("›", lambda: self.show_frame(self.index + 1))
        self.board = button("分镜", self.show_board, "link")
        self.board.setToolTip("并排看这一条的全部取样，以及前后紧邻的画面")
        self.begin = QLineEdit()
        self.end = QLineEdit()
        for time_field in (self.begin, self.end):
            time_field.setAlignment(Qt.AlignCenter)
            time_field.setObjectName("clipTime")
        self.begin.setToolTip("原片起点或高清取帧时间")
        self.end.setToolTip("原片连看、听原声和复核的终点，不含此时刻")
        self.sequence = button("原片连看…", self.sequence_menu, "link")
        self.sequence.setToolTip("从左侧起止时间抽看或逐帧核对原片，不调用模型，不改已有资料")
        self.audio = button("听原声", self.listen)
        self.hd = button("高清帧", self.high_res)
        self.review = button("复核…", self.review_menu)
        self.edit_note = button("纠错…", lambda: self.feedback("correction"), "link")
        self.edit_note.setToolTip("可先选中有问题的原文，再点这里标出问题或补充正确说法")
        self.revisions = button("历史", self.history, "link")
        self.original = button("模型原文", self.show_original, "link")
        self.context = button("看前后", self.around, "link")
        confirm = button("确认范围", self.confirm, "primary")
        for action in (confirm, self.folder, self.migrate, self.remove):
            action.setStyleSheet(action.styleSheet() + "QPushButton {padding:7px 8px;}")
        scope_bar = panel(box(label("作品"), self.work, label("本次看到"), self.through,
                              confirm, None, self.folder, self.migrate, self.remove, gap=6),
                          box(self.note, self.retry, self.meet, self.cast, self.checks, gap=4), margin=14, gap=6)
        self.finder = button("找镜头", self.find_shots)
        self.finder.setToolTip("用一句话描述构图、视角或动作。在所选集数和时间内查找画面。")
        overview = button("概览", lambda: self.search(True))
        overview.setToolTip("沿时间抽选记录。较长的画面描述尽量摘录首尾，点一条查看完整观察。")
        filters = box(self.episode, self.layer, self.low, self.high, self.filter,
                      button("查找", self.search), self.finder, overview, gap=7)
        left = panel(self.results, self.decisions, self.timeline, box(self.back, self.page, self.forward, gap=3),
                     margin=10, gap=2)
        right = panel(box(self.heading, self.original, self.context, self.revisions, gap=2),
                      self.source, self.raw, self.preview,
                      box(self.prev_image, None, self.frametime, None, self.next_image, self.board, self.mark, gap=1),
                      box(self.begin, label("至"), self.end, self.sequence, gap=4),
                      box(self.hd, self.audio, self.review, self.edit_note, gap=3), margin=12, gap=6)
        right.layout().setStretch(2, 3)
        right.layout().setStretch(3, 4)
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
        self.migrate.setEnabled(bool(names))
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
        elif self.scope and not self.checking:
            self.refresh_checks()

    def refresh_pending(self):
        pending = storage.pending(self.db)
        self.retry.setVisible(bool(pending))
        self.retry.setText(f"继续清理 {pending} 个文件…")

    def move_data(self):
        try:
            dialog = manage.MoveDialog(self, self.work.currentText())
        except (OSError, ValueError) as exc:
            return error(self, exc)
        try:
            if dialog.exec() and dialog.outcome:
                self.refresh()
                self.window.refresh()
                manage.report(self, dialog.outcome)
        finally:
            dialog.deleteLater()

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

    def remember_through(self):
        title, value = self.through_title, self.through.text().strip()
        if not title or value == self.saved_through:
            return
        try:
            if value:
                reader.Scope.parse(title, value)
            # A refresh after removal or rename must not recreate the old preference.
            self.db.execute("""INSERT OR REPLACE INTO control(name,value)
                               SELECT ?,? WHERE EXISTS(SELECT 1 FROM media WHERE title=?)""",
                            ("through/" + title, value, title))
            self.saved_through = value
        except ValueError:
            return  # Keep the previous value while an entry is incomplete.
        except sqlite3.Error as exc:
            self.window.message(f"未能记住观看进度：{exc}")

    def changed_title(self):
        self.remember_through()
        self.through_title = self.work.currentText()
        self.saved_through = lib.get(self.db, "through/" + self.through_title)
        self.through.setText(self.saved_through)
        self.filter.clear()
        self.clear_scope()
        if self.saved_through:
            self.note.setText("已填入这部作品上次的观看进度。确认范围后查看资料。")

    def folder_menu(self):
        menu = QMenu(self)
        for folder in locations.directories(self.db, self.work.currentText()):
            if folder != self.window.home:
                menu.addAction("作品资料  ·  " + str(folder).replace("&", "&&")).setData(folder)
        menu.addAction("打开资料库索引（旧版共用目录）").setData(self.window.home)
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
        if path == self.window.home or path.is_dir():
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
        self.last_shift_search = None
        self.suggestions = []
        self.checking = False
        self.decisions.hide()
        self.cast.hide()
        self.meet.hide()
        self.checks.hide()
        self.results.setHorizontalHeaderLabels(["集", "起点", "来源", "观察与原文"])
        self.selected_episodes = []
        self.note.setText("看完第 2 集填 2，第 3 集看到 12 分 30 秒填 3@12:30。电影按第 1 集填写，整部看完可填“看完”。")
        self.episode.clear()
        self.episode.addItem("全部可见集", None)
        self.entries = []
        self.results.setRowCount(0)
        self.choose(-1)
        self.page.clear()
        self.page.setToolTip("")
        self.timeline.display([])
        self.options = {}
        self.offset, self.next = 0, None
        self.back.setEnabled(False)
        self.forward.setEnabled(False)

    def confirm(self):
        try:
            self.scope = reader.Scope.parse(self.work.currentText(), self.through.text().strip())
            self.remember_through()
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
            self.cast.show()
            self.meet.show()
            self.note.setText(f"可查 {len(items)} 项  ·  跨过观看进度的记录已隐藏")
            self.refresh_checks()
            self.search()
        except Exception as exc:
            error(self, exc)

    def episode_changed(self):
        if self.episode.currentData() == -1:
            scope = self.scope
            text, ok = QInputDialog.getText(self, "多集对照", "用逗号分隔集数，例如 1, 3, 5",
                                            text=", ".join(map(str, self.selected_episodes)))
            if self.scope is not scope or scope is None:
                return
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
        self.refresh_checks()
        self.search()

    def refresh_checks(self):
        if not self.scope:
            return
        mid = self.episode.currentData()
        ids = {mid} if mid is not None else None
        if mid == -1:
            ids = {r["id"] for r in reader.coverage(self.db, self.scope) if r["episode"] in self.selected_episodes}
        self.suggestions = attention.suggestions(self.db, self.scope, ids=ids)
        episodes = {r["episode"] for r in self.suggestions}
        count = f"{len(episodes)} 集" if len(episodes) > 1 else f"{len(self.suggestions)} 处"
        self.checks.setVisible(bool(self.suggestions) or self.checking)
        self.checks.setText("返回时间线" if self.checking else f"可核对  {count}  ›")
        self.checks.setToolTip("模型仍有疑问的片段。可跳过，不影响自动处理。")

    def open_checks(self):
        if self.checking:
            self.search()
        elif self.scope:
            self.checking = True
            self.anchor = self.version = None
            self.refresh_checks()
            self.load(0)

    def answer_dialog(self, question, previous):
        scope = self.scope
        dialog = QDialog(self)
        dialog.setWindowTitle("修改回答" if previous else "回答问题")
        record = self.selected
        where = f'第 {record["episode"]} 集  ·  {lib.LABELS[record["layer"]]}  ·  {lib.stamp(record["start"])}'
        prompt = QPlainTextEdit(question)
        prompt.setReadOnly(True)
        prompt.setStyleSheet("background:#eaf4f2; border:0; color:#184e47;")
        prompt.setAccessibleName("待核对的问题")
        prompt.setMaximumHeight(100)
        text = QPlainTextEdit(previous)
        text.setAccessibleName("你的回答")
        text.setPlaceholderText("直接回答上面的问题。可以只写你能确认的部分。")
        visible = visibility_field(scope)

        def accept():
            try:
                user.visibility(scope, visible.text().strip())
            except ValueError as exc:
                error(dialog, exc)
                visible.setFocus()
                return
            dialog.accept()

        save = button("保存回答", accept, "primary")
        save.setEnabled(bool(previous))
        text.textChanged.connect(lambda: save.setEnabled(bool(text.toPlainText().strip())))
        layout = box(label(where, "muted"), prompt, label("你的回答", "h2"), text,
                     box(label("回答最早可见"), visible, None),
                     label("留空沿用本次观看范围。回答单独保存，保留模型原文。", "muted", True),
                     box(None, button("取消", dialog.reject), save), vertical=True, gap=8)
        layout.setContentsMargins(18, 18, 18, 18)
        dialog.setLayout(layout)
        # Leave the selected frame visible beside the question.
        dialog.resize(min(560, max(390, self.results.width())), 424)
        pos = self.results.mapToGlobal(self.results.rect().center()) - dialog.rect().center()
        screen = self.results.screen().availableGeometry()
        dialog.move(max(screen.left(), min(pos.x(), screen.right() - dialog.width())),
                    max(screen.top(), min(pos.y(), screen.bottom() - dialog.height() - 40)))
        text.setFocus()
        try:
            if dialog.exec():
                return text.toPlainText().strip(), visible.text().strip()
        finally:
            dialog.deleteLater()

    def correction_dialog(self):
        scope = self.scope
        dialog = QDialog(self)
        dialog.setWindowTitle("补充或纠错")
        kind = self.selected["layer"]
        choices = {"visual": ("物件认错", "动作顺序有误", "漏了镜头", "画面文字有误"),
                   "audio": ("声音来源有误", "声音先后有误", "漏听", "静音判断有误"),
                   "subtitles": ("文字有误", "时间有误", "漏了一句", "翻译有误")}
        quote = self.raw.textCursor().selectedText().replace("\u2029", "\n").strip()
        evidence = self.selected["evidence"]
        if quote not in evidence.get("visible", evidence.get("raw", self.selected["text"])):
            quote = ""
        tags = []
        for name in choices[kind]:
            tag = button(name)
            tag.setCheckable(True)
            tag.setStyleSheet("QPushButton:checked {background:#e0f3ed; border-color:#158269; color:#075848;}")
            tags.append(tag)
        snippet = " ".join(quote.split())
        excerpt = label("选中的原文  " + (snippet if len(snippet) <= 70 else snippet[:70] + "…"), "muted", True)
        excerpt.setVisible(bool(quote))
        excerpt.setToolTip(quote)
        text = QPlainTextEdit()
        text.setPlaceholderText("选了问题就可以直接保存。也可以写下你能确认的内容。")
        visible = visibility_field(scope)

        def comment():
            problems = "、".join(t.text() for t in tags if t.isChecked())
            parts = ["存疑原文「" + quote + "」" if quote else "", problems, text.toPlainText().strip()]
            return "\n".join(filter(None, parts)) if problems or parts[-1] else ""

        def accept():
            if not comment():
                text.setFocus()
                return
            try:
                user.visibility(scope, visible.text().strip())
                dialog.accept()
            except ValueError as exc:
                error(dialog, exc)
                visible.setFocus()
        layout = box(label("点选问题，或直接写补充。原始记录会保留。", "muted"), excerpt,
                     box(*tags, None, gap=6), text, box(label("这条补充最早可见"), visible, None),
                     label("留空按本次观看范围。也可填更早的进度，如 3 或 3@12:30。", "muted", True),
                     box(None, button("取消", dialog.reject), button("保存补充", accept, "primary")), vertical=True)
        layout.setContentsMargins(18, 18, 18, 18)
        dialog.setLayout(layout)
        dialog.resize(540, 365)
        if dialog.exec():
            return comment(), visible.text().strip()
        return None

    def feedback(self, state):
        if not self.selected:
            return
        target = self.selected
        comment, visible, question = "", None, None
        if state == "answer":
            mark = target.get("user_check", {})
            previous = mark.get("comment", "") if mark.get("question") else ""
            question = mark.get("question") or target.get("question")
            if not question:
                return
            reply = self.answer_dialog(question, previous)
            if not reply or not self.still_selected(target):
                return
            comment, visible = reply
            state = "correction"
        elif state == "correction":
            correction = self.correction_dialog()
            if not correction or not self.still_selected(target):
                return
            comment, visible = correction
        try:
            index = self.results.currentRow()
            user.check(self.db, self.scope, target["ref"], state, comment, visible_from=visible,
                       expected=target.get("user_check"), question=question)
            self.refresh_checks()
            if self.checking and not self.suggestions:
                self.search()
                self.note.setText("本次范围内的核对已看完。仍可从时间线补充或纠错。")
            else:
                self.load(self.offset, navigating=True)
                if self.entries:
                    self.results.setCurrentCell(min(index, len(self.entries)-1), 0)
            if question:
                self.window.message("回答已保存。可在时间线搜索回答，点“复核”修改或撤回。")
        except ValueError as exc:
            error(self, exc)

    def still_selected(self, target):
        if target is not None and self.selected is target and self.scope is not None:
            return True
        self.window.message("资料已刷新，未对其他记录执行操作。请重新选择原记录。")
        return False

    def gallery(self, frame=None):
        if Characters(self, frame).exec() and self.selected:
            index = self.index
            self.choose(self.results.currentRow())
            self.show_frame(index)

    def browse_portraits(self):
        from .portrait_view import PortraitBrowser
        if not self.scope:
            return
        dialog = PortraitBrowser(self)
        dialog.exec()
        if self.scope == dialog.scope:
            if target := dialog.jump:
                self.around(target["ref"])
                if self.selected and self.selected["ref"] == target["ref"]:
                    self.show_frame(target["pick"]-1)
            elif dialog.changed:
                self.load(self.offset, navigating=True, focus=self.selected["ref"] if self.selected else None)
        dialog.deleteLater()

    def search(self, overview=False):
        if self.checking:
            self.checking = False
            self.refresh_checks()
        self.overview, self.anchor, self.version = overview, None, None
        self.last_shift_search = None
        self.load(0)

    def time_filters(self):
        mid = self.episode.currentData()
        return dict(mid=None if mid == -1 else mid, episodes=self.selected_episodes if mid == -1 else (),
                    start=lib.seconds(self.low.text() or 0), end=lib.seconds(self.high.text()) if self.high.text() else None)

    def find_shots(self):
        if not self.scope:
            return self.load(0)
        from .shot_finder import ShotFinder
        try:
            dlg = ShotFinder(self, self.time_filters())
        except ValueError as exc:
            return error(self, exc)
        try:
            if dlg.exec() and self.scope is dlg.scope and dlg.ref:
                self.filter.setText(dlg.words.text().strip())
                self.last_shift_search = dlg.return_search()
                self.around(dlg.ref)
        finally:
            dlg.deleteLater()

    def load(self, offset, *, navigating=False, focus=None):
        if not self.scope:
            self.through.setFocus()
            self.note.setText("请先填写并确认本次观看范围。")
            return
        try:
            if self.checking:
                pages = reader.page_ranges(self.suggestions, PAGE_SIZE)
                offset = min(offset, max(0, len(pages)-1) * PAGE_SIZE)
                data = {"items": self.suggestions[offset:offset + PAGE_SIZE], "sampled": False,
                        "next_offset": offset + PAGE_SIZE if len(self.suggestions) > offset + PAGE_SIZE else None,
                        "pages": pages, "offset": offset}
            elif self.anchor:
                data = reader.context(self.db, self.scope, self.anchor, 6., limit=PAGE_SIZE, offset=offset,
                                      page_index=True, focus=focus)
            else:
                options = self.options
                if not navigating:
                    options = dict(**self.time_filters(), layer=self.layer.currentData(),
                                   search=self.filter.text().strip(), overview=self.overview, version=self.version)
                data = reader.query(self.db, self.scope, **options, ends=options["overview"],
                                    limit=PAGE_SIZE, offset=offset, page_index=True)
                self.options = options
        except Exception as exc:
            self.timeline.display(self.timeline.pages, self.offset // PAGE_SIZE)
            error(self, exc)
            return
        self.entries = data["items"]
        self.decisions.setVisible(self.checking and bool(self.entries))
        self.offset, self.next = data["offset"], data["next_offset"]
        index, pages = self.offset // PAGE_SIZE, data["pages"]
        self.timeline.display(pages, index)
        self.back.setEnabled(self.offset > 0)
        self.forward.setEnabled(self.next is not None)
        message = "前后 6 秒" if self.anchor else "历史版本" if self.version else "时间概览" if data["sampled"] else "时间线"
        view = self.results
        if self.checking:
            message = f"余 {len(self.suggestions)} 处"
        where = clock_range(pages[index], compact=True) if pages else ""
        self.page.setText(f"{message}   ·   {where}" if pages else "范围内尚无匹配记录")
        self.page.setToolTip(f"{clock_range(pages[index])}    {index+1} / {len(pages)} 页" if pages else "")
        view.setHorizontalHeaderLabels(["集", "起点", "疑点", "可核对的内容"] if self.checking
                                       else ["集", "起点", "来源", "观察与原文"])
        view.blockSignals(True)
        view.setRowCount(0)
        view.setRowCount(len(self.entries))
        for n, row in enumerate(self.entries):
            source = "听写" if row.get("source") == "asr" else lib.LABELS[row["layer"]]
            text = row["question" if self.checking else "text"].replace("\n", " ")
            if (mark := row.get("user_check", {})).get("question"):
                text = "你的回答  ·  " + mark["comment"].replace("\n", " ") + "  ·  " + text
            if row.get("characters"):
                text = "、".join(dict.fromkeys(r["name"] for r in row["characters"])) + "  ·  " + text
            cell(view, n, 0, row["episode"])
            cell(view, n, 1, lib.stamp(row["start"]).split(".")[0])
            topic = recheck.TOPICS[row["topic"]] if self.checking else source + ("复核" if row.get("review") else "")
            cell(view, n, 2, topic, color="#925910" if self.checking else
                 {"visual": "#157a66", "audio": "#614d99", "subtitles": "#42668f"}[row["layer"]])
            cell(view, n, 3, text, tip=text)
        view.blockSignals(False)
        if self.entries:
            target = next((i for i, row in enumerate(self.entries) if row["ref"] == focus), 0)
            view.setCurrentCell(target, 0)
            if not target:
                view.scrollToTop()
        else:
            self.choose(-1)

    def choose(self, n, *_):
        valid = 0 <= n < len(self.entries)
        self.stop_audio()
        self.selected = None
        self.original.hide()
        self.frames = []
        for w in (self.begin, self.end, self.revisions, self.hd, self.review, self.context, self.audio, self.edit_note):
            w.setEnabled(valid)
        self.sequence.setEnabled(valid and not self.sequence.property("reading"))
        for w in (self.source, self.raw, self.begin, self.end):
            w.clear()
        self.source.setToolTip("")
        self.heading.setText("选择一条记录")
        if not valid:
            self.show_frame(0)
            return
        row = self.entries[n]
        result = reader.query(self.db, self.scope, ref=row["ref"])["items"]
        if not result:
            return self.choose(-1)
        record = self.selected = result[0]
        kind = record["layer"]
        name = "机器听写" if record.get("source") == "asr" else lib.LABELS[kind]
        self.heading.setText(f"第 {row['episode']} 集 · {name}")
        evidence = record["evidence"]
        text = evidence.get("visible", evidence.get("raw", record["text"]))
        if "question" in row:
            record["question"] = row["question"]
            text = f'待核对  ·  {row["question"]}\n观察  ·  {text}'
        if mark := record.get("user_check"):
            if mark.get("question"):
                text = f'原问题  ·  {mark["question"]}\n你的回答  ·  {mark["comment"]}\n\n观察  ·  {text}'
            else:
                text = user.STATES[mark["state"]] + "  " + mark.get("comment", "") + "\n\n" + text
        if roles := record.get("characters"):
            labels = "、".join(f'{r["name"]}（{lib.stamp(r["at"])}）' for r in roles)
            text = "用户标记  ·  " + labels + "\n\n" + text
        self.raw.setPlainText(text)
        self.original.setVisible(kind == "visual" and "raw" in evidence)
        tags = [*record.get("flags", []), record["origin"].get("model", ""), record.get("style", ""),
                record.get("reason", ""), "跨查询边界" if row.get("overlaps_edge") else ""]
        tooltip = record["ref"]
        if kind == "visual" and evidence.get("gap"):
            tags = ["视频轨已结束"]
        elif kind == "visual":
            tags.append("模型观察，细节请对照取样帧")
        if kind == "audio":
            if reader.AUDIO_QUOTE not in tags:
                tags.append("听感记录，台词未核实" if evidence.get("method") == "model" else "信号检测")
            changes = evidence.get("level_rises_relative", [])
            if changes:
                tags.append(f"{len(changes)} 处音量突升")
                tooltip += "\n音量突升位置\n" + "、".join(lib.stamp(row["start"] + t) for t in changes)
        self.source.setText(" · ".join(filter(None, tags)) or "原文记录")
        if self.checking:
            self.source.setText("两次观察都有同类疑点  ·  可跳过" if row.get("review")
                                else "模型留有疑点  ·  不影响自动处理")
        self.source.setToolTip(self.source.text() + "\n" + tooltip)
        self.frames = record.get("frames", [])
        if not self.frames and kind != "visual":
            try:
                at, path = reader.frame(self.db, self.scope, row["id"], row["start"])
                self.frames.append({"at": at, "path": str(path), "near": True})
            except ValueError:
                pass
        self.begin.setText(lib.stamp(max(0., row["start"]), precise=True))
        self.end.setText(lib.stamp(row["end"], precise=True))
        term = self.filter.text().strip().casefold()
        matches = {c["at"] for c in record.get("characters", ()) if term and term in c["name"].casefold()}
        self.show_frame(next((i for i, f in enumerate(self.frames) if f["at"] in matches), 0))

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
        self.preview.setToolTip("")
        self.frametime.clear()
        saved = bool(self.frames and not self.frames[self.index].get("near"))
        self.mark.setVisible(saved)
        self.board.setVisible(saved)
        if self.frames:
            frame = self.frames[self.index]
            pix = QPixmap(frame["path"])
            if not pix.isNull():
                pix = pix.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                names = []
                for role in self.selected.get("characters", ()):
                    if role["at"] == frame["at"]:
                        pix = tagged(pix, (role["x"], role["y"]))
                        names.append(role["name"])
                self.preview.setToolTip("、".join(names))
                self.preview.setPixmap(pix)
            title = "邻近帧" if frame.get("near") else f"{self.index+1} / {len(self.frames)}"
            self.frametime.setText(f'{title}  {lib.stamp(frame["at"], precise=True)}')

    def show_board(self):
        from .board import build
        try:
            image = QPixmap()
            data, meta = build(self.db, self.scope, [self.selected["ref"]], neighbors=True, interactive=True)
            image.loadFromData(data)
            self.enlarge(image, "分镜对照  ·  灰色为前后记录，黄线为可能的切换，时间间隔不等",
                         meta["groups"][0]["frames"])
        except (OSError, ValueError) as exc:
            error(self, exc)

    def sequence_menu(self):
        menu = QMenu(self)
        choices = {menu.addAction(name): n for name, n in (
            ("抽看 8 帧", 8), ("抽看 16 帧", 16), ("逐帧核对短片段", None))}
        action = menu.exec(self.sequence.mapToGlobal(self.sequence.rect().bottomLeft()))
        if action and self.selected:
            self.show_sequence(choices[action])

    def show_sequence(self, count):
        from .board import source_group
        try:
            lo, hi = lib.seconds(self.begin.text()), lib.seconds(self.end.text())
        except ValueError as exc:
            return error(self, exc)
        record, scope, home = self.selected, self.scope, self.window.home
        self.sequence.setProperty("reading", True)
        self.sequence.setEnabled(False)
        self.sequence.setText("读取中…")

        def decode():
            with closing(lib.connect(home, readonly=True)) as db:
                group = source_group(db, scope, record["id"], lo, hi, count)
            return [(f["at"], QImage.fromData(f.pop("jpeg"))) for f in group["frames"]]

        def ready():
            self.sequence.setText("原片连看…")
            self.sequence.setProperty("reading", False)
            self.sequence.setEnabled(self.selected is not None)

        def show(result):
            if self.scope is scope and self.selected is record:
                self.sequence_view(result, count is None)

        background(self, decode, show, ready)

    def sequence_view(self, frames, every_frame):
        """Keep timestamps readable even when a short interval contains hundreds of frames."""
        scope, record = self.scope, self.selected
        dlg = QDialog(self)
        how = "原片逐帧" if every_frame else "原片抽看"
        dlg.setWindowTitle(f"{how}  ·  {len(frames)} 帧  ·  点一格查看原片高清帧")
        grid = QListWidget()
        grid.setObjectName("sourceFrames")
        grid.setViewMode(QListWidget.IconMode)
        grid.setMovement(QListWidget.Static)
        grid.setResizeMode(QListWidget.Adjust)
        grid.setUniformItemSizes(True)
        grid.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        grid.setCursor(Qt.PointingHandCursor)
        space = self.screen().availableGeometry().size() * .88
        cols = min(len(frames), max(1, min(4, space.width() // 245)))
        width = min(384, (space.width() - 44) // cols - 12)
        grid.setIconSize(QSize(width, width * 9 // 16))
        grid.setGridSize(grid.iconSize() + QSize(12, 36))
        for i, (at, image) in enumerate(frames, 1):
            icon = QIcon(QPixmap.fromImage(image))
            grid.addItem(QListWidgetItem(icon, f"{i:02}    ·    {lib.stamp(at, precise=True)}"))

        def open_frame(item):
            if self.scope is scope and self.selected is record:
                self.high_res(frames[grid.row(item)][0])

        grid.itemClicked.connect(open_frame)
        grid.itemActivated.connect(open_frame)
        self.through.textChanged.connect(dlg.reject)
        dlg.setLayout(box(grid))
        rows = (len(frames) + cols - 1) // cols
        dlg.resize(cols * grid.gridSize().width() + 44, min(space.height(), rows * grid.gridSize().height() + 22))
        try:
            dlg.exec()
        finally:
            self.hd_request = None
            dlg.deleteLater()

    def enlarge(self, image=None, caption=None, cells=None):
        if image is None:
            if not self.frames:
                return
            image = QPixmap(self.frames[self.index]["path"])
            caption = self.frametime.text()
        if image.isNull():
            raise ValueError("未找到关键帧")
        dlg = QDialog(self)
        dlg.setWindowTitle(caption + ("  ·  点一格查看取样原图" if cells else ""))
        view = label()
        size = self.screen().availableGeometry().size() * .87
        scaled = image.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        view.setFixedSize(scaled.size())
        view.setPixmap(scaled)
        if cells:
            scope = self.scope

            def open_cell(event):
                if scope is not self.scope or event.button() != Qt.LeftButton:
                    return
                x = event.position().x() * image.width() / scaled.width()
                y = event.position().y() * image.height() / scaled.height()
                for sample in cells:
                    left, top, right, bottom = sample["bounds"]
                    if left <= x < right and top <= y < bottom:
                        try:
                            row = reader.visual_record(self.db, scope, sample["ref"])
                            frame = next(f for f in row["frames"] if f["at"] == sample["at"])
                            self.enlarge(QPixmap(frame["path"]), "取样原图  ·  " + lib.stamp(sample["at"], precise=True))
                        except (OSError, ValueError, StopIteration):
                            error(dlg, "这张取样图已不可用，请刷新资料库")
                        return

            view.setCursor(Qt.PointingHandCursor)
            view.mousePressEvent = open_cell
        self.through.textChanged.connect(dlg.reject)
        dlg.setLayout(box(view))
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def high_res(self, at=None):
        try:
            if at is None:
                at = lib.seconds(self.begin.text())
        except ValueError as exc:
            return error(self, exc)
        scope, record, home = self.scope, self.selected, self.window.home
        # A slow seek must not reopen a dismissed grid or displace a later pick.
        request = self.hd_request = object()

        def decode():
            with closing(lib.connect(home, readonly=True)) as db:
                return reader.frame(db, scope, record["id"], at, hd=True)

        def show(result):
            if self.hd_request is request and self.scope is scope and self.selected is record:
                image = QPixmap()
                image.loadFromData(result[1])
                self.enlarge(image, "原片 · " + lib.stamp(result[0], precise=True))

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

    def around(self, ref=None):
        if self.checking:
            self.checking = False
            self.refresh_checks()
        self.anchor = ref or self.selected["ref"]
        self.version = None
        self.load(0, focus=self.anchor)

    def history(self):
        target = self.selected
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
        if chosen and self.still_selected(target):
            self.checking = False
            self.episode.setCurrentIndex(self.episode.findData(self.selected["id"]))
            self.refresh_checks()
            self.layer.setCurrentIndex(0)
            self.filter.clear()
            self.low.setText(lib.stamp(self.selected["start"]) if chosen == jump else "")
            self.high.setText(lib.stamp(self.selected["end"]) if chosen == jump else "")
            self.anchor, self.version, self.overview = None, chosen.data(), False
            self.load(0)

    def review_menu(self):
        target = self.selected
        menu = QMenu(self)
        edit = menu.addAction("修改回答…") if target.get("user_check", {}).get("question") else None
        correction = menu.addAction("补充或纠错…")
        reopen = menu.addAction("撤回本条核对结果") if self.selected.get("user_check") else None
        menu.addSeparator()
        for title, layer in (("加密画面取样", "visual"), ("重新听音", "audio")):
            menu.addAction(title).setData(layer)
        action = menu.exec(self.review.mapToGlobal(self.review.rect().bottomLeft()))
        if not action or not self.still_selected(target):
            return
        if action == edit:
            return self.feedback("answer")
        if action == correction:
            return self.feedback("correction")
        if action and action == reopen:
            return self.feedback("open")
        if action:
            try:
                reader.review(self.db, self.scope, self.selected["id"], action.data(),
                              lib.seconds(self.begin.text()), lib.seconds(self.end.text()))
                self.note.setText("复核已单独入队。可在任务队列开始处理，首次记录仍可查看。")
                self.window.refresh()
            except Exception as exc:
                error(self, exc)
