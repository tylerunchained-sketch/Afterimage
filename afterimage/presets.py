"""Batch changes to the queue keep each unselected option as it was."""
from PySide6.QtWidgets import QDialog, QFormLayout, QListWidget

from . import library as lib, portrait_setup
from .ui import box, button, combo, error, label


def choices(values):
    return combo([("保持各自设置", None)] + [(lib.LABELS[key], key) for key in values])


class Presets(QDialog):
    def __init__(self, parent, rows):
        super().__init__(parent)
        self.db = parent.db
        self.rows = [row for row in rows if row["pos"] is not None]
        self.setWindowTitle("修改分析预设")
        self.resize(530, 420)
        self.mode = choices(lib.MODES)
        self.visual = choices(lib.VISUAL_TYPES)
        self.index = combo([("保持各自设置", None), ("关闭自动索引", ""),
                            ("自动建立 · 动画", "animation"), ("自动建立 · 真人", "live")])
        self.setup = button("角色索引设置…", lambda: portrait_setup.Settings(self, self.index.currentData()).exec())
        form = QFormLayout()
        form.addRow("分析档位", self.mode)
        form.addRow("画面类型", self.visual)
        form.addRow("角色识别索引", box(self.index, self.setup))
        self.listing = QListWidget()
        self.apply = button("应用预设", self.accept, "primary")
        self.notice = label("", "muted", True)
        self.setLayout(box(label(f"已选 {len(self.rows)} 项 · 跳过已移出条目", "h2"), form,
                           self.listing, self.notice, box(None, button("取消", self.reject), self.apply),
                           vertical=True))
        self.layout().setContentsMargins(22, 20, 22, 20)
        for control in (self.mode, self.visual, self.index):
            control.currentIndexChanged.connect(self.preview)
        self.preview()

    def preview(self):
        mode, visual, kind = (c.currentData() for c in (self.mode, self.visual, self.index))
        self.setup.setEnabled(bool(kind))
        self.listing.clear()
        count = 0
        for row in self.rows:
            layers = []
            changed = mode and mode != row["mode"]
            if changed or visual and visual != row["visual_type"]:
                layers.append("画面")
            if changed and row["track"] is not None:
                layers.append("声音")
                if row["asr"]:
                    layers.append("听写")
            effects = ["重新排队 " + "、".join(layers)] if layers else []
            if kind is not None and (kind or None) != row["portrait_kind"]:
                effects.append("自动索引 " + lib.LABELS[kind] if kind else "关闭自动索引")
            count += bool(effects)
            current = f'{lib.LABELS[row["mode"]]} / {lib.LABELS[row["visual_type"]]}'
            if row["portrait_kind"]:
                current += " / " + lib.LABELS[row["portrait_kind"]] + "索引"
            self.listing.addItem(f'{row["title"]} · 第 {row["ep"]} 集 · {current}　' +
                                 ("，".join(effects) or "不变"))
        self.apply.setEnabled(bool(count))
        self.apply.setText(f"应用到 {count} 项")
        self.notice.setText("更改档位或画面类型会重新排队对应分析，旧记录保留。运行中的队列会按新设置继续，"
                            "云端分析可能再次计费。只改索引会保留画面、声音、字幕和已有索引。")

    def accept(self):
        kind = self.index.currentData()
        if kind and not portrait_setup.configured(self, kind):
            return
        try:
            lib.apply_presets(self.db, self.rows, mode=self.mode.currentData(),
                              visual_type=self.visual.currentData(), portrait_kind=kind)
        except Exception as exc:
            return error(self, exc)
        super().accept()
