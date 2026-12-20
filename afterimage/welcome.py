"""Optional desktop walkthrough. No probes, model launches or queue changes."""
import shutil

from PySide6.QtWidgets import QDialog, QVBoxLayout

from . import __version__, models
from .ui import box, button, label, panel


class Welcome(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("Afterimage  ·  入门指南")
        self.setFixedWidth(580)
        self.progress = label("", "small")
        self.title = label("", "title")
        self.intro = label("", wrap=True)
        self.action = label("", "h2")
        self.detail = label("", wrap=True)
        self.note = label("", "muted", True)
        self.back = button("上一步", lambda: self.show_step(self.step - 1))
        self.forward = button("下一步", self.advance, "primary")
        self.forward.setDefault(True)
        self.jump = button("", self.go_to_page, "link")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)
        layout.addLayout(box(label(f"Afterimage   /   {__version__}", "muted"), None, self.progress))
        layout.addWidget(self.title)
        layout.addWidget(self.intro)
        layout.addWidget(panel(self.action, self.detail, self.note, gap=12))
        layout.addStretch()
        layout.addLayout(box(button("关闭指南", self.reject, "link"), None,
                             self.jump, self.back, self.forward))
        self.setMinimumHeight(412)

    def show_step(self, step):
        self.step = step
        self.progress.setText(f"0{step + 1}    /    03")
        self.back.setVisible(step != 0)
        self.forward.setText("去接入 Agent" if step == 2 else "下一步")
        if step == 0:
            self.title.setText("先选一段熟悉的视频")
            self.intro.setText("试着找回一个你记得的镜头。Afterimage 会按原片时间分别保存画面、声音和字幕记录，方便你和本地 Agent 回看。")
            self.action.setText("任务队列  /  拖入视频")
            self.detail.setText("核对作品名、集数、音轨和资料保存位置，先选「标准」。没有文本字幕时，可标记缺失继续。点「加入队列」后还不会启动模型。")
            missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
            self.note.setText("找不到 " + "、".join(missing) + "。请先安装 FFmpeg 和 FFprobe，加入 PATH 后重启。已有文字资料仍能查。"
                              if missing else "已找到 FFmpeg 和 FFprobe。已有资料可以直接去「影视资料」查阅。")
            self.jump.setText("去任务队列")
        elif step == 1:
            self.title.setText("先试一小段，再处理整集")
            self.intro.setText("画面、声音和台词听写可以分别选本地模型或云端 API。只有一种服务时，可以暂缓其他项目，以后再补做。文本字幕直接在本机读取。")
            self.action.setText("模型设置  /  配置")
            self.detail.setText("选择服务、核对模型，按需填写 API Key。放入草稿并保存后，用「小样本试跑」核对效果，再回任务队列点「开始处理」。云端会收到相应图片或原声。")
            try:
                cfg = models.settings(self.window.home)
                missing = [title for key, title in (("visual", "画面"), ("audio", "声音"))
                           if key not in cfg and key not in models.deferred(cfg)]
                status = "还需配置或暂缓" + "、".join(missing) + "。" if missing else "已选择分析方式。"
            except (OSError, ValueError, models.ModelError):
                status = "模型设置无法读取，请在模型设置页检查。"
            self.note.setText(status + "查已有资料可跳过这一步。")
            self.jump.setText("去模型设置")
        else:
            self.title.setText("告诉 Agent 你看到哪里了")
            self.intro.setText("在「影视资料」选择作品，填写「本次看到」。看完第 2 集填 2，第 3 集看到 12 分 30 秒填 3@12:30。处理整季也可以只聊前几集。")
            self.action.setText("接入 Agent  /  复制指引")
            self.detail.setText("把指引发给可信的本地 Agent，带上作品名，试着问「我看到第 3 集 12:30。下雨时，那个站在人群外的人是谁？给我看前后两个镜头。」")
            self.note.setText("相似外观只提供线索。点开分镜核对动作，需要时再确认名字。左侧随时能重开本指南。")
            self.jump.setText("去影视资料")

    def go_to_page(self):
        self.accept()
        self.window.switch((0, 2, 1)[self.step])

    def advance(self):
        if self.step < 2:
            self.show_step(self.step + 1)
        else:
            self.accept()
            self.window.agent_guide()
