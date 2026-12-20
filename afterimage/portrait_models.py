"""Optional, offline extractors for saved animation heads and live-action faces.

The desktop, ordinary worker and all readers work without these dependencies.
Each preset identifies a measured detector/encoder pair and preprocessing recipe.
"""
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import library as lib

# Unrelated weights may have exactly the same tensor shapes but incompatible scores.
WEIGHTS = {
    "animation": ("69b069d15c9b97e0d7e6db33ac1c3fd480b1be67b078922c29beacfac81ad9ac",
                  "14a1d62976a354252325aa034e4742fd4d3b856e5eb902f9332782e89f552d04"),
    "live": ("8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
             "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}


def load(kind, detector, encoder, device):
    for path, digest in zip((detector, encoder), WEIGHTS[kind], strict=True):
        if lib.digest(Path(path)) != digest:
            raise ValueError(f"所选文件与 {kind} 实测模型不匹配，请核对角色检索说明和文件校验值")
    try:
        import cv2
        cv2.setNumThreads(3)
        if kind == "live":
            if device != "cpu":
                raise ValueError("此真人组合使用 OpenCV 的 CPU 推理，请指定 --device cpu")
            return _Live(cv2, detector, encoder)
        import onnxruntime as ort
    except ImportError as exc:
        raise ValueError("请用装好角色索引依赖的独立 Python 环境运行。查阅 docs/characters.md。") from exc
    return _Animation(cv2, ort, detector, encoder, device)


class _Live:
    def __init__(self, cv, detector, encoder):
        self.cv = cv
        self.detect = cv.FaceDetectorYN.create(str(detector), "", (544, 320), .6, .35)
        self.encode = cv.FaceRecognizerSF.create(str(encoder), "")

    def __call__(self, images):
        results = []
        for image in images:
            h, w = image.shape[:2]
            sw, sh = 544, max(32, round(544 * h / w / 32) * 32)
            self.detect.setInputSize((sw, sh))
            _, faces = self.detect.detect(self.cv.resize(image, (sw, sh)))
            boxes = []
            if faces is not None:
                for row in faces:
                    x, y, width, height = row[:4]
                    box = (x/sw, y/sh, (x+width)/sw, (y+height)/sh)
                    landmarks = row.copy()
                    landmarks[:14:2] *= w/sw
                    landmarks[1:14:2] *= h/sh
                    aligned = self.encode.alignCrop(image, landmarks)
                    boxes.append((box, row[-1], self.encode.feature(aligned).ravel().copy()))
            results.append(boxes)
        return results


class _Animation:
    def __init__(self, cv, ort, detector, encoder, device):
        self.cv = cv
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        opts.intra_op_num_threads = 3
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        provider = "CPUExecutionProvider"
        settings = {}
        if device == "cuda":
            provider = "CUDAExecutionProvider"
            if provider not in ort.get_available_providers():
                raise ValueError("当前环境不可用 CUDA，请检查角色索引环境")
            ort.preload_dlls(directory="")
            settings = {"cudnn_conv_algo_search": "HEURISTIC", "use_tf32": 0}
        self.detect, self.encode = (ort.InferenceSession(str(p), sess_options=opts,
                                                         providers=[(provider, settings)])
                                    for p in (detector, encoder))
        if any(model.get_providers()[0] != provider for model in (self.detect, self.encode)):
            raise ValueError(f"角色模型没有使用指定的设备 {device}")

    def _detect(self, images):
        # Match the frame's aspect ratio to the nearest 32-pixel network stride.
        h, w = images[0].shape[:2]
        sw, sh = 512, max(32, round(512 * h / w / 32) * 32)
        pixels = np.stack([self.cv.resize(im, (sw, sh))[:, :, ::-1] for im in images])
        batch = pixels.transpose(0, 3, 1, 2).astype(np.float32) / 255
        for det in self.detect.run(None, {"images": batch})[0]:
            rows = det.T[det[4] >= .36]
            rows[:, :2] -= rows[:, 2:4] / 2
            picks = self.cv.dnn.NMSBoxes(rows[:, :4].tolist(), rows[:, 4].tolist(), .36, .5)
            boxes = []
            for i in np.asarray(picks).ravel():
                x, y, width, height, score = rows[i]
                boxes.append(((x/sw, y/sh, (x+width)/sw, (y+height)/sh), score))
            yield boxes

    @staticmethod
    def _crop(image, box):
        h, w = image.shape[:2]
        l, t, r, b = np.clip(box, 0., 1.).astype(float)
        cx, cy = (l+r)*w/2, (t+b)*h/2
        radius = max((r-l)*w, (b-t)*h)*.56
        left, top = max(0, round(cx-radius)), max(0, round(cy-radius))
        right, bottom = min(w, round(cx+radius)), min(h, round(cy+radius))
        if right <= left or bottom <= top:
            return None
        pic = Image.fromarray(image[top:bottom, left:right, ::-1])
        return ImageOps.pad(pic, (224, 224), method=Image.Resampling.BICUBIC, color=(128,)*3)

    def __call__(self, images):
        regions = []
        results = [[] for _ in images]
        for n, boxes in enumerate(self._detect(images)):
            for box, score in boxes:
                pic = self._crop(images[n], box)
                if pic is not None:
                    regions.append((n, box, score, pic))
        for start in range(0, len(regions), 12):
            group = regions[start:start+12]
            data = np.stack([np.asarray(r[3]) for r in group]).astype(np.float32) / 255
            data -= np.array([.485, .456, .406], np.float32)
            data /= np.array([.229, .224, .225], np.float32)
            x = data.transpose(0, 3, 1, 2).astype(np.float16)
            features = self.encode.run(None, {self.encode.get_inputs()[0].name: x})[0]
            for (n, box, score, _), vector in zip(group, features, strict=True):
                results[n].append((box, score, vector))
        return results
