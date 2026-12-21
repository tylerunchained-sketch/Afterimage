import os
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QListWidget, QMenu, QPlainTextEdit, QPushButton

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

    def test_source_sheet_ignores_old_results_after_scope_change(self):
        p = self.page
        record = p.selected
        self.assertTrue(p.sequence.isEnabled())
        with open(p.frames[0]["path"], "rb") as stream:
            raw = stream.read()
        answer = [(.5, QImage.fromData(raw))]
        with patch("afterimage.viewer.background") as launch, patch.object(p, "sequence_view") as show:
            p.show_sequence(8)
            self.assertFalse(p.sequence.isEnabled())
            _, _, complete, ready = launch.call_args.args
            ready()
            complete(answer)
            self.assertIs(p.selected, record)
            show.assert_called_once_with(answer, False)
            show.reset_mock()
            p.show_sequence(None)
            _, _, complete, ready = launch.call_args.args
            p.through.setText("1@0.25")
            ready()
            complete(answer)
            self.assertFalse(p.sequence.isEnabled())
            show.assert_not_called()

    def test_many_source_frames_scroll_to_the_last_time_without_shrinking(self):
        p = self.page
        image = QImage(p.frames[0]["path"]).scaled(384, 216)
        frames = [(n / 25, image) for n in range(96)]
        states = []

        def select_last():
            dlg = QApplication.activeModalWidget()
            QTimer.singleShot(0, dlg, dlg.reject)
            grid = dlg.findChild(QListWidget, "sourceFrames")
            last = grid.item(95)
            grid.scrollToItem(last, QListWidget.PositionAtBottom)
            rect = grid.visualItemRect(last)
            states.append((rect.height() > 100, grid.verticalScrollBar().value() > 0, last.text()))
            QTest.mouseClick(grid.viewport(), Qt.LeftButton, pos=rect.center())

        with patch.object(p, "high_res") as hd:
            QTimer.singleShot(0, select_last)
            p.sequence_view(frames, True)
        self.assertEqual(states, [(True, True, "96    ·    00:00:03.800")])
        hd.assert_called_once_with(3.8)

    def test_last_clicked_source_time_wins_and_can_be_opened_again(self):
        p = self.page
        with open(p.frames[0]["path"], "rb") as stream:
            raw = stream.read()
        with patch("afterimage.viewer.background") as work, patch.object(p, "enlarge") as show:
            p.high_res(.25)
            slow = work.call_args.args[2]
            p.high_res(.50)
            work.call_args.args[2]((.50, raw))
            slow((.25, raw))
            self.assertEqual(show.call_count, 1)
            self.assertIn("00:00:00.500", show.call_args.args[1])
            p.high_res(.50)
            self.assertEqual(work.call_count, 3)
            work.call_args.args[2]((.50, raw))
            self.assertEqual(show.call_count, 2)

    def test_prefilled_times_keep_submillisecond_boundaries(self):
        p = self.page
        self.db.execute("UPDATE notes SET start=.083417, end=3.900125")
        p.confirm()
        self.assertEqual(lib.seconds(p.begin.text()), .083417)
        self.assertEqual(lib.seconds(p.end.text()), 3.900125)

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
        self.assertFalse(page.meet.isVisible())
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

    def test_backfill_one_visible_episode_refreshes_candidates_without_naming(self):
        from afterimage import portrait_setup, portrait_view
        from .test_portrait_queue import detected
        self.record(self.add(ep=9), "red", "blue")
        self.record(self.add(ep=10), "black")
        p = self.page
        p.through.setText("9")
        p.confirm()

        def immediate(parent, work, success, finished):
            result = work()
            finished()
            success(result)

        def choose(dlg):
            self.assertEqual(dlg.choice.count(), 3)
            self.assertIn("第 9 集", dlg.choice.itemText(1))
            dlg.choice.setCurrentIndex(1)
            dlg.kind.setCurrentIndex(dlg.kind.findData("live"))
            dlg.run.click()
            self.assertTrue(dlg.updated)
            self.assertIn("新建 2 张", dlg.notice.text())
            dlg.run.click()
            return dlg.result()

        with patch.object(portrait_view, "background", immediate), patch.object(portrait_setup, "background", immediate), \
                patch.object(portrait_setup, "configured", return_value=True), detected():
            dlg = portrait_view.PortraitBrowser(p)
            with patch.object(portrait_setup.Backfill, "exec", choose):
                dlg.backfill()
            self.assertEqual(dlg.grid.count(), 2)
            self.assertEqual({item["episode"] for item in dlg.items}, {9})
            self.assertFalse(user.gallery(self.db, p.scope))
            self.assertEqual(self.db.execute("SELECT count(*) FROM portrait_cache").fetchone()[0], 2)

    def test_browsing_portraits_only_saves_checked_images_and_returns_to_exact_frame(self):
        from afterimage import portrait_index, portrait_view
        from .test_portraits import Fake, region

        def immediate(parent, work, success, finished):
            value = work()
            finished()
            success(value)

        p = self.page
        self.assertTrue(p.meet.isVisible())
        with patch.object(portrait_view, "background", immediate):
            dlg = portrait_view.PortraitBrowser(p)
            self.assertIn("补建角色索引", dlg.status.text())
            self.assertFalse(dlg.save.isEnabled())
            dlg.reject()
            portrait_index.build(self.db, p.scope, "live", lambda: Fake([[region()]]*3))
            dlg = portrait_view.PortraitBrowser(p)
            self.assertEqual(dlg.grid.count(), 3)
            dlg.grid.setCurrentRow(2)
            self.assertEqual(dlg.photo.point, [.3, .4])
            self.assertEqual(user.gallery(self.db, p.scope), {})
            for i in (0, 1):
                dlg.grid.item(i).setCheckState(Qt.Checked)
            dlg.save.click()
            self.assertEqual(user.gallery(self.db, p.scope), {})
            dlg.name.setCurrentText("晴")
            dlg.save.click()
            self.assertEqual(len(user.gallery(self.db, p.scope)["晴"]), 2)
            self.assertEqual(dlg.grid.count(), 1)
            self.assertIn("已标 2 张", dlg.progress.text())
            dlg.switch.click()
            self.assertEqual(dlg.gallery.currentData(), "晴")
            self.assertEqual(dlg.method.currentData(), "suggest")
            self.assertFalse(dlg.items)
            self.assertIn("可以先停", dlg.advice.text())
            self.assertIn("外观约 1 组", dlg.progress.text())
            dlg.switch.click()
            self.assertEqual(dlg.items[0]["status"], "similar")
            self.assertFalse(dlg.save.isEnabled())
            dlg.reject()

            def visit(browser):
                browser.open.click()

            with patch.object(portrait_view.PortraitBrowser, "exec", visit):
                p.meet.click()
            self.assertEqual(p.frames[p.index]["at"], 2.)
            self.assertEqual(len(user.gallery(self.db, p.scope)["晴"]), 2)
            self.assertEqual(lib.get(self.db, "intent"), "")

    def test_portrait_cue_shows_original_pair_without_filling_a_name(self):
        from afterimage import portrait_index, portrait_view
        from .test_portraits import Fake, region

        def immediate(parent, work, success, finished):
            result = work()
            finished()
            success(result)

        p = self.page
        mid = p.selected["id"]
        portrait_index.build(self.db, p.scope, "live", lambda: Fake([[region()]]*3))
        version = lib.key("paired")
        self.db.execute("INSERT INTO runs(version,media,layer,provenance) VALUES(?,?,'subtitles',?)",
                        (version, mid, lib.pack({"kind": "text"})))
        self.db.execute("UPDATE jobs SET version=? WHERE media=? AND layer='subtitles'", (version, mid))
        for n, text in enumerate(("小枫你来了\n小楓が来た", "等等小枫\n待って小楓さん", "小楓は？")):
            self.db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                            (version, n, n, n+.5, text, lib.pack({"raw": text})))
        self.db.execute("UPDATE runs SET complete=1 WHERE version=?", (version,))
        with patch.object(portrait_view, "background", immediate):
            dlg = portrait_view.PortraitBrowser(p)
            self.assertEqual(dlg.roster, [("小枫", 2)])
            dlg.quick[0].click()
            self.assertEqual((dlg.cue.text(), dlg.name.currentText()), ("小枫", "小枫"))
            self.assertFalse(dlg.checked())
            dlg.cue.clear()
            dlg.go.click()
            dlg.cue.setText("小枫")
            dlg.go.click()
            self.assertIn("小楓", dlg.status.text())
            self.assertIn("小楓が来た", dlg.status.toolTip())
            self.assertIn("小枫你来了", dlg.status.toolTip())
            self.assertFalse(dlg.name.currentText() or dlg.checked())
            self.assertTrue(any("matched_term" in i["subtitle"] for i in dlg.items))
            dlg.bilingual.setChecked(False)
            dlg.go.click()
            self.assertFalse(dlg.status.toolTip())
            self.assertTrue(all("matched_term" not in i["subtitle"] for i in dlg.items))
            self.assertFalse(user.gallery(self.db, p.scope))
            dlg.reject()

    def test_confirm_and_skip_advance_through_distinct_portrait_batches(self):
        from afterimage import portrait_index, portrait_view
        from .test_portraits import Fake, region

        def immediate(parent, work, success, finished):
            result = work()
            finished()
            success(result)

        p = self.page
        mid = p.selected["id"]
        faces = [region(), region(left=.6, right=.9)]
        portrait_index.build(self.db, p.scope, "live", lambda: Fake([faces] * 3))
        version = lib.key("calls")
        self.db.execute("INSERT INTO runs(version,media,layer,provenance) VALUES(?,?,'subtitles',?)",
                        (version, mid, lib.pack({"kind": "text"})))
        self.db.execute("UPDATE jobs SET version=? WHERE media=? AND layer='subtitles'", (version, mid))
        self.db.execute("INSERT INTO notes VALUES(?,0,0,1,'小枫和小雪',?)", (version, lib.pack({"raw": "小枫和小雪"})))
        with patch.object(portrait_view, "background", immediate), patch.object(portrait_view, "PAGE", 2):
            dlg = portrait_view.PortraitBrowser(p)
            dlg.cue.setText("小枫")
            dlg.go.click()

            def keys():
                return {(i["at"], tuple(i["box"])) for i in dlg.items}

            first = keys()
            self.assertEqual(len(first), 2)
            dlg.grid.item(0).setCheckState(Qt.Checked)
            self.assertFalse(dlg.next.isEnabled())
            dlg.name.setCurrentText("枫")
            dlg.visible_from.setText("1")
            dlg.save.click()
            second = keys()
            self.assertEqual(dlg.name.currentText(), "枫")
            self.assertEqual(dlg.visible_from.text(), "1")
            self.assertIn("已标 1 张", dlg.progress.text())
            self.assertIn("3–5 张", dlg.advice.text())
            self.assertFalse(dlg.checked())
            self.assertEqual(len(second), 2)
            self.assertFalse(first & second)
            dlg.next.click()
            third = keys()
            self.assertEqual(len(first | second | third), 6)
            self.assertEqual(dlg.name.currentText(), "枫")
            dlg.back.click()
            self.assertEqual(keys(), second)
            dlg.next.click()
            self.assertEqual(keys(), third)
            dlg.grid.item(0).setCheckState(Qt.Checked)
            dlg.save.click()
            self.assertFalse(dlg.items)
            self.assertIn("本轮已看完", dlg.status.text())
            self.assertFalse(dlg.next.isEnabled())
            self.assertEqual(len(user.gallery(self.db, p.scope)["枫"]), 2)
            self.assertEqual(user.gallery(self.db, p.scope, excluded=True), {})
            dlg.go.click()
            self.assertTrue(keys() <= first | second | third)
            self.assertTrue(keys())
            dlg.cue.setText("小雪")
            dlg.go.click()
            self.assertFalse(dlg.name.currentText())
            self.assertFalse(dlg.batches)
            dlg.reject()

    def test_edit_roster_and_fill_name_without_losing_checks(self):
        from afterimage import portrait_index, portrait_view, roster
        from .test_portraits import Fake, region

        def immediate(parent, work, success, finished):
            result = work()
            finished()
            success(result)

        p = self.page
        portrait_index.build(self.db, p.scope, "live", lambda: Fake([[region()]]*3))
        with patch.object(portrait_view, "background", immediate):
            dlg = portrait_view.PortraitBrowser(p)
            editor = portrait_view.RosterDialog(dlg)
            editor.entry.setText("小枫")
            editor.add()
            editor.change.click()
            self.assertFalse(dlg.roster)
            editor.hidden.setChecked(True)
            editor.change.click()
            editor.reject()
            self.assertEqual(dlg.roster, [("小枫", 0)])
            dlg.grid.item(0).setCheckState(Qt.Checked)
            dlg.quick[0].click()
            self.assertEqual(dlg.name.currentText(), "小枫")
            self.assertEqual(dlg.checked(), [0])
            self.assertFalse(user.gallery(self.db, p.scope))
            dlg.save.click()
            roster.edit(p.db, p.scope, "小枫", False)
            dlg.refresh_roster()
            self.assertEqual(len(user.gallery(p.db, p.scope)["小枫"]), 1)
            self.assertFalse(dlg.roster)
            dlg.reject()

    def test_portrait_browser_discards_stale_progress(self):
        from afterimage import portrait_view
        with patch.object(portrait_view, "background") as load:
            dlg = portrait_view.PortraitBrowser(self.page)
            _, read, complete, ready = load.call_args.args
            result = read()
            self.page.through.setText("1@1")
            ready()
            complete(result)
            self.assertFalse(dlg.result())
            self.assertFalse(dlg.items)
            self.assertFalse(self.page.meet.isVisible())

    def test_adjusting_one_candidate_keeps_the_new_point_until_confirmed(self):
        from PySide6.QtCore import QPoint
        from afterimage import portrait_index, portrait_view
        from .test_portraits import Fake, region

        def immediate(parent, work, success, finished):
            value = work()
            finished()
            success(value)

        p = self.page
        portrait_index.build(self.db, p.scope, "live", lambda: Fake([[region()]]*3))
        with patch.object(portrait_view, "background", immediate):
            dlg = portrait_view.PortraitBrowser(p)
            dlg.show()
            self.app.processEvents()
            view = dlg.photo
            x = (view.width() + .5*view.pixmap().width()) / 2
            QTest.mouseClick(view, Qt.LeftButton, pos=QPoint(round(x), view.height()//2))
            self.assertEqual(dlg.checked(), [0])
            self.assertAlmostEqual(view.point[0], .75, places=2)
            adjusted = view.point
            self.assertFalse(user.gallery(self.db, p.scope))
            dlg.grid.setCurrentRow(1)
            self.assertEqual(view.point, [.3, .4])
            dlg.grid.setCurrentRow(0)
            self.assertEqual(view.point, adjusted)
            self.assertIn("已调整位置", dlg.caption.text())
            dlg.name.setCurrentText("猫")
            dlg.save.click()
            saved, = user.gallery(self.db, p.scope)["猫"]
            self.assertEqual((saved["x"], saved["y"]), adjusted)
            self.assertFalse(portrait_view.portraits.find(self.db, p.scope, name="猫")["references"])
            dlg.reject()

    def test_portraits_offline_and_missing_during_confirmation(self):
        from pathlib import Path
        from afterimage import portrait_index, portrait_view
        from .test_portraits import Fake, region

        def immediate(parent, work, success, finished):
            value = work()
            finished()
            success(value)

        p = self.page
        portrait_index.build(self.db, p.scope, "live", lambda: Fake([[region()]]*3))
        with patch.object(portrait_view, "background", immediate), patch.object(portrait_view, "error") as warning:
            dlg = portrait_view.PortraitBrowser(p)
            dlg.grid.item(0).setCheckState(Qt.Checked)
            dlg.grid.item(1).setCheckState(Qt.Checked)
            dlg.name.setCurrentText("明")
            missing = dlg.items[1]
            path = Path(p.frames[missing["pick"]-1]["path"])
            path.rename(path.with_suffix(".offline"))
            dlg.save.click()
            self.assertEqual(len(user.gallery(self.db, p.scope)["明"]), 1)
            warning.assert_called_once()
            self.assertIn("已保存 1 张", warning.call_args.args[1])
            self.assertEqual(dlg.checked(), [1])
            dlg.search()
            self.assertIn("不可读", dlg.status.text())
            self.assertFalse(dlg.save.isEnabled())
            self.assertEqual(dlg.grid.item(dlg.pictures.index(None)).flags(), Qt.NoItemFlags)
            dlg.reject()

    def test_answer_question_then_find_edit_and_reopen(self):
        p = self.page
        p.checks.click()
        ref = p.selected["ref"]
        original = p.selected["evidence"]["raw"]
        question = p.entries[0]["question"]
        self.assertTrue(p.answer.isVisible())
        seen = []

        def respond():
            dlg = QApplication.activeModalWidget()
            QTimer.singleShot(0, dlg, dlg.reject)
            prompt, reply = dlg.findChildren(QPlainTextEdit)
            save = next(b for b in dlg.findChildren(QPushButton) if b.text() == "保存回答")
            reply.setPlainText("  ")
            seen.append((prompt.toPlainText(), prompt.isReadOnly(), save.isEnabled()))
            reply.setPlainText("还拿着杯子")
            dlg.findChild(QLineEdit).setText("2")
            save.click()
            seen.append((dlg.isVisible(), reply.toPlainText()))
            dlg.findChild(QLineEdit).clear()
            save.click()

        with patch("afterimage.viewer.error") as warning:
            QTimer.singleShot(0, respond)
            p.answer.click()
        warning.assert_called_once()
        self.assertEqual(seen, [(question, True, False), (True, "还拿着杯子")])
        self.assertFalse(p.checking)
        self.assertFalse(p.suggestions)
        p.filter.setText("杯子")
        p.search()
        self.assertEqual(p.selected["ref"], ref)
        self.assertEqual(p.selected["evidence"]["raw"], original)
        self.assertIn("原问题  ·  " + question, p.raw.toPlainText())
        self.assertIn("你的回答  ·  还拿着杯子", p.raw.toPlainText())
        with patch.object(p, "answer_dialog", return_value=("左手还拿着杯子", "")) as edit:
            p.feedback("answer")
        edit.assert_called_once_with(question, "还拿着杯子")
        self.assertIn("左手", p.raw.toPlainText())
        p.feedback("open")
        self.assertIsNone(p.selected)
        self.assertEqual(p.suggestions[0]["question"], question)

    def test_answer_advances_to_next_question(self):
        p = self.page
        self.record(self.add(ep=2), "white")
        body = lib.pack({"raw": "需复核：招牌文字是否完整", "flags": ["辨识疑点"]})
        self.db.execute("UPDATE notes SET body=? WHERE brief='测试' AND version IN "
                        "(SELECT version FROM runs WHERE media=(SELECT id FROM media WHERE ep=2))", (body,))
        p.through.setText("2")
        p.confirm()
        p.checks.click()
        first, second = p.entries
        with patch.object(p, "answer_dialog", return_value=("已经放下", "")) as answer:
            p.answer.click()
        answer.assert_called_once_with(first["question"], "")
        self.assertTrue(p.checking)
        self.assertEqual(p.selected["ref"], second["ref"])
        self.assertIn(second["question"], p.raw.toPlainText())
        self.assertNotIn("已经放下", p.raw.toPlainText())

    def test_answer_cancel_and_selection_change_leave_question_pending(self):
        p = self.page
        p.checks.click()
        with patch.object(p, "answer_dialog", return_value=None):
            p.answer.click()
        self.assertTrue(p.checking)

        def refresh(*_):
            p.search()
            return "过期回答", ""

        with patch.object(p, "answer_dialog", side_effect=refresh):
            p.answer.click()
        self.assertFalse(user.visible(self.db, p.scope))
        self.assertTrue(p.suggestions)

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
