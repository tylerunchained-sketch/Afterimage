"""Optional, offline extractors for heads, faces and separately located people.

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
    "live-arc": ("5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
                 "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43"),
}
PERSON = "39630caadaeb5d803ac074688921215b6284540c85d6945f7f6f2fc38e8d4944"
WEIGHTS["anime-body"] = (PERSON, WEIGHTS["animation"][1])
WEIGHTS["live-body"] = (PERSON, "83141175ec78b4ff9a2bb58a4c7c264ba0054d1c2e122e5a8114b79a8d4179ea")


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
    if kind == "live-arc":
        return _Arc(cv2, ort, detector, encoder, device)
    return _Appearance(cv2, ort, detector, encoder, device, kind)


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


class _Networks:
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


class _Appearance(_Networks):
    def __init__(self, cv, ort, detector, encoder, device, kind):
        super().__init__(cv, ort, detector, encoder, device)
        self.head = kind == "animation"
        self.dino = kind == "live-body"

    def _detect(self, images):
        # Match the frame's aspect ratio to the nearest 32-pixel network stride.
        h, w = images[0].shape[:2]
        sw, sh = 512, max(32, round(512 * h / w / 32) * 32)
        pixels = np.stack([self.cv.resize(im, (sw, sh))[:, :, ::-1] for im in images])
        batch = pixels.transpose(0, 3, 1, 2).astype(np.float32) / 255
        threshold = .36 if self.head else .22
        for det in self.detect.run(None, {"images": batch})[0]:
            rows = det.T[det[4] >= threshold]
            rows[:, :2] -= rows[:, 2:4] / 2
            picks = self.cv.dnn.NMSBoxes(rows[:, :4].tolist(), rows[:, 4].tolist(), threshold, .5)
            boxes = []
            for i in np.asarray(picks).ravel():
                x, y, width, height, score = rows[i]
                boxes.append(((x/sw, y/sh, (x+width)/sw, (y+height)/sh), score))
            yield boxes

    def _crop(self, image, box):
        h, w = image.shape[:2]
        l, t, r, b = np.clip(box, 0., 1.).astype(float)
        if not self.head:
            x, y, right, bottom = round(l*w), round(t*h), round(r*w), round(b*h)
            if r-l <= .01 or b-t <= .01 or right <= x or bottom <= y:
                return None
            return self.cv.resize(image[y:bottom, x:right], (224, 224))[:, :, ::-1]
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
            x = data.transpose(0, 3, 1, 2).astype(np.float32 if self.dino else np.float16)
            features = self.encode.run(None, {self.encode.get_inputs()[0].name: x})[0]
            if self.dino:
                # Use the global view and the mean of local patch tokens equally.
                views = [features[:, 0], features[:, 1:].mean(axis=1)]
                features = np.hstack([v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-8)
                                      for v in views])
            for (n, box, score, _), vector in zip(group, features, strict=True):
                results[n].append((box, score, vector))
        return results


class _Arc(_Networks):
    """SCRFD five landmarks and a 112px aligned ArcFace crop. Optional research weights."""

    def _faces(self, image):
        cv = self.cv
        height, width = image.shape[:2]
        w, h = 640, max(32, round(640 * height / width / 32) * 32)
        data = cv.dnn.blobFromImage(image, 1/128, (w, h), (127.5,)*3, swapRB=True)
        out = self.detect.run(None, {self.detect.get_inputs()[0].name: data})
        proposals = []
        for i, stride in enumerate((8, 16, 32)):
            scores = out[i].ravel()
            keep = np.flatnonzero(scores >= .30)
            x, y = (keep // 2) % (w // stride), (keep // 2) // (w // stride)
            centers = np.stack((x, y), axis=1) * stride
            dist = out[i+3][keep] * stride
            points = out[i+6][keep] * stride + np.tile(centers, (1, 5))
            proposals.append(np.c_[centers-dist[:, :2], centers+dist[:, 2:], scores[keep], points])
        rows = np.vstack(proposals).astype(np.float32)
        if not len(rows):
            return
        rects = rows[:, :4].copy()
        rects[:, 2:] -= rects[:, :2]
        ids = cv.dnn.NMSBoxes(rects.tolist(), rows[:, 4].tolist(), .30, .4)
        for row in rows[np.asarray(ids, dtype=int).ravel()]:
            box = np.clip(row[:4] / [w, h, w, h], 0., 1.)
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            points = row[5:].reshape(5, 2) * [width/w, height/h]
            yield box, row[4], self._align(image, points)

    def _align(self, image, points):
        # Least-squares similarity transform, without a second recognition network.
        dst = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                        [41.5493, 92.3655], [70.7299, 92.2041]])
        src = points - points.mean(axis=0)
        target = dst - dst.mean(axis=0)
        length = max(1e-8, (src**2).sum())
        a = (src * target).sum() / length
        b = (src[:, 0] @ target[:, 1] - src[:, 1] @ target[:, 0]) / length
        matrix = np.array([[a, -b], [b, a]])
        move = dst.mean(axis=0) - matrix @ points.mean(axis=0)
        return self.cv.warpAffine(image, np.c_[matrix, move], (112, 112))

    def __call__(self, images):
        results = [[] for _ in images]
        regions = [(i, *row) for i, im in enumerate(images) for row in self._faces(im)]
        for start in range(0, len(regions), 16):
            group = regions[start:start+16]
            data = self.cv.dnn.blobFromImages([r[3] for r in group], 1/127.5, (112, 112),
                                             (127.5,)*3, swapRB=True)
            vectors = self.encode.run(None, {self.encode.get_inputs()[0].name: data})[0]
            for (i, box, score, _), vector in zip(group, vectors, strict=True):
                results[i].append((box, score, vector))
        return results
