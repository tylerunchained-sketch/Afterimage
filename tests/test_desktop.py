"""Interaction tests use synthetic media, the native Qt event loop and an isolated home."""
import os
import time
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from afterimage import desktop, importer, library as lib, models, ui, worker
from .support import FilmCase
from .test_worker import fixture


class DesktopTests(FilmCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        ui.app_style(cls.app)

    def panel(self):
        window = desktop.Window(self.home)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        self.app.processEvents()
        self.addCleanup(window.db.close)
        self.addCleanup(window.close_panel)
        return window

    def wait_until(self, condition):
        deadline = time.monotonic() + 14
        while not condition():
            self.app.processEvents()
            if time.monotonic() >= deadline:
                self.fail("desktop condition timed out")
            time.sleep(.03)

    def test_import_decisions(self):
        w = self.panel()
        paths = [self.film("海岸 01.mkv", embedded=True), self.film("海岸 02.mkv"),
                 self.film("海岸 03.mkv", audio=False)]
        rows, errors = importer.scan(paths)
        self.assertFalse(errors)
        dialog = importer.ImportDialog(w, rows)
        self.assertEqual(dialog.policy.currentData(), "text")
        dialog.ep.setValue(12)
        dialog.list.setCurrentCell(1, 0)
        self.assertEqual(dialog.policy.currentData(), "wait")
        self.assertEqual(rows[0]["ep"], 12)
        dialog.policy.setCurrentIndex(2)
        dialog.list.setCurrentCell(2, 0)
        self.assertEqual(rows[1]["subs"], lib.ASR)
        self.assertFalse(dialog.policy.model().item(2).isEnabled())
        sidecar = self.root / "补选.srt"
        sidecar.write_text("1\n00:00:00,000 --> 00:00:02,000\n下雨了", "utf8")
        dialog.add_subs([sidecar])
        dialog.accept()
        self.assertEqual(rows[2]["subs"], [str(sidecar)])
        with patch.object(importer.ImportDialog, "exec", return_value=1):
            w.queue.confirm((rows, []), [])
        self.assertEqual(w.queue.view.rowCount(), 3)
        w.queue.move(1)
        self.assertEqual(w.queue.view.currentRow(), 1)
        QTest.mouseClick(w.queue.urgent, Qt.LeftButton)
        self.assertTrue(w.queue.current()["urgent"])

    def test_detach_reconnect_and_offline(self):
        path = self.film(seconds=12)
        self.add(path)
        models.save(self.home, fixture(self.root, "slow"))
        first = self.panel()
        QTest.mouseClick(first.queue.start, Qt.LeftButton)
        self.wait_until(lambda: worker.status(self.db)["worker"])
        with patch.object(QMessageBox, "exec", return_value=0), \
             patch.object(QMessageBox, "clickedButton", lambda msg: msg.defaultButton()):
            first.close()
        self.assertFalse(first.isVisible())
        self.assertTrue(worker.status(self.db)["worker"])
        second = self.panel()
        second.refresh()
        self.assertTrue(second.queue.report["worker"])
        self.wait_until(lambda: not worker.status(self.db)["worker"])
        path.rename(self.root / "离线.mkv")
        second.refresh()
        self.assertEqual(second.queue.report["progress"], 1.)
        QTest.mouseClick(second.tabs[1], Qt.LeftButton)
        page = second.library
        self.assertIsNone(page.scope)
        page.through.setText("1")
        page.confirm()
        page.layer.setCurrentIndex(page.layer.findData("visual"))
        page.search()
        self.assertTrue(page.selected)
        self.assertTrue(page.frames)
        self.assertIsNotNone(page.preview.pixmap())
        self.assertFalse(page.preview.pixmap().isNull())
        page.through.setText("1@0.1")
        self.assertIsNone(page.scope)
        self.assertIsNone(page.selected)
        self.assertFalse(page.frames)
        page.confirm()
        self.assertEqual(page.results.rowCount(), 0)
        worker.control(self.db, "quit")
        second.refresh()
        self.assertFalse(second.isVisible())
