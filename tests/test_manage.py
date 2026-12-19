"""Native widget and keyboard paths with isolated, generated titles only."""
import os
import time
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from afterimage import desktop, manage, storage, ui
from .test_storage import SyntheticLibrary


class ManageTests(SyntheticLibrary):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        ui.app_style(cls.app)

    def setUp(self):
        super().setUp()
        self.first = self.add()
        self.second = self.add(ep=2)
        self.a, self.shared = self.record(self.first, "orange", "gray")
        self.b, _ = self.record(self.second, "green", "gray")
        window = desktop.Window(self.home)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        window.switch(1)
        self.app.processEvents()
        self.addCleanup(window.db.close)
        self.addCleanup(window.close_panel)
        self.page = window.library

    def wait(self, condition):
        deadline = time.monotonic() + 8
        while not condition():
            self.app.processEvents()
            if time.monotonic() > deadline:
                self.fail("dialog timed out")
            time.sleep(.01)

    def dialog(self, selected=None):
        dlg = manage.RemoveDialog(self.page, "甲", selected)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        self.wait(lambda: dlg.plan)
        return dlg

    def test_cancel_is_the_default_with_and_without_backup(self):
        self.assertTrue(self.page.remove.isVisible())
        self.assertIsNone(self.page.scope)
        for key in (Qt.Key_Return, Qt.Key_Escape):
            d = self.dialog()
            self.assertTrue(d.copy.isChecked())
            self.assertEqual(len(d.plan["entries"]), 2)
            self.assertTrue(d.cancel.isDefault())
            if key == Qt.Key_Escape:
                d.permanent.click()
            QTest.keyClick(d, key)
            self.assertFalse(d.isVisible())
            self.assertIsNone(d.outcome)
            self.assertTrue(self.a.exists() and self.b.exists())

    def test_whole_work_backup_requires_explicit_final_click(self):
        d = self.dialog()
        with patch.object(manage.QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            QTest.mouseClick(d.apply, Qt.LeftButton)
        self.assertTrue(d.isVisible())
        self.assertTrue(self.a.exists() and self.b.exists())
        self.assertEqual(d.backup, str(self.root))
        QTest.mouseClick(d.apply, Qt.LeftButton)
        self.wait(lambda: d.outcome)
        self.assertTrue(d.outcome["backup"])
        self.assertFalse(self.a.exists() or self.b.exists() or self.shared.exists())
        self.page.window.refresh()
        self.assertFalse(self.page.remove.isEnabled())
        self.assertFalse(self.page.window.queue.rows)

    def test_enter_after_choosing_backup_still_cancels(self):
        d = self.dialog()
        self.assertFalse(d.apply.autoDefault())
        self.assertFalse(d.destination.autoDefault())
        with patch.object(manage.QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            QTest.mouseClick(d.apply, Qt.LeftButton)
        d.apply.setFocus()
        QTest.keyClick(d.apply, Qt.Key_Return)
        self.assertFalse(d.isVisible())
        self.assertIsNone(d.outcome)
        self.assertTrue(self.a.exists() and self.b.exists())

    def test_multi_selection_and_failure_recovery(self):
        third = self.add(ep=3)
        self.record(third, "red")
        page = self.page
        page.through.setText("3")
        page.confirm()
        page.episode.setCurrentIndex(page.episode.findData(-1))
        page.selected_episodes = [1, 3]

        def run(dlg):
            dlg.setAttribute(Qt.WA_DontShowOnScreen)
            dlg.show()
            self.wait(lambda: dlg.plan)
            self.assertEqual(dlg.target.currentData(), [self.first, third])
            self.assertEqual(dlg.plan["counts"]["media"], 2)
            dlg.permanent.click()
            with patch.object(ui, "error") as error, patch.object(storage, "remove", side_effect=ValueError("stale")):
                QTest.mouseClick(dlg.apply, Qt.LeftButton)
                self.wait(lambda: error.called)
            self.assertTrue(dlg.cancel.isEnabled())
            self.assertFalse(dlg.removing or dlg.apply.isEnabled())
            dlg.target.setCurrentIndex(1)
            self.wait(lambda: dlg.plan)
            self.assertEqual(dlg.target.currentData(), [self.first])
            self.assertTrue(dlg.apply.isEnabled())
            dlg.reject()
            return QDialog.Rejected

        with patch.object(manage.RemoveDialog, "exec", run):
            QTest.mouseClick(page.remove, Qt.LeftButton)
        self.assertEqual(len(storage.choices(self.db, "甲")), 3)

    def test_panel_notices_external_retry(self):
        with patch.object(storage, "_unlink", side_effect=PermissionError()):
            self.remove(ids=[self.first])
        self.page.window.refresh()
        self.assertTrue(self.page.retry.isVisible())
        plan = storage.retry(self.db)
        storage.retry(self.db, confirm=plan["preview_id"])
        self.page.window.refresh()
        self.assertFalse(self.page.retry.isVisible())

    def test_selected_episode_and_refresh_after_deletion(self):
        page = self.page
        page.through.setText("2")
        page.confirm()
        page.episode.setCurrentIndex(page.episode.findData(self.second))
        page.episode_changed()
        self.assertEqual(page.selected["id"], self.second)

        def run(dlg):
            dlg.setAttribute(Qt.WA_DontShowOnScreen)
            dlg.show()
            self.wait(lambda: dlg.plan)
            self.assertEqual(dlg.target.currentData(), [self.second])
            self.assertEqual(dlg.plan["shared"], 1)
            dlg.target.setCurrentIndex(0)
            self.assertFalse(dlg.apply.isEnabled())
            dlg.target.setCurrentIndex(2)
            self.wait(lambda: dlg.plan)
            self.assertEqual(dlg.plan["entries"], [{"id": self.second, "ep": 2}])
            dlg.permanent.click()
            QTest.mouseClick(dlg.apply, Qt.LeftButton)
            self.wait(lambda: dlg.outcome)
            return QDialog.Accepted

        with patch.object(manage.RemoveDialog, "exec", run), patch.object(manage, "report") as report:
            QTest.mouseClick(page.remove, Qt.LeftButton)
            report.assert_called_once()
        self.assertTrue(self.a.exists() and self.shared.exists())
        self.assertFalse(self.b.exists())
        self.assertEqual(page.selected["id"], self.first)
        self.assertEqual(len(page.window.queue.rows), 1)
        self.assertEqual(storage.choices(self.db, "甲"), [{"id": self.first, "ep": 1}])
