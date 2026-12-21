"""Explicit feedback on generated stills only. No model or desktop session required."""
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from afterimage import annotations as user, characters, library as lib, portrait_view, reader, storage, ui
from .test_storage import SyntheticLibrary


class Stills(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.mid = self.add()
        self.files = self.record(self.mid, "green", "blue", "orange")
        self.early, self.scope = reader.Scope("甲", 1), reader.Scope("甲", 2, 3.)
        self.recording, = reader.query(self.db, self.scope, detail=True)["items"]
        self.ref = self.recording["ref"]


class FeedbackTests(Stills):
    def test_private_until_requested_and_reached(self):
        notes = list(map(tuple, self.db.execute("SELECT * FROM notes")))
        args = self.db, self.scope, self.ref, " 鹿 ", 1., .2, .4
        mark = user.mark(*args, exclude=True)
        self.assertEqual(user.mark(*args, exclude=True), mark)
        self.assertTrue(mark["excluded"])
        self.assertEqual(user.visible(self.db, self.scope), {})
        self.assertEqual(user.gallery(self.db, self.scope), {})
        self.assertFalse(reader.query(self.db, self.scope, search="鹿")["items"])
        self.assertNotIn("鹿", str(reader.query(self.db, self.scope, detail=True)))
        explicit = user.visible(self.db, self.scope, self.mid, include_exclusions=True)
        self.assertEqual(explicit, {self.ref: {"exclusions": [mark]}})
        self.assertFalse(list(user.matches(explicit, "鹿")))
        for scope in self.early, reader.Scope("甲", 2, 2.999), reader.Scope("乙", 2):
            self.assertFalse(user.visible(self.db, scope, include_exclusions=True))
            self.assertFalse(user.gallery(self.db, scope, excluded=True))
            with self.assertRaises(ValueError):
                user.withdraw(self.db, scope, self.ref, mark["key"])
        positive = user.mark(*args)
        self.assertNotIn("excluded", positive)
        self.assertNotEqual(mark["key"], positive["key"])
        self.assertEqual(storage.preview(self.db, "甲")["counts"]["character_marks"], 2)
        user.withdraw(self.db, self.scope, self.ref, mark["key"])
        self.assertFalse(user.gallery(self.db, self.scope, excluded=True))
        self.assertEqual(user.visible(self.db, self.scope), {self.ref: {"characters": [positive]}})
        self.assertNotEqual(user.mark(*args, exclude=True)["key"], mark["key"])
        with self.assertRaises(ValueError):
            user.withdraw(self.db, self.scope, self.ref, mark["key"])
        self.assertEqual(notes, list(map(tuple, self.db.execute("SELECT * FROM notes"))))

    def test_exact_frame_and_point_survive_reanalysis_and_backup(self):
        for at, x, y in ((1.00001, .2, .4), (1., -.1, .4), (1., .2, float("nan"))):
            with self.assertRaises(ValueError):
                user.mark(self.db, self.scope, self.ref, "兔", at, x, y, exclude=True)
        args = self.db, self.scope, self.ref, "兔", 2., .75, .35
        with self.assertRaises(ValueError):
            user.mark(*args, visible_from="2@4", exclude=True)
        saved = user.mark(*args, visible_from="1@3", exclude=True)
        self.assertFalse(user.gallery(self.db, reader.Scope("甲", 1, 3.99), excluded=True))
        self.assertFalse(user.gallery(self.db, self.scope, "鹿", excluded=True))
        lib.reset(self.db, self.mid, "visual")
        self.record(self.mid, "pink")
        result = self.remove(backup=self.root)
        with closing(lib.connect(result["backup"], readonly=True)) as db:
            self.assertFalse(user.gallery(db, self.scope))
            row, = user.gallery(db, self.early, "兔", excluded=True)["兔"]
            self.assertEqual(row["ref"], self.ref)
            self.assertTrue(Path(row["path"]).is_file())
            self.assertEqual({k: row[k] for k in saved}, saved)


def immediate(parent, work, success, finished):
    result = work()
    finished()
    success(result)


class FeedbackUI(Stills):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        ui.app_style(cls.app)

    def setUp(self):
        super().setUp()
        p = self.page = QWidget()
        p.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(p.close)
        p.db, p.scope, p.selected = self.db, self.scope, self.recording
        p.time_filters = lambda: {"mid": self.mid, "start": 0., "end": 4.}
        self.enterContext(patch.object(portrait_view, "background", immediate))
        self.find = self.enterContext(patch.object(portrait_view.portraits, "find"))
        common = dict(ref=self.ref, id=self.mid, episode=1, box=[.1, .2, .5, .6], point=[.3, .4])
        rows = [dict(common, pick=1, at=0., status="suggestion", gain=3, reason="角度不同"),
                dict(common, pick=2, at=1., status="appearance"),
                dict(common, pick=3, at=2., status="continuity", reason="附近画面")]
        for row in rows:
            row["_candidate"] = (self.mid, row["at"], tuple(row["box"]))
        self.find.return_value = dict(items=rows, frames=3, indexed=3, damaged=0, next_offset=None)

    def show(self, dlg):
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.resize(800, 540)
        dlg.show()
        self.addCleanup(dlg.reject)
        self.app.processEvents()
        self.assertLessEqual(dlg.width(), 800)
        self.assertLessEqual(dlg.height(), 540)
        return dlg

    def test_named_modes_are_mutually_exclusive_and_do_not_reuse_checks(self):
        user.mark(self.db, self.scope, self.ref, "鹿", 2., .7, .8)
        dlg = self.show(portrait_view.PortraitBrowser(self.page))
        self.assertFalse(dlg.method.isEnabled())
        self.assertNotIn("suggest", self.find.call_args.kwargs)
        self.assertNotIn("leads", self.find.call_args.kwargs)
        dlg.gallery.setCurrentIndex(dlg.gallery.findData("鹿"))
        dlg.cue.setText("小鹿")
        dlg.words.setText("帽子")
        dlg.mode()
        self.assertTrue(self.find.call_args.kwargs["suggest"])
        for mode in ("suggest", "leads", "wider", None):
            dlg.grid.item(1).setCheckState(Qt.Checked)
            dlg.method.setCurrentIndex(dlg.method.findData(mode))
            dlg.method.activated.emit(dlg.method.currentIndex())
            self.assertFalse(dlg.checked())
            self.assertEqual(dlg.name.currentText(), "鹿")
            args = self.find.call_args.kwargs
            self.assertEqual((args["name"], args["cue"], args["words"], args["mid"], args["end"]),
                             ("鹿", "小鹿", "帽子", self.mid, 4.))
            self.assertEqual([m for m in ("wider", "suggest", "leads") if args.get(m)], [mode] if mode else [])
        self.assertIn("角度不同", dlg.caption.text())
        self.assertIn("预计可多查 3 条", dlg.caption.text())
        dlg.grid.setCurrentRow(1)
        self.assertIn("外观", dlg.caption.text())
        dlg.grid.setCurrentRow(2)
        self.assertIn("相邻画面待核对", dlg.caption.text())
        dlg.gallery.setCurrentIndex(0)
        dlg.mode()
        self.assertFalse(dlg.method.isEnabled())
        self.assertFalse(dlg.name.currentText())

    def test_guide_recommends_a_pause_and_surfaces_repeated_looks(self):
        dlg = self.show(portrait_view.PortraitBrowser(self.page))
        dlg.counts["鹿"] = 18
        dlg.query = {"name": "鹿", "suggest": True}
        dlg.guidance({"reference_use": {"head": 18, "groups": 6}})
        self.assertIn("可以先停", dlg.advice.text())
        self.assertIn("外观约 6 组", dlg.progress.text())
        dlg.guidance({"reference_use": {"head": 18, "groups": 1}})
        self.assertIn("相似外观已经够了", dlg.advice.text())
        dlg.guidance({"reference_use": {"head": 0, "unused": 18}})
        self.assertIn("头部", dlg.advice.text())

    def test_exclude_adjusted_point_only_then_withdraw_via_separate_gallery(self):
        dlg = self.show(portrait_view.PortraitBrowser(self.page))
        self.assertFalse(dlg.exclude.isEnabled())
        photo = dlg.photo
        pos = QPoint(round(photo.width()/2 + photo.pixmap().width()/4), photo.height()//2)
        QTest.mouseClick(photo, Qt.LeftButton, pos=pos)
        point = photo.point
        self.assertAlmostEqual(point[0], .75, places=2)
        self.assertNotIn("预计可多查", dlg.caption.text())
        dlg.grid.setCurrentRow(2)
        dlg.exclude.click()
        self.assertIn("角色名", dlg.note.text())
        dlg.name.setCurrentText("兔")
        dlg.visible_from.setText("1")
        prompts = []

        def cancel():
            modal = self.app.activeModalWidget()
            prompts.append(modal.text())
            modal.defaultButton().click()

        QTimer.singleShot(0, cancel)
        dlg.exclude.click()
        self.assertIn("不是 兔", prompts[0])
        self.assertFalse(user.gallery(self.db, self.scope, excluded=True))
        self.assertEqual(dlg.checked(), [0])
        with patch.object(portrait_view, "confirm_exclusion", return_value=True) as confirm:
            dlg.exclude.click()
            confirm.assert_called_once_with(dlg, "兔", 1)
        row, = user.gallery(self.db, self.early, excluded=True)["兔"]
        self.assertEqual((row["at"], row["x"], row["y"]), (0., *point))
        self.assertFalse(user.gallery(self.db, self.scope))
        self.assertEqual(dlg.gallery.findData("兔"), -1)
        self.assertEqual(dlg.name.findText("兔"), -1)
        self.assertFalse(dlg.name.currentText())
        dlg.reject()
        gallery = self.show(characters.Characters(self.page))
        self.assertFalse(gallery.refs)
        gallery.kind.setCurrentIndex(1)
        self.assertIn("不是 兔", gallery.caption.text())
        self.assertEqual(gallery.photo.point, point)
        gallery.kind.setCurrentIndex(0)
        self.assertIsNone(gallery.photo.point)
        self.assertFalse(gallery.revoke.isEnabled())
        gallery.kind.setCurrentIndex(1)
        gallery.revoke.click()
        self.assertFalse(user.gallery(self.db, self.scope, excluded=True))

    def test_manual_exclusion_requires_point_and_rechecks_media(self):
        dlg = self.show(characters.Characters(self.page, self.recording["frames"][1]))
        dlg.name.setCurrentText("鹿")
        with patch.object(characters, "confirm_exclusion", return_value=True) as confirm:
            dlg.exclude.click()
            confirm.assert_not_called()
            QTest.mouseClick(dlg.photo, Qt.LeftButton, pos=dlg.photo.rect().center())
            offline = self.files[1].rename(self.files[1].with_suffix(".offline"))
            with patch.object(characters, "error") as error:
                dlg.exclude.click()
                error.assert_called_once()
                self.assertFalse(user.gallery(self.db, self.scope, excluded=True))
            offline.rename(self.files[1])

        def accept():
            modal = self.app.activeModalWidget()
            next(b for b in modal.buttons() if b.text() == "确认排除").click()

        QTimer.singleShot(0, accept)
        dlg.exclude.click()
        saved, = user.gallery(self.db, self.scope, excluded=True)["鹿"]
        self.assertEqual((saved["at"], saved["x"], saved["y"]), (1., *dlg.photo.point))
        self.assertFalse(user.gallery(self.db, self.scope))

    def test_same_page_supports_confirm_exclude_and_skip_with_one_name(self):
        user.mark(self.db, self.scope, self.ref, "鹿", 2., .7, .8)
        dlg = self.show(portrait_view.PortraitBrowser(self.page))
        dlg.gallery.setCurrentIndex(dlg.gallery.findData("鹿"))
        dlg.mode()
        dlg.grid.setCurrentRow(1)
        dlg.reject_one.click()
        self.assertEqual(dlg.pending(), [1])
        dlg.grid.item(1).setCheckState(Qt.Checked)
        self.assertFalse(dlg.pending())
        dlg.reject_one.click()
        dlg.grid.item(0).setCheckState(Qt.Checked)
        self.assertEqual(dlg.checked(), [0])
        self.assertEqual(dlg.pending(), [1])
        with patch.object(portrait_view, "confirm_exclusion", return_value=False):
            dlg.save.click()
        self.assertEqual(dlg.pending(), [1])
        self.assertEqual(len(user.gallery(self.db, self.scope)["鹿"]), 1)
        with patch.object(portrait_view, "confirm_exclusion", return_value=True) as confirm:
            dlg.save.click()
            confirm.assert_called_once_with(dlg, "鹿", 1, accepted=1)
        self.assertEqual([r["at"] for r in user.gallery(self.db, self.scope)["鹿"]], [0., 2.])
        self.assertEqual([r["at"] for r in user.gallery(self.db, self.scope, excluded=True)["鹿"]], [1.])
        self.assertFalse(dlg.pending())
        self.assertFalse(dlg.checked())

    def test_partial_failure_and_stale_scope_never_exclude_other_rows(self):
        dlg = self.show(portrait_view.PortraitBrowser(self.page))
        dlg.name.setCurrentText("鹿")
        for i in (0, 1):
            dlg.grid.item(i).setCheckState(Qt.Checked)
        with patch.object(portrait_view, "confirm_exclusion", return_value=True), \
                patch.object(portrait_view, "error") as warning:
            self.files[1].rename(self.files[1].with_suffix(".offline"))
            dlg.exclude.click()
            self.assertIn("已保存 1 张", warning.call_args.args[1])
            self.assertEqual(dlg.checked(), [1])
            dlg.search()
            self.assertEqual(dlg.grid.item(1).flags(), Qt.NoItemFlags)
            dlg.grid.item(2).setCheckState(Qt.Checked)
            self.page.scope = self.early
            dlg.exclude.click()
            self.assertIn("观看范围", warning.call_args.args[1])
        saved, = user.gallery(self.db, self.scope, excluded=True)["鹿"]
        self.assertEqual(saved["at"], 0.)
        self.assertFalse(user.gallery(self.db, self.scope))

    def test_partial_save_refreshes_the_pending_exclusion_button(self):
        user.mark(self.db, self.scope, self.ref, "鹿", 2., .7, .8)
        dlg = self.show(portrait_view.PortraitBrowser(self.page))
        dlg.gallery.setCurrentIndex(dlg.gallery.findData("鹿"))
        dlg.mode()
        for i in (0, 1):
            dlg.grid.setCurrentRow(i)
            dlg.reject_one.click()
        dlg.grid.setCurrentRow(0)
        self.files[1].rename(self.files[1].with_suffix(".offline"))
        with patch.object(portrait_view, "confirm_exclusion", return_value=True), patch.object(portrait_view, "error"):
            dlg.save.click()
        self.assertEqual(dlg.pending(), [1])
        self.assertFalse(dlg.batches)
        self.assertEqual(dlg.reject_one.text(), "排除这张")
        self.assertNotIn("待排除", dlg.caption.text())
