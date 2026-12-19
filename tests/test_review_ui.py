import os
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QPlainTextEdit, QPushButton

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
        p.through.setText("看完")
        p.confirm()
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
        self.assertEqual(dlg.visible_from.placeholderText(), "整部看完后")
        dlg.visible_from.setText("1")
        dlg.save()
        self.assertTrue(dlg.result())
        label = user.gallery(self.db, scope)["棕兔"][0]
        self.assertIn("棕兔", user.gallery(self.db, reader.Scope("甲", 1)))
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
        with patch.object(p, "correction_dialog", return_value=("桌上的物品未动", "")):
            p.correct.click()
        self.assertFalse(p.checking)
        self.assertIn("用户补充", p.raw.toPlainText())
        raw = reader.query(self.db, p.scope, search="未动", detail=True)["items"][0]
        self.assertNotIn("未动", raw["evidence"]["raw"])
        self.assertNotIn("未动", raw["text"])
        self.assertEqual(raw["user_check"]["comment"], "桌上的物品未动")

    def test_future_visibility_keeps_the_correction_open_for_editing(self):
        p = self.page
        kept = []

        def fill_dialog():
            dlg = QApplication.activeModalWidget()
            QTimer.singleShot(0, dlg, dlg.reject)  # Don't hang the suite if the dialog changes.
            text = dlg.findChild(QPlainTextEdit)
            when = dlg.findChild(QLineEdit)
            save = next(b for b in dlg.findChildren(QPushButton) if b.text() == "保存补充")
            text.setPlainText("确认后的文字")
            when.setText("2")
            save.click()
            kept.append((dlg.isVisible(), text.toPlainText()))
            when.clear()
            save.click()

        with patch("afterimage.viewer.error") as warning:
            QTimer.singleShot(0, fill_dialog)
            p.feedback("correction")
        warning.assert_called_once()
        self.assertEqual(kept, [(True, "确认后的文字")])
        self.assertEqual(p.selected["user_check"]["requires"], [1, None])
        self.assertIn("确认后的文字", p.raw.toPlainText())

    def test_withdraw_at_end_removes_the_earlier_correction_everywhere(self):
        p = self.page
        p.through.setText("看完")
        p.confirm()
        with patch.object(p, "correction_dialog", return_value=("较早可见的补充", "1")):
            p.feedback("correction")
        self.assertIn("较早可见的补充", p.raw.toPlainText())
        p.feedback("open")
        self.assertNotIn("较早可见的补充", p.raw.toPlainText())
        p.through.setText("1")
        p.confirm()
        self.assertNotIn("较早可见的补充", p.raw.toPlainText())
        self.assertTrue(p.suggestions)

    def test_refresh_during_input_never_writes_another_record(self):
        p = self.page
        self.record(self.add(ep=2), "blue")
        self.record(self.add("乙"), "red")
        p.through.setText("2")
        p.confirm()
        p.results.setCurrentCell(1, 0)
        self.assertEqual(p.selected["episode"], 2)

        def remove_elsewhere():
            self.remove("乙")
            self.window.refresh()
            return "不应写给第一条", ""
        with patch.object(p, "correction_dialog", side_effect=remove_elsewhere):
            p.feedback("correction")
        self.assertEqual(p.selected["episode"], 1)
        self.assertFalse(user.visible(p.db, p.scope))
        p.results.setCurrentCell(1, 0)

        def refresh_with_menu(parent):
            menu = QMenu(parent)
            proxy = Mock(wraps=menu)
            def choose(*_):
                action = menu.actions()[-1]
                p.confirm()
                return action
            proxy.exec.side_effect = choose
            return proxy
        with patch("afterimage.viewer.QMenu", side_effect=refresh_with_menu), \
                patch.object(reader, "review") as submitted:
            p.review_menu()
            submitted.assert_not_called()
            p.results.setCurrentCell(1, 0)
            p.history()
        self.assertIsNone(p.version)
        self.assertIsNone(p.selected.get("user_check"))

    def test_queue_edits_merge_only_independent_changes(self):
        queue = self.window.queue
        mid = queue.current()["id"]
        def edit_elsewhere(parent, rows, _):
            lib.edit(self.db, mid, mode="deep", visual_type="animation")
            rows[0]["title"] = "标题变更"
            return type("Accepted", (), {"exec": lambda _: True})()
        with patch("afterimage.queue_page.importer.ImportDialog", side_effect=edit_elsewhere):
            queue.edit()
        now = queue.current()
        self.assertEqual((now["title"], now["mode"], now["visual_type"]), ("标题变更", "deep", "animation"))
        def conflict(parent, rows, _):
            lib.edit(self.db, mid, visual_type="live")
            rows[0]["visual_type"] = "general"
            return type("Accepted", (), {"exec": lambda _: True})()
        with patch("afterimage.queue_page.importer.ImportDialog", side_effect=conflict), \
                patch("afterimage.queue_page.error") as report:
            queue.edit()
            report.assert_called_once()
        queue.refresh()
        self.assertEqual(queue.current()["visual_type"], "live")
