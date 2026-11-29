"""Where the dispatcher keeps its data, and crash-safe JSON writes.

Paths are module attributes so tests can point them at a temporary folder (storage.RUNS_DIR = ...).
"""
from __future__ import annotations

import json
import os
import uuid

from .common import ROOT

RUNS_DIR = os.path.join(ROOT, "runs")

UI_DIR = os.path.join(ROOT, "ui")

PACKETS_DIR = os.path.join(ROOT, "packets")

CHATS_DIR = os.path.join(RUNS_DIR, "_chats")


def atomic_write_json(path: str, obj, indent: int | None = 1):
    """Write JSON so a crash or power cut never leaves a half-written file: temp file in the same folder, then
    an atomic rename over the old one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=indent, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
