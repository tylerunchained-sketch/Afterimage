"""Executed by the selected Python in isolation. No catalogue, models or media."""
import ctypes
import json
from pathlib import Path
import sys


def check(kind, device):
    try:
        import cv2
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
    except (ImportError, OSError) as exc:
        return f"请在此 Python 环境安装或修复 NumPy、Pillow 和 OpenCV。{exc}"
    if kind == "live":
        if not all(hasattr(cv2, attr) for attr in ("FaceDetectorYN", "FaceRecognizerSF")):
            return "此 OpenCV 缺少真人检测或特征提取功能，请更换环境。"
        return ""
    try:
        import onnxruntime as ort
    except (ImportError, OSError) as exc:
        package = "onnxruntime-gpu" if device == "cuda" else "onnxruntime"
        return f"动画索引需要 {package}，请检查此 Python 环境。{exc}"
    if device == "cpu":
        return "" if "CPUExecutionProvider" in ort.get_available_providers() else "此环境不支持 CPU 推理。"
    if "CUDAExecutionProvider" not in ort.get_available_providers():
        return "此 Python 环境不支持 CUDA。请选择装有 onnxruntime-gpu 的 Python，或切回 CPU。"
    try:
        ort.preload_dlls(directory="")
        if sys.platform == "win32":
            # Provider registration alone does not imply its dependencies can load.
            path = Path(ort.__file__).parent / "capi" / "onnxruntime_providers_cuda.dll"
            ctypes.WinDLL(str(path))
            driver = ctypes.WinDLL("nvcuda.dll")
            count = ctypes.c_int()
            if driver.cuInit(0) or driver.cuDeviceGetCount(ctypes.byref(count)) or count.value < 1:
                return "CUDA 未发现可用显卡。请检查 NVIDIA 驱动和设备可见性，或切回 CPU。"
    except (AttributeError, OSError, RuntimeError) as exc:
        return f"无法加载 CUDA 组件。请检查 onnxruntime-gpu、CUDA、cuDNN 和驱动，或切回 CPU。{exc}"
    return ""


if __name__ == "__main__":
    print(json.dumps(check(*sys.argv[1:])), flush=True)
