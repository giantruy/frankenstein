"""all-MiniLM-L6-v2 embedding service (authenticated, OpenAI-compatible /v1/embeddings) on ONNX Runtime.

Prefer llama.cpp when the installed build supports it:
    llama-server -m all-MiniLM-L6-v2-Q8_0.gguf --embeddings --pooling mean --api-key-file key.txt --port 8081
This service is the ONNX alternative (the Pi already runs MiniLM with ONNX):
  POST /v1/embeddings {"input": ["text", ...]} -> {"data": [{"index", "embedding"}], "model", "usage"}
  GET  /health
Needs: onnxruntime, numpy, and the model folder with model.onnx + vocab.txt (e.g. the onnx/ export of
sentence-transformers/all-MiniLM-L6-v2). Tokenizer: BERT uncased WordPiece, implemented here (no `tokenizers` needed).
Pooling: attention-masked mean, then L2 normalisation (as sentence-transformers does for this model).
  run: FRANK_SERVICE_KEY=... python3 -m services.embed_server --model-dir ~/models/all-MiniLM-L6-v2 --port 8081
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.authhttp import load_key, serve  # noqa: E402


class WordPiece:
    def __init__(self, vocab_path: str, max_len: int = 256):
        self.vocab = {t.rstrip("\n"): i for i, t in enumerate(open(vocab_path, encoding="utf-8"))}
        self.max_len = max_len
        self.cls, self.sep, self.unk = self.vocab["[CLS]"], self.vocab["[SEP]"], self.vocab["[UNK]"]

    @staticmethod
    def _basic(text: str) -> list[str]:
        text = unicodedata.normalize("NFD", text.lower())
        text = "".join(c for c in text if unicodedata.category(c) != "Mn")  # strip accents (uncased model)
        out = []
        for tok in text.split():
            out += [t for t in re.split(r"([^\w]|_)", tok) if t and not t.isspace()]
        return out

    def encode(self, text: str) -> list[int]:
        ids = [self.cls]
        for word in self._basic(text):
            start, pieces = 0, []
            while start < len(word):
                end, cur = len(word), None
                while start < end:
                    sub = word[start:end] if start == 0 else "##" + word[start:end]
                    if sub in self.vocab:
                        cur = self.vocab[sub]
                        break
                    end -= 1
                if cur is None:
                    pieces = [self.unk]
                    break
                pieces.append(cur)
                start = end
            ids += pieces
            if len(ids) >= self.max_len - 1:
                break
        return ids[: self.max_len - 1] + [self.sep]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--key-file")
    ap.add_argument("--model-dir", required=True, help="folder with model.onnx (or onnx/model.onnx) and vocab.txt")
    ap.add_argument("--threads", type=int, default=0)
    a = ap.parse_args()
    key = load_key(a.key_file)
    import numpy as np
    import onnxruntime as ort
    onnx_path = next(p for p in (os.path.join(a.model_dir, "model.onnx"), os.path.join(a.model_dir, "onnx", "model.onnx"))
                     if os.path.exists(p))
    so = ort.SessionOptions()
    if a.threads:
        so.intra_op_num_threads = a.threads
    t0 = time.time()
    sess = ort.InferenceSession(onnx_path, so, providers=["CPUExecutionProvider"])
    tok = WordPiece(os.path.join(a.model_dir, "vocab.txt"))
    names = {i.name for i in sess.get_inputs()}
    load_s = round(time.time() - t0, 2)

    def embed(body):
        texts = body.get("input")
        if isinstance(texts, str):
            texts = [texts]
        if not texts or not all(isinstance(t, str) for t in texts):
            raise ValueError("input must be a string or a list of strings")
        out, n_tok = [], 0
        for i in range(0, len(texts), 16):
            batch = [tok.encode(t) for t in texts[i:i + 16]]
            L = max(len(b) for b in batch)
            ids = np.zeros((len(batch), L), dtype=np.int64)
            mask = np.zeros((len(batch), L), dtype=np.int64)
            for k, b in enumerate(batch):
                ids[k, :len(b)] = b
                mask[k, :len(b)] = 1
                n_tok += len(b)
            feeds = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in names:
                feeds["token_type_ids"] = np.zeros_like(ids)
            hidden = sess.run(None, feeds)[0]
            m = mask[:, :, None].astype(np.float32)
            v = (hidden * m).sum(1) / np.clip(m.sum(1), 1e-9, None)
            v = v / np.clip(np.linalg.norm(v, axis=1, keepdims=True), 1e-12, None)
            out += v.tolist()
        return {"object": "list", "model": "all-MiniLM-L6-v2",
                "data": [{"object": "embedding", "index": i, "embedding": e} for i, e in enumerate(out)],
                "usage": {"prompt_tokens": n_tok, "total_tokens": n_tok}}

    serve(a.host, a.port, key, {"/v1/embeddings": embed}, lambda: {"model": "all-MiniLM-L6-v2", "load_s": load_s},
          "MiniLM embedding service")


if __name__ == "__main__":
    main()
