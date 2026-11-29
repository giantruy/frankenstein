"""PP-OCRv6 OCR service (authenticated HTTP) for the OCR device.

  POST /ocr    {"image_b64": "..."} -> {"lines": [{text, score, bbox (0-1000 scale)}], "text", "size", "det_s", "rec_s", "models"}
  GET  /health {"status": "ok", "models": ..., "load_s": ...}

Runs PP-OCRv6 (tiny by default) through frankenstein/ocr_ppocr.py on ONNX Runtime. On x86 machines where the
`paddleocr` package installs, --backend paddleocr uses PaddleOCR itself (same response shape).
  setup:  .\\scripts\\setup_ocr.ps1
  run:    set FRANK_SERVICE_KEY=...   (or --key-file secrets\\win11-ocr.key)
          %LOCALAPPDATA%\\frankenstein-ocr\\venv\\Scripts\\python.exe -m services.ocr_server --port 8070
"""
from __future__ import annotations

import argparse
import base64
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.authhttp import load_key, serve  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8070)
    ap.add_argument("--key-file")
    ap.add_argument("--model-dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "ocr"))
    ap.add_argument("--det", default="PP-OCRv6_tiny_det")
    ap.add_argument("--rec", default="PP-OCRv6_tiny_rec")
    ap.add_argument("--backend", choices=["onnx", "paddleocr"], default="onnx")
    a = ap.parse_args()
    key = load_key(a.key_file)
    t0 = time.time()
    if a.backend == "onnx":
        from frankenstein.ocr_ppocr import PPOCR
        ocr = PPOCR(a.model_dir, a.det, a.rec)
        run = ocr.run
        models = ocr.names
    else:  # PaddleOCR 3.x package (x86 machines): normalise its output to the same shape
        from paddleocr import PaddleOCR
        import numpy as np
        import cv2
        p = PaddleOCR(text_detection_model_name=a.det, text_recognition_model_name=a.rec,
                      use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False)
        models = {"det": a.det, "rec": a.rec}

        def run(image_bytes):
            img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
            H, W = img.shape[:2]
            t1 = time.time()
            r = p.predict(img)[0]
            lines = [{"text": t, "score": round(float(s), 3),
                      "bbox": [round(float(b[0]) / W * 1000), round(float(b[1]) / H * 1000),
                               round(float(b[2]) / W * 1000), round(float(b[3]) / H * 1000)]}
                     for t, s, b in zip(r["rec_texts"], r["rec_scores"], r["rec_boxes"]) if t.strip()]
            return {"lines": lines, "text": "\n".join(ln["text"] for ln in lines), "size": [W, H],
                    "det_s": None, "rec_s": round(time.time() - t1, 3), "models": models}
    load_s = round(time.time() - t0, 2)

    def ocr_route(body):
        data = body.get("image_b64")
        if not data:
            raise ValueError("image_b64 is required")
        t1 = time.time()
        out = run(base64.b64decode(data))
        out["seconds"] = round(time.time() - t1, 3)
        return out

    serve(a.host, a.port, key, {"/ocr": ocr_route}, lambda: {"models": models, "load_s": load_s, "backend": a.backend},
          "PP-OCRv6 OCR service")


if __name__ == "__main__":
    main()
