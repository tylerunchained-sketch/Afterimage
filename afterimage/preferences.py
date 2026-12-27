"""Explicit model connections, validation, and a user-selected short capability check."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import api_keys, media, models, prompt_files, providers, skill
from . import library as lib
from .ui import background, box, button, combo, error, label, panel

KINDS = [("画面理解", "visual"), ("声音理解", "audio"), ("台词听写", "asr")]


class ConnectionDialog(QDialog):
    def __init__(self, parent, role, previous):
        super().__init__(parent)
        self.role = role
        self.previous = previous
        self.setWindowTitle("配置" + {k: n for n, k in KINDS}[role])
        self.setFixedWidth(570)
        choices = [("自定义 API / 本地服务", "custom"), ("本机 llama-server 与已有权重", "managed")]
        self.presets = {p.name: p for p in providers.PRESETS if role in p.models}
        choices.extend((name, name) for name in self.presets)
        if role == "asr":
            choices.append(("沿用声音理解模型", "inherit"))
        self.source = combo(choices)
        self.api = combo([(name, k) for k, (name, roles) in providers.APIS.items() if role in roles])
        self.model = QLineEdit()
        self.model.setPlaceholderText("服务要求的模型 ID")
        self.url = QLineEdit()
        self.auth = combo([("填写 API Key", "paste"), ("环境变量名", "env"), ("无需密钥", "none")])
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("由当前 Windows 账户加密保存")
        self.env = QLineEdit()
        self.env.setPlaceholderText("例如 OPENAI_API_KEY，勿在此填写密钥")
        self.form = form = QFormLayout()
        form.setVerticalSpacing(12)
        form.addRow("服务来源", self.source)
        form.addRow("接口格式", self.api)
        form.addRow("模型名称", self.model)
        form.addRow("API 根地址", self.url)
        form.addRow("认证方式", self.auth)
        form.addRow("API Key", self.key)
        form.addRow("变量名", self.env)
        self.server, self.weight, self.projector = QLineEdit(), QLineEdit(), QLineEdit()
        for name, field, pattern in (("服务程序", self.server, "*.exe"), ("模型权重", self.weight, "*.gguf"),
                                     ("多模态投影", self.projector, "*.gguf")):
            browse = button("选择…", lambda w=field, p=pattern: self.browse(w, p))
            form.addRow(name, box(field, browse))
        self.structured = QCheckBox("使用 JSON Schema（需服务支持）")
        form.addRow("结构化输出", self.structured)
        self.hint = label("", "muted", True)
        self.source.currentIndexChanged.connect(self.reset)
        self.auth.currentIndexChanged.connect(self.toggle)
        self.api.currentIndexChanged.connect(self.toggle)
        self.url.textChanged.connect(self.toggle)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(15)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        layout.addLayout(box(None, button("取消", self.reject), button("放入草稿", self.accept, "primary")))
        source = next((p.name for p in self.presets.values() if p.root == previous.get("base_url")
                       and p.models[role][0] == previous.get("api", "chat")), "custom")
        if "command" in previous:
            source = "managed"
        self.source.setCurrentIndex(self.source.findData(source))
        self.reset()
        if previous and "base_url" in previous:
            self.api.setCurrentIndex(self.api.findData(previous.get("api", "chat")))
            self.model.setText(previous["model"])
            self.url.setText(previous["base_url"])
            self.env.setText(previous.get("key_env", ""))
            method = "paste" if "key_dpapi" in previous else "env" if previous.get("key_env") else "none"
            self.auth.setCurrentIndex(self.auth.findData(method))
            self.structured.setChecked(previous.get("structured", False))
        self.toggle()

    def reset(self):
        preset = self.presets.get(self.source.currentData())
        self.key.clear()
        self.env.setText(preset.env if preset else "")
        self.auth.setCurrentIndex(0 if preset else 2)
        api, model = preset.models[self.role] if preset else ("chat", "")
        self.api.setCurrentIndex(self.api.findData(api))
        self.url.setText(preset.root if preset else "http://127.0.0.1:8080/v1")
        self.model.setText(model)
        self.structured.setChecked(False)
        self.toggle()

    def toggle(self):
        source = self.source.currentData()
        external = source not in ("managed", "inherit")
        api = self.api.currentData()
        self.api.setEnabled(source == "custom")
        self.url.setReadOnly(source != "custom" and api != "frames")
        self.form.setRowVisible(self.api, external)
        self.form.setRowVisible(self.model, source != "inherit" and api != "deepseek_asr")
        self.form.setRowVisible(self.url, external)
        self.form.setRowVisible(self.auth, external)
        self.form.setRowVisible(self.key, external and self.auth.currentData() == "paste")
        self.form.setRowVisible(self.env, external and self.auth.currentData() == "env")
        self.key.setPlaceholderText("留空可沿用当前地址的密钥" if self.can_reuse() else "由当前 Windows 账户加密保存")
        for index in range(7, 10):
            self.form.setRowVisible(index, source == "managed")
        self.form.setRowVisible(self.structured, source in ("custom", "managed") and
                                self.role != "visual" and api == "chat")
        self.hint.setText("可填百炼工作空间的兼容 API 根地址。短于四帧会改为按图片发送。" if api == "frames" else {
            "managed": "此处新建本机启动命令。已有自定义命令请到高级设置中编辑。",
            "inherit": "仅在导入时明确选择听写才会使用。声音模型需要支持听写。",
            "custom": "填入 API 根地址，程序会按接口格式自动追加请求路径。请核对服务地址。"
        }.get(source, "可更改模型 ID。保存后用小样本试跑，确认该账户和模型支持此类输入。"))
        self.adjustSize()

    def can_reuse(self):
        return "key_dpapi" in self.previous and self.previous.get("base_url") == self.url.text().strip()

    def browse(self, field, pattern):
        path, _ = QFileDialog.getOpenFileName(self, "选取本机文件", "", pattern)
        if path:
            field.setText(path)
            if field == self.weight and not self.model.text():
                self.model.setText(Path(path).stem)

    def spec(self):
        source = self.source.currentData()
        if source == "inherit":
            return None
        model = self.model.text().strip()
        if source == "managed":
            if not all(field.text().strip() for field in (self.server, self.weight, self.projector)):
                raise ValueError("请选择服务程序、已有权重和多模态投影文件。")
            result = {"command": [self.server.text(), "-m", self.weight.text(), "--mmproj",
                                  self.projector.text(), "--host", "127.0.0.1", "--port", "{port}"]}
        else:
            root = self.url.text().strip()
            api = self.api.currentData()
            if api == "deepseek_asr":
                model = "asr"
            if self.previous.get("base_url") == root and self.previous.get("api", "chat") == api:
                result = self.previous.copy()
            else:
                result = self.presets[source].spec(self.role) if source in self.presets else {"base_url": root}
                if api != "chat":
                    result["api"] = api
            result["base_url"] = root
            result.pop("allow_remote", None)
            result.pop("key_env", None)
            result.pop("key_dpapi", None)
            if urlsplit(root).hostname not in ("127.0.0.1", "::1", "localhost"):
                result["allow_remote"] = True
            auth = self.auth.currentData()
            if auth == "env":
                name = self.env.text().strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
                    raise ValueError("请填写环境变量名。直接填密钥请切换认证方式。")
                result["key_env"] = name
            elif auth == "paste":
                key = self.key.text().strip()
                if not key and self.can_reuse():
                    result["key_dpapi"] = self.previous["key_dpapi"]
                else:
                    result["key_dpapi"] = api_keys.seal(key, root)
            elif source in self.presets:
                raise ValueError("该服务需要 API Key 或环境变量。")
        result["model"] = model
        if self.role in models.PACKS and "prompt_files" in self.previous:
            result["prompt_files"] = self.previous["prompt_files"].copy()
        if source in ("custom", "managed") and self.role != "visual" and self.api.currentData() == "chat":
            if self.structured.isChecked():
                result["structured"] = True
            else:
                result.pop("structured", None)
        models.validate({self.role: result})
        return result

    def accept(self):
        try:
            self.result_spec = self.spec()
        except (ValueError, OSError) as exc:
            return error(self, exc)
        super().accept()

    def done(self, result):
        self.key.clear()
        super().done(result)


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
        self.editor = QPlainTextEdit()
        self.editor.setStyleSheet("font-family:Consolas,'Microsoft YaHei UI';font-size:14px;")
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setPlaceholderText("{}")
        self.probe_button = button("小样本试跑", self.pick_probe)
        self.note = label("", "muted", True)
        self.rows = {}
        self.prompt_rows = {}
        lines = []
        for name, role in KINDS:
            state = label("", "muted")
            pause = button("暂缓", lambda k=role: self.defer(k), "link")
            self.rows[role] = state, pause
            lines.append(box(label(name), state, None, pause, button("配置…", lambda k=role: self.setup(k))))
            if role in models.PACKS:
                filename = label("", "muted")
                pick = button("选择文件…", lambda k=role: self.choose_prompt(k))
                clear = button("恢复内置", lambda k=role: self.choose_prompt(k, reset=True), "link")
                title = lib.LABELS[role] + "提示词"
                pick.setAccessibleName("选择" + title + "文件")
                clear.setAccessibleName("恢复内置" + title)
                self.prompt_rows[role] = filename, clear, pick
                lines.append(box(label(title), filename, None, clear, pick))
        top = panel(box(label("分析来源", "h2"), label("本地模型 / 云端 API", "muted"), None, self.probe_button), *lines,
                    label("文本字幕在本机读取。听写只用于明确选择听写的影片。暂缓保留进度，恢复后可补做。", "muted", True))
        controls = box(button("高级设置  ▾", self.toggle_editor, "link"), None,
                       button("重读", self.reload, "link"), button("检查设置", self.check),
                       button("保存", self.save, "primary"))
        self.path = label(str(self.home / "models.json"), "small", True)
        bottom = panel(controls, self.path, self.editor, self.note)
        self.editor.hide()
        self.path.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.addWidget(top)
        layout.addWidget(bottom)
        layout.addStretch()
        self.editor.textChanged.connect(self.preview)
        self.reload()

    def toggle_editor(self):
        show = self.editor.isHidden()
        self.editor.setVisible(show)
        self.path.setVisible(show)
        self.layout().setStretch(1, int(show))
        self.layout().setStretch(2, int(not show))

    def reload(self):
        path = self.home / "models.json"
        self.editor.setPlainText(path.read_text("utf-8-sig") if path.is_file() else "{}")
        if self.preview():
            self.note.setText("选择本机服务或云端 API。直接填写的密钥由当前 Windows 账户加密保存。")
        elif self.editor.isHidden():
            self.toggle_editor()

    def preview(self):
        try:
            cfg = models.validate(json.loads(self.editor.toPlainText()))
        except ValueError as exc:
            self.note.setText(str(exc))
            for filename, clear, pick in self.prompt_rows.values():
                filename.setText("请修复高级设置")
                filename.setToolTip("")
                pick.setEnabled(False)
                clear.setEnabled(False)
            for state, _ in self.rows.values():
                state.setText("请修复高级设置")
            return False
        for role, (filename, clear, pick) in self.prompt_rows.items():
            spec = cfg.get(role, {})
            path = prompt_files.selected(spec)
            title = lib.LABELS[role]
            name = Path(path).name if path else ("内置" if spec else f"先配置{title}模型")
            filename.setText(name if len(name) < 46 else name[:42] + "…")
            filename.setToolTip(path or f"为当前{title}模型选择提示词文件。切换模型 ID 时自动切换。")
            pick.setEnabled(bool(spec))
            clear.setEnabled(bool(path))
        for role, (state, pause) in self.rows.items():
            spec = cfg.get(role)
            text = "沿用声音模型" if role == "asr" and cfg.get("audio") else "尚未设置"
            if spec:
                root = spec.get("base_url")
                service = next((p.name for p in providers.PRESETS if p.root == root),
                               urlsplit(root).hostname if root else "本机自管")
                text = f'{service}   ·   {spec["model"]}'
                if spec.get("concurrency", 1) > 1:
                    text = f'并发 {spec["concurrency"]}   ·   {text}'
            if role in models.deferred(cfg):
                text = "暂缓   ·   " + text
            inherited = role == "asr" and not spec and "audio" in cfg.get("defer", [])
            pause.setEnabled(not inherited)
            pause.setText("恢复" if role in models.deferred(cfg) else "暂缓")
            state.setText(text if len(text) < 50 else text[:47] + "…")
            state.setToolTip(text)
        self.note.setText("草稿尚未保存。试跑和队列仍使用已保存的设置。")
        return True

    def choose_prompt(self, role, *, reset=False):
        """Change just this model's binding, including for custom managed commands."""
        try:
            cfg = models.validate(json.loads(self.editor.toPlainText()))
            spec = cfg[role]
            paths = spec.setdefault("prompt_files", {})
            if reset:
                paths.pop(spec["model"], None)
                if not paths:
                    del spec["prompt_files"]
            else:
                root, _ = skill.installation()
                examples = root / ("prompts/audio" if role == "audio" else "prompts")
                initial = paths.get(spec["model"], str(examples) if examples.is_dir() else "")
                path, _ = QFileDialog.getOpenFileName(self, f"选择{lib.LABELS[role]}提示词文件",
                                                     initial, "提示词文件 (*.json)")
                if not path:
                    return
                paths[spec["model"]] = path
                models.mount(spec, role)
            self.editor.setPlainText(json.dumps(cfg, indent=2, ensure_ascii=False))
        except ValueError as exc:
            error(self, exc)

    def edit(self, role, *, pause=False):
        cfg = models.validate(json.loads(self.editor.toPlainText()))
        roles = set(cfg.get("defer", []))
        if pause and role not in roles:
            roles.add(role)
        else:
            roles.discard(role)
        if roles:
            cfg["defer"] = sorted(roles)
        else:
            cfg.pop("defer", None)
        return cfg

    def defer(self, role):
        try:
            cfg = self.edit(role, pause=True)
            self.editor.setPlainText(json.dumps(cfg, indent=2, ensure_ascii=False))
        except ValueError as exc:
            error(self, exc)

    def setup(self, role):
        try:
            cfg = self.edit(role)
            dialog = ConnectionDialog(self, role, cfg.get(role, {}))
            if dialog.exec():
                if dialog.result_spec is None:
                    cfg.pop(role, None)
                else:
                    cfg[role] = dialog.result_spec
                self.editor.setPlainText(json.dumps(cfg, indent=2, ensure_ascii=False))
            dialog.deleteLater()
        except ValueError as exc:
            error(self, exc)

    def check(self):
        try:
            cfg = models.validate(json.loads(self.editor.toPlainText()), files=True)
            missing = [label for label, key in KINDS[:2] if not cfg.get(key) and key not in models.deferred(cfg)]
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
        remote = []
        for name, kind in KINDS:
            spec = cfg.get(kind, cfg.get("audio") if kind == "asr" else None)
            if kind not in models.deferred(cfg) and spec and spec.get("allow_remote") and "base_url" in spec:
                if kind in models.PACKS and (path := prompt_files.selected(spec)):
                    name += f"（含 {Path(path).name} 的提示词）"
                remote.append(f"{name} → {spec['base_url']}")
        if remote and QMessageBox.question(
                self, "机器外的服务", "试跑和队列会把对应的取样图或原声片段发往以下地址。确认保存？\n\n"
                + "\n".join(remote),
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
