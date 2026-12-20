"""Optional local model setup and a scoped, queue-independent backfill."""
from contextlib import closing
import json
from threading import Event

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QFileDialog, QFormLayout, QLineEdit, QProgressBar

from . import library as lib, portrait_runner as runner, reader, runtime
from .ui import background, box, button, combo, error, label


def kinds():
    return [(lib.LABELS[k], k) for k in runner.KINDS]


class Settings(QDialog):
    def __init__(self, parent, kind):
        super().__init__(parent)
        self.kind = kind
        self.setWindowTitle("角色索引设置 · " + lib.LABELS[kind])
        self.setMinimumWidth(550)
        try:
            cfg = runner.settings(kind)
        except (ValueError, OSError):
            cfg = {}
        form = QFormLayout()
        self.paths = {}
        for key, name in (("python", "独立 Python"), ("detector", "检测模型"), ("encoder", "特征模型")):
            field = self.paths[key] = QLineEdit(cfg.get(key, ""))
            form.addRow(name, box(field, button("选择…", lambda checked=False, k=key: self.pick(k))))
        self.device = combo([("CPU", "cpu")] + ([("CUDA", "cuda")] if kind == "animation" else []))
        self.device.setCurrentIndex(max(0, self.device.findData(cfg.get("device"))))
        form.addRow("运行设备", self.device)
        pair = "DeepGHS 动画头部检测和 AAR-AnimeReID" if kind == "animation" else "YuNet 和 SFace"
        self.setLayout(box(label(f"选择本机可信的 python.exe 和 {pair} 两个 ONNX 文件。", wrap=True),
                           form, label("只在本机运行。环境需装 NumPy、Pillow、OpenCV，动画另需 ONNX Runtime。"
                                       "可请本地 Agent 按 docs/characters.md 准备。保存后本机各资料库共用此设置。",
                                       "muted", True),
                           box(None, button("取消", self.reject), button("保存", self.accept, "primary")),
                           vertical=True))
        self.layout().setContentsMargins(22, 20, 22, 20)

    def pick(self, key):
        file = QFileDialog.getOpenFileName(self, "选择文件", self.paths[key].text(),
                                           "Python (python.exe)" if key == "python" else "ONNX (*.onnx)")[0]
        if file:
            self.paths[key].setText(file)

    def accept(self):
        try:
            runner.save(self.kind, dict(device=self.device.currentData(),
                                        **{k: v.text().strip() for k, v in self.paths.items()}))
        except Exception as exc:
            return error(self, exc)
        super().accept()


def configured(parent, kind):
    try:
        runner.validate(kind, runner.settings(kind))
        return True
    except (OSError, ValueError):
        return bool(Settings(parent, kind).exec())


def backfill(home, targets, kind, check, report):
    with closing(lib.connect(home)) as db, runtime.exclusive(home, "engine"):
        total = reused = regions = 0
        for i, (mid, scope, filters) in enumerate(targets):
            check()
            row = lib.medium(db, mid)
            if row["title"] != scope.title or row["ep"] != scope.episode:
                raise ValueError("条目已变化，请重新选择。")
            result = runner.process(db, scope, kind, mid=mid, check=check,
                                    report=lambda done, count: report(i, done, count), **filters)
            total += result["indexed"]
            reused += result["reused"]
            regions += result["regions"]
        return total, reused, regions


class Backfill(QDialog):
    def __init__(self, parent, db, rows, *, scope=None, filters=None):
        super().__init__(parent)
        self.setWindowTitle("补建角色索引")
        self.setMinimumWidth(480)
        self.home = lib.home_of(db)
        self.targets = []
        self.choice = combo()
        self.kind = combo(kinds())
        self.cancelled = Event()
        self.running = self.updated = False
        for row in rows:
            ep, mid = row["ep"], row["id"]
            edge = scope.at if scope and scope.episode == ep else None
            target = (mid, reader.Scope(row["title"], ep, edge), dict(filters or {}))
            self.targets.append(target)
            self.choice.addItem(f'{row["title"]} · 第 {ep} 集 · #{mid}', [target])
        if len(rows) > 1:
            self.choice.addItem(f"全部所选条目（{len(rows)} 项）", self.targets)
            self.choice.setCurrentIndex(len(rows))
        self.choice.currentIndexChanged.connect(lambda: self.suggest(db))
        self.suggest(db)
        self.setup = button("角色索引设置…", lambda: Settings(self, self.kind.currentData()).exec())
        self.setup.setEnabled(self.kind.currentIndex() >= 0)
        self.kind.currentIndexChanged.connect(lambda i: self.setup.setEnabled(i >= 0))
        self.run = button("开始补建", self.start, "primary")
        self.stop = button("取消", self.reject)
        self.progress = QProgressBar()
        self.progress.hide()
        self.notice = label("", "muted", True)
        self.notice.setText("只用已保存的取样图，跳过已有索引。不重新分析影片，也不启动队列。")
        hint = "选择要补建的集数"
        if scope:
            hint += " · 仅限当前观看范围和时间筛选"
        self.setLayout(box(label(hint, "h2", True), self.choice, box(label("角色类型"), self.kind, None, self.setup),
                           self.notice, self.progress, box(None, self.stop, self.run), vertical=True))
        self.layout().setContentsMargins(22, 20, 22, 20)

    def suggest(self, db):
        modes = set()
        for mid, _, _ in self.choice.currentData():
            info = json.loads(lib.medium(db, mid)["info"])
            modes.add(info.get("portrait_kind") or ("live" if info.get("visual_type") in
                                                    ("live", "live_storyboard") else "animation"))
        self.kind.setCurrentIndex(self.kind.findData(next(iter(modes))) if len(modes) == 1 else -1)

    def start(self):
        kind = self.kind.currentData()
        if not kind:
            return error(self, "请选择动画或真人。混合类型可分批补建。")
        if runtime.busy(self.home, "engine"):
            return error(self, "当前队列或试跑正在使用模型。请等它结束或释放模型后补建。也可以在任务队列右键修改分析预设，开启自动索引。")
        if not configured(self, kind):
            return
        targets, home = self.choice.currentData(), self.home
        self.running = True
        self.cancelled.clear()
        for control in (self.choice, self.kind, self.setup, self.run):
            control.setEnabled(False)
        self.stop.setText("停止并保留进度")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.notice.setText("正在核对已有取样图…")
        state = []
        cancel = self.cancelled

        def check():
            if cancel.is_set():
                raise lib.Interrupted

        def report(i, done, count):
            state[:] = [i, done, count]

        def refresh():
            if state and not cancel.is_set():
                i, done, count = state
                self.notice.setText(f"第 {i+1}/{len(targets)} 项 · 已索引 {done}/{count} 张")
                self.progress.setRange(0, max(1, count))
                self.progress.setValue(done)

        timer = QTimer(self)
        timer.timeout.connect(refresh)
        timer.start(200)

        def work():
            try:
                return backfill(home, targets, kind, check, report)
            except lib.Interrupted:
                return None

        def finished():
            timer.stop()
            self.running = False
            self.progress.hide()
            for control in (self.choice, self.kind, self.setup, self.run):
                control.setEnabled(True)
            self.stop.setText("关闭")
            self.notice.setText("已保存完成的部分，可以继续补建。")

        def complete(result):
            self.updated = True
            if result is None:
                return
            done, reused, regions = result
            if not done + reused:
                self.notice.setText("所选范围没有可用取样图。请检查时间筛选或先完成画面分析。")
                return
            self.notice.setText(f"完成 · 新建 {done} 张，复用 {reused} 张，检测到 {regions} 个位置。"
                                "到「认识角色」查看候选并确认姓名。")
            for control in (self.choice, self.kind, self.setup):
                control.setEnabled(False)
            self.stop.hide()
            self.run.setText("完成")
            self.run.clicked.disconnect()
            self.run.clicked.connect(self.accept)

        background(self, work, complete, finished)

    def reject(self):
        if self.running:
            self.cancelled.set()
            self.notice.setText("正在停止，已完成的部分会保留…")
            return
        super().reject()
