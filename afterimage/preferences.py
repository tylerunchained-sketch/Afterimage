"""Explicit model connections, validation, and a user-selected short capability check."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QFormLayout, QLineEdit, QMessageBox,
                               QPlainTextEdit, QVBoxLayout, QWidget)

from . import library as lib, media, models
from .ui import background, box, button, combo, error, label, panel

KINDS = [("画面", "visual"), ("声音", "audio"), ("听写", "asr")]


class ConnectionDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("添加或替换接入")
        self.setMinimumWidth(580)
        self.kind = combo(KINDS)
        self.type = combo([("已有服务", "external"), ("本机 llama-server 与已有权重", "managed")])
        self.model = QLineEdit()
        self.model.setPlaceholderText("服务要求的模型名称")
        self.url = QLineEdit("http://127.0.0.1:8080/v1")
        self.server, self.weight, self.projector = QLineEdit(), QLineEdit(), QLineEdit()
        form = QFormLayout()
        form.setVerticalSpacing(12)
        form.addRow("用于", self.kind)
        form.addRow("接入方式", self.type)
        form.addRow("模型名称", self.model)
        form.addRow("API 根地址", self.url)
        self.fields = []
        for name, field, pattern in (("服务程序", self.server, "*.exe"), ("模型权重", self.weight, "*.gguf"),
                                     ("多模态投影", self.projector, "*.gguf")):
            browse = button("选择…", lambda w=field, p=pattern: self.browse(w, p))
            form.addRow(name, box(field, browse))
            self.fields.extend([field, browse])
        self.structured = QCheckBox("声音或听写使用结构化输出（服务需支持 JSON Schema）")
        self.type.currentIndexChanged.connect(self.toggle)
        self.toggle()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(15)
        layout.addLayout(form)
        layout.addWidget(self.structured)
        layout.addWidget(label("仅生成设置草稿。可在高级设置中补充参数，核对后再保存。", "muted"))
        layout.addLayout(box(None, button("取消", self.reject), button("放入草稿", self.accept, "primary")))

    def toggle(self):
        local = self.type.currentData() == "managed"
        self.url.setEnabled(not local)
        for field in self.fields:
            field.setEnabled(local)

    def browse(self, field, pattern):
        path, _ = QFileDialog.getOpenFileName(self, "选取本机文件", "", pattern)
        if path:
            field.setText(path)
            if field == self.weight and not self.model.text():
                self.model.setText(Path(path).stem)

    def spec(self):
        result = {"model": self.model.text().strip()}
        if self.type.currentData() == "external":
            result["base_url"] = self.url.text().strip()
        else:
            result["command"] = [self.server.text(), "-m", self.weight.text(), "--mmproj",
                                 self.projector.text(), "--host", "127.0.0.1", "--port", "{port}"]
        if self.kind.currentData() != "visual" and self.structured.isChecked():
            result["structured"] = True
        return result

    def accept(self):
        if self.type.currentData() == "managed" and not all(
                field.text().strip() for field in (self.server, self.weight, self.projector)):
            return error(self, "请选择服务程序、已有权重和多模态投影文件。其他启动方式可直接编辑高级设置。")
        super().accept()


class ProbeDialog(QDialog):
    def __init__(self, parent, path, info):
        super().__init__(parent)
        self.setWindowTitle("小样本试跑")
        self.setMinimumWidth(485)
        self.kind = combo(KINDS)
        self.mode = combo([(lib.LABELS[m], m) for m in lib.MODES])
        self.visual_type = combo([(lib.LABELS[m], m) for m in lib.VISUAL_TYPES])
        self.kind.currentIndexChanged.connect(lambda: self.visual_type.setEnabled(self.kind.currentData() == "visual"))
        self.track = combo([(name, key) for key, name in info["audio"].items()])
        self.track.setCurrentIndex(self.track.findData(info["track"]))
        self.start, self.end = QLineEdit("0"), QLineEdit(str(min(6., info["duration"])))
        self.gpu = QCheckBox("采样整机显存使用量（需要 nvidia-smi）")
        form = QFormLayout()
        form.addRow("测试内容", self.kind)
        form.addRow("分析档位", self.mode)
        form.addRow("画面类型", self.visual_type)
        form.addRow("音轨", self.track)
        form.addRow("起止时间", box(self.start, label("至"), self.end))
        layout = QVBoxLayout(self)
        layout.setSpacing(15)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.addWidget(label(Path(path).name, "h2", True))
        layout.addWidget(label(f'时长 {lib.stamp(info["duration"])} · 使用已保存的设置，结果不写入资料库。', "muted", True))
        layout.addLayout(form)
        layout.addWidget(self.gpu)
        layout.addLayout(box(None, button("取消", self.reject), button("开始试跑", self.accept, "primary")))


class ModelPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.home = window.home
        self.summary = label("", "muted", True)
        self.editor = QPlainTextEdit()
        self.editor.setStyleSheet("font-family:Consolas,'Microsoft YaHei UI';font-size:14px;")
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setPlaceholderText("{}")
        self.probe_button = button("小样本试跑", self.pick_probe)
        self.note = label("", "muted", True)
        self.reload()
        self.editor.textChanged.connect(lambda: self.note.setText("有未保存的修改，试跑和队列仍使用已保存设置。"))
        top = panel(box(label("模型连接", "h2"), None, button("添加或替换…", self.setup), self.probe_button),
                    self.summary, label("使用已有权重或现有服务。自管模型按需启动，任务结束后自动释放。", "muted"))
        controls = box(label("高级设置", "h2"), None, button("重读", self.reload, "link"),
                       button("检查设置", self.check), button("保存", self.save, "primary"))
        bottom = panel(controls, label(str(self.home / "models.json"), "small", True),
                       self.editor, self.note)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addWidget(top)
        layout.addWidget(bottom, 1)

    def reload(self):
        path = self.home / "models.json"
        self.editor.setPlainText(path.read_text("utf-8-sig") if path.is_file() else "{}")
        try:
            cfg = models.settings(self.home)
        except Exception as exc:
            self.note.setText(str(exc))
            self.summary.setText("设置需要修复")
            return
        lines = []
        for name, kind in KINDS:
            spec = cfg.get(kind)
            state = "沿用声音模型" if kind == "asr" and cfg.get("audio") else "尚未设置"
            if spec:
                method = "自管" if "command" in spec else "已有服务"
                state = f'{spec["model"]}   ·   {method}'
            lines.append(f"{name}     {state}")
        self.summary.setText("\n".join(lines))
        self.note.setText("仅信任自己核实的启动命令。密钥用环境变量名 key_env 引用。")

    def setup(self):
        dialog = ConnectionDialog(self)
        if dialog.exec():
            try:
                cfg = json.loads(self.editor.toPlainText())
                cfg[dialog.kind.currentData()] = dialog.spec()
                self.editor.setPlainText(json.dumps(cfg, indent=2, ensure_ascii=False))
            except Exception as exc:
                error(self, exc)

    def check(self):
        try:
            cfg = models.validate(json.loads(self.editor.toPlainText()), files=True)
            missing = [label for label, key in KINDS[:2] if not cfg.get(key)]
            self.note.setText("设置和文件已检查，实际能力需试跑。" +
                              ("  尚未配置" + "、".join(missing) if missing else ""))
            return cfg
        except Exception as exc:
            error(self, exc)
            return None

    def save(self):
        cfg = self.check()
        if cfg is None:
            return
        remote = any(isinstance(v, dict) and v.get("allow_remote") for v in cfg.values())
        if remote and QMessageBox.question(
                self, "机器外的服务", "此设置允许把所选影片的图片或原声发往指定的外部服务。确认保存？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            models.save(self.home, cfg)
            self.reload()
            self.note.setText("已保存。新设置从下个任务开始使用，已完成的结果仍然保留。")
        except Exception as exc:
            error(self, exc)

    def pick_probe(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择试跑原片")
        if path:
            background(self, lambda: media.inspect(path), lambda info: self.probe(path, info))

    def probe(self, path, info):
        dialog = ProbeDialog(self, path, info)
        if not dialog.exec():
            return
        try:
            start, end = lib.seconds(dialog.start.text()), lib.seconds(dialog.end.text())
        except ValueError as exc:
            return error(self, exc)
        kind, mode = dialog.kind.currentData(), dialog.mode.currentData()
        visual_type = dialog.visual_type.currentData()
        track, gpu = dialog.track.currentData(), dialog.gpu.isChecked()
        self.window.testing = True
        self.probe_button.setEnabled(False)
        self.note.setText("试跑中，正在读取所选片段…")

        def task():
            from .pipeline import probe
            return probe(self.home, path, kind, start, end, mode, track, gpu=gpu,
                         check=self.window.check_probe, visual_type=visual_type)

        def finished():
            self.window.testing = False
            self.probe_button.setEnabled(True)
            self.note.setText("试跑已结束。自管进程已释放。")

        def report(result):
            dlg = QDialog(self)
            dlg.resize(700, 530)
            dlg.setWindowTitle("小样本试跑结果")
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
            layout = QVBoxLayout(dlg)
            layout.addWidget(label(f'总耗时 {result["total_seconds"]} 秒  ·  加载 {result["loaded_seconds"]} 秒', "h2"))
            layout.addWidget(label("请对照原片核实实际观察。显存为整机采样值，包含其他程序。", "muted"))
            layout.addWidget(view)
            layout.addLayout(box(None, button("关闭", dlg.accept)))
            dlg.exec()

        background(self, task, report, finished)
