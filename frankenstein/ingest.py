"""Turn uploaded files into a document inventory of small units (one page or short passage each)."""
from __future__ import annotations

import os
import re
import struct

from .pdfmini import read_pdf_pages

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
TEXT_EXT = {".txt", ".eml", ".md"}


def image_size(path: str):
    with open(path, "rb") as f:
        head = f.read(32)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", head[16:24])
            return w, h
        if head[:2] == b"\xff\xd8":
            f.seek(2)
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    return None
                ln = struct.unpack(">H", f.read(2))[0]
                if 0xC0 <= marker[1] <= 0xCF and marker[1] not in (0xC4, 0xC8, 0xCC):
                    f.read(1)
                    h, w = struct.unpack(">HH", f.read(4))
                    return w, h
                f.seek(ln - 2, 1)
    return None


def _split_email(text: str) -> list[str]:
    starts = [m.start() for m in re.finditer(r"(?m)^From:\s", text)]
    if not starts:
        return []
    msgs = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else len(text)
        chunk = text[s:e]
        chunk = re.sub(r"\n-{3,}\s*$", "", chunk.rstrip()).strip()
        msgs.append(chunk)
    return msgs


def _split_passages(text: str, limit: int = 1200) -> list[str]:
    if re.search(r"(?m)^-{3,}\s*$", text):  # explicit separators: one entry (sign-up, budget page, notice) per passage
        return [c.strip() for c in re.split(r"(?m)^-{3,}\s*$", text) if c.strip()]
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) > limit:
            out.append(cur); cur = ""
        cur = (cur + "\n\n" + p).strip()
    if cur:
        out.append(cur)
    return out


def build_inventory(src_dir: str) -> list[dict]:
    units: list[dict] = []
    for name in sorted(os.listdir(src_dir)):
        path = os.path.join(src_dir, name)
        if not os.path.isfile(path):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext in IMAGE_EXT:
            size = image_size(path)
            units.append({"unit_id": name, "doc": name, "kind": "image", "locator": None, "text": None,
                          "size": size, "preview": f"scanned image {size[0]}x{size[1]}" if size else "scanned image"})
        elif ext == ".pdf":
            for i, t in enumerate(read_pdf_pages(path), start=1):
                units.append({"unit_id": f"{name}#p{i}", "doc": name, "kind": "text", "locator": f"page={i}",
                              "page": i, "text": t, "preview": t[:280]})
        elif ext in TEXT_EXT:
            text = open(path, encoding="utf-8", errors="replace").read()
            msgs = _split_email(text)
            if msgs:
                for i, m in enumerate(msgs, start=1):
                    units.append({"unit_id": f"{name}#m{i}", "doc": name, "kind": "text", "locator": f"message={i}",
                                  "text": m, "preview": m[:280]})
            else:
                for i, p in enumerate(_split_passages(text), start=1):
                    units.append({"unit_id": f"{name}#s{i}", "doc": name, "kind": "text", "locator": f"passage={i}",
                                  "text": p, "preview": p[:280]})
    return units
