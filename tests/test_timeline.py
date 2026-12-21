"""Timeline interaction and optional corrections on synthetic records."""
import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from afterimage import cinema, desktop, library as lib, pipeline, reader, ui
from afterimage.shot_finder import ShotFinder
from afterimage.timeline import clock_range
from .test_movement import patterns
from .test_storage import SyntheticLibrary


class TimelineTests(SyntheticLibrary):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        ui.app_style(cls.app)

    def episode(self, ep, count=99, title="甲"):
        mid = self.add(title, ep)
        self.record(mid, "red", "black")
        self.db.execute("UPDATE media SET duration=? WHERE id=?", (count*6, mid))
        version = self.db.execute("SELECT version FROM jobs WHERE media=? AND layer='visual'", (mid,)).fetchone()[0]
        with lib.transaction(self.db):
            for i in range(1, count):
                text = ("走廊" if i % 2 else "海边") + f"画面 {i}"
                self.db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                                (version, i, 6*i, 6*i+4, text, lib.pack({"raw": text})))
        return mid, version

    def open_page(self, scope="1"):
        w = self.w = desktop.Window(self.home)
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.resize(1000, 680)
        w.show()
        w.timer.stop()
        w.switch(1)
        p = w.library
        p.through.setText(scope)
        p.confirm()
        self.app.processEvents()
        return p

    def test_overview_quotes_both_ends_but_selection_shows_full_scoped_note(self):
        _, version = self.episode(1, 2)
        raw = "图1：桌上有书。" + "书页有横线。" * 24 + "\n图2：近处是一双手。\n图3：纸页合上。"
        self.db.execute("UPDATE notes SET body=? WHERE version=? AND n=0", (lib.pack({"raw": raw}), version))
        p = self.open_page("1@5")
        self.assertNotIn("纸页合上", p.entries[0]["text"])
        next(b for b in p.findChildren(QPushButton) if b.text() == "概览").click()
        row, = p.entries
        self.assertIn("纸页合上", row["text"])
        self.assertIn("〔中略〕", p.results.item(0, 3).toolTip())
        self.assertEqual(p.raw.toPlainText(), raw)
        self.assertFalse(reader.query(self.db, reader.Scope("甲", 1, 2), ends=True)["items"])
        p.search()
        self.assertNotIn("纸页合上", p.entries[0]["text"])

    def test_page_bounds_overlap_and_filtered_scope(self):
        mid, version = self.episode(1, 42)
        self.episode(2, 80)
        self.episode(3)
        self.episode(1, title="乙")
        self.db.execute("UPDATE notes SET end=250 WHERE version=? AND n=1", (version,))
        scope = reader.Scope.parse("甲", "2@01:30")
        def pages(**args):
            return reader.query(self.db, scope, limit=40, page_index=True, **args)
        self.assertEqual(pages()["pages"], [[1, 0, 1, 250], [1, 240, 2, 88]])
        self.assertEqual(pages(mid=mid)["pages"][-1], [1, 240, 1, 250])
        self.assertEqual(pages(episodes=[2])["pages"], [[2, 0, 2, 88]])
        self.assertEqual(pages(search="海边")["pages"], [[1, 12, 2, 88]])
        self.assertEqual(pages(layer="audio")["pages"], [])
        self.assertEqual(pages(version=version, start=251)["pages"], [])
        self.assertEqual(pages(start=8, end=14, strict=True)["pages"], [])
        self.assertEqual(len(pages(overview=True)["pages"]), 1)
        self.assertEqual(pages(offset=440)["offset"], 40)
        self.assertEqual(pages(offset=440)["items"][0]["start"], 240)
        self.assertNotIn("pages", reader.query(self.db, scope))
        self.assertIn("01:02:03", clock_range([1, 3723, 1, 3780]))
        self.assertIn("00:01.123", clock_range([1, 1.123, 1, 1.345]))

    def wait_finder(self, dlg):
        loop = QEventLoop()
        timer = QTimer(dlg)
        timer.timeout.connect(lambda: loop.quit() if dlg.go.isEnabled() else None)
        timer.start(15)
        QTimer.singleShot(4000, loop.quit)
        loop.exec()
        timer.stop()
        self.assertTrue(dlg.go.isEnabled())

    def test_shot_finder_real_search_jump_and_clear(self):
        mid, version = self.episode(1, 2)
        self.episode(2, 2)
        text = lib.pack({"raw": "大特写，手掌占据画面左侧前景。"})
        self.db.execute("UPDATE notes SET body=? WHERE n=0", (text,))
        p = self.open_page()
        p.filter.setText("手伸向镜头")
        dlg = ShotFinder(p, p.time_filters())
        self.addCleanup(dlg.close)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        self.wait_finder(dlg)
        self.assertEqual([r["id"] for r in dlg.items], [mid])
        self.assertEqual(dlg.ref, version+"/0")
        self.assertFalse(dlg.image.isNull())
        self.assertTrue(dlg.jump.isEnabled())
        self.assertGreater(dlg.photo.width(), dlg.list.width())
        with patch.object(p, "enlarge") as show:
            dlg.zoom()
            p.board.click()
            self.assertEqual(show.call_count, 2)
        dlg.words.clear()
        self.assertFalse(dlg.items)
        self.assertTrue(dlg.image.isNull())
        self.assertFalse(dlg.jump.isEnabled())
        p.through.setText("1@2")
        self.assertFalse(dlg.isVisible())
        self.assertTrue(p.board.isHidden())
        self.assertEqual(lib.get(self.db, "intent"), "")

    def test_shift_picker_jump_reopen_and_scope_change(self):
        _, version = self.episode(1, 2)
        samples = list(enumerate(patterns((0, 0), (0, 0), (0, -10)), 6))
        frames = pipeline.store_frames(self.home, samples)
        self.db.executemany("INSERT INTO frames VALUES(?,?,?,?)",
                            ((version, 1, at, path) for at, path in frames))
        page = self.open_page()
        dlg = ShotFinder(page, page.time_filters())
        self.addCleanup(dlg.close)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        dlg.shift.setCurrentIndex(dlg.shift.findData("up"))
        self.assertIn("可直接", dlg.photo.text())
        dlg.go.click()
        self.assertFalse(dlg.shift.isEnabled())
        self.wait_finder(dlg)
        self.assertTrue(dlg.shift.isEnabled())
        self.assertEqual(dlg.ref, version + "/1")
        self.assertEqual([s["index"] for s in dlg.cells], [2, 3])
        self.assertIn("向上", dlg.hint.text())
        self.assertIn("00:07", dlg.caption.text())
        self.assertFalse(dlg.image.isNull())
        dlg.jump.click()
        page.last_shift_search = dlg.return_search()
        page.around(dlg.ref)
        self.assertTrue(dlg.cancel.is_set())
        with patch.object(cinema, "find", side_effect=AssertionError):
            back = ShotFinder(page, page.time_filters())
            self.addCleanup(back.close)
            self.assertEqual(back.ref, dlg.ref)
            self.assertEqual(back.shift.currentData(), "up")
            self.assertEqual(back.return_search()[0], page.last_shift_search[0])
        self.db.execute("UPDATE notes SET brief='新观察' WHERE n=1")
        changed = ShotFinder(page, page.time_filters())
        self.addCleanup(changed.close)
        self.assertFalse(changed.items)
        changed.words.setText("走廊")
        changed.shift.setCurrentIndex(changed.shift.findData("left"))
        changed.go.click()
        self.wait_finder(changed)
        self.assertFalse(changed.items)
        self.assertFalse(changed.text_only.isHidden())
        changed.text_only.click()
        self.wait_finder(changed)
        self.assertEqual(changed.ref, version + "/1")
        self.assertTrue(changed.text_only.isHidden())
        self.assertFalse(changed.shift.currentData())
        page.through.setText("1@6")
        self.assertIsNone(page.last_shift_search)

    def test_shot_pair_displays_two_rows_and_separate_sources(self):
        _, version = self.episode(1, 2)
        self.db.execute("UPDATE notes SET body=? WHERE n=0", (lib.pack({"raw": "背影，手里有一把伞。"}),))
        self.db.execute("UPDATE notes SET start=4,body=? WHERE n=1", (lib.pack({"raw": "空旷的雪山。"}),))
        self.db.execute("INSERT INTO frames SELECT version,1,4,file FROM frames WHERE n=0 AND at=0")
        p = self.open_page()
        dlg = ShotFinder(p, p.time_filters())
        self.addCleanup(dlg.close)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        dlg.populate(cinema.find(p.db, p.scope, "背影，然后切到雪山")["items"])
        self.assertIn("相邻两段", dlg.caption.text())
        self.assertIn("\n02", dlg.excerpt.text())
        self.assertIn("雪山", dlg.excerpt.text())
        self.assertEqual(dlg.ref, version + "/0")
        self.assertEqual([x["at"] for x in dlg.cells], [0, 1, 4])
        self.assertEqual(dlg.cells[-1]["ref"], version + "/1")
        self.assertGreater(dlg.cells[-1]["bounds"][1], dlg.cells[0]["bounds"][3])
        with patch.object(p, "enlarge") as zoom:
            dlg.zoom()
            self.assertEqual(zoom.call_args.args[2], dlg.cells)
        dlg.reset()
        self.assertFalse(dlg.cells)

    def test_dense_context_opens_on_correct_page(self):
        _, version = self.episode(1, 101)
        self.db.execute("UPDATE notes SET start=n*.03,end=n*.03+.02 WHERE n>0")
        p = self.open_page()
        p.around(version+"/92")
        self.assertEqual(p.offset, 80)
        self.assertEqual(p.selected["ref"], version+"/92")
        self.assertEqual(p.results.currentRow(), 12)
        p.back.click()
        self.assertEqual(p.offset, 40)
        p.search()
        self.assertIsNone(p.anchor)

    def test_sheet_click_reopens_the_saved_sample_and_closes_with_scope(self):
        self.episode(1, 1)
        p = self.open_page()
        seen = []

        def check_frame():
            dlg = QApplication.activeModalWidget()
            seen.append((dlg.windowTitle(), dlg.findChild(QLabel).pixmap().toImage().pixelColor(5, 5).red()))
            p.through.setText("1@0.1")

        def click_tile():
            dlg = QApplication.activeModalWidget()
            QTimer.singleShot(2000, dlg, dlg.reject)
            view = dlg.findChild(QLabel)
            QTimer.singleShot(0, dlg, check_frame)
            QTest.mouseClick(view, Qt.LeftButton, pos=QPoint(view.width()*3//4, view.height()//2))

        QTimer.singleShot(0, click_tile)
        p.board.click()
        self.assertEqual(seen, [("取样原图  ·  00:00:01.000", 0)])
        self.assertIsNone(p.scope)
        self.assertFalse(QApplication.activeModalWidget())

    def test_through_survives_switch_and_restart_without_opening_records(self):
        self.episode(1, 2, "甲")
        self.episode(1, 2, "乙")
        p = self.open_page("看完")
        first = p.work.currentText()
        second = "甲" if first == "乙" else "乙"
        p.work.setCurrentText(second)
        self.assertEqual(p.through.text(), "")
        p.through.setText("1@00:05")
        p.work.setCurrentText(first)
        self.assertEqual(p.through.text(), "看完")
        self.assertIsNone(p.scope)
        self.assertFalse(p.entries)
        p.through.setText("1@00:04")
        self.w.close_panel()
        w = desktop.Window(self.home)
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        w.switch(1)
        page = w.library
        page.work.setCurrentText(first)
        self.assertEqual(page.through.text(), "1@00:04")
        self.assertIsNone(page.scope)
        page.work.setCurrentText(second)
        self.assertEqual(page.through.text(), "1@00:05")
        page.confirm()
        self.assertTrue(all(row["end"] <= 5 for row in page.entries))
        page.through.clear()
        page.work.setCurrentText(first)
        page.through.setText("1@")
        page.work.setCurrentText(second)
        self.assertEqual(page.through.text(), "")
        page.work.setCurrentText(first)
        self.assertEqual(page.through.text(), "1@00:04")

    def test_hover_click_drag_and_keyboard(self):
        self.episode(1, 951)
        p = self.open_page()
        bar = p.timeline
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.maximum(), 23)
        left = QPoint(1, bar.height()//2)
        right = QPoint(bar.width()-2, left.y())
        def move(pos):
            buttons = Qt.LeftButton if bar.isSliderDown() else Qt.NoButton
            event = QMouseEvent(QEvent.MouseMove, QPointF(pos), QPointF(bar.mapToGlobal(pos)),
                                Qt.NoButton, buttons, Qt.NoModifier)
            QApplication.sendEvent(bar, event)
        with patch.object(p, "load", wraps=p.load) as load:
            for positions in (range(0, bar.width(), 5), range(bar.width()-1, -1, -5)):
                for x in positions:
                    move(QPoint(x, left.y()))
                    self.assertTrue(bar.tip.isVisible())
                    self.assertTrue(self.w.rect().contains(bar.tip.geometry()))
                    self.assertLess(bar.tip.geometry().bottom(), bar.mapTo(self.w, left).y() - left.y())
                    self.assertIn(clock_range(bar.pages[bar._at(x)]), bar.tip.text())
            QApplication.sendEvent(bar, QEvent(QEvent.Leave))
            self.assertTrue(bar.tip.isHidden())
            move(right)
            self.assertIn("第 1 集", bar.tip.text())
            self.assertIn("01:32:00", bar.tip.text())
            self.assertEqual(bar.value(), 0)
            self.assertEqual(p.offset, 0)
            load.assert_not_called()
            QTest.mouseClick(bar, Qt.LeftButton, pos=right)
            self.assertEqual(p.offset, 920)
            self.assertEqual(p.entries[0]["start"], 5520)
            self.assertFalse(p.forward.isEnabled())
            self.assertEqual(load.call_count, 1)
            QTest.mousePress(bar, Qt.LeftButton, pos=right)
            move(bar.rect().center())
            move(left)
            self.assertEqual(p.offset, 920)
            self.assertIn("00:00", bar.tip.text())
            self.assertEqual(load.call_count, 1)
            QTest.mouseRelease(bar, Qt.LeftButton, pos=left)
            self.assertTrue(bar.tip.isHidden())
            self.assertEqual(load.call_count, 2)
            self.assertEqual(p.offset, 0)
            self.assertFalse(p.back.isEnabled())
        QTest.keyClick(bar, Qt.Key_Right)
        self.assertEqual(p.offset, 40)
        QTest.keyClick(bar, Qt.Key_End)
        self.assertEqual(p.offset, 920)
        p.back.click()
        self.assertEqual(bar.value(), 22)
        p.forward.click()
        self.assertEqual(bar.value(), 23)
        self.assertIn("01:32:00", p.page.text())

    def test_search_and_scope_clear_mid_drag(self):
        self.episode(1, 119)
        self.episode(2, 85)
        p = self.open_page("2")
        bar = p.timeline
        self.assertIn("第 2 集", clock_range(bar.pages[2]))
        p.filter.setText("走廊")
        p.search()
        self.assertEqual(len(bar.pages), 3)
        p.filter.setText("尚未执行的搜索")
        p.forward.click()
        self.assertTrue(p.entries)
        self.assertTrue(all("走廊" in r["text"] for r in p.entries))
        QTest.mousePress(bar, Qt.LeftButton, pos=bar.rect().center())
        p.through.setText("1@20")
        QTest.mouseRelease(bar, Qt.LeftButton, pos=bar.rect().center())
        self.assertFalse(bar.isVisible())
        self.assertFalse(bar.pages)
        self.assertFalse(p.entries)
        self.assertFalse(p.scope)
        self.assertFalse(p.edit_note.isEnabled())
        p.filter.clear()
        p.confirm()
        self.assertFalse(bar.isVisible())
        self.assertEqual(bar.pages, [[1, 0, 1, 16]])
        self.assertEqual(p.entries[-1]["end"], 16)

    def test_no_typing_highlight_and_save_separate_correction(self):
        self.episode(1)
        p = self.open_page()
        ref = p.selected["ref"]
        p.raw.selectAll()
        def click_tags():
            dlg = QApplication.activeModalWidget()
            QTimer.singleShot(0, dlg, dlg.reject)
            buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
            buttons["动作顺序有误"].click()
            buttons["漏了镜头"].click()
            buttons["保存补充"].click()
        QTimer.singleShot(0, click_tags)
        p.edit_note.click()
        row = reader.query(self.db, p.scope, ref=ref)["items"][0]
        self.assertEqual(row["user_check"]["comment"], "存疑原文「测试」\n动作顺序有误、漏了镜头")
        self.assertEqual(row["evidence"]["raw"], "测试")
        self.assertEqual(row["text"], "测试")
        self.assertFalse(reader.query(self.db, reader.Scope("甲", 1, 30), search="漏了镜头")["items"])
