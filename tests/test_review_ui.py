import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from afterimage import annotations as user, characters, desktop, library as lib, reader, ui
from .test_storage import SyntheticLibrary


class ReviewUI(SyntheticLibrary):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        ui.app_style(cls.app)

    def setUp(self):
        super().setUp()
        mid = self.add()
        self.record(mid, "black", "green", "white")
        body = lib.pack({"raw": "画面：桌上有物品\n需复核：手中物品是否放下", "flags": ["辨识疑点"]})
        self.db.execute("UPDATE notes SET body=?", (body,))
        w = self.window = desktop.Window(self.home)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.resize(1000, 680)
        w.show()
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        w.switch(1)
        self.page = w.library
        self.page.through.setText("1")
        self.page.confirm()
        self.app.processEvents()

    def test_hint_no_modal_and_progress_gate(self):
        w, page = self.window, self.page
        self.assertTrue(page.checks.isVisible())
        self.assertIn("1 处", page.checks.text())
        w.switch(0)
        w.hint.click()
        self.app.processEvents()
        self.assertTrue(page.checking)
        self.assertIn("手中物品", page.raw.toPlainText())
        self.assertTrue(page.checked.isVisible())
        self.assertGreater(page.heading.width(), 92)
        self.assertLess(page.preview.geometry().bottom(), page.next_image.y())
        self.assertIsNone(QApplication.activeModalWidget())
        page.unclear.click()
        self.assertFalse(page.checks.isVisible())
        self.assertFalse(page.checking)
        self.assertIn("仍看不清", page.raw.toPlainText())
        self.assertEqual(lib.get(w.db, "intent"), "")
        page.through.setText("1@3")
        self.assertFalse(page.mark.isVisible())
        self.assertFalse(page.cast.isVisible())
        self.assertFalse(page.entries)
        page.confirm()
        self.assertFalse(page.suggestions)
        self.assertFalse(page.entries)

    def test_mark_frame_then_search_and_withdraw(self):
        p = self.page
        p.next_image.click()
        scope, frame = p.scope, p.frames[p.index]
        dlg = characters.Characters(p, frame)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        self.app.processEvents()
        dlg.save()
        self.assertFalse(dlg.result())
        QTest.mouseClick(dlg.photo, Qt.LeftButton, pos=dlg.photo.rect().center())
        dlg.name.setCurrentText("棕兔")
        dlg.save()
        self.assertTrue(dlg.result())
        label = user.gallery(self.db, scope)["棕兔"][0]
        self.assertEqual(label["at"], frame["at"])
        self.assertAlmostEqual(label["x"], .5, places=2)
        p.filter.setText("棕兔")
        p.search()
        self.assertEqual(p.frames[p.index]["at"], frame["at"])
        self.assertEqual(p.preview.toolTip(), "棕兔")
        p.prev_image.click()
        self.assertEqual(p.preview.toolTip(), "")
        self.assertIn("棕兔", p.raw.toPlainText())
        self.assertNotIn("棕兔", p.selected["evidence"]["raw"])
        dlg = characters.Characters(p)
        self.assertEqual(dlg.gallery.count(), 1)
        self.assertEqual(dlg.photo.point, (label["x"], label["y"]))
        dlg.revoke.click()
        self.assertFalse(user.gallery(self.db, scope))

    def test_correction_navigation_and_version(self):
        p = self.page
        p.checks.click()
        p.context.click()
        self.assertFalse(p.checking)
        p.checks.click()
        with patch("afterimage.viewer.QInputDialog.getMultiLineText", return_value=("桌上的物品未动", True)):
            p.correct.click()
        self.assertFalse(p.checking)
        self.assertIn("用户补充", p.raw.toPlainText())
        raw = reader.query(self.db, p.scope, search="未动", detail=True)["items"][0]
        self.assertNotIn("未动", raw["evidence"]["raw"])
        self.assertNotIn("未动", raw["text"])
        self.assertEqual(raw["user_check"]["comment"], "桌上的物品未动")
