"""Interaction tests use synthetic media, the native Qt event loop and an isolated home."""
import os
import time
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from afterimage import desktop, importer, library as lib, locations, manage, models, ui, worker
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

    def test_queue_count_and_per_episode_time(self):
        mid = self.add(self.film("first.mkv"))
        self.add(self.film("second.mkv"), ep=2)
        self.db.execute("""UPDATE jobs SET state='done',elapsed=CASE layer WHEN 'visual' THEN 3600 ELSE 12 END,
                           version=layer WHERE media=? AND layer!='subtitles'""", (mid,))
        self.db.execute("""INSERT INTO jobs(media,layer,parent,lo,hi,reason,state,elapsed)
                           VALUES(?,'visual','visual',0,1,'manual','done',50)""", (mid,))
        window = self.panel()
        page = window.queue
        self.assertIn("全队列已完成 1/2 个视频", page.steps.text())
        self.assertEqual(page.view.item(0, 8).text(), "1:01:02")
        self.assertIn("画面首遍 1:00:00", page.detail.text())
        self.assertIn("画面复核 00:50", page.detail.text())
        self.assertIn("听取原声 00:12", page.detail.text())
        self.assertEqual(page.view.item(1, 8).text(), "—")
        page.view.selectRow(1)
        self.assertNotIn("画面首遍", page.detail.text())
        self.db.execute("UPDATE jobs SET state='done' WHERE state='pending'")
        page.refresh()
        self.assertIn("全队列已完成 2/2 个视频", page.summary.text())
        self.assertIn("未计时", page.detail.text())

    def test_saved_asr_tail_and_failure_without_records(self):
        self.add(self.film(), subs=lib.ASR)
        self.db.execute("UPDATE media SET duration=1000")
        self.db.execute("UPDATE jobs SET state='done'")
        self.db.execute("""UPDATE jobs SET state='failed',error='empty',cursor=997.325,done=150
                           WHERE layer='subtitles'""")
        window = self.panel()
        page = window.queue
        cell = page.view.item(0, 3)
        self.assertEqual(cell.text(), "听写 99%")
        self.assertEqual(page.notices.text(), "1 项部分完成")
        for text in (page.activity.text(), page.detail.text(), cell.toolTip()):
            self.assertIn("99.73%", text)
            self.assertIn("已保存 150 条", text)
            self.assertIn("00:16:37.325", text)
            self.assertIn("2.675 秒", text)
        self.assertIn("empty", cell.toolTip())
        self.db.execute("UPDATE jobs SET state='failed',error='offline' WHERE layer='visual'")
        page.refresh()
        self.assertEqual(page.view.item(0, 4).text(), "失败")
        self.assertIn("1 项失败", page.notices.text())
        with patch.object(window, "report") as report:
            page.show_errors()
            message = report.call_args.args[1]
            self.assertIn("原声听写 · 已完成 99.73%", message)
            self.assertIn("画面首遍 · 失败", message)
            self.assertIn("empty", message)
            self.assertIn("offline", message)

    def test_queue_shift_ctrl_and_right_click_retry(self):
        ids = [self.add(self.film(f"{ep}.mkv"), ep=ep) for ep in range(1, 5)]
        self.db.execute("UPDATE jobs SET state='failed',error='offline',cursor=2,done=1 WHERE layer!='subtitles'")
        self.db.execute("UPDATE jobs SET state='done' WHERE layer='subtitles'")
        page = self.panel().queue
        view = page.view

        def point(row):
            return view.visualItemRect(view.item(row, 0)).center()

        def click(row, modifiers=Qt.NoModifier):
            QTest.mouseClick(view.viewport(), Qt.LeftButton, modifiers, point(row))

        def selected():
            return {r["id"] for r in page.selection()}

        click(0)
        click(1, Qt.ShiftModifier)
        lib.rearrange(self.db, ids[2], "first")
        page.refresh()
        click(3, Qt.ShiftModifier)
        self.assertEqual(selected(), set(ids))
        click(1, Qt.ControlModifier)
        self.assertEqual(selected(), {ids[0], ids[2], ids[3]})
        self.assertFalse(page.edit_button.isEnabled())
        self.assertFalse(page.up.isEnabled())
        self.assertIn("6", page.retry_button.text())
        lib.rearrange(self.db, ids[1], "move", 1)
        page.refresh()
        self.assertEqual(selected(), {ids[0], ids[2], ids[3]})

        actions = []

        def retry():
            menu = self.app.activePopupWidget()
            try:
                actions.extend(a.text() for a in menu.actions())
                view.selectRow(0)  # The open menu keeps its original targets.
                menu.actions()[0].trigger()
            finally:
                menu.close()

        with patch.object(worker, "start") as start:
            QTest.mouseClick(view.viewport(), Qt.RightButton, Qt.NoModifier, point(2))
            self.assertEqual(selected(), {ids[0], ids[2], ids[3]})
            QTimer.singleShot(0, retry)
            view.customContextMenuRequested.emit(point(2))
            start.assert_not_called()
        self.assertEqual(actions, ["重试出错项（6）", "修改分析预设…", "补建角色索引…"])
        for j in self.db.execute("SELECT * FROM jobs"):
            if j["layer"] == "subtitles":
                self.assertEqual(j["state"], "done")
            else:
                self.assertEqual((j["cursor"], j["done"]), (2, 1))
                expected = ("failed", "offline") if j["media"] == ids[1] else ("pending", "")
                self.assertEqual((j["state"], j["error"]), expected)
        self.assertEqual(page.report["intent"], "idle")
        self.assertEqual(len(page.report["failures"]), 2)
        page.retry_button.click()
        self.assertFalse(page.report["failures"])

    def test_queue_select_all_archive_and_clear_selection(self):
        a, b = self.add(self.film("a.mkv")), self.add(self.film("b.mkv"), ep=2)
        self.db.execute("UPDATE jobs SET state='failed' WHERE layer='visual'")
        page = self.panel().queue
        view = page.view
        QTest.keyClick(view, Qt.Key_A, Qt.ControlModifier)
        self.assertEqual(len(page.selection()), 2)
        lib.rearrange(self.db, b, "archive")
        page.refresh()
        self.assertEqual(page.current()["id"], a)
        page.archive.setChecked(True)
        QTest.keyClick(view, Qt.Key_A, Qt.ControlModifier)
        self.assertIn("1", page.retry_button.text())
        page.retry_button.click()
        self.assertIsNone(lib.medium(self.db, b)["pos"])
        self.assertEqual([f["id"] for f in page.report["failures"]], [b])
        view.clearSelection()
        page.archive.setChecked(False)
        self.assertFalse(page.selection())
        self.assertFalse(page.more.isEnabled())
        with patch("afterimage.queue_page.QMenu") as popup:
            page.menu(view.viewport().rect().bottomRight())
            popup.assert_not_called()
            page.menu(view.visualItemRect(view.item(0, 0)).center())
            popup.assert_called_once()
        self.assertEqual(page.current()["id"], a)

    def test_missing_work_directory_stops_before_start_and_can_resume(self):
        parent = self.root / "资料"
        parent.mkdir()
        lib.put(self.db, locations.ROOT, parent)
        self.add(self.film())
        page = self.panel().queue
        moved = parent.rename(self.root / "改名")
        warnings = []

        def dismiss(dialog):
            warnings.append(dialog.text() + dialog.informativeText())
            return QMessageBox.Ok

        with patch.object(worker, "start") as start, patch.object(QMessageBox, "exec", dismiss):
            page.start.click()
            start.assert_not_called()
            self.assertIn(str(parent / "海岸"), warnings[0])
            self.assertIn("改名", warnings[0])
            self.assertFalse(worker.status(self.db)["failures"])
            moved.rename(parent)
            page.start.click()
            start.assert_called_once()

    def test_directory_popup_groups_background_failures_and_handles_mixed_queue(self):
        parent = self.root / "资料"
        parent.mkdir()
        lib.put(self.db, locations.ROOT, parent)
        mid = self.add(self.film())
        self.add(self.film("other.mkv"), title="其他")
        page = self.panel().queue
        original = locations.path_for(self.db, mid)
        original.rename(parent / "改名")
        with patch.object(worker, "start") as start, patch.object(QMessageBox, "exec", return_value=QMessageBox.Cancel):
            page.start.click()
            start.assert_not_called()
        with patch.object(worker, "start") as start, patch.object(QMessageBox, "exec", return_value=QMessageBox.Ok):
            page.start.click()
            start.assert_called_once()
        with self.assertRaises(ValueError) as exc:
            locations.check(self.db, locations.token(self.db, mid))
        self.db.execute("UPDATE jobs SET state='failed',error=? WHERE media=?", (str(exc.exception), mid))
        page.refresh()
        dialog = page.folder_notice
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.text().count(str(original)), 1)
        dialog.accept()
        lib.rearrange(self.db, mid, "first")
        page.refresh()
        self.assertFalse(dialog.isVisible())
        lib.retry(self.db, mid)
        page.refresh()
        self.assertIsNone(page.folder_notice)

    def test_missing_model_pause_and_deferred_recovery(self):
        self.add(self.film())
        cfg = fixture(self.root)
        cfg["visual"] = dict(cfg["visual"], command=["missing.exe", "{port}"])
        models.save(self.home, cfg)
        worker.start(self.db, foreground=True)
        w = self.panel()
        w.refresh()
        self.assertIn("暂停", w.queue.summary.text())
        self.assertIn("模型设置", w.queue.activity.text())
        self.assertTrue(w.queue.start.isEnabled())
        self.assertEqual(w.queue.start.text(), "继续处理")
        models.save(self.home, dict(cfg, defer=["visual"]))
        status = worker.start(self.db, foreground=True)
        self.assertFalse(status["failures"] or status["last_error"])
        self.assertIn("visual", status["deferred"])
        models.save(self.home, fixture(self.root))
        self.assertEqual(worker.start(self.db, foreground=True)["progress"], 1.)

    def test_first_launch_guide_is_optional_and_repeatable(self):
        w = self.panel()
        with patch("afterimage.welcome.shutil.which", return_value=None):
            w.show_guide(automatic=True)
        guide = w.guide
        self.assertTrue(guide.isVisible())
        self.assertFalse(guide.isModal())
        self.assertIn("ffprobe", guide.note.text())
        guide.forward.click()
        self.assertIn("声音", guide.note.text())
        guide.back.click()
        self.assertEqual(guide.step, 0)
        guide.reject()
        w.show_guide(automatic=True)
        self.assertFalse(guide.isVisible())
        w.show_guide()
        guide.forward.click()
        guide.jump.click()
        self.assertEqual(w.stack.currentIndex(), 2)
        w.show_guide()
        guide.forward.click()
        guide.forward.click()
        self.assertIn("3@12:30", guide.intro.text())
        with patch.object(w, "agent_guide") as agent:
            guide.forward.click()
            agent.assert_called_once()
        self.assertFalse(worker.status(w.db)["worker"])
        self.assertEqual(worker.status(w.db)["intent"], "idle")
        self.assertFalse((self.home / "models.json").exists())

    def test_existing_library_does_not_get_automatic_guide(self):
        self.add(self.film())
        w = self.panel()
        w.show_guide(automatic=True)
        self.assertIsNone(w.guide)
        w.show_guide()
        self.assertTrue(w.guide.isVisible())
        w.guide.reject()

    def test_select_default_and_move_library(self):
        w = self.panel()
        first, second = self.root / "保存", self.root / "迁往"
        first.mkdir()
        second.mkdir()
        rows, errors = importer.scan([self.film("晴天 01.mkv"), self.film("晴天 02.mkv")])
        title = rows[0]["title"]
        self.assertEqual(title, rows[1]["title"])

        def choose(form):
            with patch.object(importer.QFileDialog, "getExistingDirectory", return_value=str(first)):
                form.browse.click()
            self.assertEqual(form.destination.text(), str(first))
            form.list.setCurrentCell(1, 0)
            form.accept()
            return form.result()

        with patch.object(importer.ImportDialog, "exec", choose):
            w.queue.confirm((rows, errors), [])
        self.assertEqual(locations.directories(w.db, title), [first / title])
        next_import = importer.ImportDialog(w.queue, [{**rows[0], "title": "新作"}])
        self.assertEqual(next_import.destination.text(), str(first))
        with patch.object(importer.QFileDialog, "getExistingDirectory", return_value=str(second)):
            next_import.browse.click()
            next_import.reject()
        self.assertEqual(locations.default(w.db), first)
        w.switch(1)
        self.assertTrue(w.library.migrate.isEnabled())
        dialog = manage.MoveDialog(w.library, title)
        self.assertFalse(dialog.apply.isEnabled())
        with patch.object(manage.QFileDialog, "getExistingDirectory", return_value=str(second)):
            dialog.pick.click()
        self.wait_until(lambda: dialog.plan)
        self.assertEqual(len(dialog.plan["entries"]), 2)
        self.assertFalse(list(second.iterdir()))
        dialog.apply.click()
        self.wait_until(lambda: dialog.outcome)
        self.assertEqual(dialog.result(), 1)
        self.assertEqual(locations.directories(w.db, title), [second / title])
        self.assertEqual(locations.default(w.db), first)
        self.assertTrue(list((second / title).rglob("*.json")))

    def test_import_and_batch_preset_dialog_only_touch_targeted_fields(self):
        from afterimage import presets
        w = self.panel()
        paths = [self.film(f"{ep}.mkv") for ep in (8, 9, 10)]
        rows, errors = importer.scan(paths)
        self.assertFalse(errors)
        dialog = importer.ImportDialog(w.queue, rows)
        self.assertFalse(dialog.auto_index.isChecked())
        dialog.auto_index.click()
        dialog.index_kind.setCurrentIndex(1)
        with patch.object(importer.portrait_setup, "configured", return_value=True):
            dialog.accept()
        self.assertTrue(all(r["portrait_kind"] == "live" for r in rows))
        for row in rows:
            row["subs"] = lib.SKIP
            lib.enqueue(self.db, **row)
        w.queue.refresh()
        with patch.object(worker, "start") as start:
            batch = presets.Presets(w.queue, w.queue.rows[::2])
            self.assertFalse(batch.apply.isEnabled())
            batch.visual.setCurrentIndex(batch.visual.findData("storyboard"))
            self.assertIn("重新排队 画面", batch.listing.item(0).text())
            self.assertNotIn("声音", batch.listing.item(0).text())
            batch.mode.setCurrentIndex(batch.mode.findData("deep"))
            self.assertIn("声音", batch.listing.item(0).text())
            batch.index.setCurrentIndex(batch.index.findData(""))
            batch.apply.click()
            start.assert_not_called()
        w.queue.refresh()
        self.assertEqual([(r["mode"], r["visual_type"], r["portrait_kind"]) for r in w.queue.rows],
                         [("deep", "storyboard", None), ("standard", "general", "live"), ("deep", "storyboard", None)])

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
        self.assertTrue(page.original.isVisible())
        self.assertLess(page.through.width(), 170)
        with patch("afterimage.viewer.QDesktopServices.openUrl", return_value=True) as open_folder:
            page.reveal(self.home)
            self.assertEqual(os.path.normpath(open_folder.call_args.args[0].toLocalFile()), str(self.home))
        if os.name == "nt":
            from pathlib import Path
            with patch("afterimage.viewer.QProcess.startDetached", return_value=(True, 1)) as reveal:
                page.reveal(Path(page.frames[0]["path"]))
                self.assertEqual(reveal.call_args.args[-1], ["/select,", page.frames[0]["path"]])
        page.through.setText("1@0.1")
        self.assertIsNone(page.scope)
        self.assertIsNone(page.selected)
        self.assertFalse(page.frames)
        page.confirm()
        self.assertEqual(page.results.rowCount(), 0)
        worker.control(self.db, "quit")
        second.refresh()
        self.assertFalse(second.isVisible())

    def test_start_waiting_and_cancel_then_choose(self):
        mid = self.add(self.film(), ep=7, subs=[])
        w = self.panel()
        queue = w.queue
        self.assertTrue(queue.start.isEnabled())
        self.assertTrue(queue.waiting.isVisible())
        self.assertIn("第 7 集", queue.waiting_text.text())
        with patch.object(worker, "start") as start:
            with patch.object(importer.SubtitleChoice, "exec", return_value=0):
                QTest.mouseClick(queue.start, Qt.LeftButton)
            start.assert_not_called()
            self.assertEqual(lib.medium(self.db, mid)["subs"], "[]")
            with patch.object(importer.SubtitleChoice, "exec", lambda d: d.missing.click() or d.result()):
                QTest.mouseClick(queue.start, Qt.LeftButton)
            start.assert_called_once()
        self.assertFalse(queue.waiting.isVisible())
        self.assertEqual(lib.medium(self.db, mid)["subs"], lib.pack(lib.SKIP))

    def test_waiting_batch_and_subtitle_file(self):
        one = self.add(self.film("one.mkv"), subs=[])
        two = self.add(self.film("two.mkv", audio=False), ep=2, subs=[])
        w = self.panel()
        decision = importer.SubtitleChoice(w, w.queue.rows, True)
        self.assertTrue(decision.asr.isEnabled())
        decision.all.setChecked(True)
        self.assertFalse(decision.asr.isEnabled())
        decision.all.setChecked(False)
        decision.episode.setCurrentIndex(1)
        self.assertFalse(decision.asr.isEnabled())
        extra = self.root / "临时.srt"
        extra.write_text("1\n00:00:00,100 --> 00:00:02,000\n海边", "utf8")
        with (patch.object(importer, "pick_subtitles", return_value=[str(extra)]),
              patch.object(importer.SubtitleChoice, "exec", lambda d: d.select.click() or d.result()),
              patch.object(worker, "start") as start):
            QTest.mouseClick(w.queue.start, Qt.LeftButton)
            start.assert_called_once()
        self.assertEqual(lib.medium(self.db, one)["subs"], lib.pack([str(extra)]))
        self.assertEqual(lib.medium(self.db, two)["subs"], "[]")
        self.assertTrue(w.queue.waiting.isVisible())
        with (patch.object(importer.SubtitleChoice, "exec") as popup, patch.object(worker, "start") as start):
            QTest.mouseClick(w.queue.start, Qt.LeftButton)
            start.assert_called_once()
            popup.assert_not_called()
        lib.rearrange(self.db, two, "archive")
        w.queue.archive.setChecked(True)
        self.assertFalse(w.queue.waiting.isVisible())

    def test_waiting_does_not_override_agent_change(self):
        one = self.add(self.film("one.mkv"), subs=[])
        two = self.add(self.film("two.mkv"), ep=2, subs=[])
        w = self.panel()
        before = w.queue.rows
        self.assertEqual(worker.start(self.db)["requested"], "waiting")
        self.assertEqual(lib.get(self.db, "intent"), "")
        lib.edit(self.db, two, subs=lib.SKIP)
        with self.assertRaises(ValueError):
            lib.choose_waiting_subtitles(self.db, before, lib.ASR)
        self.assertEqual(lib.medium(self.db, one)["subs"], "[]")
        self.assertEqual(lib.medium(self.db, two)["subs"], lib.pack(lib.SKIP))
        w.refresh()
        with (patch.object(importer.SubtitleChoice, "exec", lambda d: d.asr.click() or d.result()),
              patch.object(worker, "start") as start):
            QTest.mouseClick(w.queue.decide, Qt.LeftButton)
            start.assert_not_called()
        self.assertEqual(lib.medium(self.db, one)["subs"], lib.pack(lib.ASR))
