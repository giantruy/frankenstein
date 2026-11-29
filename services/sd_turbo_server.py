"""SD-Turbo image service (authenticated HTTP) for the SD device (Windows 10, 32 GB).

  POST /generate {"prompt", "steps": 1, "width": 512, "height": 512, "seed": 42}
               -> {"image_b64": PNG, "seconds", "model", "steps", "size"}
  GET  /health   {"status": "ok", "model", "backend", "load_s"}

Backends
  optimum    (default) the OpenVINO SD-Turbo already on the device: rupeshs/sd-turbo-openvino through
             optimum-intel's OVStableDiffusionPipeline (pip install "optimum[openvino]" diffusers pillow).
             SD-Turbo is distilled for 1-4 steps with guidance off (guidance_scale 0).
  fastsdcpu  forward to a running FastSD CPU API server (python src/app.py --api) at --upstream; it already loads
             rupeshs/sd-turbo-openvino with OpenVINO. The request mapping follows FastSD CPU's /api/generate; check it
             against your FastSD CPU version (not verified here).
  mock       SIMULATED: returns a generated gradient PNG (tests only; labelled "simulated": true).

  run: set FRANK_SERVICE_KEY=...   then   python -m services.sd_turbo_server --port 8060
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.authhttp import load_key, serve  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8060)
    ap.add_argument("--key-file")
    ap.add_argument("--backend", choices=["optimum", "fastsdcpu", "mock"], default="optimum")
    ap.add_argument("--model", default="rupeshs/sd-turbo-openvino", help="HF id or local folder of the OpenVINO model")
    ap.add_argument("--upstream", default="http://127.0.0.1:8000", help="FastSD CPU API base URL (fastsdcpu backend)")
    ap.add_argument("--max-steps", type=int, default=4)
    a = ap.parse_args()
    key = load_key(a.key_file)
    t0 = time.time()
    pipe = None
    if a.backend == "optimum":
        from optimum.intel.openvino import OVStableDiffusionPipeline
        pipe = OVStableDiffusionPipeline.from_pretrained(a.model, compile=True)
    load_s = round(time.time() - t0, 1)

    def generate(body):
        prompt = (body.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("prompt is required")
        steps = max(1, min(int(body.get("steps", 1)), a.max_steps))
        w, h = int(body.get("width", 512)), int(body.get("height", 512))
        seed = int(body.get("seed", 42))
        t1 = time.time()
        if a.backend == "optimum":
            import numpy as np
            np.random.seed(seed)
            img = pipe(prompt=prompt, num_inference_steps=steps, guidance_scale=0.0, width=w, height=h).images[0]
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode()
        elif a.backend == "fastsdcpu":
            req = {"prompt": prompt, "diffusion_task": "text_to_image", "use_openvino": True,
                   "openvino_lcm_model_id": a.model, "inference_steps": steps, "guidance_scale": 1.0,
                   "image_width": w, "image_height": h, "seed": seed, "use_seed": True, "number_of_images": 1}
            r = urllib.request.Request(a.upstream.rstrip("/") + "/api/generate", data=json.dumps(req).encode(),
                                       headers={"Content-Type": "application/json"})
            data = json.load(urllib.request.urlopen(r, timeout=600))
            imgs = data.get("images") or []
            if not imgs:
                raise RuntimeError(f"FastSD CPU returned no image: {str(data)[:200]}")
            b64 = imgs[0].split(",")[-1]
        else:  # SIMULATED
            from frankenstein.worker import write_png
            import tempfile
            p = os.path.join(tempfile.gettempdir(), f"sdmock_{os.getpid()}.png")
            write_png(p, 128, 128, seed=seed)
            b64 = base64.b64encode(open(p, "rb").read()).decode()
        return {"image_b64": b64, "seconds": round(time.time() - t1, 2), "model": a.model, "steps": steps,
                "size": [w, h], "simulated": a.backend == "mock"}

    serve(a.host, a.port, key, {"/generate": generate},
          lambda: {"model": a.model, "backend": a.backend, "load_s": load_s, "simulated": a.backend == "mock"},
          "SD-Turbo image service")


if __name__ == "__main__":
    main()
