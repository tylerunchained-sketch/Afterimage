"""Desktop controls for the same queue used by the command line."""
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QItemSelection, QItemSelectionModel, Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QFileDialog, QFrame, QMenu, QMessageBox, QProgressBar,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import importer, library as lib, locations, media, portrait_setup, presets, progress, worker
from .ui import background, box, button, cell, error, format_time, icon, label, panel, table

COLORS = {"done": "#087763", "running": "#285fb2", "failed": "#b74236", "partial": "#a26411", "deferred": "#846126",
          "blocked": "#a26411", "pending": "#63768a", "missing": "#8a95a3", "noted": "#8a95a3"}


def duration_text(seconds):
    if not seconds:
        return "—"
    if seconds < 1:
        return "<1秒"
    hours, rest = divmod(round(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def timing(row):
    stages = row["stages"]
    total = duration_text(sum(stage["elapsed"] for stage in stages.values()))
    parts = []
    for key, stage in stages.items():
        if stage["elapsed"] or stage["done"]:
            value = duration_text(stage["elapsed"]) if stage["elapsed"] else "未计时"
            parts.append(f"{progress.NAMES[key]} {value}")
    return total, parts


def saved_progress(job):
    """Only continuous passes have a remaining duration on the source clock."""
    count = job["count"]
    if job["kind"] == "subtitles":
        return f"已保留 {count} 条字幕"
    percent = f'{job["progress"] * 100:.2f}%' if job["progress"] else "<0.01%"
    if job["kind"] == "portraits":
        return f"已处理 {count} 张（{percent}）"
    text = f"已完成 {percent}，已保存 {count} 条"
    if job.get("method") != "focused":
        end = job["range"][1]
        remaining = end - job["through"]
        if remaining > 0:
            duration = f"{remaining:.3f} 秒" if remaining < 60 else duration_text(remaining)
            text += f'，断点 {lib.stamp(job["through"])}，剩余片长 {duration}'
        else:
            text += "，已到末尾，任务尚未完成"
    return text


def failure_summary(job):
    name = progress.NAMES[job["kind"] + ("_review" if job["review"] else "")]
    return f"{name} · " + (saved_progress(job) if job["partial"] else "失败")


class QueuePage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.rows = []
        self.report = {}
        self.folder_notice = None
        self.count = label("0%", "number")
        self.summary = label("", "h2", True)
        self.activity = label("", "muted", True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.start = button("开始处理", self.run, "primary", "play")
        self.pause = button("暂停", lambda: self.command("pause"), symbol="pause")
        self.release = button("释放模型", lambda: self.command("release"))
        self.release.setToolTip("在当前请求结束后暂停并释放自管模型，外部服务不受影响")
        controls = box(self.count, box(self.summary, self.activity, vertical=True, gap=4),
                       self.pause, self.release, self.start, gap=12)
        controls.setStretch(1, 1)
        self.steps = label("", "muted", True)
        self.summary_box = panel(controls, self.progress, self.steps, gap=9)
        self.title = label("", "h2")
        self.archive = QCheckBox("显示已移出")
        self.archive.toggled.connect(self.refresh)
        self.notices = button("", self.show_errors, "link")
        self.waiting_text = label("", wrap=True)
        self.decide = button("选择字幕处理方式…", self.resolve_waiting)
        self.waiting = QFrame()
        self.waiting.setObjectName("waiting")
        self.waiting.setStyleSheet("QFrame#waiting {background:#fff6e4; border:1px solid #f0cd8a; border-radius:9px;}"
                                   "QFrame#waiting QLabel {color:#854e09;}")
        warning = box(self.waiting_text, self.decide)
        warning.setStretch(0, 1)
        warning.setContentsMargins(15, 9, 12, 9)
        self.waiting.setLayout(warning)
        self.view = table(["作品", "集数", "档位", "字幕", "画面", "声音", "角色索引", "总进度", "本集用时"],
                          [0, 50, 54, 88, 84, 84, 84, 74, 88], 50)
        self.view.horizontalHeaderItem(8).setToolTip("累计已记录的处理用时（分:秒或时:分:秒），不含排队和暂停。选中一行查看各步用时。")
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.itemSelectionChanged.connect(self.selected)
        self.view.cellDoubleClicked.connect(lambda *_: self.edit())
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.menu)
        self.detail = label("", "small", True)
        self.edit_button = button("修改与选轨", self.edit)
        self.up = button("上移", lambda: self.move(-1))
        self.down = button("下移", lambda: self.move(1))
        self.urgent = button("优先完成", self.prioritize)
        self.more = button("更多…", self.menu)
        self.retry_button = button("", lambda: self.retry_failed(self.failures(self.selection())))
        self.retry_button.setToolTip("仅重新排队出错的任务，保留已保存的记录和断点")
        self.pages = QStackedWidget()
        empty = QWidget()
        image = label()
        image.setPixmap(icon("folder", "#348773", 56).pixmap(56, 56))
        image.setAlignment(Qt.AlignCenter)
        heading = label("拖入视频或文件夹", "title")
        caption = label("自动识别集数、音轨和字幕。核对并开始后，才会加载模型。", "muted")
        for w in (heading, caption):
            w.setAlignment(Qt.AlignCenter)
        empty.setLayout(box(None, image, heading, caption,
                            box(None, button("选择视频", self.pick_files, "primary"),
                                button("选择文件夹", self.pick_dir), None), None, vertical=True, gap=16))
        self.pages.addWidget(empty)
        listing = QWidget()
        listing.setLayout(box(self.view, box(self.edit_button, self.up, self.down, self.urgent, self.more,
                                             None, self.retry_button, gap=7),
                              self.detail, vertical=True))
        self.pages.addWidget(listing)
        heading = box(self.title, self.notices, None, self.archive)
        container = panel(heading, self.pages, margin=16)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addWidget(self.summary_box)
        layout.addWidget(self.waiting)
        layout.addWidget(container, 1)

    def selection(self):
        return [self.rows[index.row()] for index in self.view.selectionModel().selectedRows()]

    def current(self):
        rows = self.selection()
        return rows[0] if len(rows) == 1 else None

    @staticmethod
    def failures(rows):
        return [(row["id"], j["job"]) for row in rows if row["pos"] is not None
                for j in row["jobs"] if j["state"] == "failed"]

    def selected(self):
        rows = self.selection()
        count = len(self.failures(rows))
        self.retry_button.setText(f"重试出错项（{count}）")
        self.retry_button.setVisible(bool(count))
        self.more.setEnabled(bool(rows))
        self.edit_button.setEnabled(len(rows) == 1)
        if len(rows) != 1:
            self.up.setEnabled(False)
            self.down.setEnabled(False)
            self.urgent.setEnabled(False)
            self.urgent.setText("优先完成")
            self.detail.setText(f"已选 {len(rows)} 条   ·   可重试 {count} 项   ·   已移出的条目会跳过" if rows
                                else "按住 Shift 连选，按住 Ctrl 增减选择，右键可重试出错项。")
            return
        row = rows[0]
        archived = row["pos"] is None
        index = self.rows.index(row)
        self.up.setEnabled(not archived and index > 0)
        self.down.setEnabled(not archived and index + 1 < sum(r["pos"] is not None for r in self.rows))
        self.urgent.setEnabled(not archived)
        self.urgent.setText("取消优先" if row["urgent"] else "优先完成")
        review = [j for j in row["jobs"] if j["review"] and not j.get("skip") and j["state"] != "noted"]
        done = sum(j["state"] == "done" for j in review)
        info = [f'条目 #{row["id"]}', lib.LABELS[row["visual_type"]], format_time(row["duration"]),
                f'音轨 #{row["track"]}' if row["track"] is not None else "无音轨"]
        if row["portrait_kind"]:
            info.append(f'自动角色索引 · {lib.LABELS[row["portrait_kind"]]}')
        if review:
            info.append(f"复核 {done}/{len(review)}")
        if row["noted"]:
            info.append(f'另有 {row["noted"]} 段留疑，不重复处理')
        if archived:
            info.append("已移出，资料保留")
        if row["id"] in self.report["blocked"]:
            info.append("等待选择字幕处理方式，双击此行设置")
        partial = [j for j in row["jobs"] if j.get("partial")]
        lines = ["   ·   ".join(info)]
        if partial:
            more = f"（另有 {len(partial) - 1} 项部分完成）" if len(partial) > 1 else ""
            lines.append(failure_summary(partial[0]) + more)
        _, breakdown = timing(row)
        if breakdown:
            lines.append("   ·   ".join(breakdown))
        self.detail.setText("\n".join(lines))

    def refresh(self, *_):
        status = worker.status(self.db, archived=self.archive.isChecked())
        if status == self.report:
            return
        old_ids = [r["id"] for r in self.rows]
        selected = {r["id"] for r in self.selection()}
        focus = old_ids[self.view.currentRow()] if self.view.currentRow() >= 0 else None
        self.report = status
        self.rows = rows = status["items"]
        active = status["worker"]
        paused = status["intent"] == "pause"
        queued = [row for row in rows if row["pos"] is not None]
        current, part = progress.stage_in_view(status)
        ready, blocked = status["ready"], status["blocked"]
        self.waiting.setVisible(bool(blocked))
        if blocked:
            row = next(r for r in queued if r["id"] in blocked)
            title = row["title"] if len(row["title"]) <= 24 else row["title"][:23] + "…"
            name = f'《{title}》第 {row["ep"]} 集'
            if len(blocked) > 1:
                name += f"等 {len(blocked)} 项"
            self.waiting_text.setText(f"{name}正在等待补选字幕。" + (
                "其他影片可以先处理。" if ready else "点“开始处理”即可选择，不会自动听写。"))
        self.pages.setCurrentIndex(int(bool(rows)))
        self.summary_box.setVisible(bool(rows) or active or bool(status["last_error"]))
        self.title.setText(f"影片列表   {len(queued)}" if rows else "导入影片")
        self.window.add.setVisible(bool(rows) and self.window.stack.currentIndex() == 0)
        self.window.folder.setVisible(bool(rows) and self.window.stack.currentIndex() == 0)
        self.start.setEnabled(bool(ready or blocked) and (not active or paused))
        resume = paused or status["interrupted"] or status["intent"] == "release" or (
            not active and current and any(j["count"] for j in current["jobs"]))
        self.start.setText("继续处理" if ready and resume else "开始处理")
        self.release.setEnabled(active)
        self.pause.setEnabled(active and not paused)
        done = sum(all(j["state"] in progress.FINISHED for j in r["jobs"]) for r in queued)
        self.count.setText(f'{int(status["progress"] * 100)}%')
        self.progress.setValue(int(status["progress"] * 1000))
        total = len(queued)
        queue_count = f"全队列已完成 {done}/{total} 个视频"
        headline = queue_count if total else "尚未加入影片"
        activity = "按需处理，队列完成后自动释放自管模型。"
        self.steps.hide()
        if current and part in current["stages"]:
            stage = current["stages"][part]
            self.count.setText(f'{int(stage["progress"]*100)}%')
            self.progress.setValue(int(stage["progress"]*1000))
            headline = progress.NAMES[part]
            if part.endswith("_review"):
                headline += f' {stage["done"]}/{stage["total"]}段'
            if stage["eta"] is not None:
                headline += " · 本步约剩" + format_time(stage["eta"]).replace(" ", "")
            activity = f'《{current["title"][:24]}》第 {current["ep"]} 集'
            if not active:
                activity += "  ·  " + ("进度已保存" if current["progress"] else "等待开始")
            later = []
            for key, other in current["stages"].items():
                if key != part and other["pending"]:
                    count = f' {other["pending"]} 段' if key.endswith("_review") else ""
                    later.append(progress.NAMES[key] + count)
            subject = "已排模型任务" if status["pending_text"] else "已排任务"
            estimate = (subject + "约剩 " + format_time(status["eta"]) if status["eta"] is not None
                        else "队列总时间待估")
            if part in ("visual", "audio") and stage["progress"] < 1:
                estimate += "，可能新增复核"
            upcoming = "本集后续  " + " → ".join(later) if later else "本集当前为最后一步"
            self.steps.setText(f"{upcoming}   ·   {estimate}   ·   {queue_count}")
            self.steps.show()
        if status["last_error"]:
            activity = status["last_error"][:140]
            if paused:
                headline = "队列已暂停"
                self.steps.hide()
        elif status["interrupted"]:
            activity = "上次处理意外中断，继续时会从已保存的位置恢复。"
        elif active and status["intent"] in ("release", "stop", "quit"):
            activity = "正在保存进度并释放自管模型…"
        elif paused:
            activity = "已请求暂停，当前模型暂时保留。" if active else "已暂停，进度已保存。"
        elif current:
            if active and not status["current"]:
                activity += "  ·  准备中"
        elif blocked:
            activity = f"开始后先处理可用的 {len(ready)} 项。" if ready else "尚未开始，需先决定如何处理字幕。"
        elif status["failures"]:
            failures = status["failures"]
            if len(failures) == 1 and failures[0]["partial"]:
                item = next(r for r in rows if r["id"] == failures[0]["id"])
                activity = f'《{item["title"][:24]}》第 {item["ep"]} 集 · ' + failure_summary(failures[0])
            else:
                activity = "点击影片列表旁的提示查看原因。重试会保留已保存的记录。"
        elif any(j["state"] == "deferred" for row in queued for j in row["jobs"]):
            activity = "有项目暂缓。到模型设置恢复对应项目，再开始处理即可补做。"
        elif total and done == total:
            activity = "队列已完成，可在影视资料中查阅。"
        elif total:
            activity = "已保存当前进度。开始后将复用已完成的记录。"
        self.summary.setText(headline)
        self.activity.setText(activity)
        warnings = []
        partial = sum(f["partial"] for f in status["failures"])
        failed = len(status["failures"]) - partial
        if partial:
            warnings.append(f"{partial} 项部分完成")
        if failed:
            warnings.append(f"{failed} 项失败")
        self.notices.setVisible(bool(warnings))
        self.notices.setText("  ·  ".join(warnings))
        view = self.view
        view.blockSignals(True)
        view.setUpdatesEnabled(False)
        view.setRowCount(len(rows))
        for i, row in enumerate(rows):
            prefix = "已移出 · " if row["pos"] is None else "优先 · " if row["urgent"] else ""
            cell(view, i, 0, prefix + row["title"], data=row["id"])
            cell(view, i, 1, row["ep"])
            cell(view, i, 2, lib.LABELS[row["mode"]])
            for col, layer in enumerate((*lib.LAYERS, "portraits"), 3):
                jobs = [j for j in row["jobs"] if j["layer"] == layer and not j.get("skip")]
                if not jobs:
                    cell(view, i, col, "待画面" if row["portrait_kind"] else "—",
                         tip="右键修改分析预设，或单独补建角色索引", color=COLORS["pending"])
                    continue
                job = next((j for state in ("running", "failed", "pending", "deferred") for j in jobs if j["state"] == state),
                           jobs[0])
                state = job["state"]
                text = "等字幕" if row["id"] in blocked and state == "pending" else lib.LABELS[state]
                if job.get("partial"):
                    prefix = "复核" if job["review"] else "听写" if job["kind"] == "asr" else "已存"
                    percent = int(job["progress"] * 100)
                    text = "部分完成" if job["kind"] == "subtitles" or not percent else f"{prefix} {percent}%"
                    cell(view, i, col, text, tip=failure_summary(job) + "\n" + job["error"], color=COLORS["partial"])
                    continue
                if job["review"]:
                    text = "复核" + ("中" if state == "running" else text)
                elif job["kind"] == "asr":
                    text = "听写" + ("中" if state == "running" else text)
                elif state == "running" and job["progress"]:
                    text = f'{int(job["progress"]*100)}%'
                cell(view, i, col, text, tip=job["error"] or f'已保存 {job["count"]} 条', color=COLORS[state])
            cell(view, i, 7, f"{int(100 * row['progress'])}%")
            elapsed, breakdown = timing(row)
            cell(view, i, 8, elapsed, tip="\n".join(breakdown) or "暂无计时记录")
        # Leave Qt's Shift anchor alone during ordinary progress updates.
        ids = [r["id"] for r in rows]
        if ids and not old_ids:
            view.setCurrentCell(0, 0)
        elif ids != old_ids:
            selection = QItemSelection()
            for i, mid in enumerate(ids):
                if mid in selected:
                    selection.select(view.model().index(i, 0), view.model().index(i, view.columnCount() - 1))
            view.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)
            index = ids.index(focus) if focus in ids else next((i for i, mid in enumerate(ids) if mid in selected), -1)
            view.setCurrentCell(index, 0, QItemSelectionModel.NoUpdate)
        view.setUpdatesEnabled(True)
        view.blockSignals(False)
        self.selected()
        self.show_folder_failures(queued)

    def show_folder_failures(self, queued):
        # Background work may lose a disk after startup. Group the errors across episodes.
        issues = list(dict.fromkeys(j["error"] for row in queued for j in row["jobs"]
                      if j["state"] == "failed" and j["error"].startswith(
                          (locations.MISSING, locations.MISMATCH, "作品目录离线、已被替换或归属不符"))))
        if not issues:
            if self.folder_notice:
                self.folder_notice.close()
                self.folder_notice.deleteLater()
                self.folder_notice = None
            return
        if self.folder_notice is None:
            self.folder_notice = self.folder_warning(issues)
            self.folder_notice.setInformativeText("请接回磁盘或恢复原目录。修复后，选中受影响的影片，右键重试出错项。")
            self.folder_notice.open()
        else:
            self.folder_notice.setText(self.folder_text(issues))

    @staticmethod
    def folder_text(issues):
        extra = f"\n另有 {len(issues) - 3} 个目录不可用。" if len(issues) > 3 else ""
        return "\n\n".join(issues[:3]) + extra

    def folder_warning(self, issues):
        dialog = QMessageBox(QMessageBox.Warning, "作品资料目录不可用", "", QMessageBox.Ok, self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(self.folder_text(issues))
        return dialog

    def check_folders(self):
        keys = {locations.token(self.db, mid) for mid in self.report["ready"]}
        issues = []
        for key in keys:
            try:
                locations.check(self.db, key)
            except (ValueError, OSError) as exc:
                issues.append(str(exc))
        if not issues:
            return True
        dialog = self.folder_warning(issues)
        mixed = len(issues) < len(keys)
        hint = "请接回磁盘，或把改名、移动过的资料目录恢复到上面的位置。请勿新建同名空目录。"
        if mixed:
            dialog.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
            dialog.button(QMessageBox.Ok).setText("仍然开始")
            dialog.setDefaultButton(QMessageBox.Cancel)
            hint += "\n仍然开始会处理其他影片，目录不可用的任务可能失败。"
        else:
            hint += "\n本次未启动处理，进度已保留。修复后再点开始或继续。"
        dialog.setInformativeText(hint)
        answer = dialog.exec()
        dialog.deleteLater()
        return mixed and answer == QMessageBox.Ok

    def run(self):
        try:
            self.refresh()
            if self.report["blocked"] and not self.report["ready"] and not self.resolve_waiting(start=True):
                return
            if not self.check_folders():
                return
            worker.start(self.db)
            self.window.refresh()
        except Exception as exc:
            error(self, exc)

    def resolve_waiting(self, start=False):
        self.refresh()
        waiting = [r for r in self.rows if r["id"] in self.report["blocked"]]
        if not waiting:
            return False
        if self.current() in waiting:
            waiting.insert(0, waiting.pop(waiting.index(self.current())))
        self.view.selectRow(self.rows.index(waiting[0]))
        dialog = importer.SubtitleChoice(self, waiting, start)
        if not dialog.exec():
            return False
        row = waiting[dialog.episode.currentIndex()]
        try:
            self.refresh()
            if row["id"] not in self.report["blocked"]:
                return self.window.message("这项的字幕选择已经变化，请核对后再开始。")
            pos = next(i for i, r in enumerate(self.rows) if r["id"] == row["id"])
            self.view.selectRow(pos)
            if dialog.choice == "edit":
                entry = importer.editable(self.db, row["id"])
                if entry["info"]["subtitles"]:
                    self.edit()
                else:
                    files = importer.pick_subtitles(self, entry["path"])
                    if not files:
                        return False
                    lib.choose_waiting_subtitles(self.db, [row], files)
            else:
                lib.choose_waiting_subtitles(self.db, waiting if dialog.all.isChecked() else [row], dialog.choice)
            self.refresh()
            return row["id"] not in self.report["blocked"] and bool(self.report["ready"])
        except Exception as exc:
            error(self, exc)
            return False

    def command(self, action):
        worker.control(self.db, action)
        self.window.refresh()

    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择影片", "",
                     "视频文件 (" + " ".join("*" + f for f in sorted(media.VIDEO)) + ");;所有文件 (*)")
        self.add(files)

    def pick_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if folder:
            self.add([folder])

    def add(self, paths):
        if not paths:
            return
        subs = [p for p in paths if Path(p).suffix.lower() in media.TEXT]
        if len(subs) == len(paths):
            return self.edit(subs)
        self.window.message("正在识别影片和轨道…", 0)
        background(self, lambda: importer.scan(paths), lambda result: self.confirm(result, subs),
                   self.window.clear_message)

    def confirm(self, result, subs):
        rows, errors = result
        if errors:
            self.window.report("部分文件未能识别", "\n\n".join(errors))
        if not rows:
            if not errors:
                self.window.message("未找到可读视频。")
            return
        dialog = importer.ImportDialog(self, rows, subs if len(rows) == 1 else ())
        if dialog.exec():
            added, failures = 0, []
            for row in rows:
                try:
                    exists = self.db.execute("SELECT 1 FROM media WHERE path=?", (row["path"],)).fetchone()
                    lib.enqueue(self.db, **row, managed=True, save_to=dialog.chosen_root)
                    added += int(not exists)
                except Exception as exc:
                    failures.append(f'{Path(row["path"]).name} · {exc}')
            self.refresh()
            self.window.message(f"已核对 {len(rows)} 项，新增 {added} 项。已有条目沿用此前选择。")
            if failures:
                self.window.report("未能加入的影片", "\n".join(failures))

    def edit(self, extra_subs=(), *, mid=None):
        if mid is None:
            if not self.current():
                return self.window.message("请只选择一条影片再修改或补字幕。")
            mid = self.current()["id"]
        row = importer.editable(self.db, mid)
        previous = {k: row[k] for k in ("title", "ep", "track", "mode", "visual_type", "subs")}
        previous["subs"] = list(previous["subs"])
        dialog = importer.ImportDialog(self, [row], extra_subs)
        if dialog.exec():
            try:
                changes = {k: row[k] for k, v in previous.items() if row[k] != v}
                if changes:
                    expected = {k: previous[k] for k in changes}
                    lib.edit(self.db, mid, **changes, expected={"path": row["path"], **expected})
                self.refresh()
            except Exception as exc:
                error(self, exc)

    def move(self, offset):
        row = self.current()
        lib.rearrange(self.db, row["id"], "move", self.rows.index(row) + 1 + offset)
        self.refresh()

    def prioritize(self):
        row = self.current()
        lib.rearrange(self.db, row["id"], "normal" if row["urgent"] else "first")
        self.refresh()

    def relink(self, mid):
        path, _ = QFileDialog.getOpenFileName(self, "重新定位同一份原片")
        if path:
            self.window.message("正在核实原片内容…", 0)
            home = self.window.home

            def check():
                with closing(lib.connect(home)) as db:
                    lib.relink(db, mid, path)
            background(self, check, lambda _: self.window.message("原片已重连。"), self.window.clear_message)

    def retry_failed(self, failures):
        try:
            count = lib.retry_selected(self.db, failures)
            self.refresh()
            if not count:
                return self.window.message("所选条目中已没有可重试的任务。")
            hint = ""
            if not self.report["worker"] and self.start.isEnabled():
                hint = f"准备好后点“{self.start.text()}”。"
            self.window.message(f"已将 {count} 个任务重新排队，保留已保存的进度。{hint}")
        except Exception as exc:
            error(self, exc)

    def menu(self, point=None):
        if point is not None:
            index = self.view.indexAt(point)
            if not index.isValid():
                return
            if not self.view.selectionModel().isRowSelected(index.row()):
                self.view.selectRow(index.row())
        rows = self.selection()
        if not rows:
            return
        failures = self.failures(rows)
        menu = QMenu(self)
        if len(rows) == 1 and rows[0]["pos"] is None:
            if any(j["state"] == "failed" for j in rows[0]["jobs"]):
                menu.addAction("恢复到队列并重试出错项", lambda: lib.retry(self.db, rows[0]["id"]))
        else:
            retry = menu.addAction(f"重试出错项（{len(failures)}）", lambda: self.retry_failed(failures))
            retry.setEnabled(bool(failures))
        if any(row["pos"] is not None for row in rows):
            menu.addAction("修改分析预设…", lambda: self.show_dialog(presets.Presets(self, rows)))
        menu.addAction("补建角色索引…", lambda: self.show_dialog(portrait_setup.Backfill(self, self.db, rows)))
        if len(rows) == 1:
            if menu.actions():
                menu.addSeparator()
            self.single_actions(menu, rows[0])
        where = self.view.viewport().mapToGlobal(point) if point is not None else self.more.mapToGlobal(self.more.rect().bottomLeft())
        menu.exec(where)
        menu.deleteLater()
        self.refresh()

    @staticmethod
    def show_dialog(dialog):
        dialog.exec()
        dialog.deleteLater()

    def single_actions(self, menu, row):
        mid = row["id"]
        menu.addAction("修改与选轨", lambda: self.edit(mid=mid))
        menu.addAction("重连原片…", lambda: self.relink(mid))
        rerun = menu.addMenu("重新分析，保留旧版本")
        for layer in lib.LAYERS:
            rerun.addAction(lib.LABELS[layer], lambda checked=False, name=layer: lib.reset(self.db, mid, name))
        rerun.addAction("所有层", lambda: lib.reset(self.db, mid))
        menu.addSeparator()
        if row["pos"] is None:
            menu.addAction("恢复到队列", lambda: lib.rearrange(self.db, mid, "move", len(self.rows)))
        else:
            menu.addAction("移出队列，保留资料", lambda: lib.rearrange(self.db, mid, "archive"))

    def show_errors(self):
        titles = {row["id"]: f'{row["title"]} · 第 {row["ep"]} 集' for row in self.rows}
        messages = [f'{titles[f["id"]]} · {failure_summary(f)}\n{f["error"]}' for f in self.report["failures"]]
        messages.extend(f"{titles[mid]} · 请双击条目选择字幕处理方式。" for mid in self.report["blocked"])
        self.window.report("待处理项目", "\n\n".join(messages), bool(self.report["failures"]))
