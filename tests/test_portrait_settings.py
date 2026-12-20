"""Device switching and preflight without local model files or GPU access."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from afterimage import portrait_probe, portrait_runner as runner, portrait_setup as setup


class Environments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.enterContext(patch.object(runner, "SETTINGS", root))
        self.paths = {}
        for name in ("cpu", "cuda"):
            directory = root / f"环境 {name}"
            directory.mkdir()
            executable = directory / "python.exe"
            executable.touch()
            self.paths[name] = str(executable)
        self.file = root / "portraits-animation.json"
        self.old = {"device": "cpu", "python": self.paths["cpu"],
                    "detector": str(root / "检测.onnx"), "encoder": str(root / "特征.onnx")}
        for key in ("detector", "encoder"):
            Path(self.old[key]).touch()
        self.file.write_text(json.dumps(self.old), encoding="utf8")

    @staticmethod
    def immediate(parent, work, success):
        success(work())

    def test_first_setup_prefers_cuda_only_for_animation_and_does_not_save(self):
        with patch.object(runner, "SETTINGS", self.file.parent / "new"), patch.object(runner, "probe") as probe:
            animation = setup.Settings(None, "animation")
            self.assertEqual(animation.device.currentData(), "cuda")
            self.assertIn("CPU", animation.notice.text())
            self.assertFalse(animation.save_button.isEnabled())
            animation.device.setCurrentIndex(animation.device.findData("cpu"))
            self.assertEqual(animation.device.currentData(), "cpu")
            animation.reject()
            self.assertEqual(runner.settings("animation"), {})
            self.assertEqual(setup.Settings(None, "live").device.currentData(), "cpu")
            probe.assert_not_called()

    def test_switch_verify_save_and_reopen_both_devices(self):
        def verify(kind, device, path):
            return "" if path == self.paths[device] else "不支持 CUDA"

        with patch.object(setup, "background", self.immediate), patch.object(runner, "probe", side_effect=verify):
            dlg = setup.Settings(None, "animation")
            self.assertEqual(dlg.device.currentData(), "cpu")
            self.assertTrue(dlg.save_button.isEnabled())
            dlg.device.setCurrentIndex(1)
            self.assertFalse(dlg.save_button.isEnabled())
            self.assertIn("不支持 CUDA", dlg.notice.text())
            dlg.accept()
            self.assertEqual(runner.settings("animation"), self.old)
            with patch.object(setup.QFileDialog, "getOpenFileName", return_value=(self.paths["cuda"], "")):
                dlg.pick("python")
            self.assertTrue(dlg.save_button.isEnabled())
            dlg.save_button.click()
            stored = runner.settings("animation")
            self.assertEqual(stored["python"], self.paths["cuda"])
            self.assertEqual(runner.interpreters(stored), self.paths)
            for i, device in ((0, "cpu"), (1, "cuda")):
                dlg = setup.Settings(None, "animation")
                dlg.device.setCurrentIndex(i)
                self.assertEqual(dlg.paths["python"].text(), self.paths[device])
                dlg.save_button.click()
                cfg = runner.settings("animation")
                self.assertEqual(cfg["device"], device)
                self.assertEqual(cfg["python"], self.paths[device])
                self.assertEqual(cfg["detector"], self.old["detector"])
                self.assertEqual(cfg["encoder"], self.old["encoder"])

    def test_stale_success_cannot_approve_another_device_or_edited_path(self):
        replies = []
        with patch.object(setup, "background", side_effect=lambda parent, work, success: replies.append(success)):
            dlg = setup.Settings(None, "animation")
            dlg.device.setCurrentIndex(1)
            replies[1]("不支持 CUDA")
            replies[0]("")
            self.assertFalse(dlg.save_button.isEnabled())
            self.assertIn("不支持 CUDA", dlg.notice.text())
            dlg.check_button.click()
            dlg.paths["python"].setText(self.paths["cuda"])
            replies[2]("")
            self.assertFalse(dlg.save_button.isEnabled())
            dlg.check_button.click()
            replies[3]("")
            self.assertTrue(dlg.save_button.isEnabled())
            dlg.reject()
        self.assertEqual(runner.settings("animation"), self.old)

    def test_same_interpreter_can_support_both_and_live_remains_cpu_only(self):
        with patch.object(setup, "background", self.immediate), patch.object(runner, "probe", return_value=""):
            dlg = setup.Settings(None, "animation")
            dlg.device.setCurrentIndex(1)
            dlg.save_button.click()
            self.assertEqual(runner.settings("animation")["python_cuda"], self.old["python"])
            live = setup.Settings(None, "live")
            self.assertEqual(live.device.count(), 1)
            self.assertEqual(live.device.currentData(), "cpu")
            self.assertFalse(live.save_button.isEnabled())

    def test_probe_dependencies_and_no_silent_cpu_fallback(self):
        ort = Mock()
        modules = {"cv2": Mock(), "onnxruntime": ort}
        with patch.dict(sys.modules, modules):
            ort.get_available_providers.return_value = ["CPUExecutionProvider"]
            self.assertIn("onnxruntime-gpu", portrait_probe.check("animation", "cuda"))
            self.assertFalse(portrait_probe.check("animation", "cpu"))
            ort.preload_dlls.assert_not_called()
            ort.get_available_providers.return_value = ["CUDAExecutionProvider"]
            ort.preload_dlls.side_effect = OSError("DLL")
            self.assertIn("cuDNN", portrait_probe.check("animation", "cuda"))
            ort.InferenceSession.assert_not_called()

    def test_missing_path_timeout_malformed_and_diagnostics(self):
        with patch.object(runner.sp, "run") as run:
            self.assertIn("python.exe", runner.probe("animation", "cpu", "absent"))
            run.assert_not_called()
            run.side_effect = subprocess.TimeoutExpired("python", 20)
            self.assertIn("超时", runner.probe("animation", "cuda", self.paths["cuda"]))
            run.side_effect = None
            run.return_value.stdout = b"not JSON"
            self.assertIn("失败", runner.probe("animation", "cuda", self.paths["cuda"]))
            run.return_value.stdout = b'warning\n""\n'
            self.assertEqual(runner.probe("animation", "cuda", self.paths["cuda"]), "")
            self.assertEqual(run.call_args.args[0][0], self.paths["cuda"])
            self.assertEqual(run.call_args.args[0][-2:], ["animation", "cuda"])
