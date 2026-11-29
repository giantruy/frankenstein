"""PP-OCRv6 (tiny by default) on ONNX Runtime, without the PaddlePaddle framework or the paddleocr package.

Used only by an OCR worker (`py -m frankenstein.worker --ocr-model-dir models/ocr ...`). Needs:
  onnxruntime, numpy, opencv-python-headless, shapely, pyyaml
(paddleocr itself needs pyclipper, which has no Windows-ARM64 wheel; shapely's buffer() does the same box expansion).

Pipeline (mirrors PaddleOCR's PP-OCR inference):
  detection   BGR image -> /255, (x-mean)/std from inference.yml -> sides rounded to multiples of 32
              -> DB probability map -> threshold 0.2 -> contours -> box score >= 0.4 -> unclip x1.4 -> boxes
  recognition each box cropped (perspective), resized to height 48, (x/255-0.5)/0.5, right-padded
              -> CTC greedy decode over [blank] + character_dict + [space]
"""
from __future__ import annotations

import math
import os
import re
import time

import cv2
import numpy as np
import onnxruntime as ort
import yaml
from shapely.geometry import Polygon


_DIGITISH = str.maketrans({"O": "0", "o": "0", "D": "0", "l": "1", "I": "1", "|": "1", "S": "5", "B": "8"})
_NUMTOKEN = re.compile(r"(?<![A-Za-z])[0-9OoDlI|SB]{1,4}(?:[:.][0-9OoDlI|SB]{2})(?![A-Za-z0-9])|"
                       r"(?<![A-Za-z])[0-9][0-9OolI|]*[0-9Ool](?=\s*[AaPp]\.?\s?[Mm]\b|[^A-Za-z]|$)")


def fix_digits(text: str) -> str:
    """OCR confusions inside numbers and times only: '6:OO PM' -> '6:00 PM', '1O:30' -> '10:30'. Words are untouched."""
    def fix(m):
        tok = m.group(0)
        return tok.translate(_DIGITISH) if any(c.isdigit() for c in tok) else tok
    return _NUMTOKEN.sub(fix, text)


class PPOCR:
    def __init__(self, model_dir: str, det: str = "PP-OCRv6_tiny_det", rec: str = "PP-OCRv6_tiny_rec", threads: int = 0):
        so = ort.SessionOptions()
        if threads:
            so.intra_op_num_threads = threads
        t0 = time.time()
        self.det_dir, self.rec_dir = os.path.join(model_dir, det), os.path.join(model_dir, rec)
        self.det = ort.InferenceSession(os.path.join(self.det_dir, "inference.onnx"), so, providers=["CPUExecutionProvider"])
        self.rec = ort.InferenceSession(os.path.join(self.rec_dir, "inference.onnx"), so, providers=["CPUExecutionProvider"])
        dcfg = yaml.safe_load(open(os.path.join(self.det_dir, "inference.yml"), encoding="utf-8"))
        rcfg = yaml.safe_load(open(os.path.join(self.rec_dir, "inference.yml"), encoding="utf-8"))
        norm = next(o["NormalizeImage"] for o in dcfg["PreProcess"]["transform_ops"] if "NormalizeImage" in o)
        self.mean = np.array(norm["mean"], dtype=np.float32)
        self.std = np.array(norm["std"], dtype=np.float32)
        pp = dcfg["PostProcess"]
        self.thresh, self.box_thresh, self.unclip_ratio = pp["thresh"], pp["box_thresh"], pp["unclip_ratio"]
        self.max_candidates = pp.get("max_candidates", 1000)
        rshape = next(o["RecResizeImg"]["image_shape"] for o in rcfg["PreProcess"]["transform_ops"] if "RecResizeImg" in o)
        self.rec_h, self.rec_w = int(rshape[1]), int(rshape[2])
        chars = rcfg["PostProcess"]["character_dict"]
        self.charset = ["<blank>"] + [str(c) for c in chars] + [" "]
        self.names = {"det": dcfg["Global"]["model_name"], "rec": rcfg["Global"]["model_name"]}
        self.load_s = round(time.time() - t0, 3)

    # ------------------------------------------------------------ detection
    def _det_input(self, img, limit_min=64, max_side=4000):
        h, w = img.shape[:2]
        ratio = 1.0
        if min(h, w) < limit_min:
            ratio = limit_min / min(h, w)
        if max(h, w) * ratio > max_side:
            ratio = max_side / max(h, w)
        rh, rw = max(32, int(round(h * ratio / 32) * 32)), max(32, int(round(w * ratio / 32) * 32))
        x = cv2.resize(img, (rw, rh)).astype(np.float32) / 255.0
        x = (x - self.mean) / self.std
        return x.transpose(2, 0, 1)[None], rh / h, rw / w

    @staticmethod
    def _mini_box(contour):
        rect = cv2.minAreaRect(contour)
        pts = sorted(cv2.boxPoints(rect).tolist(), key=lambda p: p[0])
        l1, l2 = sorted(pts[:2], key=lambda p: p[1]), sorted(pts[2:], key=lambda p: p[1])
        return np.array([l1[0], l2[0], l2[1], l1[1]], dtype=np.float32), min(rect[1])

    @staticmethod
    def _box_score(prob, box):
        h, w = prob.shape
        xs, ys = box[:, 0], box[:, 1]
        x0, x1 = int(np.clip(np.floor(xs.min()), 0, w - 1)), int(np.clip(np.ceil(xs.max()), 0, w - 1))
        y0, y1 = int(np.clip(np.floor(ys.min()), 0, h - 1)), int(np.clip(np.ceil(ys.max()), 0, h - 1))
        mask = np.zeros((y1 - y0 + 1, x1 - x0 + 1), dtype=np.uint8)
        cv2.fillPoly(mask, [(box - [x0, y0]).astype(np.int32)], 1)
        return float(cv2.mean(prob[y0:y1 + 1, x0:x1 + 1], mask)[0])

    def _unclip(self, box):
        poly = Polygon(box)
        if poly.length == 0:
            return None
        dist = poly.area * self.unclip_ratio / poly.length
        out = poly.buffer(dist, join_style=1)  # round joins, like pyclipper JT_ROUND
        if out.is_empty or out.geom_type != "Polygon":
            return None
        return np.array(out.exterior.coords, dtype=np.float32)

    def detect(self, img):
        x, ry, rx = self._det_input(img)
        prob = self.det.run(None, {"x": x})[0][0, 0]
        bitmap = (prob > self.thresh).astype(np.uint8) * 255
        contours, _ = cv2.findContours(bitmap, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        H, W = img.shape[:2]
        for c in contours[: self.max_candidates]:
            box, side = self._mini_box(c)
            if side < 3 or self._box_score(prob, box) < self.box_thresh:
                continue
            exp = self._unclip(box)
            if exp is None:
                continue
            box, side = self._mini_box(exp.reshape(-1, 1, 2))
            if side < 5:
                continue
            box[:, 0] = np.clip(np.round(box[:, 0] / rx), 0, W)
            box[:, 1] = np.clip(np.round(box[:, 1] / ry), 0, H)
            boxes.append(box)
        boxes.sort(key=lambda b: (b[0][1], b[0][0]))
        for i in range(len(boxes) - 1):  # reading order: same line (within 10 px) -> left to right
            for j in range(i, -1, -1):
                if abs(boxes[j + 1][0][1] - boxes[j][0][1]) < 10 and boxes[j + 1][0][0] < boxes[j][0][0]:
                    boxes[j], boxes[j + 1] = boxes[j + 1], boxes[j]
                else:
                    break
        return boxes

    # ------------------------------------------------------------ recognition
    @staticmethod
    def _crop(img, box):
        w = int(max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[2] - box[3])))
        h = int(max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2])))
        m = cv2.getPerspectiveTransform(box, np.float32([[0, 0], [w, 0], [w, h], [0, h]]))
        crop = cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)
        if crop.shape[0] / max(1, crop.shape[1]) >= 1.5:
            crop = np.rot90(crop)
        return crop

    def recognize(self, crops, batch=8):
        out = [None] * len(crops)
        order = np.argsort([c.shape[1] / max(1, c.shape[0]) for c in crops])
        for s in range(0, len(crops), batch):
            idx = order[s:s + batch]
            max_ratio = max(self.rec_w / self.rec_h, *[crops[i].shape[1] / max(1, crops[i].shape[0]) for i in idx])
            W = int(math.ceil(self.rec_h * max_ratio))
            x = np.zeros((len(idx), 3, self.rec_h, W), dtype=np.float32)
            for k, i in enumerate(idx):
                c = crops[i]
                rw = min(W, int(math.ceil(self.rec_h * c.shape[1] / max(1, c.shape[0]))))
                r = cv2.resize(c, (max(1, rw), self.rec_h)).astype(np.float32) / 255.0
                x[k, :, :, :rw] = ((r - 0.5) / 0.5).transpose(2, 0, 1)
            logits = self.rec.run(None, {"x": x})[0]
            for k, i in enumerate(idx):
                ids, probs = logits[k].argmax(1), logits[k].max(1)
                chars, confs, prev = [], [], -1
                for t, p in zip(ids, probs):
                    if t != prev and t != 0:
                        chars.append(self.charset[t] if t < len(self.charset) else "")
                        confs.append(float(p))
                    prev = t
                out[i] = ("".join(chars), float(np.mean(confs)) if confs else 0.0)
        return out

    # ------------------------------------------------------------ full page
    def run(self, image_bytes: bytes, min_score: float = 0.5) -> dict:
        t0 = time.time()
        img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("not a decodable image")
        H, W = img.shape[:2]
        boxes = self.detect(img)
        t1 = time.time()
        texts = self.recognize([self._crop(img, b) for b in boxes]) if boxes else []
        lines = []
        for b, (txt, sc) in zip(boxes, texts):
            raw = txt.strip()
            txt = fix_digits(raw)
            if txt.strip() and sc >= min_score:
                x0, y0 = float(b[:, 0].min()), float(b[:, 1].min())
                x1, y1 = float(b[:, 0].max()), float(b[:, 1].max())
                lines.append({"text": txt.strip(), "score": round(sc, 3), **({"raw": raw} if raw != txt.strip() else {}),
                              "bbox": [round(x0 / W * 1000), round(y0 / H * 1000), round(x1 / W * 1000), round(y1 / H * 1000)]})
        # Rows: boxes whose vertical centres fall within the other's height are one printed line
        # ("Available from:" + the handwritten "4:00 PM" next to it), joined left to right.
        rows: list[list[dict]] = []
        for ln in sorted(lines, key=lambda l: (l["bbox"][1] + l["bbox"][3]) / 2):
            cy = (ln["bbox"][1] + ln["bbox"][3]) / 2
            if rows:
                r = rows[-1]
                ry0, ry1 = min(x["bbox"][1] for x in r), max(x["bbox"][3] for x in r)
                if ry0 <= cy <= ry1:
                    r.append(ln)
                    continue
            rows.append([ln])
        text_rows = ["  ".join(x["text"] for x in sorted(r, key=lambda l: l["bbox"][0])) for r in rows]
        return {"lines": lines, "text": "\n".join(text_rows), "size": [W, H],
                "boxes_found": len(boxes), "det_s": round(t1 - t0, 3), "rec_s": round(time.time() - t1, 3),
                "models": self.names}
