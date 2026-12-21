"""Windows panel. Closing the panel does not implicitly destroy an active queue."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

from PySide6.QtCore import QTimer, QSize
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QStackedWidget, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

from . import library as lib
from . import worker
from .preferences import ModelPage
from .queue_page import QueuePage
from .ui import app_style, box, button, error, icon, label
from .viewer import LibraryPage
from .welcome import Welcome


class Window(QMainWindow):
    def __init__(self, home):
        super().__init__()
        self.db = lib.connect(home)
        self.home = lib.home_of(self.db)
        self.quit_token = lib.get(self.db, "quit")
        self.testing = self.leaving = False
        self.cancel_probe = threading.Event()
        self.setWindowTitle("Afterimage  ·  本地影视资料库")
        self.setAcceptDrops(True)
        self.setMinimumSize(1000, 680)
        available = self.screen().availableGeometry()
        self.resize(min(1320, int(available.width() * .88)), min(860, int(available.height() * .88)))
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(196)
        logo = label()
        logo.setPixmap(icon("brand", size=38).pixmap(38, 38))
        brand = box(logo, label("Afterimage", "brand"), None, gap=8)
        brand.setContentsMargins(5, 6, 0, 4)
        nav = QVBoxLayout(rail)
        nav.setContentsMargins(14, 22, 14, 18)
        nav.addLayout(brand)
        nav.addSpacing(30)
        nav.setSpacing(6)
        self.tabs = []
        self.names = ["任务队列", "影视资料", "模型设置"]
        for i, symbol in enumerate(("queue", "library", "models")):
            tab = button("   " + self.names[i], lambda n=i: self.switch(n))
            tab.setCheckable(True)
            tab.setIcon(icon(symbol))
            tab.setIconSize(QSize(20, 20))
            self.tabs.append(tab)
            nav.addWidget(tab)
        nav.addStretch()
        self.hint = button("查看核对建议  ›", self.open_checks, "hint")
        self.hint.setToolTip("处理会自动完成。选择本次观看范围后，可查看仍有疑问的片段。")
        nav.addWidget(self.hint)
        self.last_completed = None
        self.guide = None
        nav.addWidget(button("   入门指南", self.show_guide))
        nav.addWidget(button("   接入 Agent", self.agent_guide))
        self.state = label("本地处理", "small")
        self.state.setContentsMargins(12, 7, 0, 7)
        nav.addWidget(self.state)
        divider = QFrame()
        divider.setObjectName("line")
        nav.addWidget(divider)
        self.tray_option = QCheckBox("最小化到托盘")
        self.tray_option.setContentsMargins(12, 10, 0, 6)
        self.tray_option.setVisible(QSystemTrayIcon.isSystemTrayAvailable())
        self.tray_option.toggled.connect(self.tray_toggle)
        nav.addWidget(self.tray_option)
        exit_btn = button("   完全退出", self.exit_all)
        exit_btn.setIcon(icon("quit"))
        nav.addWidget(exit_btn)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("Afterimage")
        tray_menu = QMenu(self)
        tray_menu.addAction("打开面板", self.restore_panel)
        tray_menu.addAction("继续处理", lambda: self.queue.run())
        tray_menu.addAction("暂停并释放模型", lambda: self.queue.command("release"))
        tray_menu.addAction("完全退出", self.exit_all)
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self.tray_activated)
        self.title = label("", "title")
        self.stack = QStackedWidget()
        self.queue = QueuePage(self)
        self.library = LibraryPage(self)
        self.models = ModelPage(self)
        for page in (self.queue, self.library, self.models):
            self.stack.addWidget(page)
        self.folder = button("添加文件夹", self.queue.pick_dir)
        self.add = button("添加视频", self.queue.pick_files, "primary", "plus")
        self.reload = button("刷新", self.refresh_page)
        self.banner = label("", "muted", True)
        self.banner.hide()
        self.message_timer = QTimer(self)
        self.message_timer.setSingleShot(True)
        self.message_timer.timeout.connect(self.clear_message)
        content = box(box(self.title, None, self.reload, self.folder, self.add),
                      self.banner, self.stack, vertical=True, gap=18)
        content.setContentsMargins(28, 24, 28, 24)
        central = QWidget()
        central.setLayout(box(rail, content, gap=0))
        self.setCentralWidget(central)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.switch(0)
        self.refresh()

    def switch(self, index):
        for i, tab in enumerate(self.tabs):
            tab.setChecked(i == index)
        self.stack.setCurrentIndex(index)
        self.title.setText(self.names[index])
        self.reload.setVisible(index == 1)
        self.add.setVisible(index == 0 and bool(self.queue.rows))
        self.folder.setVisible(index == 0 and bool(self.queue.rows))
        self.update_hint()
        if index == 1:
            self.library.refresh()
        else:
            self.library.stop_audio()

    def refresh_page(self):
        self.library.refresh()
        if self.library.scope:
            self.library.refresh_checks()
            self.library.load(self.library.offset)

    def open_checks(self):
        self.switch(1)
        page = self.library
        if not page.scope:
            page.through.setFocus()
            page.note.setText("确认本次看到哪里，即可查看范围内的核对建议。可以跳过，不影响处理。")
        elif page.suggestions and not page.checking:
            page.open_checks()

    def update_hint(self):
        page = self.library
        if self.stack.currentIndex() == 1:
            self.hint.hide()
        elif page.scope:
            self.hint.setVisible(bool(page.suggestions))
            episodes = {x["episode"] for x in page.suggestions}
            qty = f"{len(episodes)} 集" if len(episodes) > 1 else f"{len(page.suggestions)} 处"
            self.hint.setText(f"可核对  {qty}  ›")
        else:
            self.hint.setText("查看核对建议  ›")
            self.hint.setVisible(any(j["review"] and j["state"] in ("done", "noted")
                                     for row in self.queue.rows for j in row["jobs"]))

    def refresh(self):
        if self.leaving:
            return
        if lib.get(self.db, "quit") != self.quit_token:
            self.close_panel()
            return
        if self.stack.currentIndex() == 1:
            if self.library.removal != lib.get(self.db, "last_removal"):
                self.library.refresh()
            elif self.library.retry.isVisible():
                self.library.refresh_pending()
        self.queue.refresh()
        report = self.queue.report
        completed = tuple((j["job"], j["version"]) for r in self.queue.rows for j in r["jobs"]
                          if j["state"] in ("done", "noted"))
        if completed != self.last_completed:
            self.last_completed = completed
            if self.library.scope and not self.library.checking:
                self.library.refresh_checks()
            self.update_hint()
        status = "后台处理中" if report["worker"] else "后台已停止"
        if report["intent"] == "pause":
            status = "已暂停"
        elif report["interrupted"]:
            status = "上次意外中断"
        elif self.testing:
            status = "模型试跑中"
        self.state.setText("●   " + status)
        self.tray.setToolTip(f'Afterimage · {status} · {int(report["progress"] * 100)}%')

    def check_probe(self):
        if self.cancel_probe.is_set():
            raise lib.Interrupted("试跑已取消")

    def message(self, text, duration=5500):
        self.message_timer.stop()
        self.banner.setText(text)
        self.banner.show()
        if duration:
            self.message_timer.start(duration)

    def clear_message(self):
        self.banner.hide()

    def show_guide(self, *, automatic=False):
        if automatic and (lib.get(self.db, "welcome_seen") or
                          self.db.execute("SELECT 1 FROM media LIMIT 1").fetchone()):
            return
        if self.guide is None:
            self.guide = Welcome(self)
        if not self.guide.isVisible():
            self.guide.show_step(0)
            self.guide.show()
            lib.put(self.db, "welcome_seen", "1")
        self.guide.raise_()
        self.guide.activateWindow()

    def agent_guide(self):
        frozen = getattr(sys, "frozen", False)
        root = Path(sys.executable).parent if frozen else Path(__file__).resolve().parent.parent
        skill = root / "skills" / "afterimage" / "SKILL.md"
        launcher = root / ("Afterimage-CLI.exe" if frozen else "Afterimage.cmd")
        dialog = QDialog(self)
        dialog.setWindowTitle("接入本地 Agent")
        dialog.resize(590, 360)
        prompt = (f"请阅读本机的 {skill}，用以下启动器操作 Afterimage：\n"
                  f'& "{launcher}" --home "{self.home}"\n'
                  "讨论作品之前，以本次对话明确给出的观看进度为准，未提供时先问我。")
        body = QPlainTextEdit(prompt)
        body.setReadOnly(True)
        caption = label("以下路径已按本机安装位置和当前资料库自动生成。把指引交给可信的本地 Agent。查已有资料时可关闭面板和模型。", "muted", True)

        def copy():
            QApplication.clipboard().setText(prompt)
            caption.setText("已复制。指引中包含本机目录，请只发给可信的本地 Agent。")

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(label("让 Agent 使用这份资料库", "h2"))
        layout.addWidget(caption)
        layout.addWidget(body)
        layout.addLayout(box(None, button("关闭", dialog.accept), button("复制指引", copy, "primary")))
        dialog.exec()

    def report(self, title, text, retry=False):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(580, 380)
        body = QPlainTextEdit(text)
        body.setReadOnly(True)
        actions = box(None)
        if retry:
            actions.addWidget(button("重试所有失败项", dialog.accept, "primary"))
        actions.addWidget(button("关闭", dialog.reject))
        layout = QVBoxLayout(dialog)
        layout.addWidget(body)
        layout.addLayout(actions)
        if dialog.exec() and retry:
            lib.retry(self.db)
            self.refresh()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.switch(0)
        self.queue.add([url.toLocalFile() for url in event.mimeData().urls()])
        event.acceptProposedAction()

    def tray_toggle(self, enabled):
        self.tray.setVisible(enabled)

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.restore_panel()

    def restore_panel(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event):
        super().changeEvent(event)
        if self.isMinimized() and hasattr(self, "tray") and self.tray.isVisible():
            QTimer.singleShot(0, self.hide)

    def exit_all(self):
        worker.control(self.db, "quit")
        self.close_panel()

    def close_panel(self):
        self.leaving = True
        self.cancel_probe.set()
        self.timer.stop()
        self.tray.hide()
        self.library.stop_audio()
        self.close()

    def closeEvent(self, event):
        if not self.leaving:
            status = worker.status(self.db)
            if status["worker"] or status["intent"] == "run":
                dlg = QMessageBox(self)
                dlg.setWindowTitle("关闭 Afterimage")
                dlg.setText("后台任务还在运行。关闭面板后如何处理？")
                keep = dlg.addButton("只关面板，后台继续", QMessageBox.AcceptRole)
                stop = dlg.addButton("保存进度并退出", QMessageBox.DestructiveRole)
                dlg.addButton("取消", QMessageBox.RejectRole)
                dlg.setDefaultButton(keep)
                dlg.exec()
                if dlg.clickedButton() == stop:
                    worker.control(self.db, "stop")
                elif dlg.clickedButton() != keep:
                    event.ignore()
                    return
            self.cancel_probe.set()
            self.timer.stop()
            self.tray.hide()
            self.library.stop_audio()
        self.library.remember_through()
        self.leaving = True
        event.accept()


def launch(home):
    app = QApplication.instance() or QApplication([])
    app_style(app)
    try:
        window = Window(home)
    except Exception as exc:
        error(None, exc)
        return
    old_hook = sys.excepthook
    sys.excepthook = lambda kind, exc, trace: error(window, exc)
    try:
        window.show()
        window.show_guide(automatic=True)
        app.exec()
    finally:
        sys.excepthook = old_hook
        window.db.close()
